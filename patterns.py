"""
바닥 패턴 (고전 차트 패턴, 일봉 기준)
- 쌍바닥(Double Bottom): 비슷한 높이(±4%)의 두 저점, 사이 고점(넥라인)이 저점보다 8% 이상 위,
  최근 5일 안에 종가가 넥라인을 거래량 실어(20일 평균 1.5배↑) 돌파.
- 역헤드앤숄더(Inverse H&S): 저점 세 개 중 가운데(머리)가 가장 낮고, 양 어깨는 서로 ±6% 이내이며 머리보다 3% 이상 위.
  두 어깨 사이 고점을 이은 넥라인을 최근 5일 안에 거래량 실어 돌파.
- 슈팅 후 바닥 다짐: 40일 안 바닥권 장대양봉(슈팅) 뒤 10일 이상 장대양봉 중심값을 종가로 지키며
  최근 10일 고저폭 12% 이하로 좁아지고, 거래량이 슈팅일의 30% 이하로 줄었으며, 종가가 20일선 위·20일선 상승.

목표는 패턴 높이만큼(측정 목표, Bulkowski 방식). 손절은 넥라인 -5%(돌파 실패) 또는 마지막 저점 -2% 중 높은 값.
돌파 확인 전에는 '형성 중'으로만 표시하고 신호로 쓰지 않는다.
"""
from __future__ import annotations

import copy

import numpy as np
import pandas as pd


def _pivots(lo: np.ndarray, hi: np.ndarray, w: int = 5):
    """좌우 w봉 안에서 가장 낮은 저점 / 가장 높은 고점의 위치"""
    n = len(lo)
    lows = [i for i in range(w, n - w) if lo[i] == lo[i - w:i + w + 1].min()]
    highs = [i for i in range(w, n - w) if hi[i] == hi[i - w:i + w + 1].max()]
    return lows, highs


def _breakout(c: np.ndarray, v: np.ndarray, neck: float, within: int = 5) -> int | None:
    """최근 within일 안에 종가가 넥라인을 처음 넘은 날 (그날 거래량 ≥ 직전 20일 평균 1.5배), 이후 종가 유지"""
    n = len(c)
    for k in range(n - within, n):
        if k < 21:
            continue
        if c[k] > neck >= c[k - 1] and v[k] >= 1.5 * v[k - 20:k].mean():
            if c[-1] > neck * 0.99:
                return k
    return None


def double_bottom(h: pd.DataFrame, look: int = 120) -> dict | None:
    g = h.tail(look)
    lo, hi, c, v = (g[k].values.astype(float) for k in ("저가", "고가", "종가", "거래량"))
    lows, _ = _pivots(lo, hi)
    best = None
    for a in range(len(lows)):
        for b in range(a + 1, len(lows)):
            i, j = lows[a], lows[b]
            if j - i < 10 or j > len(c) - 3:
                continue
            l1, l2 = lo[i], lo[j]
            if abs(l2 / l1 - 1) > 0.04:
                continue
            neck = hi[i:j + 1].max()
            if neck < max(l1, l2) * 1.08:
                continue
            k = _breakout(c, v, neck)
            if k is None or k <= j:
                continue
            low = min(l1, l2)
            best = {"패턴": "쌍바닥", "저점1일": g.index[i].strftime("%Y%m%d"), "저점2일": g.index[j].strftime("%Y%m%d"),
                    "넥라인": round(neck), "돌파일": g.index[k].strftime("%Y%m%d"),
                    "손절": round(max(l2 * 0.98, neck * 0.95)), "목표": round(neck + (neck - low)),
                    "패턴높이": round(float(neck / low - 1), 4)}
    return best


