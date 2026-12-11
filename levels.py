"""
보유 종목용 전문가 규칙 기준선 (규칙별로 따로 계산하고, 합의선을 만든다)

1. 오닐(CAN SLIM): 매수가 대비 -8% 최대 손실, +20~25% 1차 익절
2. 샹들리에 엑시트(Chuck LeBeau): 22일 최고가 - ATR(22) × 3
3. 장대양봉 중심값: 거래량 터진 장대양봉 몸통 절반 가격 지지
4. 와이코프 매집: 투매 저점(SC) → 자동 반등 고점(AR) → 재시험(ST, 거래량 감소)
5. 피보나치 되돌림: SC 저점 → AR 고점 구간의 38.2 / 50 / 61.8 / 78.6%
6. 앵커드 VWAP(Brian Shannon): 슈팅일부터의 거래량 가중 평균가
모두 참고선이며 투자 권유가 아니다.
"""
from __future__ import annotations

import copy

import numpy as np
import pandas as pd

import screener as S


def atr(h: pd.DataFrame, n: int = 22) -> float:
    hi, lo, c = h["고가"].values, h["저가"].values, h["종가"].values
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(hi - lo, np.maximum(abs(hi - prev), abs(lo - prev)))
    return float(tr[-n:].mean())


def expert_levels(h: pd.DataFrame, buy: float, cfg: S.Config) -> dict:
    close = float(h["종가"].iloc[-1])
    hi, lo, v = h["고가"], h["저가"], h["거래량"]
    rules: list[dict] = []

    # 1) 오닐
    rules.append({"규칙": "오닐 7~8% 손절·20~25% 익절", "손절": round(buy * 0.92), "목표": round(buy * 1.20),
                  "설명": "매수가 기준 -8%를 넘는 손실은 허용하지 않고, +20~25%에서 일부 이익 실현"})

    # 2) 샹들리에
    a22 = atr(h, 22)
    ch = float(hi.tail(22).max()) - 3 * a22
    rules.append({"규칙": "샹들리에 엑시트 (22일 고가 − 3×ATR)", "손절": round(ch), "목표": None,
                  "설명": f"하루 평균 변동폭(ATR) {a22:,.0f}원의 3배를 버퍼로 둔 추적 손절"})

    # 3) 장대양봉 중심값 + 6) 앵커드 VWAP (최근 40거래일 안의 슈팅)
    c2 = copy.copy(cfg)
    c2.s_days_max = 40
    shot = S.shot_metrics(h, c2, days_min=0)
    avwap = None
    if shot.get("슈팅일"):
        k = h.index.get_loc(pd.Timestamp(shot["슈팅일"]))
        seg = h.iloc[k:]
        tp = (seg["고가"] + seg["저가"] + seg["종가"]) / 3
        avwap = float((tp * seg["거래량"]).sum() / seg["거래량"].sum())
        rules.append({"규칙": "장대양봉 중심값 지지", "손절": round(shot["슈팅중간값"]), "목표": round(shot["슈팅후고점"]),
                      "설명": f"{shot['슈팅일'][4:6]}/{shot['슈팅일'][6:]} 장대양봉(+{shot['슈팅상승률']:.0%}, 거래량 "
                              f"{shot['슈팅거래량배수']:.0f}배)의 몸통 절반. 이탈 시 슈팅 실패로 판단"})
        rules.append({"규칙": "앵커드 VWAP (슈팅일 기준)", "손절": round(avwap), "목표": None,
                      "설명": "슈팅일 이후 매수자들의 평균 단가. 아래로 내려가면 그 매수자들이 손실 구간"})

    # 4) 와이코프 + 5) 피보나치 (최근 60일 저점 → 이후 고점)
    w = h.tail(60)
    sc_i = int(np.argmin(w["저가"].values))
    wy = None
    if sc_i < len(w) - 3:
        sc_low = float(w["저가"].iloc[sc_i])
        after = w.iloc[sc_i + 1:]
        ar_i = int(np.argmax(after["고가"].values))
        ar_high = float(after["고가"].iloc[ar_i])
        sc_vol = float(w["거래량"].iloc[max(0, sc_i - 2):sc_i + 3].max())
        st = after.iloc[ar_i + 1:]
        st_low = float(st["저가"].min()) if len(st) else None
        st_vol = float(st["거래량"].mean()) if len(st) else None
        if ar_high > sc_low * 1.08:                       # 의미 있는 반등이 있었을 때만
            rng = ar_high - sc_low
            fib = {p: round(ar_high - rng * p) for p in (0.382, 0.5, 0.618, 0.786)}
            phase = "자동 반등 진행 중"
            if st_low is not None:
                if st_low < sc_low:
                    phase = "SC 저점 이탈 (스프링 가능성 또는 구조 실패)"
                elif st_vol is not None and st_vol < sc_vol * 0.6:
                    phase = "재시험 중 거래량 감소 (매집 구조에 부합)"
                else:
                    phase = "재시험 중 (거래량 확인 필요)"
            wy = {"SC저점": round(sc_low), "SC일": w.index[sc_i].strftime("%Y%m%d"), "AR고점": round(ar_high),
                  "단계": phase, "피보": fib}
            rules.append({"규칙": "와이코프 매집 (SC → AR → ST)", "손절": round(sc_low), "목표": round(ar_high),
                          "설명": f"투매 저점 {sc_low:,.0f} / 자동 반등 고점 {ar_high:,.0f}. {phase}"})
            rules.append({"규칙": "피보나치 되돌림 (SC→AR)", "손절": fib[0.786], "목표": round(ar_high),
                          "설명": f"눌림 구간 38.2~61.8% = {fib[0.618]:,}~{fib[0.382]:,}, 78.6% {fib[0.786]:,} 아래는 구조 훼손"})

    # 합의선
    for r in rules:
        r["손절까지"] = round(r["손절"] / close - 1, 4) if r.get("손절") else None
        r["목표까지"] = round(r["목표"] / close - 1, 4) if r.get("목표") else None
    # 앵커드 VWAP는 '관심 가격'이라 손절 후보에서 제외, 노이즈(1×ATR 이내)도 제외
    structural = [r["손절"] for r in rules if r.get("손절") and r["손절"] < close - a22
                  and not r["규칙"].startswith(("오닐", "앵커드"))]
    oneil = buy * 0.92
    struct_stop = max(structural) if structural else None
    if struct_stop and oneil < close:
        stop, why = (max(struct_stop, oneil), "구조 손절선과 오닐 -8% 한도 중 더 가까운 값")
    elif struct_stop:
        stop, why = (struct_stop, "가장 가까운 구조 손절선 (이미 매수가 -8% 아래)")
    else:
        stop, why = (oneil if oneil < close else None, "오닐 -8% 한도")
    if stop and stop < close:
        rules.append({"규칙": "2R (손절폭의 2배)", "손절": None, "목표": round(close + 2 * (close - stop)),
                      "설명": "감수하는 손실의 2배를 첫 목표로 보는 손익비 기준", "손절까지": None,
                      "목표까지": round(2 * (close - stop) / close, 4)})
    ups = sorted((r["목표"], r["규칙"]) for r in rules if r.get("목표") and r["목표"] > close)
    far = [u for u in ups if u[0] > close * 1.03]
    target, target_rule = far[0] if far else (None, None)
    near = [u for u in ups if u[0] <= close * 1.03]
    stop_rule = next((r["규칙"] for r in rules if r.get("손절") and stop and round(stop) == r["손절"]), None)
    # 손절선 밀집도: 합의 손절 ±3% 안에 있는 규칙 수
    cluster = sum(1 for r in rules if r.get("손절") and stop and abs(r["손절"] / stop - 1) <= 0.03)
    return {
        "규칙별": rules,
        "와이코프": wy,
        "ATR22": round(a22),
        "합의_손절": round(stop) if stop else None, "합의_손절_근거": why,
        "합의_목표": round(target) if target else None, "합의_목표_규칙": target_rule, "합의_손절_규칙": stop_rule,
        "근접저항": round(near[0][0]) if near else None,
        "손절선_밀집": cluster,
        "오닐_한도초과": close < oneil,
        "앵커드VWAP": round(avwap) if avwap else None,
    }


