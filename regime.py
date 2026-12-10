"""
시장 국면 판별과 국면별 대응 규칙 (백테스트·스크리너·아침 브리핑·실전 추적이 같은 규칙을 쓴다)
검증: 2025.12~2026.12 1년, 코스피 고점(6/22) 전후 두 구간 모두에서 플러스였던 방식
"""
from __future__ import annotations

import pandas as pd

# 검증을 통과한 매수 패턴 (나머지는 '관찰')
BUY_PATTERNS = ("pullback", "dryup")

def market_regime(ib: pd.DataFrame) -> dict:
    """지수 국면 (전문가들이 흔히 쓰는 추세·추세강도 조합)
    - 상승장: 종가 > 60일선 이고 20일선 > 60일선, ADX(14) ≥ 20 (추세 있음)
    - 하락장: 종가 < 60일선 이고 20일선 < 60일선
    - 횡보장: 그 밖 (방향이 엇갈리거나 ADX < 20 으로 추세가 약함)"""
    c, hi, lo = (ib[k].astype(float) for k in ("종가", "고가", "저가"))
    ma20, ma60 = c.rolling(20).mean(), c.rolling(60).mean()
    up, dn = hi.diff(), -lo.diff()
    pdm = ((up > dn) & (up > 0)) * up
    ndm = ((dn > up) & (dn > 0)) * dn
    tr = pd.concat([hi - lo, (hi - c.shift()).abs(), (lo - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    ndi = 100 * ndm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    adx = (100 * (pdi - ndi).abs() / (pdi + ndi)).ewm(alpha=1 / 14, adjust=False).mean()
    out = {}
    for d in c.index:
        if pd.isna(ma60[d]):
            continue
        if c[d] > ma60[d] and ma20[d] > ma60[d] and adx[d] >= 20:
            lab = "상승장"
        elif c[d] < ma60[d] and ma20[d] < ma60[d]:
            lab = "하락장"
        else:
            lab = "횡보장"
        out[d.strftime("%Y%m%d")] = lab
    return out


# 국면별 대응 (실무 관행: 추세장은 이익을 길게, 횡보장은 박스 상단에서 실현, 하락장은 현금)
REGIME_PLAYBOOK = {
    "상승장": {"mode": "trail", "hold": 40, "slot": 0.10},     # 샹들리에 추적 손절, 고정 목표 없음
    "횡보장": {"mode": "target", "hold": 20, "slot": 0.07},    # 1차 저항에서 실현, 비중 축소
    "하락장": None,                                              # 신규 매수 중단
}



PLAYBOOK_TEXT = {
    "상승장": "추적 손절(보유 중 최고가 − 3×ATR)로 이익을 따라감 · 고정 목표 없음 · 최대 40일 · 비중 10%",
    "횡보장": "1차 저항에서 익절 · 손절 참고 이탈 시 정리 · 최대 20일 · 비중 7%",
    "하락장": "신규 매수 중단 권장 · 매수한다면 비중 축소, 1차 저항 익절, 손절 엄수",
}


def regime_now(ib: pd.DataFrame) -> dict | None:
    """가장 최근 날짜의 국면과 근거 수치"""
    lab = market_regime(ib)
    if not lab:
        return None
    d = max(lab)
    c = ib["종가"].astype(float)
    ts = pd.Timestamp(d)
    k = c.index.get_loc(ts)
    seg = c.iloc[:k + 1]
    return {"날짜": d, "국면": lab[d], "종가": round(float(seg.iloc[-1]), 2),
            "MA20": round(float(seg.tail(20).mean()), 2), "MA60": round(float(seg.tail(60).mean()), 2),
            "ADX": _adx(ib.iloc[:k + 1]), "대응": PLAYBOOK_TEXT[lab[d]]}


def _adx(ib: pd.DataFrame) -> float | None:
    c, hi, lo = (ib[k].astype(float) for k in ("종가", "고가", "저가"))
    up, dn = hi.diff(), -lo.diff()
    pdm = ((up > dn) & (up > 0)) * up
    ndm = ((dn > up) & (dn > 0)) * dn
    tr = pd.concat([hi - lo, (hi - c.shift()).abs(), (lo - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    ndi = 100 * ndm.ewm(alpha=1 / 14, adjust=False).mean() / atr
    adx = (100 * (pdi - ndi).abs() / (pdi + ndi)).ewm(alpha=1 / 14, adjust=False).mean()
    v = adx.iloc[-1]
    return None if pd.isna(v) else round(float(v), 1)
