"""
국내 주식 거래량 급증 초기 종목 1차 스크리너 (정량 필터 + 점수화)

- 데이터: KRX(pykrx, 로그인 필요) + 네이버 수정주가(pykrx 경유) + DART 공시(선택)
- 출력: out/<기준일>/candidates.csv, excluded.csv, meta.json
- LLM 은 이 결과 파일만 해석한다. 이 스크립트가 계산하지 않은 수치는 '확인 불가'.

실행:
    export KRX_ID=... KRX_PW=...        # pykrx 1.2.10+ 필수
    export DART_API_KEY=...             # 선택 (공시 이벤트 체크)
    python screener.py --date 20261208
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pandas as pd
import groups as G


# ─────────────────────────────────────────────────────────────
# 설정 (모든 조건은 여기서만 정의한다)
# ─────────────────────────────────────────────────────────────
@dataclass
class Config:
    min_trading_value: int = 10_000_000_000      # 거래대금 100억 원 이상
    min_vol_ratio: float = 2.5                   # 당일 거래량 / 직전 20일 평균(당일 제외)
    chg_lower: float = -3.0                      # 당일 등락률 > -3%
    chg_upper: float = 3.0                       # 당일 등락률 < +3%
    max_ret_5d: float = 0.05                     # 5일 누적 +5% 초과 제외
    max_ret_20d: float = 0.10                    # 20일 누적 +10% 초과 제외
    spike_5d: float = 0.10                       # 최근 5일 중 하루 +10% 이상 제외
    theme_spike_20d: float = 0.15                # 최근 20일 중 하루 +15% 이상 = 테마성 급등 제외
    near_52w_high: float = 0.95                  # 종가 >= 52주 고가 × 0.95 제외
    min_history: int = 61                        # MA60 + 20일 평균 계산 최소 거래일
    exclude_name_keywords: tuple = ("스팩", "리츠", "REIT", "인프라", "맥쿼리", "ETN", "ETF")
    investors: tuple = ("외국인", "기관합계", "개인", "연기금", "투신", "사모", "금융투자")
    dart_lookback_days: int = 14
    request_sleep: float = 0.3                   # KRX/네이버 과호출 방지
    # 전략 B: 조용한 매집
    q_min_value: int = 3_000_000_000             # 거래대금 30억 이상
    q_min_streak: int = 5                        # 외국인+기관 합산 순매수 연속일
    q_min_flow_ratio: float = 0.002              # 10일 누적 순매수 / 시총 0.2% 이상
    q_max_box: float = 0.20                      # 20일 박스폭 20% 이하
    q_max_ret_10d: float = 0.05                  # 10일 수익률 ±5% 이내
    # 전략 C: 거래량 고갈 후 첫 증가
    d_min_value: int = 3_000_000_000             # 거래대금 30억 이상
    d_chg_lower: float = -2.0
    d_chg_upper: float = 4.0
    d_min_ratio: float = 1.5                     # 당일 거래량배수 1.5 ~ min_vol_ratio 미만
    d_max_dry: float = 0.6                       # 직전20일/직전120일 평균 거래량 ≤ 0.6
    d_max_bb_pct: float = 0.2                    # 전일 BB폭이 120일 중 하위 20%
    # 전략 D: 추세 전환 (하락 → 횡보/상승)
    r_min_value: int = 3_000_000_000
    r_chg_lower: float = -3.0
    r_chg_upper: float = 5.0
    r_ma60_fall: float = -0.05                   # MA60 이 60거래일 전보다 5% 이상 낮음 = 이전 하락 추세
    r_max_hi52: float = 0.80                     # 종가 ≤ 52주 고가의 80%
    r_max_above_ma120: float = 0.05              # 종가 ≤ MA120 × 1.05 (아직 초기)
    r_max_ret_20d: float = 0.20
    r_min_ma20_slope: float = 0.005              # MA20 5일 기울기 +0.5% 이상
    r_min_off_low: float = 0.05                  # 120일 저점 대비 +5% 이상 반등
    r_min_vs_ma60: float = -0.05                 # 종가 ≥ MA60 × 0.95 (중기선 접근)
    # 전략 E: 눌림목 (상승 추세 중 조정)
    p_min_value: int = 3_000_000_000
    p_min_ret_60d: float = 0.15                  # 60일 수익률 15% 이상 = 상승 추세
    p_pull_min: float = -0.15                    # 20일 고점 대비 -15% ~ -5%
    p_pull_max: float = -0.05
    p_max_above_ma20: float = 0.03               # MA60 ≤ 종가 ≤ MA20 × 1.03
    p_max_vol_5v20: float = 0.9                  # 최근 5일 평균 거래량 / 그 이전 20일 평균 ≤ 0.9
    # 전략 F: 슈팅 후 첫 눌림 (하락 추세 끝 대량 장대양봉 → 조정)
    s_prefilter_value: int = 300_000_000         # 당일 거래대금 3억 이상만 이력 조회 (속도용 1차 필터)
    s_min_shot_value: int = 2_000_000_000        # 슈팅일 거래대금 20억 이상
    s_min_value_mult: float = 5.0                # 슈팅일 거래대금 ≥ 직전 20일 평균 × 5
    s_min_avg_value: int = 300_000_000           # 최근 20일 평균 거래대금 3억 이상 (최소 유동성)
    s_chg_lower: float = -7.0
    s_chg_upper: float = 5.0
    s_min_jump: float = 0.10                     # 슈팅일 일간 상승률 +10% 이상
    s_min_vol_mult: float = 5.0                  # 슈팅일 거래량 ≥ 직전 20일 평균 × 5
    s_days_min: int = 2                          # 슈팅이 2~15 거래일 전
    s_days_max: int = 15
    s_pre_max_hi52: float = 0.70                 # 슈팅 전날 종가 ≤ 52주 고가 × 0.7 (하락 추세 끝)
    s_pull_min: float = -0.20                    # 슈팅 후 고점 대비 -20% ~ -5%
    s_pull_max: float = -0.05
    s_max_post_vol: float = 0.5                  # 슈팅 이후 평균 거래량 ≤ 슈팅일 × 0.5
    # 업종 지수
    sector_exclude: tuple = ("코스피", "코스닥", "KOSPI", "KOSDAQ", "KRX", "대형", "중형", "소형", "200", "100",
                             "150", "50", "배당", "우량", "벤처", "글로벌", "기술성장", "외국", "TOP", "프리미어",
                             "지배구조", "레버리지", "인버스", "선물", "동일가중", "ESG", "중견", "신성장", "밸류업")


DART_RISK_KEYWORDS = {
    "희석/오버행": ["유상증자", "전환사채", "신주인수권", "교환사채", "전환청구", "전환가액",
                "추가상장", "보호예수", "의무보유"],
    "지배구조/대량매매": ["최대주주변경", "대량보유", "주식등의대량보유", "임원ㆍ주요주주", "자기주식처분",
                   "시간외대량매매"],
    "거래소 경고/상폐위험": ["관리종목", "투자주의환기", "투자경고", "투자위험", "상장적격성",
                    "감사의견", "거래정지", "매매거래정지", "불성실공시"],
    "호재성 이벤트": ["단일판매", "공급계약", "자기주식취득", "무상증자", "합병", "분할"],
}


# ─────────────────────────────────────────────────────────────
# 데이터 접근 계층 (테스트 시 이 클래스만 목으로 교체)
# ─────────────────────────────────────────────────────────────
class MarketData:
    def __init__(self, sleep: float):
        from pykrx import stock  # 지연 import: 로그인 메시지 출력 시점 제어
        self.stock = stock
        self.sleep = sleep

    def _wait(self):
        time.sleep(self.sleep)

    def snapshot(self, d: str, market: str) -> pd.DataFrame:
        """KRX 전종목 시세 (원본가). 컬럼: 시가 고가 저가 종가 거래량 거래대금 등락률"""
        self._wait()
        return self.stock.get_market_ohlcv_by_ticker(d, market=market)

    def market_cap(self, d: str, market: str) -> pd.DataFrame:
        self._wait()
        return self.stock.get_market_cap_by_ticker(d, market=market)

    def name(self, ticker: str) -> str:
        return self.stock.get_market_ticker_name(ticker)

    def history(self, start: str, end: str, ticker: str) -> pd.DataFrame:
        """수정주가 일봉 (네이버). 컬럼: 시가 고가 저가 종가 거래량"""
        self._wait()
        return self.stock.get_market_ohlcv_by_date(start, end, ticker, adjusted=True)

    def net_purchase(self, start: str, end: str, market: str, investor: str) -> pd.DataFrame:
        """투자자별 종목 순매수. 순매수거래대금(원) 사용"""
        self._wait()
        return self.stock.get_market_net_purchases_of_equities_by_ticker(start, end, market, investor)

    def index_list(self, d: str, market: str) -> list[str]:
        self._wait()
        return self.stock.get_index_ticker_list(d, market=market)

    def index_name(self, t: str) -> str:
        return self.stock.get_index_ticker_name(t)

    def index_ohlcv(self, start: str, end: str, t: str) -> pd.DataFrame:
        self._wait()
        return self.stock.get_index_ohlcv_by_date(start, end, t)

    def index_members(self, t: str, d: str) -> list[str]:
        self._wait()
        return self.stock.get_index_portfolio_deposit_file(t, d)

    def nearest_business_day(self, d: str) -> str:
        return self.stock.get_nearest_business_day_in_a_week(d, prev=True)


class Dart:
    BASE = "https://opendart.fss.or.kr/api"

    def __init__(self, api_key: str):
        import requests
        self.req = requests
        self.key = api_key
        self._corp_map: dict[str, str] | None = None

    def corp_code(self, stock_code: str) -> str | None:
        if self._corp_map is None:
            r = self.req.get(f"{self.BASE}/corpCode.xml", params={"crtfc_key": self.key}, timeout=30)
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                root = ElementTree.fromstring(z.read(z.namelist()[0]))
            self._corp_map = {
                el.findtext("stock_code").strip(): el.findtext("corp_code")
                for el in root.iter("list") if (el.findtext("stock_code") or "").strip()
            }
        return self._corp_map.get(stock_code)

    def disclosures(self, stock_code: str, bgn: str, end: str) -> list[dict]:
        cc = self.corp_code(stock_code)
        if not cc:
            return []
        r = self.req.get(f"{self.BASE}/list.json", params={
            "crtfc_key": self.key, "corp_code": cc, "bgn_de": bgn, "end_de": end, "page_count": 100,
        }, timeout=15)
        data = r.json()
        return data.get("list", []) if data.get("status") == "000" else []


# ─────────────────────────────────────────────────────────────
# 지표 계산 (순수 함수)
# ─────────────────────────────────────────────────────────────
def second_thursday(y: int, m: int) -> date:
    d = date(y, m, 1)
    first_thu = d + timedelta(days=(3 - d.weekday()) % 7)
    return first_thu + timedelta(days=7)


def calendar_flags(d: date) -> list[str]:
    flags = []
    gap = abs((d - second_thursday(d.year, d.month)).days)
    if gap <= 3:
        flags.append("선물옵션 동시만기 주간" if d.month in (3, 6, 9, 12) else "옵션 만기 주간")
    if d.month in (6, 12):
        flags.append("KOSPI200/KOSDAQ150 정기변경 시즌")
    if d.month in (2, 5, 8, 11):
        flags.append("MSCI 분기 리뷰 시즌")
    if d.month == 12:
        flags.append("연말 대주주 양도세 회피 매도 시즌")
    return flags


def volume_profile_levels(h: pd.DataFrame, close: float, days: int = 60, bins: int = 20) -> tuple:
    """최근 N일 가격대별 거래량 상위 노드 중 현재가 위/아래 가장 가까운 레벨"""
    w = h.tail(days)
    typical = (w["고가"] + w["저가"] + w["종가"]) / 3
    hist, edges = np.histogram(typical, bins=bins, weights=w["거래량"])
    centers = (edges[:-1] + edges[1:]) / 2
    top = centers[np.argsort(hist)[::-1][:5]]  # 상위 5개 매물대
    above = sorted(c for c in top if c > close * 1.005)
    below = sorted((c for c in top if c < close * 0.995), reverse=True)
    return (round(above[0]) if above else None, round(below[0]) if below else None)


BOTTOM_MAX = 15   # 바닥 패턴 관찰 목록 최대 종목 수


def sanitize(h: pd.DataFrame) -> pd.DataFrame:
    """거래정지일 등 시가·고가·저가가 0 인 행은 종가로 채운다 (네이버 일봉 특성)"""
    h = h.copy()
    h = h[h["종가"] > 0]
    for col in ("시가", "고가", "저가"):
        h[col] = h[col].where(h[col] > 0, h["종가"])
    return h


def compute_metrics(h: pd.DataFrame, cfg: Config) -> dict:
    c, hi, lo, v = h["종가"], h["고가"], h["저가"], h["거래량"]
    close = float(c.iloc[-1])
    pct = c.pct_change()

    avg20_vol = float(v.iloc[-21:-1].mean())             # 당일 제외 직전 20거래일
    hi52 = float(hi.tail(250).max())
    rng20_hi, rng20_lo = float(hi.tail(20).max()), float(lo.tail(20).min())
    day_h, day_l = float(hi.iloc[-1]), float(lo.iloc[-1])
    ma5, ma20, ma60 = (float(c.rolling(n).mean().iloc[-1]) for n in (5, 20, 60))
    low_recent = float(lo.iloc[-20:].min())
    low_prev = float(lo.iloc[-40:-20].min()) if len(lo) >= 40 else np.nan
    res_vp, sup_vp = volume_profile_levels(h, close)
    prior_spikes = int((v.iloc[-11:-1] >= v.iloc[-31:-11].mean() * 2).sum()) if len(v) >= 31 else 0

    return {
        "당일거래량": int(v.iloc[-1]),
        "20일평균거래량": round(avg20_vol),
        "거래량배수": round(float(v.iloc[-1]) / avg20_vol, 2) if avg20_vol > 0 else np.nan,
        "수익률_5일": round(close / float(c.iloc[-6]) - 1, 4),
        "수익률_20일": round(close / float(c.iloc[-21]) - 1, 4),
        "최근5일_최대일간상승": round(float(pct.iloc[-5:].max()), 4),
        "최근20일_최대일간상승": round(float(pct.iloc[-20:].max()), 4),
        "52주고가": round(hi52),
        "52주고가대비": round(close / hi52, 4),
        "당일고가경신여부": day_h >= hi52,
        "20일_박스상단": round(rng20_hi),
        "20일_박스하단": round(rng20_lo),
        "20일_박스폭": round((rng20_hi - rng20_lo) / rng20_lo, 4),
        "종가위치_당일range": round((close - day_l) / (day_h - day_l), 2) if day_h > day_l else 0.5,
        "MA5": round(ma5), "MA20": round(ma20), "MA60": round(ma60),
        "MA배열": ("정배열" if ma5 > ma20 > ma60 else "역배열" if ma5 < ma20 < ma60 else "혼조"),
        "최근20일저점": round(low_recent),
        "직전20일저점": round(low_prev) if not np.isnan(low_prev) else None,
        "저점상승여부": bool(low_recent >= low_prev) if not np.isnan(low_prev) else None,
        "60일고가": round(float(hi.tail(60).max())),
        "60일고가까지": round(float(hi.tail(60).max()) / close - 1, 4),
        "매물대_저항": res_vp, "매물대_지지": sup_vp,
        "최근10일_이전거래량급증일수": prior_spikes,
    }


def exclusion_reason(m: dict, cfg: Config) -> str | None:
    if m["거래량배수"] < cfg.min_vol_ratio:
        return f"거래량배수 {m['거래량배수']} < {cfg.min_vol_ratio}"
    if m["수익률_5일"] > cfg.max_ret_5d:
        return f"5일 누적 {m['수익률_5일']:.1%} > {cfg.max_ret_5d:.0%}"
    if m["수익률_20일"] > cfg.max_ret_20d:
        return f"20일 누적 {m['수익률_20일']:.1%} > {cfg.max_ret_20d:.0%}"
    if m["최근5일_최대일간상승"] >= cfg.spike_5d:
        return f"최근 5일 내 일간 +{m['최근5일_최대일간상승']:.1%}"
    if m["최근20일_최대일간상승"] >= cfg.theme_spike_20d:
        return f"최근 20일 내 일간 +{m['최근20일_최대일간상승']:.1%} (테마성 급등)"
    if m["당일고가경신여부"] or m["52주고가대비"] >= cfg.near_52w_high:
        return f"52주 신고가 근접 ({m['52주고가대비']:.1%})"
    return None


# ─────────────────────────────────────────────────────────────
# 점수 (루브릭 고정 — 프롬프트에도 동일 표기)
# ─────────────────────────────────────────────────────────────
def score(m: dict, s: dict) -> dict:
    r = m["거래량배수"]
    vol = 25 if 6 <= r < 10 else 20 if 4 <= r < 6 else 18 if r >= 10 else 12   # 10배↑는 이벤트성 의심 감점

    w = m["20일_박스폭"]
    stab = (10 if w <= 0.10 else 7 if w <= 0.15 else 4 if w <= 0.20 else 0)
    stab += 5 if abs(s["등락률"]) <= 1.5 else 3
    p = m["종가위치_당일range"]
    stab += 5 if p >= 0.5 else 3 if p >= 0.3 else 0

    def pos(x):  # 확인 불가(None)는 0점
        return x is not None and not pd.isna(x) and x > 0
    flow = 5 * sum(pos(s.get(k)) for k in ("외국인_당일", "기관합계_당일", "외국인_5일", "기관합계_5일"))

    tv, turn = s["거래대금"], s.get("회전율")
    liq = 8 if tv >= 50_000_000_000 else 6 if tv >= 20_000_000_000 else 4
    liq += 0 if turn is None or pd.isna(turn) else (7 if turn >= 0.01 else 5 if turn >= 0.005 else 2)

    tech = {"정배열": 6, "혼조": 3, "역배열": 1}[m["MA배열"]]
    tech += 4 if s["종가"] >= m["MA20"] else 0
    tech += 4 if m["저점상승여부"] else 0
    g = m["60일고가까지"]
    tech += 6 if g >= 0.10 else 4 if g >= 0.05 else 1

    return {"점수_거래량": vol, "점수_안정성": stab, "점수_수급": flow, "점수_유동성": liq,
            "점수_기술": tech, "총점": vol + stab + flow + liq + tech}


def suggest_tier(row: dict) -> str:
    risky = bool(row.get("공시_리스크")) and any(
        k in row["공시_리스크"] for k in ("희석/오버행", "거래소 경고/상폐위험"))
    if risky:
        return "제외 검토(공시 리스크)"
    both = all((row.get(k) or 0) > 0 for k in ("외국인_5일", "기관합계_5일"))
    if row["총점"] >= 70 and both:
        return "최우선 관찰"
    return "추가 관찰"


# ─────────────────────────────────────────────────────────────
# 전략 B: 조용한 매집 / 전략 C: 거래량 고갈 후 첫 증가
# ─────────────────────────────────────────────────────────────
def extra_metrics(h: pd.DataFrame) -> dict:
    """전략 B·C 용 추가 지표 (이력 140일 이상일 때만 의미 있음)"""
    c, v = h["종가"], h["거래량"]
    out: dict = {"시가_당일": int(h["시가"].iloc[-1]),
                 "양봉여부": bool(c.iloc[-1] > h["시가"].iloc[-1]),
                 "수익률_10일": round(float(c.iloc[-1]) / float(c.iloc[-11]) - 1, 4)}
    if len(h) < 140:
        out.update({"거래량_20대120": None, "BB폭": None, "BB폭_분위": None, "직전10일_1.5배일수": None})
        return out
    avg20_prev = float(v.iloc[-21:-1].mean())
    avg120_prev = float(v.iloc[-121:-1].mean())
    ma = c.rolling(20).mean()
    sd = c.rolling(20).std()
    bbw = (4 * sd / ma)                                      # (상단-하단)/중심
    hist_bbw = bbw.iloc[-121:-1].dropna()
    # 직전 10일 각각의 거래량 / 그 날 기준 직전 20일 평균
    prior = [float(v.iloc[i]) / float(v.iloc[i - 20:i].mean()) for i in range(len(v) - 11, len(v) - 1)]
    out.update({
        "거래량_20대120": round(avg20_prev / avg120_prev, 3) if avg120_prev > 0 else None,
        "BB폭": round(float(bbw.iloc[-2]), 4),               # 급증 전날 기준 수축 상태
        "BB폭_분위": round(float((hist_bbw < bbw.iloc[-2]).mean()), 3) if len(hist_bbw) else None,
        "직전10일_1.5배일수": int(sum(p >= 1.5 for p in prior)),
    })
    return out


def common_reject(m: dict, cfg: Config) -> str | None:
    if m["수익률_20일"] > cfg.max_ret_20d:
        return "20일 상승 과다"
    if m["최근5일_최대일간상승"] >= cfg.spike_5d:
        return "5일 내 급등일"
    if m["최근20일_최대일간상승"] >= cfg.theme_spike_20d:
        return "테마성 급등"
    if m["당일고가경신여부"] or m["52주고가대비"] >= cfg.near_52w_high:
        return "52주 신고가 근접"
    return None


def quiet_reject(r: dict, cfg: Config) -> str | None:
    if r["거래대금"] < cfg.q_min_value:
        return "거래대금 부족"
    if r["거래량배수"] >= cfg.min_vol_ratio:
        return "이미 거래량 급증(급증 전략 대상)"
    if r.get("합산순매수_연속일") is None:
        return "수급 확인 불가"
    if r["합산순매수_연속일"] < cfg.q_min_streak:
        return "연속 순매수 부족"
    if (r.get("합산순매수_10일_시총비") or 0) < cfg.q_min_flow_ratio:
        return "누적 순매수 규모 부족"
    if r["20일_박스폭"] > cfg.q_max_box:
        return "횡보 아님(박스폭 초과)"
    if abs(r["수익률_10일"]) > cfg.q_max_ret_10d:
        return "10일 변동 과다"
    return common_reject(r, cfg)


def dryup_reject(r: dict, cfg: Config) -> str | None:
    if r["거래대금"] < cfg.d_min_value:
        return "거래대금 부족"
    if r.get("거래량_20대120") is None:
        return "이력 부족"
    if not (cfg.d_chg_lower < r["등락률"] < cfg.d_chg_upper):
        return "등락률 범위 밖"
    if not (cfg.d_min_ratio <= r["거래량배수"] < cfg.min_vol_ratio):
        return "거래량 증가 범위 밖"
    if r["거래량_20대120"] > cfg.d_max_dry:
        return "거래량 고갈 아님"
    if r["BB폭_분위"] is None or r["BB폭_분위"] > cfg.d_max_bb_pct:
        return "변동성 수축 아님"
    if r["직전10일_1.5배일수"] > 0:
        return "첫 증가 아님"
    if r["수익률_5일"] > cfg.max_ret_5d:
        return "5일 상승 과다"
    return common_reject(r, cfg)


def score_quiet(r: dict) -> dict:
    s = r["합산순매수_연속일"]
    streak = 30 if s >= 10 else 22 if s >= 7 else 15
    fr = r["합산순매수_10일_시총비"]
    size = 25 if fr >= 0.01 else 18 if fr >= 0.005 else 10
    both = 15 if (r.get("외국인_10일") or 0) > 0 and (r.get("기관합계_10일") or 0) > 0 else 5
    w = r["20일_박스폭"]
    box = 20 if w <= 0.08 else 14 if w <= 0.12 else 8
    tech = (5 if r["종가"] >= r["MA20"] else 0) + (5 if r["저점상승여부"] else 0)
    return {"점수_연속성": streak, "점수_규모": size, "점수_동반": both, "점수_횡보": box, "점수_기술": tech,
            "총점": streak + size + both + box + tech}


def score_dryup(r: dict) -> dict:
    dr = r["거래량_20대120"]
    dry = 25 if dr <= 0.4 else 18 if dr <= 0.5 else 10
    bp = r["BB폭_분위"]
    sq = 25 if bp <= 0.05 else 18 if bp <= 0.10 else 10
    candle = (10 if r["양봉여부"] else 0) + (10 if r["종가위치_당일range"] >= 0.5 else 0)
    flow = (7 if (r.get("외국인_당일") or 0) > 0 else 0) + (8 if (r.get("기관합계_당일") or 0) > 0 else 0)
    tech = (5 if r["종가"] >= r["MA20"] else 0) + (5 if r["저점상승여부"] else 0) \
        + (5 if r["60일고가까지"] >= 0.10 else 0)
    return {"점수_고갈": dry, "점수_수축": sq, "점수_캔들": candle, "점수_수급": flow, "점수_기술": tech,
            "총점": dry + sq + candle + flow + tech}


# ─────────────────────────────────────────────────────────────
# 전략 D: 추세 전환 / 전략 E: 눌림목 / 업종 추세 상태
# ─────────────────────────────────────────────────────────────
def trend_metrics(h: pd.DataFrame) -> dict:
    c, hi, lo, v = h["종가"], h["고가"], h["저가"], h["거래량"]
    if len(h) < 181:
        return {"MA120": None, "MA60_기울기60": None}
    ma20, ma60, ma120 = (c.rolling(n).mean() for n in (20, 60, 120))
    close = float(c.iloc[-1])
    vol_prev = float(v.iloc[-25:-5].mean())
    return {
        "MA120": round(float(ma120.iloc[-1])),
        "MA20_기울기5": round(float(ma20.iloc[-1] / ma20.iloc[-6] - 1), 4),
        "MA60_기울기20": round(float(ma60.iloc[-1] / ma60.iloc[-21] - 1), 4),
        "MA60_기울기60": round(float(ma60.iloc[-1] / ma60.iloc[-61] - 1), 4),
        "MA60대비": round(close / float(ma60.iloc[-1]) - 1, 4),
        "MA120대비": round(close / float(ma120.iloc[-1]) - 1, 4),
        "MA20대비": round(close / float(ma20.iloc[-1]) - 1, 4),
        "수익률_60일": round(close / float(c.iloc[-61]) - 1, 4),
        "수익률_120일": round(close / float(c.iloc[-121]) - 1, 4),
        "20일고점대비": round(close / float(hi.tail(20).max()) - 1, 4),
        "120일저점대비": round(close / float(lo.tail(120).min()) - 1, 4),
        "거래량_5대20": round(float(v.iloc[-5:].mean()) / vol_prev, 3) if vol_prev > 0 else None,
    }


def reversal_reject(r: dict, cfg: Config) -> str | None:
    if r["거래대금"] < cfg.r_min_value:
        return "거래대금 부족"
    if r.get("MA60_기울기60") is None:
        return "이력 부족"
    if not (cfg.r_chg_lower < r["등락률"] < cfg.r_chg_upper):
        return "등락률 범위 밖"
    if not (r["MA60_기울기60"] <= cfg.r_ma60_fall and r["52주고가대비"] <= cfg.r_max_hi52):
        return "이전 하락 추세 아님"
    if not (r["종가"] > r["MA20"] and r["MA20_기울기5"] >= cfg.r_min_ma20_slope):
        return "MA20 상승 전환 전"
    if r["120일저점대비"] < cfg.r_min_off_low:
        return "바닥 반등 미약"
    if r["MA60대비"] < cfg.r_min_vs_ma60:
        return "MA60과 거리 멂"
    if not r["저점상승여부"]:
        return "저점 상승 아님"
    if r["MA120대비"] > cfg.r_max_above_ma120:
        return "이미 장기선 위로 상승"
    if r["수익률_20일"] > cfg.r_max_ret_20d:
        return "20일 상승 과다"
    if r["최근5일_최대일간상승"] >= cfg.spike_5d:
        return "5일 내 급등일"
    if r["최근20일_최대일간상승"] >= cfg.theme_spike_20d:
        return "테마성 급등"
    return None


def pullback_reject(r: dict, cfg: Config) -> str | None:
    if r["거래대금"] < cfg.p_min_value:
        return "거래대금 부족"
    if r.get("MA60_기울기60") is None:
        return "이력 부족"
    if not (cfg.chg_lower < r["등락률"] < cfg.chg_upper):
        return "등락률 범위 밖"
    if not (r["MA20"] > r["MA60"] > r["MA120"] and r["MA60_기울기20"] > 0 and r["수익률_60일"] >= cfg.p_min_ret_60d):
        return "상승 추세 아님"
    if not (cfg.p_pull_min <= r["20일고점대비"] <= cfg.p_pull_max):
        return "조정폭 범위 밖"
    if not (r["MA60"] <= r["종가"] <= r["MA20"] * (1 + cfg.p_max_above_ma20)):
        return "지지 구간(MA20~MA60) 밖"
    if r["거래량_5대20"] is None or r["거래량_5대20"] > cfg.p_max_vol_5v20:
        return "조정 중 거래량 감소 아님"
    if r["최근20일_최대일간상승"] >= cfg.theme_spike_20d * 1.5:
        return "테마성 급등"
    return None


def score_reversal(r: dict) -> dict:
    h52 = r["52주고가대비"]
    depth = 20 if h52 <= 0.6 else 15 if h52 <= 0.7 else 10
    lb = r["120일저점대비"]
    base = 20 if 0.05 <= lb <= 0.20 else 12 if 0.20 < lb <= 0.35 else 10 if lb < 0.05 else 5
    turn = (10 if r["종가"] >= r["MA60"] else 0) + (10 if r["MA20_기울기5"] >= 0.01 else 6)
    flow = (10 if (r.get("외국인_5일") or 0) > 0 else 0) + (10 if (r.get("기관합계_5일") or 0) > 0 else 0)
    vr = r.get("거래량_5대20") or 0
    vol = 20 if vr >= 1.3 else 14 if vr >= 1.1 else 6
    return {"점수_하락폭": depth, "점수_바닥": base, "점수_전환": turn, "점수_수급": flow, "점수_거래량": vol,
            "총점": depth + base + turn + flow + vol}


def score_pullback(r: dict) -> dict:
    r60 = r["수익률_60일"]
    trend = 20 if r60 >= 0.4 else 15 if r60 >= 0.25 else 10
    pb = r["20일고점대비"]
    depth = 20 if -0.12 <= pb <= -0.07 else 12
    g = abs(r["MA20대비"])
    sup = 20 if g <= 0.015 else 14 if g <= 0.03 else 8
    vr = r["거래량_5대20"]
    vol = 20 if vr <= 0.6 else 14 if vr <= 0.75 else 8
    flow = (10 if (r.get("외국인_5일") or 0) > 0 else 0) + (10 if (r.get("기관합계_5일") or 0) > 0 else 0)
    return {"점수_추세": trend, "점수_조정폭": depth, "점수_지지": sup, "점수_거래량": vol, "점수_수급": flow,
            "총점": trend + depth + sup + vol + flow}


def shot_metrics(h: pd.DataFrame, cfg: Config, days_min: int | None = None, prefix: str = "") -> dict:
    """최근 days_min(기본 s_days_min)~s_days_max 거래일 전의 대량 장대양봉(슈팅)과 이후 조정 상태"""
    days_min = cfg.s_days_min if days_min is None else days_min
    c, o, hi, v = h["종가"].values, h["시가"].values, h["고가"].values, h["거래량"].values
    n = len(c)
    none = {prefix + "슈팅일": None}
    if n < 140:
        return none
    ma120 = pd.Series(c).rolling(120).mean().values
    for k in range(n - 1 - days_min, n - 2 - cfg.s_days_max, -1):     # 최근 슈팅 우선
        if k < 121:
            break
        jump = c[k] / c[k - 1] - 1
        base = v[k - 20:k].mean()
        if jump < cfg.s_min_jump or base <= 0 or v[k] < cfg.s_min_vol_mult * base:
            continue
        val = c * v                                                          # 거래대금 근사 (종가 × 거래량)
        base_val = val[k - 20:k].mean()
        hi52 = hi[max(0, k - 250):k].max()
        mid = (o[k] + c[k]) / 2 if o[k] > 0 else c[k - 1] + (c[k] - c[k - 1]) / 2
        post_hi = hi[k:].max()
        post_vol = v[k + 1:].mean() if k + 1 < n else v[k]
        low120 = h["저가"].values[max(0, k - 120):k].min()
        out = {
            "슈팅일": h.index[k].strftime("%Y%m%d"), "슈팅경과일": int(n - 1 - k),
            "슈팅전_120일저점대비": round(float(c[k - 1] / low120 - 1), 4) if low120 > 0 else None,
            "슈팅상승률": round(float(jump), 4), "슈팅거래량배수": round(float(v[k] / base), 2),
            "슈팅중간값": round(float(mid)), "슈팅후고점": round(float(post_hi)), "슈팅종가": round(float(c[k])),
            "슈팅전일종가": round(float(c[k - 1])),
            "슈팅후고점대비": round(float(c[-1] / post_hi - 1), 4),
            "조정거래량비": round(float(post_vol / v[k]), 3),
            "슈팅전_52주고가대비": round(float(c[k - 1] / hi52), 4) if hi52 > 0 else None,
            "슈팅전_MA120아래": bool(c[k - 1] < ma120[k - 1]),
            "슈팅거래대금": round(float(val[k])),
            "슈팅거래대금배수": round(float(val[k] / base_val), 2) if base_val > 0 else None,
            "평균거래대금_20일": round(float(val[-20:].mean())),
        }
        return {prefix + k2: v2 for k2, v2 in out.items()}
    return none


def activity_metrics(h: pd.DataFrame) -> dict:
    """요즘 움직이는지: 최근 5일 평균 거래대금 / 직전 60일 평균"""
    val = (h["종가"] * h["거래량"]).values
    if len(val) < 66:
        return {"거래대금_5대60": None}
    base = val[-65:-5].mean()
    return {"거래대금_5대60": round(float(val[-5:].mean() / base), 2) if base > 0 else None}


def shotwatch_eval(h: pd.DataFrame, cfg: Config) -> dict | None:
    """바닥 슈팅 감지 (0~15일 전 슈팅). 관찰 목록용, 매수 신호 아님"""
    m = shot_metrics(h, cfg, days_min=0)
    if m.get("슈팅일") is None:
        return None
    if not m["슈팅전_MA120아래"] or (m["슈팅전_52주고가대비"] or 1) > cfg.s_pre_max_hi52 \
            or (m["슈팅전_120일저점대비"] if m["슈팅전_120일저점대비"] is not None else 1) > 0.15:
        return None
    if m["슈팅거래대금"] < cfg.s_min_shot_value or (m["슈팅거래대금배수"] or 0) < cfg.s_min_value_mult \
            or m["평균거래대금_20일"] < cfg.s_min_avg_value:
        return None
    close = float(h["종가"].iloc[-1])
    if m["슈팅경과일"] == 0:
        st = "오늘 슈팅"
    elif close < m["슈팅중간값"]:
        st = "장대양봉 절반 이탈(무효)"
    elif cfg.s_pull_min <= m["슈팅후고점대비"] <= cfg.s_pull_max and m["슈팅경과일"] >= cfg.s_days_min:
        st = "조정 중"
    elif m["슈팅후고점대비"] > cfg.s_pull_max:
        st = "상승 지속(조정 전)"
    else:
        st = "조정 과다"
    return {**m, "감지상태": st}


def sector_activity(rows: dict, sectors: list[dict]) -> None:
    """업종별 요즘 움직임: 구성 종목 거래대금 증가 중앙값 + 5일 상승 종목 비율"""
    by: dict[str, list[dict]] = {}
    for r in rows.values():
        if r.get("_업종키"):
            by.setdefault(r["_업종키"], []).append(r)
    for sec in sectors:
        lst = by.get(f"{sec['업종']}|{sec['시장']}", [])
        vr = [r["거래대금_5대60"] for r in lst if r.get("거래대금_5대60") is not None]
        up = [r["수익률_5일"] > 0 for r in lst]
        sec["표본종목수"] = len(lst)
        sec["거래대금증가_중앙값"] = round(float(np.median(vr)), 2) if vr else None
        sec["5일상승비율"] = round(sum(up) / len(up), 2) if up else None
        v, b = sec["거래대금증가_중앙값"], sec["5일상승비율"]
        if v is None or len(lst) < 3:
            sec["활성도"] = "판단 불가"
        elif v >= 1.3 and b >= 0.6:
            sec["활성도"] = "요즘 활발"
        elif v >= 1.3:
            sec["활성도"] = "거래 증가"
        elif v <= 0.8:
            sec["활성도"] = "조용함"
        else:
            sec["활성도"] = "보통"


def shot_reject(r: dict, cfg: Config) -> str | None:
    if not (cfg.s_chg_lower < r["등락률"] < cfg.s_chg_upper):
        return "등락률 범위 밖"
    if r.get("슈팅일") is None:
        return "최근 슈팅 없음"
    if r["슈팅거래대금"] < cfg.s_min_shot_value:
        return "슈팅일 거래대금 20억 미만"
    if (r.get("슈팅거래대금배수") or 0) < cfg.s_min_value_mult:
        return "슈팅일 거래대금 배수 부족"
    if r["평균거래대금_20일"] < cfg.s_min_avg_value:
        return "평소 거래대금 3억 미만"
    if not r["슈팅전_MA120아래"] or (r["슈팅전_52주고가대비"] or 1) > cfg.s_pre_max_hi52:
        return "슈팅 전 하락 추세 아님"
    if not (cfg.s_pull_min <= r["슈팅후고점대비"] <= cfg.s_pull_max):
        return "조정폭 범위 밖"
    if r["종가"] < r["슈팅중간값"]:
        return "장대양봉 절반 이탈"
    if r["조정거래량비"] > cfg.s_max_post_vol:
        return "조정 중 거래량 감소 아님"
    return None


def score_shot(r: dict) -> dict:
    j = r["슈팅상승률"]
    jump = 25 if j >= 0.25 else 18 if j >= 0.15 else 12
    m = r["슈팅거래량배수"]
    vol = 15 if m >= 10 else 11 if m >= 7 else 7
    pb = r["슈팅후고점대비"]
    pull = 20 if -0.15 <= pb <= -0.08 else 12
    pv = r["조정거래량비"]
    dry = 20 if pv <= 0.3 else 14 if pv <= 0.4 else 8
    flow = (10 if (r.get("외국인_5일") or 0) > 0 else 0) + (10 if (r.get("기관합계_5일") or 0) > 0 else 0)
    return {"점수_슈팅": jump, "점수_거래량폭발": vol, "점수_조정폭": pull, "점수_거래량감소": dry, "점수_수급": flow,
            "총점": jump + vol + pull + dry + flow}


SHOT_STOP_BUF = 0.03    # 중심값 아래 여유 (휩쏘 방지)
SHOT_ENTRY_MAX_RISK = 0.08  # 진입가 대비 최대 손실 (오닐 7~8%)


def shot_levels(r: dict) -> dict:
    """슈팅 전략 레벨 (대기 진입형)
    - 손절: 장대양봉 중심값 -3%
    - 진입 구간 상단: 손절까지 -8%가 되는 가격 = 중심값 근처 눌림 (현재가가 위에 있으면 '대기')
    - 목표1: 슈팅 후 고점, 목표2: 고점 + 슈팅일 상승폭 (측정 목표)
    """
    close, mid, top = float(r["종가"]), float(r["슈팅중간값"]), float(r["슈팅후고점"])
    stop = mid * (1 - SHOT_STOP_BUF)
    zone_hi = stop / (1 - SHOT_ENTRY_MAX_RISK)
    sup = [float(x) for x in (r.get("매물대_지지"), r.get("MA5"), r.get("MA20"), r.get("MA60"))
           if x is not None and not (isinstance(x, float) and np.isnan(x)) and mid <= float(x) <= zone_hi]
    entry = min(close, max(sup) if sup else zone_hi)
    leg = (float(r["슈팅종가"]) - float(r["슈팅전일종가"])) if r.get("슈팅종가") and r.get("슈팅전일종가") else None
    out = {"진입참고": round(entry), "무효화": round(stop), "1차저항": round(top),
           "2차목표": round(top + leg) if leg else None,
           "손절폭_현재가": round(stop / close - 1, 4), "저항까지_현재가": round(top / close - 1, 4),
           "손절근거": "장대양봉 중심값 -3%", "진입상태": "진입 구간" if close <= entry * 1.03 else
           f"대기 (현재가가 진입 구간보다 {close / entry - 1:+.0%} 위)"}
    out["손익비_현재가"] = round((top - close) / (close - stop), 2) if close > stop else None
    rr = round((top - entry) / (entry - stop), 2) if entry > stop else None
    out["손익비_진입참고"] = rr
    out["손익비_판정"] = "구조 목표 없음" if rr is None else "양호" if rr >= 2 else "보통" if rr >= 1.5 else "미달"
    out["손익비_통과"] = bool(rr and rr >= 1.5)
    return out


def sector_state(t: dict) -> str:
    if t.get("MA60_기울기60") is None:
        return "데이터 부족"
    up = t["MA20"] > t["MA60"] > t["MA120"] and t["MA60_기울기20"] > 0
    if up and t["20일고점대비"] <= -0.03 and t["종가"] >= t["MA60"]:
        return "상승 추세 눌림"
    if up:
        return "상승 추세"
    if (t["MA60_기울기60"] < 0 or t["52주고가대비"] <= 0.85) and t["종가"] > t["MA20"] \
            and t["MA20_기울기5"] > 0 and t["저점상승여부"]:
        return "하락→전환 시도"
    if t["MA20"] < t["MA60"] < t["MA120"]:
        return "하락 추세"
    return "횡보·혼조"


def analyze_sectors(md: MarketData, d: str, start: str, cfg: Config) -> tuple[list[dict], dict[str, str]]:
    """업종 지수별 추세 상태 + 종목→업종 매핑"""
    rows, member_of = [], {}
    bench = {}
    for mkt, bt in (("KOSPI", "1001"), ("KOSDAQ", "2001")):
        try:
            bh = md.index_ohlcv(start, d, bt)
            bench[mkt] = float(bh["종가"].iloc[-1] / bh["종가"].iloc[-21] - 1)
        except Exception as e:  # noqa: BLE001
            print(f"  벤치마크 실패 {bt}: {e!r}", file=sys.stderr)
    for mkt in ("KOSPI", "KOSDAQ"):
        try:
            tickers = md.index_list(d, mkt)
        except Exception as e:  # noqa: BLE001
            print(f"  업종 목록 실패 {mkt}: {e!r}", file=sys.stderr)
            continue
        for it in tickers:
            name = md.index_name(it)
            if any(k in name for k in cfg.sector_exclude):
                continue
            try:
                h = md.index_ohlcv(start, d, it)
                if h.empty or len(h) < 61:
                    continue
                h = sanitize(h[["시가", "고가", "저가", "종가", "거래량"]])
                m = compute_metrics(h, cfg)
                tm = trend_metrics(h)
                row = {"업종코드": it, "업종": name, "시장": mkt, "종가": round(float(h["종가"].iloc[-1]), 2),
                       "등락률_당일": round(float(h["종가"].iloc[-1] / h["종가"].iloc[-2] - 1), 4),
                       "수익률_5일": m["수익률_5일"], "수익률_20일": m["수익률_20일"],
                       "시장대비_20일": round(m["수익률_20일"] - bench[mkt], 4) if mkt in bench else None,
                       "52주고가대비": m["52주고가대비"], "MA배열": m["MA배열"], "저점상승여부": m["저점상승여부"],
                       "MA20": m["MA20"], "MA60": m["MA60"], **tm}
                row["상태"] = sector_state(row)
                row["추세"] = G.trend_now(h["종가"])             # 매수 판단용 단순 추세(상승·하락·횡보)
                members = md.index_members(it, d)
                row["구성종목수"] = len(members)
                for c in members:                    # 가장 세부적인(구성종목이 적은) 업종으로 매핑
                    prev = member_of.get(c)
                    if prev is None or len(members) < prev[1]:
                        member_of[c] = (f"{name}|{mkt}", len(members))
                rows.append(row)
            except Exception as e:  # noqa: BLE001
                print(f"  업종 분석 실패 {it} {name}: {e!r}", file=sys.stderr)
    order = {"하락→전환 시도": 0, "상승 추세 눌림": 1, "상승 추세": 2, "횡보·혼조": 3, "하락 추세": 4, "데이터 부족": 5}
    rows.sort(key=lambda r: (order.get(r["상태"], 9), -(r.get("시장대비_20일") or -9)))
    print(f"  업종 {len(rows)}개 분석", file=sys.stderr)
    return rows, {c: v[0] for c, v in member_of.items()}


def price_levels(r: dict) -> dict:
    """규칙 기반 참고 레벨: 진입 참고(현재가 아래 최근접 지지), 무효화(최근 20일 저점), 1차 저항(현재가 위 최근접)"""
    close = float(r["종가"])
    def ok(x):
        return x is not None and not (isinstance(x, float) and np.isnan(x))
    sup = [float(x) for x in (r.get("매물대_지지"), r.get("MA20"), r.get("MA60")) if ok(x) and float(x) < close]
    named = [("매물대 저항", r.get("매물대_저항")), ("20일 박스 상단", r.get("20일_박스상단")),
             ("60일 고가", r.get("60일고가")), ("120일선", r.get("MA120")), ("60일선", r.get("MA60"))]
    named = [(n, float(x)) for n, x in named if ok(x) and float(x) > close * 1.005]
    res = [x for _, x in named]
    stop = float(r["최근20일저점"])
    entry = max(sup) if sup else close
    if entry <= stop:
        entry = close
    target = min(res) if res else None
    out = {"진입참고": round(entry), "무효화": round(stop), "1차저항": round(target) if target else None,
           "_저항후보": [(n, round(x)) for n, x in named],
           "손절폭_현재가": round(stop / close - 1, 4),
           "저항까지_현재가": round(target / close - 1, 4) if target else None}
    out["손익비_현재가"] = round((target - close) / (close - stop), 2) if target and close > stop else None
    out["손익비_진입참고"] = round((target - entry) / (entry - stop), 2) if target and entry > stop else None
    return out


def sector_member_score(r: dict) -> int:
    """업종 내 관심 종목 정렬용 규칙 점수 (0~7, 백테스트 안 됨)"""
    sc = 0
    sc += 2 if r.get("MA배열") == "정배열" else 0
    sc += 1 if r["종가"] >= r["MA20"] else 0
    sc += 1 if (r.get("MA20_기울기5") or 0) > 0 else 0
    sc += 1 if r["수익률_20일"] > 0 else 0
    sc += 1 if (r.get("합산순매수_10일") or 0) > 0 else 0
    sc += 1 if r.get("저점상승여부") else 0
    return sc


def sector_members(rows: dict, results: dict, top: int = 8) -> list[dict]:
    """업종별(업종키) 거래대금 30억↑ 종목 중 관심 점수 상위 + 스크리너 후보 표시"""
    tags: dict[str, list[str]] = {}
    for key, res in results.items():
        for r in res:
            tags.setdefault(r["종목코드"], []).append(key)
    by: dict[str, list[dict]] = {}
    for t, r in rows.items():
        k = r.get("_업종키")
        if not k or r["거래대금"] < 3_000_000_000:
            continue
        try:
            lv = price_levels(r)
        except Exception:  # noqa: BLE001
            lv = {}
        by.setdefault(k, []).append({
            "업종키": k, "종목코드": t, "종목명": r["종목명"], "시장": r["시장"], "종가": r["종가"],
            "등락률": r["등락률"], "거래대금": r["거래대금"], "수익률_5일": r["수익률_5일"], "수익률_20일": r["수익률_20일"],
            "52주고가대비": r["52주고가대비"], "MA배열": r["MA배열"], "MA20대비": r.get("MA20대비"),
            "합산순매수_10일": r.get("합산순매수_10일"), "관심점수": sector_member_score(r),
            "거래대금_5대60": r.get("거래대금_5대60"),
            "후보전략": ",".join(tags.get(t, [])), "진입참고": lv.get("진입참고"), "무효화": lv.get("무효화"),
            "1차저항": lv.get("1차저항"),
        })
    out = []
    for k, lst in by.items():
        lst.sort(key=lambda x: (not x["후보전략"], -x["관심점수"], -x["수익률_20일"]))
        out += lst[:top]
    return out


def tier_simple(r: dict) -> str:
    risky = isinstance(r.get("공시_리스크"), str) and any(
        k in r["공시_리스크"] for k in ("희석/오버행", "거래소 경고/상폐위험"))
    if risky:
        return "제외 검토(공시 리스크)"
    return "최우선 관찰" if r["총점"] >= 70 else "추가 관찰"


# ─────────────────────────────────────────────────────────────
# 파이프라인
# ─────────────────────────────────────────────────────────────
def is_common_stock(ticker: str, name: str, cfg: Config) -> bool:
    if not ticker.endswith("0"):                   # 우선주(5,7,9,K,L…) 제외
        return False
    return not any(k in name for k in cfg.exclude_name_keywords)


def daily_flows(md: MarketData, days: list[str], investors: tuple) -> dict[str, pd.DataFrame]:
    """투자자별 [종목 x 날짜] 일별 순매수거래대금"""
    out = {}
    for inv in investors:
        cols = {}
        for dd in days:
            parts = []
            for mkt in ("KOSPI", "KOSDAQ"):
                try:
                    parts.append(md.net_purchase(dd, dd, mkt, inv)["순매수거래대금"])
                except Exception as e:  # noqa: BLE001
                    print(f"  일별 수급 실패 {dd}/{mkt}/{inv}: {e}", file=sys.stderr)
            cols[dd] = pd.concat(parts) if parts else pd.Series(dtype="int64")
        out[inv] = pd.DataFrame(cols)
    return out


def streak_from_end(row: pd.Series) -> int:
    n = 0
    for x in row.iloc[::-1]:
        if pd.notna(x) and x > 0:
            n += 1
        else:
            break
    return n


def run(d: str, out_dir: Path, cfg: Config, md: MarketData, dart: Dart | None) -> None:
    base = datetime.strptime(d, "%Y%m%d").date()
    excluded: list[dict] = []                       # 전략 A 상세 제외 사유
    rej_b: dict[str, int] = {}
    rej_c: dict[str, int] = {}
    rej_d: dict[str, int] = {}
    rej_e: dict[str, int] = {}
    rej_f: dict[str, int] = {}

    # 1) 기준일 전종목 스냅샷
    frames = []
    for mkt in ("KOSPI", "KOSDAQ"):
        snap = md.snapshot(d, mkt)
        if snap.empty:
            raise SystemExit(f"{d} {mkt} 데이터 없음 — 휴장일이거나 장 마감 전입니다.")
        need = [c for c in ("시가총액", "상장주식수") if c not in snap.columns]
        if need:
            cap = md.market_cap(d, mkt)
            snap = snap.join(cap[[c for c in need if c in cap.columns]], how="left")
        snap["시장"] = mkt
        frames.append(snap)
    snap = pd.concat(frames)
    snap.index.name = "종목코드"
    snap["종목명"] = [md.name(t) for t in snap.index]
    universe = snap[(snap["거래량"] > 0) & (snap["시가"] > 0) & pd.Series(
        [is_common_stock(t, n, cfg) for t, n in zip(snap.index, snap["종목명"])], index=snap.index)]

    pre_a = universe[(universe["거래대금"] >= cfg.min_trading_value)
                     & (universe["등락률"] > cfg.chg_lower) & (universe["등락률"] < cfg.chg_upper)]
    pre_c = universe[(universe["거래대금"] >= cfg.d_min_value)
                     & (universe["등락률"] > cfg.d_chg_lower) & (universe["등락률"] < cfg.d_chg_upper)]

    pre_d = universe[(universe["거래대금"] >= cfg.r_min_value)
                     & (universe["등락률"] > cfg.r_chg_lower) & (universe["등락률"] < cfg.r_chg_upper)]
    pre_e = universe[(universe["거래대금"] >= cfg.p_min_value)
                     & (universe["등락률"] > cfg.chg_lower) & (universe["등락률"] < cfg.chg_upper)]
    pre_w = universe[universe["거래대금"] >= cfg.s_prefilter_value]             # 바닥 슈팅 감지 (등락률 무관)
    pre_f = universe[(universe["거래대금"] >= cfg.s_prefilter_value)
                     & (universe["등락률"] > cfg.s_chg_lower) & (universe["등락률"] < cfg.s_chg_upper)]

    # 2) 거래일 목록 + 전략 B 1차 필터 (일별 외국인·기관 순매수)
    start = (base - timedelta(days=900)).strftime("%Y%m%d")   # 주봉 120주선까지 계산
    ref = md.history(start, d, "005930")
    tdays = [x.strftime("%Y%m%d") for x in ref.index]
    if not tdays or tdays[-1] != d:
        raise SystemExit(f"{d} 거래일 아님")
    last10 = tdays[-10:]
    flows = daily_flows(md, last10, ("외국인", "기관합계"))
    comb = flows["외국인"].add(flows["기관합계"], fill_value=0)
    streak = comb.apply(streak_from_end, axis=1)
    sum10 = comb.sum(axis=1)
    cap_s = universe["시가총액"].astype(float)
    flow_ratio = (sum10.reindex(universe.index) / cap_s).fillna(0)
    pre_b = universe[(universe["거래대금"] >= cfg.q_min_value)
                     & (streak.reindex(universe.index).fillna(0) >= cfg.q_min_streak)
                     & (flow_ratio >= cfg.q_min_flow_ratio)]
    print(f"[1] 전종목 {len(snap)} → A {len(pre_a)} / B {len(pre_b)} / C {len(pre_c)} / D {len(pre_d)} / E {len(pre_e)}",
          file=sys.stderr)

    # 업종 추세 (실패해도 종목 스크리닝은 계속)
    try:
        sectors, member_of = analyze_sectors(md, d, start, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"  업종 분석 전체 실패: {e!r}", file=sys.stderr)
        sectors, member_of = [], {}

    # 3) 이력 조회 (합집합 1회)
    targets = pre_a.index.union(pre_b.index).union(pre_c.index).union(pre_d.index).union(pre_e.index).union(pre_f.index).union(pre_w.index)
    rows: dict[str, dict] = {}
    hists: dict[str, pd.DataFrame] = {}
    for t in targets:
        s = universe.loc[t]
        h = md.history(start, d, t)
        hists[t] = h
        if h.empty or h.index[-1].date() != base or len(h) < cfg.min_history:
            if t in pre_a.index:
                why = "기준일 시세 없음(거래정지 등)" if h.empty or h.index[-1].date() != base \
                    else f"이력 {len(h)}일 < {cfg.min_history}(신규상장)"
                excluded.append({"종목코드": t, "종목명": s["종목명"], "사유": why})
            for k, pre, rej in (("B", pre_b, rej_b), ("C", pre_c, rej_c), ("D", pre_d, rej_d), ("E", pre_e, rej_e),
                                ("F", pre_f, rej_f)):
                if t in pre.index:
                    rej["이력 부족"] = rej.get("이력 부족", 0) + 1
            continue
        try:
            h = sanitize(h)
            m = compute_metrics(h, cfg)
            ex = {**extra_metrics(h), **trend_metrics(h), **shot_metrics(h, cfg), **activity_metrics(h)}
        except Exception as e:  # noqa: BLE001  종목 하나의 데이터 이상이 전체를 멈추지 않게
            print(f"  계산 오류 {t} {s['종목명']}: {e!r}", file=sys.stderr)
            if t in pre_a.index:
                excluded.append({"종목코드": t, "종목명": s["종목명"], "사유": "데이터 이상(계산 오류)"})
            for pre, rej in ((pre_b, rej_b), (pre_c, rej_c), (pre_d, rej_d), (pre_e, rej_e), (pre_f, rej_f)):
                if t in pre.index:
                    rej["데이터 이상"] = rej.get("데이터 이상", 0) + 1
            continue
        row = {"종목코드": t, "종목명": s["종목명"], "시장": s["시장"], "종가": int(s["종가"]),
               "등락률": round(float(s["등락률"]), 2), "거래대금": int(s["거래대금"]),
               "시가총액": s.get("시가총액"),
               "회전율": round(s["거래대금"] / s["시가총액"], 4) if s.get("시가총액") else None,
               **m, **ex}
        if abs(m["당일거래량"] - s["거래량"]) / max(s["거래량"], 1) > 0.01:
            row["데이터경고"] = f"거래량 소스 불일치 KRX={int(s['거래량'])} 네이버={m['당일거래량']}"
        if t in pre_w.index:
            try:
                wv = shotwatch_eval(h, cfg)
            except Exception:  # noqa: BLE001
                wv = None
            if wv:
                row["_watch"] = wv
            if s["거래대금"] >= 1_000_000_000:                  # 바닥 패턴(쌍바닥·역헤드앤숄더·슈팅 후 바닥 다짐)
                try:
                    import patterns as PT
                    bp = PT.bottom_patterns(h, cfg, within=10)   # 최근 10일 안 돌파 + 지금 넥라인 +3% 이내(아래 필터)
                    # 7년 검증(early_lab): 돌파 당일 매수 −0.8% < 되돌림 대기 +0.04% → 당일로 좁히지 않는다
                except Exception:  # noqa: BLE001
                    bp = {}
                if bp:
                    row["_bottom"] = bp
                try:
                    fm = PT.forming_bottom(h)                    # 쌍바닥 완성 직전 (넥라인 돌파 전)
                except Exception:  # noqa: BLE001
                    fm = None
                if fm:
                    row["_forming"] = fm
                try:
                    wp = PT.wick_pullback(h)                     # 바닥 윗꼬리 후 눌림 (수급은 뒤에서 확인)
                except Exception:  # noqa: BLE001
                    wp = None
                if wp:
                    row["_wick"] = wp
        try:
            row.update(G.horizons(h["종가"]))                    # 종목 단기·중기·장기 추세
        except Exception:  # noqa: BLE001
            pass
        key = member_of.get(t)
        row["업종"] = key.split("|")[0] if key else None
        row["_업종키"] = key
        if t in comb.index:
            row["합산순매수_연속일"] = int(streak.get(t, 0))
            row["합산순매수_10일"] = int(sum10.get(t, 0))
            row["합산순매수_10일_시총비"] = round(float(flow_ratio.get(t, 0)), 5)
            row["외국인_10일"] = int(flows["외국인"].loc[t].sum()) if t in flows["외국인"].index else None
            row["기관합계_10일"] = int(flows["기관합계"].loc[t].sum()) if t in flows["기관합계"].index else None
        try:
            import leaders as LD
            row["_rs_raw"] = LD.rs_raw(h["종가"].astype(float))
            tt = LD.trend_template(h)
            tt["TT_미충족"] = ", ".join(tt.get("TT_미충족") or [])
            row.update(tt)
        except Exception:  # noqa: BLE001
            pass
        rows[t] = row

    passed_a, passed_b, passed_c, passed_d, passed_e, passed_f = [], [], [], [], [], []
    for t, r in rows.items():
        if t in pre_a.index:
            reason = exclusion_reason(r, cfg)
            if reason:
                excluded.append({"종목코드": t, "종목명": r["종목명"], "사유": reason})
            else:
                passed_a.append(t)
        if t in pre_b.index:
            why = quiet_reject(r, cfg)
            if why:
                rej_b[why] = rej_b.get(why, 0) + 1
            else:
                passed_b.append(t)
        if t in pre_c.index:
            why = dryup_reject(r, cfg)
            if why:
                rej_c[why] = rej_c.get(why, 0) + 1
            else:
                passed_c.append(t)
        for pre, fn, rej, out in ((pre_d, reversal_reject, rej_d, passed_d), (pre_e, pullback_reject, rej_e, passed_e),
                                  (pre_f, shot_reject, rej_f, passed_f)):
            if t in pre.index:
                why = fn(r, cfg)
                if why:
                    rej[why] = rej.get(why, 0) + 1
                else:
                    out.append(t)
    print(f"[2] 통과 A {len(passed_a)} / B {len(passed_b)} / C {len(passed_c)} / D {len(passed_d)} / E {len(passed_e)}"
          f" / F {len(passed_f)}",
          file=sys.stderr)

    # 4) 수급·공시 (후보 합집합)
    cand = set(passed_a) | set(passed_b) | set(passed_c) | set(passed_d) | set(passed_e) | set(passed_f) \
        | {t for t, r in rows.items() if r.get("_watch")}
    if cand:
        d5_start = tdays[-5]
        flow: dict[str, dict] = {c: {} for c in cand}
        for mkt in ("KOSPI", "KOSDAQ"):
            for inv in cfg.investors:
                for label, f in (("당일", d), ("5일", d5_start)):
                    try:
                        df = md.net_purchase(f, d, mkt, inv)
                    except Exception as e:  # noqa: BLE001
                        print(f"  수급 조회 실패 {mkt}/{inv}/{label}: {e}", file=sys.stderr)
                        continue
                    for c in cand & set(df.index):
                        flow[c][f"{inv}_{label}"] = int(df.at[c, "순매수거래대금"])
        bgn = (base - timedelta(days=cfg.dart_lookback_days)).strftime("%Y%m%d")
        dart_ok = dart_fail = dart_hits = 0
        for t in cand:
            r = rows[t]
            for inv in cfg.investors:
                for label in ("당일", "5일"):
                    r[f"{inv}_{label}"] = flow[t].get(f"{inv}_{label}")
            if dart is None:
                r["공시_리스크"], r["공시_목록"] = "확인 불가(DART 키 없음)", ""
                continue
            try:
                items = dart.disclosures(t, bgn, d)
            except Exception as e:  # noqa: BLE001
                r["공시_리스크"], r["공시_목록"] = f"확인 불가({e})", ""
                dart_fail += 1
                print(f"  DART 조회 실패: {type(e).__name__}", file=sys.stderr)
                continue
            dart_ok += 1
            hits = {cat for it in items for cat, kws in DART_RISK_KEYWORDS.items()
                    if any(k in it["report_nm"] for k in kws)}
            dart_hits += bool(hits)
            r["공시_리스크"] = ", ".join(sorted(hits))
            r["공시_목록"] = " | ".join(f"{it['rcept_dt']} {it['report_nm'].strip()}" for it in items[:10])

        if dart is not None:
            print(f"[3] DART 공시 조회 성공 {dart_ok} / 실패 {dart_fail} / 리스크 키워드 해당 {dart_hits}", file=sys.stderr)

        # 4-0) 실적·재무 (참고용 표시 — 매수 규칙 반영은 백테스트 검증 후)
        try:
            import fundamentals as FN
            val = FN.krx_valuation(md, d)
            fin = {}
            if dart is not None:
                fz = FN.Fundamentals(dart)
                fin = fz.get(sorted(cand), d)
                fz.save()
            for t in cand:
                r, f, v = rows[t], fin.get(t), val.get(t) or {}
                r["PER"], r["PBR"] = v.get("PER"), v.get("PBR")
                if f:
                    r["재무등급"], r["재무근거"], r["재무보고서"] = f["등급"], f["근거"], f["보고서"]
                    r["매출_전년비"], r["영업이익_전년비"], r["부채비율"] = f.get("매출_전년비"), f.get("영업이익_전년비"), f.get("부채비율")
            n = {g: sum(1 for t in cand if rows[t].get("재무등급") == g) for g in ("양호", "보통", "주의")}
            print(f"[3-1] 실적 양호 {n['양호']} / 보통 {n['보통']} / 주의 {n['주의']} / 정보없음 {len(cand) - sum(n.values())}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print(f"  실적·재무 조회 실패: {type(e).__name__}", file=sys.stderr)

    # 4-1) 주도주(RS + 트렌드 템플릿)와 테마
    import leaders as LD
    rs = LD.rank_rs({t: r.get("_rs_raw") for t, r in rows.items()})
    for t, r in rows.items():
        r["RS"] = rs.get(t)
        r["주도주"] = bool(r.get("트렌드템플릿") and (r["RS"] or 0) >= 80)
    themes_raw = LD.fetch_themes() if not os.getenv("SKIP_THEMES") else {}
    theme_rows, by_stock = LD.theme_strength(themes_raw, rows)
    for t, r in rows.items():
        if t in by_stock:
            r["테마"] = ", ".join(by_stock[t][:3])
    # 업종·테마 추세: 매수 여부는 섹터·테마 흐름으로, 비중은 지수 국면으로 (groups.py)
    sec_trend = {f"{x['업종']}|{x['시장']}": x.get("추세") for x in sectors}
    theme_trend = {}
    for name, codes in themes_raw.items():
        gi = G.group_index(hists, codes, tail=160)
        if gi is not None:
            theme_trend[name] = G.trend_now(gi)
    for tr_ in theme_rows:
        tr_["추세"] = theme_trend.get(tr_["테마"])
    for t, r in rows.items():
        r["업종추세"] = sec_trend.get(r.get("_업종키"))
        up_th = [n for n in by_stock.get(t, []) if theme_trend.get(n) == G.UP]
        r["상승테마"] = ", ".join(up_th[:3]) or None
        r["섹터테마_통과"] = bool(r["업종추세"] == G.UP or up_th)
    print(f"  업종 추세 상승 {sum(1 for v in sec_trend.values() if v == G.UP)}/{len(sec_trend)} · 테마 추세 상승 "
          f"{sum(1 for v in theme_trend.values() if v == G.UP)}/{len(theme_trend)} · 섹터·테마 통과 종목 "
          f"{sum(1 for r in rows.values() if r.get('섹터테마_통과'))}", file=sys.stderr)
    leader_rows = sorted(({k: v for k, v in r.items() if not k.startswith("_")} for r in rows.values() if r.get("주도주")),
                         key=lambda x: -(x["RS"] or 0))[:60]
    print(f"  주도주 {sum(1 for r in rows.values() if r.get('주도주'))}종목 · 테마 {len(themes_raw)}개 수집, 강도 상위 {len(theme_rows)}개",
          file=sys.stderr)

    # 5) 전략별 점수
    def build(codes, scorer, tierer, leveler=None, key=None):
        out = []
        for t in codes:
            r = dict(rows[t])
            r.update((leveler or price_levels)(r))
            if leveler is None and key:                          # 패턴별 진입 자리 → 이 가격 기준으로 손절·목표 계산
                import levels as L
                r.update(L.entry_plan(key, r))
            if leveler is None:                                  # 슈팅 전략은 장대양봉 중심값 기준 유지
                try:
                    import levels as L
                    hh_ = sanitize(hists[t])
                    hc = float(hh_["종가"].iloc[-1])
                    if abs(hc / float(r["종가"]) - 1) > 0.01:          # 일봉 소스와 KRX 종가 불일치
                        r["데이터경고"] = (str(r.get("데이터경고") or "") + f" 종가 불일치 KRX={r['종가']:.0f} 일봉={hc:.0f}").strip()
                    r.update(L.candidate_levels(hh_, r, cfg))
                    r.update(L.horizon_levels(hh_, r))             # 단기·중기·장기 목표·손절
                    r.update(L.volume_resistance(hh_, float(r.get("진입참고") or hc)))   # 진입가 위 가장 가까운 두꺼운 매물대
                except Exception as e:  # noqa: BLE001
                    print(f"  레벨 재계산 실패 {t}: {type(e).__name__}", file=sys.stderr)
            try:
                import expert_rules as E
                r["고수조건"] = ",".join(E.matched(E.expert_flags(sanitize(hists[t]))))
            except Exception:  # noqa: BLE001
                r["고수조건"] = ""
            r.pop("_저항후보", None)
            rr = r.get("손익비_진입참고")
            r.setdefault("손익비_판정", "양호" if rr and rr >= 2 else "보통" if rr and rr >= 1.5 else "미달")
            r.setdefault("손익비_통과", bool(rr and rr >= 1.5))
            r.update(scorer(r))
            r["제안등급"] = tierer(r) if r.get("손익비_통과", True) else "관찰 보류(손익비)"
            out.append(r)
        return sorted(out, key=lambda x: (not x.get("손익비_통과"), -x["총점"]))

    res_a = build(passed_a, lambda r: score(r, r), suggest_tier, key="surge")
    res_b = build(passed_b, score_quiet, tier_simple, key="quiet")
    res_c = build(passed_c, score_dryup, tier_simple, key="dryup")
    res_d = build(passed_d, score_reversal, tier_simple, key="reversal")
    res_e = build(passed_e, score_pullback, tier_simple, key="pullback")
    res_f = build(passed_f, score_shot, tier_simple, shot_levels)
    watch = []
    order = {"오늘 슈팅": 0, "조정 중": 1, "상승 지속(조정 전)": 2, "조정 과다": 3, "장대양봉 절반 이탈(무효)": 4}
    for t, r in rows.items():
        if not r.get("_watch"):
            continue
        w = {k: v for k, v in r.items() if k != "_watch"}
        w.update(r["_watch"])
        try:
            w.update(shot_levels(w))
        except Exception:  # noqa: BLE001
            pass
        w["총점"] = 0
        w["제안등급"] = w["감지상태"]
        watch.append(w)
    watch.sort(key=lambda x: (order.get(x["감지상태"], 9), -(x.get("슈팅거래대금배수") or 0)))
    print(f"  바닥 슈팅 감지 {len(watch)}종목", file=sys.stderr)
    import patterns as PT

    def not_chased(lst, name):
        """이미 급등해 들어갈 자리가 지난 종목을 관찰 목록에서 뺀다 (검증된 매수 패턴 눌림목·고갈은 그대로)"""
        keep, drop = [], {}
        for r in lst:
            why = PT.chase_reason(sanitize(hists[r["종목코드"]])["종가"], r.get("진입참고"))
            if why:
                drop[why] = drop.get(why, 0) + 1
            else:
                keep.append(r)
        if drop:
            print(f"  이미 오름 제외 [{name}] " + ", ".join(f"{k} {v}" for k, v in drop.items()), file=sys.stderr)
        return keep

    res_a, res_b, res_d = not_chased(res_a, "급증"), not_chased(res_b, "매집"), not_chased(res_d, "전환")
    res_f, watch = not_chased(res_f, "슈팅 눌림"), not_chased(watch, "슈팅 감지")
    res_h = []                                                     # 쌍바닥 완성 직전
    for t, r0 in rows.items():
        fm = r0.get("_forming")
        if not fm or PT.chase_reason(sanitize(hists[t])["종가"]):
            continue
        r = {k: v for k, v in r0.items() if not k.startswith("_")}
        r.update(fm)
        r["총점"] = int(min(100, 40 + 15 * min(fm["손익비_진입참고"], 3) + 75 * min(fm["패턴높이"], 0.2)))
        r["제안등급"] = "완성 직전"
        res_h.append(r)
    res_h.sort(key=lambda x: (-x["총점"], -(x.get("RS") or 0)))
    print(f"  쌍바닥 완성 직전 {len(res_h)}종목 → 표시 {min(len(res_h), BOTTOM_MAX)}", file=sys.stderr)
    res_h = res_h[:BOTTOM_MAX]

    # 바닥 윗꼬리 후 눌림 + 20일 수급(외국인+기관+기타법인 순매수 합 > 0, 검증과 같은 정의)
    res_i, n_w = [], sum(1 for r in rows.values() if r.get("_wick"))
    if n_w:
        try:
            parts = [md.net_purchase(tdays[-20], d, mkt, inv)["순매수거래대금"]
                     for inv in ("외국인", "기관합계", "기타법인") for mkt in ("KOSPI", "KOSDAQ")]
            smart = pd.concat(parts).groupby(level=0).sum()
        except Exception as e:  # noqa: BLE001
            print(f"  윗꼬리 수급 조회 실패 — 목록 생략: {type(e).__name__}", file=sys.stderr)
            smart = pd.Series(dtype=float)
        for t, r0 in rows.items():
            wp = r0.get("_wick")
            if not wp or not smart.get(t, 0) > 0 or PT.chase_reason(sanitize(hists[t])["종가"]):
                continue
            r = {k: v for k, v in r0.items() if not k.startswith("_")}
            r.update(wp)
            r["합산순매수_20일"] = int(smart[t])
            r["총점"] = int(min(100, 50 + 12 * min(wp["손익비_진입참고"], 3) + (10 if wp["신호첫날"] else 0)))
            r["제안등급"] = "윗꼬리 눌림"
            res_i.append(r)
        res_i.sort(key=lambda x: (not x["신호첫날"], -x["총점"]))
    print(f"  바닥 윗꼬리 후 눌림 {n_w}종목 → 수급 통과 {len(res_i)} (오늘 첫 신호 {sum(1 for r in res_i if r['신호첫날'])})", file=sys.stderr)
    res_g, g_drop, g_kind = [], {}, {}
    for t, r0 in rows.items():
        bp = r0.get("_bottom")
        if not bp:
            continue
        for x in bp.values():
            g_kind[x["패턴"]] = g_kind.get(x["패턴"], 0) + 1
        # 하락장에는 30% 넘게 빠진 종목이 많아 '쌍바닥 모양'이 흔하다. 바닥에서 실제로 돌아서는 종목만 남긴다
        # (불코우스키·오닐: 돌파 후 시장보다 강하고, 20일선이 돌아섰고, 넥라인에서 너무 멀지 않은 패턴)
        try:
            hc = sanitize(hists[t])["종가"].astype(float)
            ma20 = hc.rolling(20).mean()
            neck = max(float(x.get("넥라인") or x.get("박스상단") or 0) for x in bp.values())
            why = None
            if (r0.get("RS") or 0) < 50:
                why = "상대강도 50 미만 (시장보다 약함)"
            elif not (hc.iloc[-1] > ma20.iloc[-1] and ma20.iloc[-1] >= ma20.iloc[-6]):
                why = "20일선 아래거나 20일선이 아직 하락"
            elif neck and hc.iloc[-1] > neck * 1.03:
                why = "넥라인보다 3% 넘게 올라 추격 구간"
        except Exception:  # noqa: BLE001
            why = None
        if why:
            g_drop[why] = g_drop.get(why, 0) + 1
            continue
        r = {k: v for k, v in r0.items() if not k.startswith("_")}
        cands = [(PT.levels(p, float(r["종가"]), "throwback" if p.get("되돌림진입") else "breakout"), p) for p in bp.values()]
        cands.sort(key=lambda x: (not x[0]["손익비_통과"], -(x[0]["손익비_진입참고"] or -9)))
        lv, p = cands[0]
        why = PT.chase_reason(sanitize(hists[t])["종가"], lv["진입참고"])   # 이미 급등해 진입가가 의미 없는 종목 제외
        if why:
            g_drop[why] = g_drop.get(why, 0) + 1
            continue
        r.update(lv)
        r["패턴"] = " · ".join(x["패턴"] for x in bp.values())
        r["패턴상세"] = " / ".join(f"{x['패턴']}: " + ", ".join(f"{k} {v}" for k, v in x.items() if k != "패턴") for x in bp.values())
        r["넥라인"] = p.get("넥라인") or p.get("박스상단")
        try:
            import expert_rules as E
            r["고수조건"] = ",".join(E.matched(E.expert_flags(sanitize(hists[t]))))
        except Exception:  # noqa: BLE001
            r["고수조건"] = ""
        rr = lv["손익비_진입참고"] or 0
        r["총점"] = int(min(100, 40 + 20 * min(rr, 2) + 100 * min(float(p.get("패턴높이") or 0.1), 0.2)))
        r["제안등급"] = "바닥 패턴 완성" if lv["손익비_통과"] else "관찰 보류(손익비)"
        res_g.append(r)
    res_g.sort(key=lambda x: (not x["손익비_통과"], -x["총점"], -(x.get("RS") or 0)))
    n_all = len(res_g)
    res_g = res_g[:BOTTOM_MAX]                                    # 관찰 목록이 바닥 패턴으로 뒤덮이지 않게 상위만
    print(f"  바닥 패턴 감지 " + ", ".join(f"{k} {v}" for k, v in g_kind.items()) +
          f" → 걸러짐 " + (", ".join(f"{k} {v}" for k, v in g_drop.items()) or "0") +
          f" → 남음 {n_all} → 표시 {len(res_g)}종목", file=sys.stderr)
    try:
        sector_activity(rows, sectors)
    except Exception as e:  # noqa: BLE001
        print(f"  업종 활성도 실패: {e!r}", file=sys.stderr)

    # 업종별 후보 수
    for sec in sectors:
        for key, res in (("surge", res_a), ("quiet", res_b), ("dryup", res_c), ("reversal", res_d), ("pullback", res_e),
                         ("shot", res_f)):
            sec[f"후보_{key}"] = sum(1 for r in res if r.get("_업종키") == f"{sec['업종']}|{sec['시장']}")

    try:
        members = sector_members(rows, {"surge": res_a, "quiet": res_b, "dryup": res_c,
                                        "reversal": res_d, "pullback": res_e, "shot": res_f})
    except Exception as e:  # noqa: BLE001
        print(f"  업종 종목 목록 실패: {e!r}", file=sys.stderr)
        members = []
    out_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(members).to_csv(out_dir / "sector_members.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(leader_rows).to_csv(out_dir / "leaders.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(theme_rows).to_csv(out_dir / "themes.csv", index=False, encoding="utf-8-sig")
    snap[["종목명", "시장"]].reset_index().to_csv(out_dir / "tickers.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([{k: v for k, v in w.items() if not k.startswith("_")} for w in watch]).to_csv(
        out_dir / "candidates_shotwatch.csv", index=False, encoding="utf-8-sig")

    regimes = {}
    try:
        import regime as RG
        st_i = (base - timedelta(days=520)).strftime("%Y%m%d")  # 200일선+기울기, 최근 120거래일 흐름
        for mkt, code in (("KOSPI", "1001"), ("KOSDAQ", "2001")):
            rn = RG.regime_now(md.index_ohlcv(st_i, d, code))
            if rn:
                regimes[mkt] = rn
        print(f"[국면] " + " · ".join(f"{k} {v['국면']}" for k, v in regimes.items()), file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"  국면 판별 실패: {e!r}", file=sys.stderr)
    # 차트용 일봉 (후보·관찰 카드에 그릴 종목만)
    try:
        import charts as CH
        codes = {r.get("종목코드") for lst in (res_a, res_b, res_c, res_d, res_e, res_f, res_g, res_h, res_i, watch) for r in (lst or [])}
        ch = {}
        for t in sorted(c for c in codes if c and c in hists):
            sr = CH.series(sanitize(hists[t]))
            if sr:
                ch[t] = sr
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "charts.json").write_text(json.dumps(ch, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"[차트] {len(ch)}종목", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"  차트 데이터 실패: {type(e).__name__}", file=sys.stderr)
    _write(out_dir, d, cfg, res_a, excluded, calendar_flags(base),
           {"quiet": (res_b, rej_b), "dryup": (res_c, rej_c), "reversal": (res_d, rej_d), "pullback": (res_e, rej_e),
            "shot": (res_f, rej_f), "bottom": (res_g, {}), "forming": (res_h, {}), "wick": (res_i, {})},
           sectors, regimes)
    print(f"[완료] {out_dir}", file=sys.stderr)


STRATEGIES = {
    "surge": {"이름": "거래량 급증", "설명": "거래량이 평소의 2.5배 이상 터졌지만 주가는 아직 ±3% 안에 있는 종목",
              "파일": "candidates.csv"},
    "quiet": {"이름": "조용한 매집", "설명": "외국인+기관 합산 순매수가 연속되는데 거래량은 평이하고 주가는 횡보 중인 종목",
              "파일": "candidates_quiet.csv"},
    "dryup": {"이름": "거래량 고갈 후 첫 증가", "설명": "거래량이 말라 있고 변동성이 수축한 상태에서 처음으로 거래량이 늘어난 종목",
              "파일": "candidates_dryup.csv"},
    "reversal": {"이름": "추세 전환", "설명": "하락 추세였다가 저점을 높이며 MA20이 위로 돌아선, 아직 장기선 근처의 초기 전환 종목",
                 "파일": "candidates_reversal.csv"},
    "pullback": {"이름": "눌림목", "설명": "상승 추세(정배열·60일 +15%↑)에서 20일 고점 대비 5~15% 조정받아 MA20~MA60에서 거래량이 줄어든 종목",
                 "파일": "candidates_pullback.csv"},
    "shot": {"이름": "슈팅 후 첫 눌림", "설명": "하락 추세 끝에서 평소의 5배 넘는 거래량·거래대금(20억↑)을 동반한 장대양봉(+10%↑)이 나온 뒤 2~15일 조정 중이며 장대양봉 절반 위를 지키는 종목",
             "파일": "candidates_shot.csv"},
    "bottom": {"이름": "바닥 패턴 완성", "설명": "쌍바닥·역헤드앤숄더의 넥라인을 거래량 실어 돌파했거나, 바닥 슈팅 뒤 10일 이상 중심값을 지키며 좁은 박스로 바닥을 다진 종목",
               "파일": "candidates_bottom.csv"},
    "forming": {"이름": "쌍바닥 완성 직전", "설명": "첫 바닥 근처까지 다시 내려왔다가 거래량이 줄며 두 번째 저점을 지키고 있고, 아직 넥라인을 넘지 않은 종목",
                "파일": "candidates_forming.csv"},
    "wick": {"이름": "바닥 윗꼬리 후 눌림", "설명": "바닥권에서 거래량 실린 윗꼬리가 나온 뒤 그 저가를 지키며 거래량이 줄어든 눌림, 20일 외국인·기관·기타법인 순매수",
             "파일": "candidates_wick.csv"},
}


def _write(out_dir: Path, d: str, cfg: Config, passed, excluded, cal_flags, others: dict | None = None,
           sectors: list | None = None, regimes: dict | None = None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        import provenance as PV
        PV.write(out_dir, "screener", d)
    except Exception:  # noqa: BLE001
        pass
    others = {k: ([], {}) for k in STRATEGIES if k != "surge"} | (others or {})
    pd.DataFrame(sectors or []).to_csv(out_dir / "sectors.csv", index=False, encoding="utf-8-sig")
    def strip(rs):
        return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rs]
    passed = strip(passed)
    others = {k: (strip(v[0]), v[1]) for k, v in others.items()}
    pd.DataFrame(passed).to_csv(out_dir / "candidates.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(excluded).to_csv(out_dir / "excluded.csv", index=False, encoding="utf-8-sig")
    for key, (res, _) in others.items():
        pd.DataFrame(res).to_csv(out_dir / STRATEGIES[key]["파일"], index=False, encoding="utf-8-sig")
    meta = {
        "기준일": d,
        "생성시각": datetime.now().isoformat(timespec="seconds"),
        "출처": {
            "전종목 시세·거래대금·시가총액·투자자별 순매수": "KRX 정보데이터시스템 (pykrx)",
            "수정주가 일봉": "네이버 금융 (pykrx adjusted=True)",
            "공시": "DART OpenAPI" if os.getenv("DART_API_KEY") else "미사용",
        },
        "정의": {
            "거래량배수": "기준일 거래량 / 기준일 제외 직전 20거래일 평균 거래량 (수정주가 기준)",
            "수익률_5일": "기준일 종가 / 5거래일 전 종가 - 1 (수정종가)",
            "수익률_20일": "기준일 종가 / 20거래일 전 종가 - 1 (수정종가)",
            "회전율": "기준일 거래대금 / 시가총액",
            "수급": "순매수거래대금(원), 5일 = 기준일 포함 최근 5거래일 누적",
            "매물대": "최근 60일 (고+저+종)/3 가격대 20구간 거래량 상위 5개 노드 중 현재가 최근접",
            "합산순매수_연속일": "외국인+기관합계 일별 순매수거래대금 합이 양수인 날이 기준일부터 거꾸로 연속된 일수 (최대 10)",
            "합산순매수_10일_시총비": "최근 10거래일 외국인+기관 순매수 합 / 시가총액",
            "거래량_20대120": "직전 20일 평균 거래량 / 직전 120일 평균 거래량 (당일 제외)",
            "BB폭_분위": "전일 볼린저밴드(20,2σ) 폭이 직전 120일 중 하위 몇 % 인지 (0=최저)",
            "MA60_기울기60": "MA60 / 60거래일 전 MA60 - 1",
            "20일고점대비": "종가 / 최근 20일 고가 최고치 - 1",
            "거래량_5대20": "최근 5일 평균 거래량 / 그 이전 20일 평균 거래량",
            "업종_상태": "상승 추세(MA20>MA60>MA120, MA60 상승) / 상승 추세 눌림(20일 고점 -3%↓, MA60 위) / 하락→전환 시도(MA60 하락 또는 52주 고가 85%↓에서 MA20 위·MA20 상승·저점 상승) / 하락 추세(역배열) / 횡보·혼조",
        },
        "전략": {k: {**v, "후보": len(passed) if k == "surge" else len(others[k][0]),
                     "제외요약": None if k == "surge" else dict(sorted(others[k][1].items(), key=lambda x: -x[1]))}
               for k, v in STRATEGIES.items()},
        "설정": asdict(cfg),
        "시장_캘린더_경고": cal_flags,
        "국면": regimes or {},
        "업종_수": len(sectors or []),
        "건수": {"후보": len(passed), "제외(이력 단계)": len(excluded)},
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="기준일 YYYYMMDD (기본: 최근 영업일)")
    ap.add_argument("--out", default="out")
    ap.add_argument("--vol-ratio", type=float, help="거래량배수 기준 override (테스트용, 결과 폴더에 -test 접미사)")
    args = ap.parse_args()

    if not (os.getenv("KRX_ID") and os.getenv("KRX_PW")):
        raise SystemExit("KRX_ID / KRX_PW 환경변수를 설정하세요 (pykrx 1.2.10+ 필요).")

    cfg = Config()
    suffix = ""
    if args.vol_ratio:
        cfg.min_vol_ratio, suffix = args.vol_ratio, "-test"
    md = MarketData(cfg.request_sleep)
    d = args.date or md.nearest_business_day(datetime.now().strftime("%Y%m%d"))
    if not args.date and datetime.now().strftime("%Y%m%d") == d and datetime.now().hour < 18:
        print("경고: 당일 18시 이전 실행 — 투자자별 수급은 잠정치일 수 있습니다.", file=sys.stderr)
    dart = Dart(os.environ["DART_API_KEY"]) if os.getenv("DART_API_KEY") else None
    run(d, Path(args.out) / f"{d}{suffix}", cfg, md, dart)


if __name__ == "__main__":
    main()