MIN_RR = 1.5   # 손익비 하한 (오닐은 손실 7~8% 대 이익 20~25%, 약 3:1을 지향)


def weekly_lines(h: pd.DataFrame) -> list[tuple[str, float]]:
    """주봉 이동평균 (HTS 주봉 차트의 20·60·120주선). 일봉 종가를 주 단위(금요일)로 묶어 계산"""
    try:
        w = h["종가"].resample("W-FRI").last().dropna()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for n in (20, 60, 120):
        if len(w) >= n:
            out.append((f"{n}주선", round(float(w.tail(n).mean()))))
    return out


def candidate_levels(h: pd.DataFrame, lv: dict, cfg: S.Config) -> dict:
    """스크리너 후보용: 진입참고가를 매수가로 가정해 전문가 규칙 손절·목표로 다시 잡고 손익비를 판정"""
    entry = float(lv["진입참고"])
    close = float(lv.get("종가") or h["종가"].iloc[-1])      # 표시 기준은 KRX 당일 종가
    ex = expert_levels(h, entry, cfg)
    stop = ex["합의_손절"]
    if stop is None or stop >= entry:                       # 진입가 아래 구조선이 없으면 오닐 -8%
        stop = round(entry * 0.92)
    stop = max(stop, round(entry * 0.92))                     # 진입가 기준 -8% 한도
    a22 = ex.get("ATR22") or 0
    if a22 and entry - stop < a22:                            # 하루 평균 변동폭보다 좁은 손절은 노이즈에 걸림
        stop = round(max(entry - a22, entry * 0.92))
    named = [(r["규칙"].split(" (")[0], r["목표"]) for r in ex["규칙별"]
             if r.get("목표") and not r["규칙"].startswith(("오닐", "2R"))]
    named += [(n, x) for n, x in (lv.get("_저항후보") or [])]
    named += weekly_lines(h)
    if not lv.get("_저항후보") and lv.get("1차저항"):
        named.append(("가까운 저항", lv["1차저항"]))
    above = sorted((x, n) for n, x in named if x > entry)
    far = [(x, n) for x, n in above if x > entry * 1.03]
    target, target_src = far[0] if far else (None, None)
    nxt = [(x, n) for x, n in far if target and x > target * 1.03]
    t2, t2_src = nxt[0] if nxt else (None, None)
    near = [x for x, n in above if x <= entry * 1.03]
    near_src = next((n for x, n in above if x <= entry * 1.03), None)
    # 같은 가격대(±1%)의 근거는 합쳐서 표시
    cand_txt = []
    for x, n in above[:6]:
        if cand_txt and abs(x / cand_txt[-1][0] - 1) <= 0.01:
            cand_txt[-1][1].append(n)
        else:
            cand_txt.append([x, [n]])
    rr = round((target - entry) / (entry - stop), 2) if target and entry > stop else None
    verdict = ("구조 목표 없음" if rr is None else "양호" if rr >= 2 else "보통" if rr >= MIN_RR else "미달")
    if near:
        verdict += " · 바로 위 저항"
    return {
        "무효화": round(stop), "1차저항": round(target) if target else None,
        "손절폭_현재가": round(stop / close - 1, 4),
        "저항까지_현재가": round(target / close - 1, 4) if target else None,
        "손익비_현재가": round((target - close) / (close - stop), 2) if target and close > stop else None,
        "손익비_진입참고": rr, "손익비_판정": verdict,
        "손익비_통과": rr is not None and rr >= MIN_RR and not near,
        "손절근거": ex.get("합의_손절_규칙") or "오닐 -8% 한도",
        "목표근거": target_src,
        "2차저항": round(t2) if t2 else None, "2차근거": t2_src,
        "근접저항": round(min(near)) if near else None, "근접저항근거": near_src,
        "저항후보": " · ".join(f"{x:,.0f}원 {'/'.join(dict.fromkeys(ns))}" for x, ns in cand_txt),
        # 운영 청산 = 단기 스윙 A: 손절을 진입가 − ATR 로 좁히고 +1R 에서 절반 익절
        "ATR": round(a22) if a22 else None,
        "스윙손절": round(max(stop, entry - a22)) if a22 else round(stop),
        "스윙1R": round(entry + (entry - max(stop, entry - a22))) if a22 else round(entry + (entry - stop)),
    }


