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
# 파이프라인
# ─────────────────────────────────────────────────────────────
def is_common_stock(ticker: str, name: str, cfg: Config) -> bool:
    if not ticker.endswith("0"):                   # 우선주(5,7,9,K,L…) 제외
        return False
    return not any(k in name for k in cfg.exclude_name_keywords)


def run(d: str, out_dir: Path, cfg: Config, md: MarketData, dart: Dart | None) -> None:
    base = datetime.strptime(d, "%Y%m%d").date()
    excluded: list[dict] = []

    # 1) 기준일 전종목 스냅샷 + 1차 필터
    frames = []
    for mkt in ("KOSPI", "KOSDAQ"):
        snap = md.snapshot(d, mkt)
        if snap.empty:
            raise SystemExit(f"{d} {mkt} 데이터 없음 — 휴장일이거나 장 마감 전입니다.")
        print(f"  {mkt} 시세 컬럼: {list(snap.columns)}", file=sys.stderr)
        need = [c for c in ("시가총액", "상장주식수") if c not in snap.columns]
        if need:
            cap = md.market_cap(d, mkt)
            snap = snap.join(cap[[c for c in need if c in cap.columns]], how="left")
        snap["시장"] = mkt
        frames.append(snap)
    snap = pd.concat(frames)
    snap.index.name = "종목코드"
    snap["종목명"] = [md.name(t) for t in snap.index]

    mask = (
        (snap["거래대금"] >= cfg.min_trading_value)
        & (snap["등락률"] > cfg.chg_lower) & (snap["등락률"] < cfg.chg_upper)
        & (snap["거래량"] > 0) & (snap["시가"] > 0)                     # 거래정지 제외
        & pd.Series([is_common_stock(t, n, cfg) for t, n in zip(snap.index, snap["종목명"])], index=snap.index)
    )
    pre = snap[mask]
    print(f"[1] 전종목 {len(snap)} → 1차 필터 {len(pre)}", file=sys.stderr)

    # 2) 종목별 수정주가 이력으로 정량 필터
    start = (base - timedelta(days=420)).strftime("%Y%m%d")
    passed: list[dict] = []
    for t, s in pre.iterrows():
        h = md.history(start, d, t)
        if h.empty or h.index[-1].date() != base:
            excluded.append({"종목코드": t, "종목명": s["종목명"], "사유": "기준일 시세 없음(거래정지 등)"})
            continue
        if len(h) < cfg.min_history:
            excluded.append({"종목코드": t, "종목명": s["종목명"], "사유": f"이력 {len(h)}일 < {cfg.min_history}(신규상장)"})
            continue
        m = compute_metrics(h, cfg)
        reason = exclusion_reason(m, cfg)
        if reason:
            excluded.append({"종목코드": t, "종목명": s["종목명"], "사유": reason})
            continue
        row = {"종목코드": t, "종목명": s["종목명"], "시장": s["시장"], "종가": int(s["종가"]),
               "등락률": round(float(s["등락률"]), 2), "거래대금": int(s["거래대금"]),
               "시가총액": s.get("시가총액"),
               "회전율": round(s["거래대금"] / s["시가총액"], 4) if s.get("시가총액") else None,
               **m}
        if abs(m["당일거래량"] - s["거래량"]) / max(s["거래량"], 1) > 0.01:
            row["데이터경고"] = f"거래량 소스 불일치 KRX={int(s['거래량'])} 네이버={m['당일거래량']}"
        passed.append(row)
    print(f"[2] 정량 필터 통과 {len(passed)}", file=sys.stderr)

    if not passed:
        _write(out_dir, d, cfg, [], excluded, calendar_flags(base))
        print("조건 충족 종목 없음.", file=sys.stderr)
        return

    # 3) 수급 (당일 / 최근 5거래일 누적, 순매수거래대금)
    hist_idx = md.history(start, d, passed[0]["종목코드"]).index
    d5_start = hist_idx[-5].strftime("%Y%m%d")
    codes = {r["종목코드"] for r in passed}
    flow: dict[str, dict] = {c: {} for c in codes}
    for mkt in ("KOSPI", "KOSDAQ"):
        for inv in cfg.investors:
            for label, f in (("당일", d), ("5일", d5_start)):
                try:
                    df = md.net_purchase(f, d, mkt, inv)
                except Exception as e:  # noqa: BLE001
                    print(f"  수급 조회 실패 {mkt}/{inv}/{label}: {e}", file=sys.stderr)
                    continue
                for c in codes & set(df.index):
                    flow[c][f"{inv}_{label}"] = int(df.at[c, "순매수거래대금"])
    for r in passed:
        for inv in cfg.investors:
            for label in ("당일", "5일"):
                r[f"{inv}_{label}"] = flow[r["종목코드"]].get(f"{inv}_{label}")  # 없으면 None=확인 불가

    # 4) 공시 이벤트 (선택)
    bgn = (base - timedelta(days=cfg.dart_lookback_days)).strftime("%Y%m%d")
    for r in passed:
        if dart is None:
            r["공시_리스크"], r["공시_목록"] = "확인 불가(DART 키 없음)", ""
            continue
        try:
            items = dart.disclosures(r["종목코드"], bgn, d)
        except Exception as e:  # noqa: BLE001
            r["공시_리스크"], r["공시_목록"] = f"확인 불가({e})", ""
            continue
        hits = {cat for it in items for cat, kws in DART_RISK_KEYWORDS.items()
                if any(k in it["report_nm"] for k in kws)}
        r["공시_리스크"] = ", ".join(sorted(hits))
        r["공시_목록"] = " | ".join(f"{it['rcept_dt']} {it['report_nm'].strip()}" for it in items[:10])

    # 5) 점수 + 제안 등급
    for r in passed:
        r.update(score(r, r))
        r["제안등급"] = suggest_tier(r)
    passed.sort(key=lambda x: x["총점"], reverse=True)

    _write(out_dir, d, cfg, passed, excluded, calendar_flags(base))
    print(f"[완료] {out_dir}", file=sys.stderr)


def _write(out_dir: Path, d: str, cfg: Config, passed, excluded, cal_flags) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(passed).to_csv(out_dir / "candidates.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(excluded).to_csv(out_dir / "excluded.csv", index=False, encoding="utf-8-sig")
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
        },
        "설정": asdict(cfg),
        "시장_캘린더_경고": cal_flags,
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
