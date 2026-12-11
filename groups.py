"""
업종·테마 추세와 미국장 연결

- 업종: KRX 업종 지수 일봉으로 추세 판정
- 테마: 네이버 테마 구성 종목 일봉을 같은 비중으로 묶은 '테마 지수'로 추세 판정
  (구성은 수집 시점 기준이라 과거 백테스트에는 그 뒤에 편입된 종목이 섞이는 오차가 있다)
- 추세 판정 (눌림목을 사는 전략이라 20일선 아래 눌림도 상승 추세로 본다)
    상승: 20일선 > 60일선, 60일선이 20거래일 전보다 높음, 종가 > 60일선
    하락: 20일선 < 60일선, 60일선이 20거래일 전보다 낮음, 종가 < 60일선
    그 밖: 횡보
- 매수 판단(운영 후보 규칙 '섹터·테마 기준'): 종목의 업종 또는 소속 테마 하나라도 상승이면 통과.
  지수 국면은 비중만 조절 (상승장 20% · 횡보장 15% · 하락장 10%)
- 미국장: 전날 밤 미국 지수·섹터 ETF·대표 종목 등락을 국내 업종·테마 키워드에 연결
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

UP, DOWN, FLAT = "상승", "하락", "횡보"


def trend_labels(c: pd.Series) -> pd.Series:
    """날짜별 추세 라벨 (앞쪽 80봉은 None)"""
    c = c.astype(float)
    ma20, ma60 = c.rolling(20).mean(), c.rolling(60).mean()
    slope = ma60 - ma60.shift(20)
    up = (ma20 > ma60) & (slope > 0) & (c > ma60)
    dn = (ma20 < ma60) & (slope < 0) & (c < ma60)
    lab = pd.Series(np.where(up, UP, np.where(dn, DOWN, FLAT)), index=c.index, dtype=object)
    lab[slope.isna()] = None
    return lab


def trend_now(c: pd.Series) -> str | None:
    lab = trend_labels(c.tail(120))
    return lab.iloc[-1] if len(lab) else None


def group_index(hist: dict[str, pd.DataFrame], codes: list[str], min_n: int = 3, tail: int | None = None) -> pd.Series | None:
    """구성 종목 일간 수익률의 같은 비중 평균을 누적한 지수 (구성 종목 min_n 개 미만이면 None)"""
    rets = []
    for c in codes:
        h = hist.get(c)
        if h is None or len(h) < 30:
            continue
        s = h["종가"].astype(float)
        if tail:
            s = s.tail(tail)
        rets.append(s.pct_change().clip(-0.3, 0.3).rename(c))
    if len(rets) < min_n:
        return None
    r = pd.concat(rets, axis=1).mean(axis=1, skipna=True).fillna(0)
    return (1 + r).cumprod()


def horizons(c: pd.Series) -> dict:
    """종목·지수 공통 단기·중기·장기 추세
    단기(20일선): 상승 = 종가 > 20일선·20일선 5일 전보다 높음 / 하락 = 반대 / 반등 시도 / 조정
    중기(20·60일선): trend_labels 와 같음 (상승·하락·횡보, 20일선 아래 눌림도 상승)
    장기(200일선): 상승 = 종가 > 200일선·200일선 20일 전보다 높음 / 하락 = 반대 / 전환"""
    c = c.astype(float)
    out = {}
    if len(c) >= 30:
        m20 = c.rolling(20).mean(); a, b = m20.iloc[-1], m20.iloc[-6]; now = c.iloc[-1]
        out["단기추세"] = UP if now > a and a > b else DOWN if now < a and a < b else "반등 시도" if now > a else "조정"
    if len(c) >= 85:
        out["중기추세"] = trend_labels(c.tail(150)).iloc[-1]
    if len(c) >= 225:
        m200 = c.rolling(200).mean(); a, b = m200.iloc[-1], m200.iloc[-21]; now = c.iloc[-1]
        out["장기추세"] = UP if now > a and a > b else DOWN if now < a and a < b else "전환"
    return out


# ───────────────────────── 미국장 연결 ─────────────────────────
# (그룹, 미국 지표, 국내 업종·테마 이름에 들어 있으면 연결할 키워드)
US_LINKS = [
    ("반도체", ["^SOX", "NVDA", "MU"], ["반도체", "HBM", "전기전자"]),
    ("2차전지·전기차", ["TSLA", "LIT"], ["2차전지", "전기차", "리튬", "양극재", "음극재"]),
    ("방산·우주", ["ITA"], ["방산", "방위", "우주", "항공"]),
    ("바이오", ["XBI"], ["바이오", "제약", "의약", "신약", "비만"]),
    ("에너지", ["XLE"], ["정유", "석유", "에너지", "가스"]),
    ("사이버보안", ["CIBR"], ["보안"]),
    ("원전", ["URA"], ["원자력", "원전", "SMR"]),
    ("소프트웨어·AI", ["IGV"], ["소프트웨어", "인공지능", "AI", "클라우드"]),
    ("조선·해운", ["BDRY"], ["조선", "해운"]),
]
US_INDEX = [("S&P500", "^GSPC"), ("나스닥", "^IXIC"), ("필라델피아 반도체", "^SOX"), ("원·달러", "KRW=X"), ("미 국채 10년", "^TNX")]
US_STRONG, US_WEAK = 0.015, -0.015


def us_tickers() -> list[str]:
    return sorted({t for _, ts, _ in US_LINKS for t in ts} | {t for _, t in US_INDEX})


def fetch_us(start: str, end: str | None = None) -> dict[str, pd.Series]:
    """{티커: 종가 Series(날짜 = 미국 거래일)} — yfinance. 실패하면 빈 dict"""
    try:
        import yfinance as yf
        df = yf.download(us_tickers(), start=pd.Timestamp(start).strftime("%Y-%m-%d"),
                         end=(pd.Timestamp(end) + pd.Timedelta(days=1)).strftime("%Y-%m-%d") if end else None,
                         progress=False, auto_adjust=True, group_by="ticker", threads=True)
        out = {}
        for t in us_tickers():
            try:
                s = df[t]["Close"].dropna()
                if len(s):
                    s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
                    out[t] = s.astype(float)
            except Exception:  # noqa: BLE001
                pass
        for t in [x for x in us_tickers() if x not in out]:          # 한꺼번에 받다 빠진 티커는 하나씩 다시
            try:
                s = yf.Ticker(t).history(start=pd.Timestamp(start).strftime("%Y-%m-%d"), auto_adjust=True)["Close"].dropna()
                if end:
                    s = s[s.index.tz_localize(None) <= pd.Timestamp(end) + pd.Timedelta(days=1)] if s.index.tz is not None else s
                if len(s):
                    s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
                    out[t] = s.astype(float)
            except Exception:  # noqa: BLE001
                pass
        return out
    except Exception as e:  # noqa: BLE001
        print(f"  미국장 수집 실패: {type(e).__name__}", file=sys.stderr)
        return {}


def us_group_moves(us: dict[str, pd.Series], kr_date: str | pd.Timestamp) -> dict[str, float]:
    """국내 날짜 d 의 신호를 다음날 아침에 볼 때 반영되는 미국 세션 = 미국 날짜 d(같은 달력일) 종가 등락.
    그날 미국이 휴장이면 그 직전 세션. {그룹: 평균 등락률}"""
    d = pd.Timestamp(kr_date).normalize()
    out = {}
    for g, ts, _ in US_LINKS:
        rs = []
        for t in ts:
            s = us.get(t)
            if s is None or len(s) < 2:
                continue
            k = s.index.searchsorted(d, side="right") - 1
            if k >= 1 and (d - s.index[k]).days <= 4:
                rs.append(float(s.iloc[k] / s.iloc[k - 1] - 1))
        if rs:
            out[g] = round(float(np.mean(rs)), 4)
    return out


def us_index_moves(us: dict[str, pd.Series]) -> list[dict]:
    out = []
    for name, t in US_INDEX:
        s = us.get(t)
        if s is None or len(s) < 2:
            continue
        chg = float(s.iloc[-1] - s.iloc[-2]) if t == "^TNX" else float(s.iloc[-1] / s.iloc[-2] - 1)
        out.append({"이름": name, "날짜": s.index[-1].strftime("%Y%m%d"), "종가": round(float(s.iloc[-1]), 3),
                    "등락": round(chg, 4), "단위": "%p" if t == "^TNX" else "%"})
    return out


def link_groups(names: list[str]) -> list[str]:
    """국내 업종·테마 이름 목록 → 연결되는 미국 그룹"""
    out = []
    for g, _, kws in US_LINKS:
        if any(k in str(n) for n in names for k in kws):
            out.append(g)
    return out