def entry_plan(key: str, r: dict) -> dict:
    """패턴별 진입 자리 (분석으로 정한 가격 → 이 가격 기준으로 손절·목표·손익비를 계산한다)
    - 눌림목: 현재가 아래 가장 가까운 지지(20일선·매물대·60일선). 이미 지지 +2% 이내면 지금 구간.
    - 고갈 후 첫 증가: 수축 구간(20일 박스) 상단 돌파 확인 자리. 이미 위에 있으면 박스 상단 +1% 되돌림 대기.
    - 그 밖(관찰용): 가장 가까운 지지.
    지지 아래로 이미 내려와 있으면 '진입 자리 없음'으로 표시한다."""
    close = float(r["종가"])

    def ok(x):
        return x is not None and not (isinstance(x, float) and np.isnan(x))

    named = [("20일선", r.get("MA20")), ("매물대 지지", r.get("매물대_지지")), ("60일선", r.get("MA60"))]
    sups = sorted(((float(x), n) for n, x in named if ok(x) and float(x) <= close * 1.005), reverse=True)
    if key == "dryup" and ok(r.get("20일_박스상단")):
        top = float(r["20일_박스상단"])
        if close <= top * 1.03:
            return {"진입참고": round(min(close, top * 1.01)), "진입근거": f"수축 박스 상단({top:,.0f}원) 돌파 확인 자리",
                    "진입상태": "지금 구간"}
        return {"진입참고": round(top * 1.01), "진입근거": f"수축 박스 상단({top:,.0f}원) +1%까지 되돌림 대기",
                "진입상태": "대기"}
    if not sups:
        return {"진입참고": round(close), "진입근거": "가까운 지지 없음 — 현재가 기준(추격 주의)", "진입상태": "지지 없음"}
    px, src = sups[0]
    if close <= px * 1.02:
        return {"진입참고": round(close), "진입근거": f"{src}({px:,.0f}원) 바로 위 — 지금 구간", "진입상태": "지금 구간"}
    return {"진입참고": round(px * 1.005), "진입근거": f"{src}({px:,.0f}원)까지 눌림 대기", "진입상태": "대기"}


