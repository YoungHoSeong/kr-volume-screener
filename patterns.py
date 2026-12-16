"""
바닥 패턴 (고전 차트 패턴, 일봉 기준)
- 쌍바닥(Double Bottom): 비슷한 높이(±4%)의 두 저점, 사이 고점(넥라인)이 저점보다 8% 이상 위,
  최근 5일 안에 종가가 넥라인을 거래량 실어(20일 평균 1.5배↑) 돌파.
- 역헤드앤숄더(Inverse H&S): 저점 세 개 중 가운데(머리)가 가장 낮고, 양 어깨는 서로 ±6% 이내이며 머리보다 3% 이상 위.
  두 어깨 사이 고점을 이은 넥라인을 최근 5일 안에 거래량 실어 돌파.
- 슈팅 후 바닥 다짐: 40일 안 바닥권 장대양봉(슈팅) 뒤 10일 이상 장대양봉 중심값을 종가로 지키며
  최근 10일 고저폭 12% 이하로 좁아지고, 거래량이 슈팅일의 30% 이하로 줄었으며, 종가가 20일선 위·20일선 상승.

목표는 패턴 높이만큼(측정 목표, Bulkowski 방식). 손절은 넥라인 -7%(돌파 실패) 또는 마지막 저점 -2% 중 높은 값. 진입은 돌파 직후 또는 넥라인 되돌림(눌림).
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


def _vol_around(v: np.ndarray, i: int) -> float:
    return float(v[max(0, i - 2):i + 3].mean())


def _true_bottom(lo: np.ndarray, c: np.ndarray, low: float, i: int) -> bool:
    """'진짜 바닥' 조건: 저점이 직전 250봉 최저가의 +15% 이내이고, 첫 저점 때 종가가 200일선 아래(장기 하락 국면).
    상승 추세 중간의 조정(52주 저점에서 이미 크게 오른 종목)은 바닥으로 보지 않는다."""
    lo52 = lo[max(0, i - 250):i + 1].min()
    ma200 = c[max(0, i - 199):i + 1].mean() if i >= 199 else None
    return low <= lo52 * 1.15 and (ma200 is None or c[i] < ma200)


def _prior_drop(hi: np.ndarray, lo_min: float, upto: int) -> float:
    """패턴 시작 전 120봉 고점 대비 바닥까지 하락률"""
    top = hi[max(0, upto - 120):upto + 1].max()
    return lo_min / top - 1


def double_bottom(h: pd.DataFrame, look: int = 160, within: int = 1) -> dict | None:
    """쌍바닥 (Bulkowski 기준을 좁혀 적용)
    - 바닥 전 120봉 고점 대비 30% 이상 하락, 두 저점 높이 차 ±4%, 간격 15~80봉
    - 넥라인(두 저점 사이 고점)이 바닥보다 12% 이상 위
    - 두 번째 저점 부근 거래량 < 첫 번째 저점 부근 거래량 (매도 압력 감소)
    - 최근 within일 안에 거래량 실어(20일 평균 1.5배↑) 넥라인 종가 돌파"""
    g = h.tail(look + 260)
    lo, hi, c, v = (g[k].values.astype(float) for k in ("저가", "고가", "종가", "거래량"))
    lows, _ = _pivots(lo, hi, w=7)
    best = None
    for a in range(len(lows)):
        for b in range(a + 1, len(lows)):
            i, j = lows[a], lows[b]
            if not (15 <= j - i <= 80) or j > len(c) - 3 or i < 120:
                continue
            l1, l2 = lo[i], lo[j]
            if abs(l2 / l1 - 1) > 0.04:
                continue
            low = min(l1, l2)
            neck = hi[i:j + 1].max()
            if neck < low * 1.12 or _prior_drop(hi, low, i) > -0.30 or not _true_bottom(lo, c, low, j):
                continue
            if _vol_around(v, j) >= _vol_around(v, i):
                continue
            k = _breakout(c, v, neck, within)
            if k is None or k <= j:
                continue
            best = {"패턴": "쌍바닥", "저점1일": g.index[i].strftime("%Y%m%d"), "저점2일": g.index[j].strftime("%Y%m%d"),
                    "넥라인": round(neck), "돌파일": g.index[k].strftime("%Y%m%d"),
                    "손절": round(max(l2 * 0.98, neck * 0.93)), "목표": round(neck + (neck - low)),
                    "되돌림진입": round(neck * 1.02), "패턴높이": round(float(neck / low - 1), 4)}
    return best


def inverse_hs(h: pd.DataFrame, look: int = 180, within: int = 1) -> dict | None:
    """역헤드앤숄더: 머리가 양 어깨보다 5% 이상 낮고 어깨끼리 ±6%, 바닥 전 30% 이상 하락,
    오른어깨 거래량 < 머리 거래량, 넥라인이 머리보다 12% 이상 위, 거래량 실어 넥라인 돌파"""
    g = h.tail(look + 260)
    lo, hi, c, v = (g[k].values.astype(float) for k in ("저가", "고가", "종가", "거래량"))
    lows, _ = _pivots(lo, hi, w=7)
    best = None
    for a in range(len(lows) - 2):
        ls, hd, rs = lows[a], lows[a + 1], lows[a + 2]
        if hd - ls < 8 or rs - hd < 8 or rs - ls > 120 or rs > len(c) - 3 or ls < 120:
            continue
        L, H, R = lo[ls], lo[hd], lo[rs]
        if not (H < L * 0.95 and H < R * 0.95 and abs(R / L - 1) <= 0.06):
            continue
        if _prior_drop(hi, H, ls) > -0.30 or _vol_around(v, rs) >= _vol_around(v, hd) or not _true_bottom(lo, c, H, hd):
            continue
        neck = max(hi[ls:hd + 1].max(), hi[hd:rs + 1].max())
        if neck < H * 1.12:
            continue
        k = _breakout(c, v, neck, within)
        if k is None or k <= rs:
            continue
        best = {"패턴": "역헤드앤숄더", "왼어깨일": g.index[ls].strftime("%Y%m%d"), "머리일": g.index[hd].strftime("%Y%m%d"),
                "오른어깨일": g.index[rs].strftime("%Y%m%d"), "넥라인": round(neck), "돌파일": g.index[k].strftime("%Y%m%d"),
                "손절": round(max(R * 0.98, neck * 0.93)), "목표": round(neck + (neck - H)),
                "되돌림진입": round(neck * 1.02), "패턴높이": round(float(neck / H - 1), 4)}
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


def bottom_patterns(h: pd.DataFrame, cfg, within: int = 1) -> dict:
    out = {}
    for key, fn in (("dbl", double_bottom), ("ihs", inverse_hs)):
        try:
            r = fn(h, within=within)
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


def forming_at(lo: np.ndarray, hi: np.ndarray, c: np.ndarray, v: np.ndarray, t: int, lows: list | None = None) -> dict | None:
    """쌍바닥 '완성 직전' (넥라인 돌파 전). t = 기준일 위치, t 이후 값은 쓰지 않는다. 7년 검증(early_lab.py)과 스크리너가 같은 함수를 쓴다.
    - 두 번째 저점 j: 최근 2~10봉 전의 저점, 이후 더 낮은 저가 없음 (7봉 확정을 기다리지 않음)
    - 첫 저점 i: 좌우 7봉 확정 저점, 간격 15~80봉, 높이 차 ±4%, 진짜 바닥·직전 30% 하락 조건은 쌍바닥과 같음
    - 두 번째 저점 거래량 < 첫 번째, 종가가 5일선 위, 아직 넥라인보다 5% 이상 아래
    - 손절 = 두 번째 저점 −2% (최대 −8%), 1차 목표 = 넥라인(손익비 1.5 이상), 2차 목표 = 넥라인 + 패턴 높이"""
    if t < 140:
        return None
    a = t - 10
    j = a + int(np.argmin(lo[a:t + 1]))
    if not (2 <= t - j <= 10) or lo[j] > lo[j - 7:j + 1].min():
        return None
    if not c[t] > c[t - 4:t + 1].mean():
        return None
    l2 = lo[j]
    if lows is None:
        s0 = max(0, j - 95)
        lows = [x + s0 for x in _pivots(lo[s0:t + 1], hi[s0:t + 1], w=7)[0]]
    for i in reversed(lows):
        if i > j - 15 or i < 120:
            continue
        if i < j - 80:
            break
        l1 = lo[i]
        if abs(l2 / l1 - 1) > 0.04 or lo[i:t + 1].min() < min(l1, l2):
            continue
        low, neck = min(l1, l2), hi[i:j + 1].max()
        if neck < low * 1.12 or c[t] > neck * 0.95 or c[j:t + 1].max() > neck:
            continue
        if _prior_drop(hi, low, i) > -0.30 or not _true_bottom(lo, c, low, j):
            continue
        if float(v[j - 2:min(j + 3, t + 1)].mean()) >= _vol_around(v, i):
            continue
        stop = max(l2 * 0.98, c[t] * 0.92)
        if stop >= c[t] or (neck - c[t]) / (c[t] - stop) < 1.5:
            continue
        return {"i": i, "j": j, "넥라인": float(neck), "손절": float(stop), "목표1": float(neck),
                "목표2": float(neck + neck - low), "패턴높이": float(neck / low - 1)}
    return None


def forming_bottom(h: pd.DataFrame) -> dict | None:
    """스크리너용: 마지막 날 기준 쌍바닥 완성 직전 판정 → 후보 레벨"""
    g = h.tail(460)
    lo, hi, c, v = (g[k].values.astype(float) for k in ("저가", "고가", "종가", "거래량"))
    r = forming_at(lo, hi, c, v, len(c) - 1)
    if not r:
        return None
    close, stop, neck = c[-1], r["손절"], r["넥라인"]
    rr = round((neck - close) / (close - stop), 2)
    return {"패턴": "쌍바닥 완성 직전", "저점1일": g.index[r["i"]].strftime("%Y%m%d"), "저점2일": g.index[r["j"]].strftime("%Y%m%d"),
            "넥라인": round(neck), "넥라인까지": round(float(neck / close - 1), 4), "패턴높이": round(r["패턴높이"], 4),
            "진입참고": round(close), "무효화": round(stop), "1차저항": round(neck), "2차저항": round(r["목표2"]),
            "손익비_진입참고": rr, "손익비_현재가": rr, "손익비_판정": "양호" if rr >= 2 else "보통", "손익비_통과": rr >= 1.5,
            "손절근거": "두 번째 바닥 -2% (최대 -8%)", "목표근거": "넥라인(두 바닥 사이 고점)",
            "진입방식": "완성 직전", "진입근거": f"두 번째 바닥을 지키는 중 — 넥라인({neck:,.0f}원) 돌파 전", "진입상태": "지금 구간"}


def wick_pullback(h: pd.DataFrame) -> dict | None:
    """바닥 윗꼬리 후 눌림 (사용자 기법, early_lab.py 의 'wick' 과 같은 정의 — tests/test_wick.py 가 두 결과가 같은지 확인)
    윗꼬리 날: 꼬리 ≥ 하루 폭 50%, 장중 +5%↑, 거래량 50일 평균 2배↑, 52주 저점 +30% 이내이면서 220일 고점 −30% 이하
    눌림: 그 뒤 3~40일, 윗꼬리 저가를 3% 넘게 안 깸, 5일 평균 거래량 ≤ 윗꼬리 날의 50%, 윗꼬리 고가에서 5% 이상 아래, 5일선 위, 손익비 1.5↑
    '신호첫날'이 True 인 날만 실전 추적에 등록한다 (검증도 윗꼬리 하나에 한 번만 샀다). 수급 조건은 스크리너에서 따로 본다."""
    g = h.tail(460)
    o, hi, lo, c, v = (g[k].astype(float) for k in ("시가", "고가", "저가", "종가", "거래량"))
    n = len(g)
    if n < 130:
        return None
    wick = ((hi - np.maximum(o, c)) / (hi - lo).replace(0, np.nan) >= 0.5) & (hi / c.shift(1) - 1 >= 0.05) & \
           (v >= v.rolling(50, min_periods=40).mean() * 2)
    ds = np.nonzero(wick.to_numpy())[0]
    if not len(ds) or not 3 <= n - 1 - ds[-1] <= 40:                # 가장 최근 윗꼬리만 본다
        return None
    d, t = int(ds[-1]), n - 1
    H, L_, C, V = hi.to_numpy(), lo.to_numpy(), c.to_numpy(), v.to_numpy()
    if L_[d] > L_[max(0, d - 249):d + 1].min() * 1.30 or C[d] > H[max(0, d - 219):d + 1].max() * 0.70:
        return None
    if L_[d + 3:].min() < L_[d] * 0.97:
        return None
    ma5, v5 = c.rolling(5).mean().to_numpy(), v.rolling(5).mean().to_numpy()

    def hit(k):
        s = max(L_[d] * 0.98, C[k] * 0.92)
        return v5[k] <= 0.5 * V[d] and C[k] <= H[d] * 0.95 and C[k] > ma5[k] and s < C[k] and (H[d] - C[k]) / (C[k] - s) >= 1.5

    if not hit(t):
        return None
    close, stop, top = C[t], max(L_[d] * 0.98, C[t] * 0.92), H[d]
    rr = round(float((top - close) / (close - stop)), 2)
    return {"패턴": "바닥 윗꼬리 후 눌림", "윗꼬리일": g.index[d].strftime("%Y%m%d"), "윗꼬리고가": round(top), "윗꼬리저가": round(L_[d]),
            "윗꼬리경과일": t - d, "윗꼬리거래량비": round(float(v5[t] / V[d]), 3), "신호첫날": not any(hit(k) for k in range(d + 3, t)),
            "패턴손절": round(float(L_[d] * 0.98), 2), "진입참고": round(close), "무효화": round(stop), "1차저항": round(top),
            "2차저항": round(2 * top - close), "손익비_진입참고": rr, "손익비_현재가": rr, "손익비_판정": "양호" if rr >= 2 else "보통",
            "손익비_통과": rr >= 1.5, "손절근거": "윗꼬리 날 저가 -2% (최대 -8%)", "목표근거": "윗꼬리 날 고가", "진입방식": "윗꼬리 후 눌림",
            "진입근거": f"윗꼬리 저가({L_[d]:,.0f}원)를 지키며 거래량이 줄어든 자리", "진입상태": "지금 구간"}


def half_exit(o, h, l, c, v, k0, e, s, t1, t2, hold=40):
    """1차 목표에서 절반 익절 → 손절을 본전으로 → 나머지는 2차 목표 또는 hold 거래일째 종가. 같은 날 손절·목표가 모두 닿으면 손절.
    반환: (평균 청산가, 마지막 위치, 사유 또는 None(아직 보유))"""
    stop, half, got, last = s, False, 0.0, k0
    for k in range(k0, min(k0 + hold, len(c))):
        if v[k] <= 0 or not np.isfinite(o[k]):
            continue
        first, last = k == k0, k
        if l[k] <= stop:
            x = stop if first else min(o[k], stop)
            return ((got + x) / 2 if half else x), k, "본전 손절" if half else "손절"
        if not half and h[k] >= t1:
            half, got, stop = True, t1 if first else max(o[k], t1), e
        if half and h[k] >= t2:
            return (got + (t2 if first else max(t2, o[k]))) / 2, k, "목표(2차)"
    x = c[min(k0 + hold, len(c)) - 1]
    return ((got + x) / 2 if half else x), (min(k0 + hold, len(c)) - 1), "기간만료" if k0 + hold <= len(c) else None


def chase_reason(c: pd.Series, entry: float | None = None) -> str | None:
    """추격 구간이면 이유를 돌려준다 (바닥 패턴 목록 제외용). c = 종가 시계열(마지막 값 = 기준일)"""
    c = c.astype(float)
    if entry and c.iloc[-1] > entry * 1.10:
        return "진입가보다 10% 넘게 위"
    if len(c) > 5 and c.iloc[-1] / c.iloc[-6] - 1 >= 0.30:
        return "5일 +30% 이상 급등"
    up = (c.pct_change() >= 0.29).tail(10).astype(int)         # 종가 상한가
    if int(up.rolling(2).sum().max() or 0) >= 2:
        return "최근 10일 안 2연속 이상 상한가"
    return None


def levels(p: dict, close: float, mode: str = "breakout") -> dict:
    """패턴 레벨 → 진입·손절·목표·손익비
    mode='breakout': 돌파 종가 진입 / mode='throwback': 넥라인 +2%까지 되돌림(눌림) 대기 진입"""
    entry = float(p["되돌림진입"]) if mode == "throwback" and p.get("되돌림진입") else close
    neck = float(p.get("넥라인") or 0)
    broke = bool(mode == "throwback" and neck and close < neck * 0.97)   # 넥라인 아래로 3% 넘게 내려옴 = 돌파 실패 가능성
    if mode == "throwback" and close < entry:
        entry = close            # 이미 되돌림 구간(넥라인 +2% 아래)에 들어옴 → 진입가는 현재가 (현재가보다 높은 진입가를 내지 않음)
    stop = max(float(p["손절"]), entry * 0.92)                 # 오닐 -8% 한도
    tgt = float(p["목표"])
    rr = round((tgt - entry) / (entry - stop), 2) if entry > stop and tgt > entry else None
    return {"진입참고": round(entry), "무효화": round(stop), "1차저항": round(tgt),
            "손익비_진입참고": rr, "손익비_현재가": round((tgt - close) / (close - stop), 2) if close > stop and tgt > close else None,
            "손익비_판정": "목표 없음" if rr is None else "양호" if rr >= 2 else "보통" if rr >= 1.5 else "미달",
            "손익비_통과": bool(rr and rr >= 1.5),
            "손절근거": "넥라인 -7% 또는 마지막 저점 -2% 중 높은 값" if p["패턴"] != "슈팅 후 바닥 다짐" else "바닥 다짐 박스 하단·중심값 -2%",
            "목표근거": f"{p['패턴']} 측정 목표(패턴 높이)",
            "진입방식": "넥라인 되돌림(눌림) 대기" if mode == "throwback" and p.get("되돌림진입") else "돌파 확인 후",
            "진입근거": (f"넥라인({p['넥라인']:,}원) +2%까지 되돌림 대기" if mode == "throwback" and p.get("되돌림진입")
                     else f"박스 상단({p.get('박스상단') or p.get('넥라인'):,}원) 돌파 확인 자리"),
            "진입상태": "넥라인 이탈" if broke else "대기" if entry < close * 0.99 else "지금 구간",
            **({"진입근거": f"넥라인({neck:,.0f}원) 아래로 3% 넘게 내려옴 — 돌파 실패 가능성, 넥라인 회복 확인 전 진입 보류"} if broke else
               {"진입근거": f"넥라인({neck:,.0f}원) +2% 되돌림 구간 안 — 지금 구간(현재가 기준)"} if mode == "throwback" and neck and close <= float(p.get("되돌림진입") or 0) else {})}
