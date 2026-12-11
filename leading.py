"""
상승 전에 나타나는 선행 신호 3종 (검증 중 — 백테스트 시나리오 28~31)

1) VCP (미너비니, Volatility Contraction Pattern)
   - 상승 추세 종목(종가 > 60일선 > 120일선)이 최근 60거래일 안에서 조정을 2번 이상 거치며
     조정 폭이 매번 줄어든다(다음 조정 ≤ 앞 조정 × 0.75), 마지막 조정 ≤ 12%
   - 최근 10일 평균 거래량 < 50일 평균 × 0.8 (수축 끝에서 거래량 마름)
   - 종가가 마지막 고점(피벗)의 -6% 이내 → 돌파 직전
   - 손절: 마지막 조정 저점 −1%
2) 볼린저 밴드 스퀴즈
   - 20일 볼린저 밴드 폭((상단−하단)/중심)이 최근 120거래일 중 하위 10% (변동성 극도로 수축)
   - 종가 > 60일선, 20일선이 5일 전보다 낮지 않음 (상승 쪽 수축), 아직 상단 밖으로 나가지 않음
   - 손절: 최근 10일 저점 −1%
3) OBV 상승 다이버전스 (매집)
   - 최근 20일 가격은 −6%~+4% 횡보, 종가가 60일 고점보다 5% 이상 아래
   - OBV 는 60일 최고치 부근(최고치의 98% 이상)이고 20일 전보다 높음 → 가격보다 거래량이 먼저 오름
   - 종가 > 120일선 × 0.95 (장기 하락 중 반등 함정 제외)
   - 손절: 최근 20일 저점 −1%

진입은 모두 신호일 종가 근처(다음날 시가) — '오르기 전에' 사는 자리. 목표·손익비는 기존 저항 후보 규칙(levels.candidate_levels).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

NAMES = {"vcp": "VCP(변동성 수축)", "squeeze": "볼린저 스퀴즈", "obv": "OBV 매집 다이버전스"}


def _pivots(s: pd.Series, k: int = 4, kind: str = "high") -> list[int]:
    v = s.values
    out = []
    for i in range(k, len(v) - k):
        w = v[i - k:i + k + 1]
        if (kind == "high" and v[i] == w.max()) or (kind == "low" and v[i] == w.min()):
            out.append(i)
    return out


def vcp(h: pd.DataFrame) -> dict | None:
    if len(h) < 130:
        return None
    c, hi, lo, vol = (h[x].astype(float) for x in ("종가", "고가", "저가", "거래량"))
    ma60, ma120 = c.rolling(60).mean().iloc[-1], c.rolling(120).mean().iloc[-1]
    if not (c.iloc[-1] > ma60 > ma120):
        return None
    w = h.tail(60)
    H, Lw = w["고가"].astype(float).reset_index(drop=True), w["저가"].astype(float).reset_index(drop=True)
    ph = _pivots(H, 3, "high")
    if len(ph) < 2:
        return None
    depths, lows = [], []
    for a, b in zip(ph, ph[1:] + [len(H) - 1]):
        seg = Lw.iloc[a:b + 1]
        if len(seg) < 2:
            continue
        depths.append(float(1 - seg.min() / H.iloc[a])); lows.append(float(seg.min()))
    if len(depths) < 2:
        return None
    d = depths[-3:]
    if not all(d[i + 1] <= d[i] * 0.75 for i in range(len(d) - 1)) or d[-1] > 0.12 or d[0] < 0.08:
        return None
    if not vol.tail(10).mean() < vol.tail(50).mean() * 0.8:
        return None
    pivot = float(H.iloc[ph[-1]])
    if not (pivot * 0.94 <= c.iloc[-1] <= pivot * 1.01):
        return None
    return {"전략": "vcp", "손절": round(lows[-1] * 0.99), "피벗": round(pivot),
            "근거": "조정 폭 " + " → ".join(f"{x * 100:.0f}%" for x in d) + f", 피벗 {pivot:,.0f}원 −{(1 - c.iloc[-1] / pivot) * 100:.1f}%",
            "점수": int(60 + min(20, (d[0] - d[-1]) * 200) + (10 if vol.tail(5).mean() < vol.tail(50).mean() * 0.6 else 0))}


def squeeze(h: pd.DataFrame) -> dict | None:
    if len(h) < 140:
        return None
    c = h["종가"].astype(float)
    ma20, sd = c.rolling(20).mean(), c.rolling(20).std()
    width = (4 * sd / ma20)
    wv = width.tail(120)
    if wv.isna().any() or not width.iloc[-1] <= wv.quantile(0.10):
        return None
    ma60 = c.rolling(60).mean()
    if not (c.iloc[-1] > ma60.iloc[-1] and ma20.iloc[-1] >= ma20.iloc[-6]):
        return None
    if c.iloc[-1] > ma20.iloc[-1] + 2 * sd.iloc[-1]:
        return None
    return {"전략": "squeeze", "손절": round(float(h["저가"].tail(10).min()) * 0.99),
            "근거": f"밴드 폭 {width.iloc[-1] * 100:.1f}% (120일 중 하위 {(wv < width.iloc[-1]).mean() * 100:.0f}%)",
            "점수": int(60 + (1 - (wv < width.iloc[-1]).mean()) * 30)}


def obv_div(h: pd.DataFrame) -> dict | None:
    if len(h) < 130:
        return None
    c, v = h["종가"].astype(float), h["거래량"].astype(float)
    obv = (np.sign(c.diff()).fillna(0) * v).cumsum()
    r20 = c.iloc[-1] / c.iloc[-21] - 1
    if not (-0.06 <= r20 <= 0.04):
        return None
    if not c.iloc[-1] <= c.tail(60).max() * 0.95:
        return None
    o60 = obv.tail(60)
    if not (obv.iloc[-1] >= o60.max() - 0.02 * abs(o60.max()) and obv.iloc[-1] > obv.iloc[-21]):
        return None
    if not c.iloc[-1] > c.rolling(120).mean().iloc[-1] * 0.95:
        return None
    return {"전략": "obv", "손절": round(float(h["저가"].tail(20).min()) * 0.99),
            "근거": f"20일 가격 {r20 * 100:+.1f}% 횡보 · OBV 60일 최고 부근",
            "점수": int(65 + max(0, 0.04 - r20) * 200)}


def detect(h: pd.DataFrame) -> list[dict]:
    out = []
    for f in (vcp, squeeze, obv_div):
        try:
            r = f(h)
        except Exception:  # noqa: BLE001
            r = None
        if r:
            out.append(r)
    return out