def horizon_levels(h: pd.DataFrame, r: dict) -> dict:
    """기간별 목표·손절 (단기 = 운영 규칙, 중기·장기 = 참고)
    단기(3~20거래일): 목표 = 1차 저항(없으면 +1R), 손절 = 스윙 손절(진입가 − ATR)
    중기(1~3개월):   목표 = 2차 저항(없으면 120일 고가), 손절 = 구조 손절(전문가 규칙 합의선)
    장기(6개월~1년): 목표 = 52주 고가(진입가 +10% 넘을 때, 아니면 신고가 구간 +30% 참고),
                     손절 = 200일선 −3%(진입가 아래일 때, 최대 −20%) / 200일선 아래 종목은 −15%"""
    try:
        e = float(r.get("진입참고") or r["종가"])
    except Exception:  # noqa: BLE001
        return {}
    c = h["종가"].astype(float)
    out = {}

    def put(tag, tgt, stop, why_t, why_s, period):
        if not tgt or not stop or not (stop < e < tgt):
            return
        out[f"{tag}_목표"], out[f"{tag}_손절"] = round(tgt), round(stop)
        out[f"{tag}_손익비"] = round((tgt - e) / (e - stop), 2)
        out[f"{tag}_근거"] = f"{why_t} · 손절 {why_s} · {period}"

    atr = r.get("ATR")
    if not atr:
        try:
            seg = h.tail(23); pc = seg["종가"].shift(1)
            atr = float(pd.concat([seg["고가"] - seg["저가"], (seg["고가"] - pc).abs(), (seg["저가"] - pc).abs()], axis=1).max(axis=1).tail(22).mean())
        except Exception:  # noqa: BLE001
            atr = None
    sw = r.get("스윙손절") or r.get("무효화")
    sw_why = r.get("스윙손절근거") or "진입가−ATR"
    s0, n0 = support_stop(h, e, atr, 0) if atr else (None, "")
    if n0:
        sw_why += f" (가까운 지지: {n0})"
    t1 = r.get("1차저항") or (e + (e - float(sw)) if sw else None)
    put("단기", t1, sw, "1차 저항" if r.get("1차저항") else "+1R", sw_why, "3~20거래일")
    # 중기: 2차 저항·60일 고가·120일 고가 중 단기 목표 +3% 위 가장 가까운 것, 최대 +40%
    hh_ = h["고가"].astype(float)
    cands = [(r.get("2차저항"), r.get("2차근거") or "2차 저항"), (float(hh_.tail(60).max()), "60일 고가"),
             (float(hh_.tail(120).max()), "120일 고가")]
    floor_ = float(t1) * 1.03 if t1 else e * 1.03
    cands = sorted((float(v), n) for v, n in cands if v and float(v) >= floor_)
    t2, why2 = (cands[0] if cands else (max(floor_ * 1.05, e * 1.20), "위 저항 없음(신고가 구간) +20% 참고"))
    if t2 and t2 > e * 1.40:
        t2, why2 = e * 1.40, f"{why2}까지 멀어 +40% 상한"
    # 중기 손절: 돌파한 옛 고점·매물대 같은 가격 구조 지지 아래 (단기 손절보다 깊은 첫 지지), 없으면 구조 손절
    s2, n2 = None, ""
    if atr:
        for dpt in range(0, 4):
            cand, nm = support_stop(h, e, atr, dpt)
            if cand is None and dpt == 0:
                continue
            if cand and (not sw or cand < float(sw) - 0.2 * atr):
                s2, n2 = cand, nm
                break
    put("중기", t2, s2 or r.get("무효화"), why2, n2 or "구조 손절", "1~3개월")
    hi52 = float(h["고가"].astype(float).tail(250).max())
    t3, why3 = (hi52, "52주 고가(전고점)") if hi52 >= e * 1.10 else (e * 1.30, "신고가 구간 +30% 참고")
    if t3 > e * 2.0:
        t3, why3 = e * 2.0, "52주 고가가 멀어 +100% 상한"
    base = float(t2 or t1 or e)
    if t3 < base * 1.03:
        t3, why3 = max(base * 1.15, e * 1.30), "신고가 구간 참고(+30% 또는 중기 목표 +15%)"
    ma200 = float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else None
    big = [(p, n) for p, n in support_levels(h, e, look=250) if "매물대" in n or "옛 고점" in n]
    big = [(p, n) for p, n in big if e * 0.75 <= p < (float(s2) if s2 else e * 0.92)]
    if big:                                                           # 장기: 1년 매물대·옛 고점 중 큰 지지 아래
        p_, n_ = big[0]
        s3, whys = p_ * 0.97, f"1년 {n_} {p_:,.0f}원 −3%"
    elif ma200 and ma200 < e:
        s3, whys = max(ma200 * 0.97, e * 0.80), "200일선 −3%"
    else:
        s3, whys = e * 0.85, "200일선 아래라 −15%"
    put("장기", t3, s3, why3, whys, "6개월~1년")
    return out


