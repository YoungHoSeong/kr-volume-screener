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
    "상승장": {"mode": "trail", "hold": 40, "slot": 0.20},     # 샹들리에 추적 손절, 고정 목표 없음
    "횡보장": {"mode": "target", "hold": 20, "slot": 0.15},    # 1차 저항에서 실현, 비중 축소
    "하락장": None,                                              # 신규 매수 중단
}

# 운영 청산 = 단기 스윙 A (백테스트 16: 상승장·하락장 두 구간 모두 플러스)
#   손절 = 구조 손절과 (진입가 − ATR22) 중 높은 값, 매수 다음 장 마감 후 매수일 저가 −0.5% 로 한 번 더 좁힘
#   5거래일 안에 +1R 도달 → 절반 익절·남은 물량 손절 본전 → 종가가 10일선(상승장은 20일선) 아래면 정리
#   5거래일째 종가가 매수가 이하(반응 없음)면 정리, 최대 20거래일
EXIT_RULE = "단기 스윙 A"
# 운영 진입 = 진입가 지정가만 (백테스트 18-A, 2026-12-14 채택): 다음날 시가 추격 매수 없이 진입가에 지정가 10거래일 대기.
#   7년(2019.06~) 1천만원: 18-A +25.5%·최대 낙폭 −18% vs 16(다음날 시가) −15.4%·−31%. 구간마다 가장 나쁜 해 −0.2%.
#   다만 2025~26 상승장만 보면 16(+9.4%)이 18-A(+2.4%)보다 나았음 — 강한 상승장에선 지정가 미체결이 늘어남.
ENTRY_RULE = "진입가 지정가"
SWING_TIME_STOP, SWING_MAX_HOLD = 5, 20
# 절반 익절 뒤 남은 물량 정리선 = 국면별 이동평균 (백테스트 18-F, 2026-12-14 채택)
#   상승장은 20일선(크게 오르는 종목을 덜 일찍 판다), 그 밖은 10일선.
#   7년 1천만원: 18-F +33.1%·최대 낙폭 −17.7% vs 18-A(항상 10일선) +25.5%·−18.1%. 이득은 상승장 구간(2025~26 +2.4→+15.2%)에서.
TRAIL_MA = {"상승장": 20}


def trail_ma(regime: str | None) -> int:
    """절반 익절 뒤 정리 기준 이동평균 일수"""
    return TRAIL_MA.get(regime or "", 10)

# 집중 운용 (개인 계좌: 오닐·미너비니 권장 4~6종목). 한 종목 손절 손실은 총자산의 2% 로 고정하고 비중 상한은 국면별로.
MAX_POS = 6
RISK_PER_TRADE = 0.02
DOWN_SLOT = 0.10                                                 # 하락장에 그래도 산다면 비중 상한
# 이전 분산 운용(최대 10종목, 10%/7%) — 백테스트 비교용
SPREAD_SLOTS = {"상승장": 0.10, "횡보장": 0.07}



PLAYBOOK_TEXT = {
    "상승장": "종목당 최대 20% · 단기 스윙: 손절 진입가−ATR, +1R 절반 익절 후 20일선 이탈 정리, 5일 무반응 정리",
    "횡보장": "종목당 최대 15% · 단기 스윙: 손절 진입가−ATR, +1R 절반 익절 후 10일선 이탈 정리, 5일 무반응 정리",
    "하락장": "스윙 신규 매수 중단 · 대신 급락 투매만(운영 규칙 B, 12/23~): 25일선 −30% 이하 종목을 다음날 시가에 종목당 1/12, 손절 −15%, 25일선 복귀 또는 5일 뒤 매도",
}


