"""대시보드 차트용 시계열 (작게 담기)

- series(h, n): 최근 n거래일 일봉 OHLCV + 20/60일선 + 가격대별 거래량(매물대) 24칸.
  이동평균은 창 밖 데이터까지 써서 계산하므로 차트 첫날부터 값이 있다.
- index_series(ib, n): 지수 종가 + 20/60/200일선.
숫자는 화면에 필요한 만큼만 반올림해 파일 크기를 줄인다(가격 정수, 지수 소수 1자리).
"""
from __future__ import annotations

import math

import pandas as pd


def _r(x, nd=0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v):
        return None
    return int(round(v)) if nd == 0 else round(v, nd)


def series(h: pd.DataFrame, n: int = 90, bins: int = 24) -> dict | None:
    if h is None or h.empty or len(h) < 10:
        return None
    c = h["종가"].astype(float)
    ma20, ma60 = c.rolling(20).mean(), c.rolling(60).mean()
    t = h.tail(n)
    out = {"d": [x.strftime("%Y%m%d") for x in t.index],
           "o": [_r(x) for x in t["시가"]], "h": [_r(x) for x in t["고가"]],
           "l": [_r(x) for x in t["저가"]], "c": [_r(x) for x in t["종가"]],
           "v": [_r(x) for x in t["거래량"]],
           "m20": [_r(x) for x in ma20.tail(n)], "m60": [_r(x) for x in ma60.tail(n)]}
    # 매물대: 최근 120거래일 가격대별 거래량 (종가 기준 칸에 거래량을 쌓음)
    p = h.tail(120)
    lo, hi = float(p["저가"].min()), float(p["고가"].max())
    if hi > lo:
        step = (hi - lo) / bins
        vol = [0.0] * bins
        for cl, vv in zip(p["종가"].astype(float), p["거래량"].astype(float)):
            k = min(bins - 1, max(0, int((cl - lo) / step)))
            vol[k] += vv
        out["vp"] = {"lo": _r(lo), "hi": _r(hi), "v": [_r(x) for x in vol]}
    return out


def index_series(ib: pd.DataFrame, n: int = 120) -> dict | None:
    if ib is None or ib.empty:
        return None
    c = ib["종가"].astype(float)
    t = c.tail(n)
    return {"d": [x.strftime("%Y%m%d") for x in t.index], "c": [_r(x, 1) for x in t],
            "m20": [_r(x, 1) for x in c.rolling(20).mean().tail(n)],
            "m60": [_r(x, 1) for x in c.rolling(60).mean().tail(n)],
            "m200": [_r(x, 1) for x in c.rolling(200).mean().tail(n)]}