def support_levels(h: pd.DataFrame, price: float, look: int = 120) -> list[tuple[float, str]]:
    """현재가 아래 지지 후보 (가까운 순)
    - 돌파한 저항(역할 전환): 최근 look 봉의 스윙 고점(좌우 5봉) 중 지금 가격 아래로 내려온 것 = 뚫고 올라선 옛 저항 → 지지
    - 매물대: 최근 120일 가격대별 거래량 상위 노드 중 현재가 아래
    - 20일 박스 상단(이미 넘었을 때), 20·60·120일선"""
    hh = h.tail(look + 10)
    hi, lo, cl, vol = (hh[x].astype(float) for x in ("고가", "저가", "종가", "거래량"))
    out = []
    v = hi.values
    for i in range(5, len(v) - 5):                                   # 스윙 고점
        if v[i] == v[i - 5:i + 6].max() and v[i] < price * 0.995 and cl.iloc[i + 1:].max() > v[i]:
            out.append((float(v[i]), "돌파한 옛 고점"))
    tp = (hi + lo + cl) / 3
    try:                                                              # 매물대 (거래량 노드)
        bins = np.linspace(float(lo.min()), float(hi.max()), 25)
        idx = np.clip(np.digitize(tp.values, bins) - 1, 0, len(bins) - 2)
        volb = np.bincount(idx, weights=vol.values, minlength=len(bins) - 1)
        centers = (bins[:-1] + bins[1:]) / 2
        for k in np.argsort(volb)[::-1][:6]:
            if centers[k] < price * 0.995:
                out.append((float(centers[k]), "매물대"))
    except Exception:  # noqa: BLE001
        pass
    box = float(hi.iloc[-21:-1].max()) if len(hi) > 21 else None
    if box and box < price * 0.995:
        out.append((box, "20일 박스 상단"))
    c_all = h["종가"].astype(float)
    for n in (20, 60, 120):
        if len(c_all) >= n:
            m = float(c_all.tail(n).mean())
            if m < price * 0.995:
                out.append((m, f"{n}일선"))
    out.sort(key=lambda x: -x[0])
    merged = []                                                       # 1% 안쪽으로 겹치면 하나로 (이름은 합침)
    for p, n in out:
        if merged and abs(merged[-1][0] / p - 1) < 0.01:
            if n not in merged[-1][1]:
                merged[-1] = (merged[-1][0], merged[-1][1] + "·" + n)
        else:
            merged.append((p, n))
    return merged