def big_trend(c: pd.Series) -> dict | None:
    """큰 흐름 (와인스타인 단계·200일선 규칙): 200일선 위치와 기울기(20거래일 전 대비)
    - 장기 상승: 종가 > 200일선, 200일선 상승
    - 장기 하락: 종가 < 200일선, 200일선 하락
    - 전환 구간: 둘이 엇갈림 (바닥 다지기 또는 고점 꺾임)"""
    c = c.astype(float)
    if len(c) < 220:
        return None
    ma200 = c.rolling(200).mean()
    now, m, m20 = c.iloc[-1], ma200.iloc[-1], ma200.iloc[-21]
    rising = m > m20
    if now > m and rising:
        lab, why = "장기 상승", "지수가 200일선 위, 200일선도 오르는 중"
    elif now < m and not rising:
        lab, why = "장기 하락", "지수가 200일선 아래, 200일선도 내리는 중"
    elif now > m:
        lab, why = "전환 구간", "지수는 200일선 위로 올라섰지만 200일선은 아직 내리는 중 (바닥 다지기 가능성)"
    else:
        lab, why = "전환 구간", "200일선은 아직 오르지만 지수가 그 아래로 내려옴 (고점 꺾임 가능성)"
    hi52 = c.tail(250).max()
    return {"큰흐름": lab, "근거": why, "MA200": round(float(m), 2),
            "MA200_기울기": "상승" if rising else "하락",
            "52주고점": round(float(hi52), 2), "52주고점대비": round(float(now / hi52 - 1) * 100, 1)}


def regime_now(ib: pd.DataFrame) -> dict | None:
    """가장 최근 날짜의 국면과 근거 수치 + 국면 지속일, 최근 6개월 흐름, 큰 흐름(200일선)"""
    lab = market_regime(ib)
    if not lab:
        return None
    days = sorted(lab)
    d = days[-1]
    c = ib["종가"].astype(float)
    ts = pd.Timestamp(d)
    k = c.index.get_loc(ts)
    seg = c.iloc[:k + 1]
    # 같은 국면이 며칠째인지
    n = 0
    for x in reversed(days):
        if lab[x] != lab[d]:
            break
        n += 1
    since = days[-n]
    # 최근 120거래일 국면 구간 (짧은 깜빡임도 그대로 보여 준다)
    segs = []
    for x in days[-120:]:
        if segs and segs[-1]["국면"] == lab[x]:
            segs[-1]["끝"], segs[-1]["일수"] = x, segs[-1]["일수"] + 1
        else:
            segs.append({"국면": lab[x], "시작": x, "끝": x, "일수": 1})
    recent = days[-120:]
    dist = {g: sum(1 for x in recent if lab[x] == g) for g in ("상승장", "횡보장", "하락장")}
    out = {"날짜": d, "국면": lab[d], "종가": round(float(seg.iloc[-1]), 2),
           "MA20": round(float(seg.tail(20).mean()), 2), "MA60": round(float(seg.tail(60).mean()), 2),
           "ADX": _adx(ib.iloc[:k + 1]), "대응": PLAYBOOK_TEXT[lab[d]],
           "지속일": n, "시작일": since, "최근흐름": segs, "최근분포": dist}
    try:
        import charts as CH
        out["차트"] = CH.index_series(ib.iloc[:k + 1])
    except Exception:  # noqa: BLE001
        pass
    bt = big_trend(seg)
    if bt:
        out.update(bt)
    out.update(short_trend(seg))
    return out


def short_trend(c: pd.Series) -> dict:
    """단기 흐름(20일선 기준, 약 1개월): 상승 = 지수 > 20일선·20일선이 5일 전보다 높음 / 하락 = 반대 / 그 밖 혼조.
    중기 = 국면(20·60일선), 장기 = 큰 흐름(200일선)과 함께 단기·중기·장기로 본다."""
    c = c.astype(float)
    if len(c) < 30:
        return {}
    m20 = c.rolling(20).mean()
    now, a, b = c.iloc[-1], m20.iloc[-1], m20.iloc[-6]
    if now > a and a > b:
        lab, why = "상승", "지수가 20일선 위, 20일선 오르는 중"
    elif now < a and a < b:
        lab, why = "하락", "지수가 20일선 아래, 20일선 내리는 중"
    elif now > a:
        lab, why = "반등 시도", "지수는 20일선 위로 올라섰지만 20일선은 아직 내리는 중"
    else:
        lab, why = "조정", "20일선은 오르지만 지수가 그 아래로 내려옴"
    return {"단기": lab, "단기근거": why, "MA20_기울기": "상승" if a > b else "하락"}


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