def inverse_hs(h: pd.DataFrame, look: int = 150) -> dict | None:
    g = h.tail(look)
    lo, hi, c, v = (g[k].values.astype(float) for k in ("저가", "고가", "종가", "거래량"))
    lows, _ = _pivots(lo, hi)
    best = None
    for a in range(len(lows) - 2):
        ls, hd, rs = lows[a], lows[a + 1], lows[a + 2]
        if hd - ls < 5 or rs - hd < 5 or rs > len(c) - 3:
            continue
        L, H, R = lo[ls], lo[hd], lo[rs]
        if not (H < L * 0.97 and H < R * 0.97 and abs(R / L - 1) <= 0.06):
            continue
        neck = max(hi[ls:hd + 1].max(), hi[hd:rs + 1].max())
        k = _breakout(c, v, neck)
        if k is None or k <= rs:
            continue
        best = {"패턴": "역헤드앤숄더", "왼어깨일": g.index[ls].strftime("%Y%m%d"), "머리일": g.index[hd].strftime("%Y%m%d"),
                "오른어깨일": g.index[rs].strftime("%Y%m%d"), "넥라인": round(neck), "돌파일": g.index[k].strftime("%Y%m%d"),
                "손절": round(max(R * 0.98, neck * 0.95)), "목표": round(neck + (neck - H)),
                "패턴높이": round(float(neck / H - 1), 4)}
    return best


def shot_base(h: pd.DataFrame, cfg) -> dict | None:
    import screener as S
    c2 = copy.copy(cfg)
    c2.s_days_max = 40
    sm = S.shot_metrics(h, c2, days_min=10)
    if not sm.get("슈팅일"):
        return None
    k = h.index.get_loc(pd.Timestamp(sm["슈팅일"]))
    after = h.iloc[k + 1:]
    mid = float(sm["슈팅중간값"])
    if len(after) < 10 or float(after["종가"].min()) < mid:
        return None
    last = h.tail(10)
    rng = float(last["고가"].max()) / float(last["저가"].min()) - 1
    vol_ratio = float(h["거래량"].tail(5).mean()) / float(h["거래량"].iloc[k])
    c = h["종가"].astype(float)
    ma20 = c.rolling(20).mean()
    if not (rng <= 0.12 and vol_ratio <= 0.30 and c.iloc[-1] > ma20.iloc[-1] and ma20.iloc[-1] >= ma20.iloc[-6]):
        return None
    base_lo = float(last["저가"].min())
    return {"패턴": "슈팅 후 바닥 다짐", "슈팅일": sm["슈팅일"], "슈팅중간값": round(mid), "다짐일수": int(len(after)),
            "박스폭": round(rng, 4), "거래량_슈팅대비": round(vol_ratio, 3),
            "손절": round(max(base_lo, mid) * 0.98), "목표": round(float(sm["슈팅후고점"])), "박스상단": round(float(last["고가"].max()))}


def bottom_patterns(h: pd.DataFrame, cfg) -> dict:
    out = {}
    for key, fn in (("dbl", double_bottom), ("ihs", inverse_hs)):
        try:
            r = fn(h)
        except Exception:  # noqa: BLE001
            r = None
        if r:
            out[key] = r
    try:
        r = shot_base(h, cfg)
        if r:
            out["base"] = r
    except Exception:  # noqa: BLE001
        pass
    return out


def levels(p: dict, close: float) -> dict:
    """패턴 레벨 → 진입·손절·목표·손익비 (진입 = 현재 종가)"""
    stop = max(float(p["손절"]), close * 0.92)                 # 오닐 -8% 한도
    tgt = float(p["목표"])
    rr = round((tgt - close) / (close - stop), 2) if close > stop and tgt > close else None
    return {"진입참고": round(close), "무효화": round(stop), "1차저항": round(tgt),
            "손익비_진입참고": rr, "손익비_현재가": rr,
            "손익비_판정": "목표 없음" if rr is None else "양호" if rr >= 2 else "보통" if rr >= 1.5 else "미달",
            "손익비_통과": bool(rr and rr >= 1.5), "손절근거": f"{p['패턴']} 무효화(넥라인 -5% 또는 마지막 저점 -2% 중 높은 값)" if p["패턴"] != "슈팅 후 바닥 다짐" else "바닥 다짐 박스 하단·중심값 -2%",
            "목표근거": f"{p['패턴']} 측정 목표(패턴 높이)"}