def support_stop(h: pd.DataFrame, entry: float, atr: float | None, depth: int = 0) -> tuple[float | None, str]:
    """지지 기준 손절: depth 번째(0 = 가장 가까운) 의미 있는 지지 바로 아래(−0.3×ATR).
    진입가에서 0.5×ATR 보다 가까운 지지는 건너뛰고, 단기(depth 0)는 2.5×ATR 보다 멀면 쓰지 않음(None)"""
    if not atr:
        return None, ""
    allsup = [(p, n) for p, n in support_levels(h, entry) if entry - p >= 0.5 * atr]
    # 돌파한 옛 고점·매물대·박스 상단 같은 가격 구조를 먼저, 이동평균선만 있는 자리는 그다음
    struct = [x for x in allsup if any(k in x[1] for k in ("옛 고점", "매물대", "박스"))]
    sups = struct if len(struct) > depth else allsup
    if len(sups) <= depth:
        return None, ""
    p, n = sups[depth]
    stop = p - 0.3 * atr
    if depth == 0 and entry - stop > 2.5 * atr:
        return None, ""
    return stop, f"{n} {p:,.0f}원 아래"


def volume_resistance(h: pd.DataFrame, price: float, look: int = 120, bins: int = 24) -> dict:
    """현재가 위에서 가장 가까운 '두꺼운 매물대' (가격대별 거래량 상위 구간).
    최근 look거래일 종가 기준으로 거래량을 bins칸에 쌓고, 평균의 1.3배 이상인 칸을 매물대로 본다.
    현재가 +1% 위에서 처음 만나는 매물대 칸(이어진 칸은 하나로 묶음)의 하단·상단을 돌려준다.
    차트 대시보드의 매물대 막대(charts.series)와 같은 계산이다."""
    try:
        p = h.tail(look)
        lo, hi = float(p["저가"].min()), float(p["고가"].max())
        if not (hi > lo) or not price:
            return {}
        step = (hi - lo) / bins
        vol = [0.0] * bins
        for cl, vv in zip(p["종가"].astype(float), p["거래량"].astype(float)):
            vol[min(bins - 1, max(0, int((cl - lo) / step)))] += vv
        avg = sum(vol) / bins
        start = None
        for i in range(bins):
            b_lo = lo + step * i
            if b_lo + step <= price * 1.01:
                continue
            if vol[i] >= avg * 1.3:
                if start is None:
                    start = i
            elif start is not None:
                break
        if start is None:
            return {}
        end = start
        while end + 1 < bins and vol[end + 1] >= avg * 1.3:
            end += 1
        z_lo, z_hi = max(lo + step * start, price * 1.01), lo + step * (end + 1)
        share = sum(vol[start:end + 1]) / (sum(vol) or 1)
        return {"매물대저항": round(z_lo), "매물대저항_상단": round(z_hi), "매물대저항_비중": round(share, 3)}
    except Exception:  # noqa: BLE001
        return {}


def target_basis(rule: str | None) -> str:
    """1차 목표 근거 이름: 오닐 규칙이면 '오닐 +20%', 그 밖의 규칙 이름이면 그대로 짧게, 없으면 '단기 저항'"""
    r = str(rule or "")
    if "오닐" in r:
        return "오닐 +20%"
    if not r:
        return "단기 저항"
    return r.split("(")[0].strip()[:16] or "단기 저항"
