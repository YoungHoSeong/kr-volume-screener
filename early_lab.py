"""바닥 패턴 진입 시점 비교: '완성 직전' vs '돌파 당일' vs '돌파 후 되돌림 대기' vs '돌파 후 추격'

보관된 KRX 원데이터만 읽는다. 종가로 판단 → 다음 거래일 매수. 왕복 비용 0.3%.
같은 청산을 모두에 적용: 손절, 1차 목표에서 절반 익절 후 손절을 본전으로, 나머지는 2차 목표 또는 40거래일째 종가.
기준선: 같은 날 유동성 조건을 채운 종목을 무작위로 골라 같은 손절·목표 비율로 거래 (신호 1건당 3건).
통과 기준(결과를 보기 전에 고정): 거래 100건 이상, 기대값 > 0, 기준선보다 +0.5%p 이상, 현재 방식(되돌림 대기)보다 높고,
  월 단위 부트스트랩으로 기대값이 0보다 클 확률 90% 이상, 구간 5개 중 3개 이상에서 플러스.
윗꼬리 조합 (사용자 기법 + 패턴, 정의는 결과를 보기 전에 고정):
  윗꼬리 날 = 꼬리가 하루 폭의 50% 이상, 장중 +5% 이상, 거래량 50일 평균 2배 이상 (strategy_lab 과 같은 정의)
  윗꼬리+완성 직전 / 윗꼬리+되돌림 = 첫 바닥 이후 판단일(돌파 전날)까지 윗꼬리가 1회 이상 있고 최근 윗꼬리 저가를 3% 넘게 깨지 않음
  윗꼬리 눌림 = 바닥권(52주 저점 +30% 이내, 220일 고점 −30% 이하)에서 나온 윗꼬리 뒤 3~40일, 저가는 지키고 5일 거래량이 윗꼬리 날의 50% 이하,
               고가에서 5% 이상 내려와 있고 5일선 위. 손절 = 윗꼬리 저가 −2%(최대 −8%), 1차 목표 = 윗꼬리 고가(손익비 1.5 이상)
  수급 = 20일 외국인+기관+기타법인 순매수 합 > 0
사용: python early_lab.py [--start 20190603] [--out results/lab]
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import patterns as P
import strategy_lab as SL

COST, HOLD, WAIT, LIQ = SL.COST, 40, 10, 1_000_000_000
ARMS = {"early": "완성 직전", "break": "돌파 당일(넥라인 +3% 이내)", "throw": "돌파 후 되돌림 대기(현재 방식)", "chase": "돌파 후 추격(5일 뒤 매수)", "wick": "바닥 윗꼬리 후 눌림"}
COMBO = [("early", 1, None, "완성 직전 + 윗꼬리"), ("early", 0, None, "완성 직전, 윗꼬리 없음"), ("early", 1, 1, "완성 직전 + 윗꼬리 + 수급"),
         ("wick", None, 1, "바닥 윗꼬리 후 눌림 + 수급"), ("throw", 1, None, "되돌림 대기 + 윗꼬리"), ("throw", 0, None, "되돌림 대기, 윗꼬리 없음"),
         ("throw", 1, 1, "되돌림 대기 + 윗꼬리 + 수급")]
G: dict = {}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def trade(o, h, l, c, v, k0, e, s, t1, t2):
    """k0일에 e로 체결. 같은 날 손절·목표가 모두 닿으면 손절. 반환: (순수익률, R, 보유일, 청산) / 데이터가 끝나면 None"""
    stop, half, got = s, False, 0.0
    for k in range(k0, k0 + HOLD):
        if k >= len(c):
            return None
        if v[k] <= 0 or not np.isfinite(o[k]):
            continue
        first = k == k0
        if l[k] <= stop:
            x = stop if first else min(o[k], stop)
            return _out(e, s, half, got, x, k - k0 + 1, "본전" if half else "손절")
        if not half and h[k] >= t1:
            half, got, stop = True, t1 if first else max(o[k], t1), e
        if half and h[k] >= t2:
            return _out(e, s, half, got, max(t2, o[k]) if not first else t2, k - k0 + 1, "2차 목표")
    return _out(e, s, half, got, c[min(k0 + HOLD, len(c)) - 1], HOLD, "기간만료")


def _out(e, s, half, got, x, n, why):
    r = ((got + x) / 2 if half else x) / e - 1 - COST
    return r, r * e / (e - s), n, why


def buyable(o, h, l, c, v, k):
    """거래정지·상한가 시초가(점상)는 살 수 없다"""
    return k < len(c) and v[k] > 0 and np.isfinite(o[k]) and not (o[k] >= c[k - 1] * 1.29)


def one(col: int):
    o, h, l, c, v, liq = (G[k][:, col] for k in ("o", "h", "l", "c", "v", "liq"))
    rs, ma20 = G["rs"][:, col], G["ma20"][:, col]
    ok = np.isfinite(c) & np.isfinite(h) & np.isfinite(l)
    if ok.sum() < 300:
        return []
    f0 = int(np.argmax(ok))
    s_, out = pd.Series, []
    lo250 = s_(l).rolling(250, min_periods=120).min().to_numpy()
    lo60 = s_(l).rolling(95, min_periods=30).min().to_numpy()
    hi200 = s_(h).rolling(220, min_periods=60).max().to_numpy()
    ma5 = s_(c).rolling(5).mean().to_numpy()
    v20 = s_(v).rolling(20).mean().shift(1).to_numpy()
    loA, hiA, cA, vA = l[f0:], h[f0:], c[f0:], np.nan_to_num(v[f0:])
    piv = [i for i in P._pivots(loA, hiA, w=7)[0]]
    near = liq & (lo60 <= lo250 * 1.16) & (lo60 <= hi200 * 0.71)
    seen: set = set()
    T0, T1 = G["T0"], G["T1"]
    busy = dict.fromkeys(ARMS, -1)

    wk = np.nonzero(G["wick"][:, col])[0]

    def has_wick(a, b):
        """a~b 사이 윗꼬리가 있고, 가장 최근 윗꼬리 저가를 3% 넘게 깨지 않았는지"""
        x = wk[(wk >= a) & (wk <= b)]
        return bool(len(x) and l[x[-1]:b + 1].min() > l[x[-1]] * 0.97)

    def rec(arm, t, k0, e, s, t1, t2, w=None):
        if not (s < e < t1 < t2):
            return
        r = trade(o, h, l, c, v, k0, e, s, t1, t2)
        if r is None:
            return
        busy[arm] = k0 + r[2]
        out.append((arm, t, col, k0, e, s / e - 1, t1 / e - 1, t2 / e - 1, *r, w, bool(G["smart"][t, col])))

    # 1) 완성 직전
    for t in np.nonzero(near & (c > ma5))[0]:
        if t < max(T0, f0 + 140) or t > T1 or t <= busy["early"]:
            continue
        tt = t - f0
        r = P.forming_at(loA, hiA, cA, vA, tt, [i for i in piv if i + 7 <= tt])
        if not r or r["j"] in seen:
            continue
        seen.add(r["j"])
        if buyable(o, h, l, c, v, t + 1):
            rec("early", t, t + 1, o[t + 1], max(r["손절"], o[t + 1] * 0.92), r["목표1"], r["목표2"],
                has_wick(r["i"] + f0, t))
    # 2~4) 돌파 (현재 스크리너의 쌍바닥 조건 + 상대강도 50·20일선 상승 필터)
    cand = near & (v >= 1.5 * v20) & (c > np.roll(c, 1)) & (rs >= 0.5) & (c > ma20) & (ma20 >= np.roll(ma20, 5))
    for t in np.nonzero(cand)[0]:
        if t < max(T0, f0 + 160) or t > T1:
            continue
        a = max(f0, t - 419)
        df = pd.DataFrame({"저가": l[a:t + 1], "고가": h[a:t + 1], "종가": c[a:t + 1], "거래량": np.nan_to_num(v[a:t + 1])},
                          index=G["dt"][a:t + 1])
        r = P.double_bottom(df, within=1)
        if not r:
            continue
        neck, s, t2 = float(r["넥라인"]), float(r["손절"]), float(r["목표"])
        mid = (neck + t2) / 2
        w = has_wick(int(G["dt"].get_loc(pd.Timestamp(r["저점1일"]))), t - 1)
        if c[t] <= neck * 1.03 and t > busy["break"] and buyable(o, h, l, c, v, t + 1):
            e = o[t + 1]
            rec("break", t, t + 1, e, max(s, e * 0.92), max(mid, e * 1.001), t2)
        if c[t] <= neck * 1.10 and t > busy["throw"]:
            lim = neck * 1.02
            for k in range(t + 1, min(t + 1 + WAIT, len(c))):
                if v[k] > 0 and np.isfinite(o[k]) and l[k] <= lim:
                    e = min(o[k], lim)
                    rec("throw", t, k, e, max(s, e * 0.92), max(mid, e * 1.001), t2, w)
                    break
        k = t + 6
        if t > busy["chase"] and k < len(c) and c[k - 1] > neck * 1.03 and buyable(o, h, l, c, v, k):
            e = o[k]
            rec("chase", t, k, e, max(s, e * 0.92), e + (e - max(s, e * 0.92)), e + 2 * (e - max(s, e * 0.92)))
    # 5) 바닥 윗꼬리 후 눌림: 윗꼬리 하나에 한 번, 조건을 처음 채운 날
    v5 = s_(v).rolling(5).mean().to_numpy()
    for q, d in enumerate(wk):
        if not (l[d] <= lo250[d] * 1.30 and c[d] <= hi200[d] * 0.70):
            continue
        end = min(d + 41, T1 + 1, wk[q + 1] if q + 1 < len(wk) else 10 ** 9)      # 새 윗꼬리가 나오면 그쪽으로 넘긴다
        for t in range(d + 3, end):
            if l[t] < l[d] * 0.97:
                break
            if t < T0 or t <= busy["wick"] or not liq[t]:
                continue
            s = max(l[d] * 0.98, c[t] * 0.92)
            if v5[t] <= 0.5 * v[d] and c[t] <= h[d] * 0.95 and c[t] > ma5[t] and s < c[t] and (h[d] - c[t]) / (c[t] - s) >= 1.5:
                if buyable(o, h, l, c, v, t + 1):
                    e = o[t + 1]
                    rec("wick", t, t + 1, e, max(l[d] * 0.98, e * 0.92), h[d], h[d] + (h[d] - e), True)
                break
    return out


def baseline(t: pd.DataFrame, n=3, seed=7) -> pd.DataFrame:
    rng, rows = np.random.default_rng(seed), []
    for x in t.itertuples():
        pool = np.nonzero(G["liq"][x.k0 - 1])[0]
        for j in rng.choice(pool, size=min(n, len(pool)), replace=False):
            o, h, l, c, v = (G[k][:, j] for k in ("o", "h", "l", "c", "v"))
            if not buyable(o, h, l, c, v, x.k0):
                continue
            e = o[x.k0]
            r = trade(o, h, l, c, v, x.k0, e, e * (1 + x.ds), e * (1 + x.d1), e * (1 + x.d2))
            if r:
                rows.append((x.신호일, *r))
    return pd.DataFrame(rows, columns=["신호일", "수익률", "R", "보유일", "청산"])


def boot(t: pd.DataFrame, n=2000, seed=3) -> float:
    g = [x.to_numpy() for _, x in t.groupby(t["신호일"].str[:6])["수익률"]]
    s, m = np.array([x.sum() for x in g]), np.array([len(x) for x in g])
    p = np.random.default_rng(seed).integers(0, len(g), (n, len(g)))
    return round(float((s[p].sum(1) / m[p].sum(1) > 0).mean()), 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20190603")
    ap.add_argument("--end", default=pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    ap.add_argument("--out", default="results/lab")
    a = ap.parse_args()
    W = SL.load(a.start, a.end)
    F = SL.features(W)
    idx = F["c"].index
    G.update(o=W["시가"].to_numpy(float), h=F["h"].to_numpy(float), l=F["l"].to_numpy(float), c=F["c"].to_numpy(float),
             v=W["거래량"].to_numpy(float), rs=F["rs"].to_numpy(float), ma20=F["ma20"].to_numpy(float),
             liq=((W["거래대금"].rolling(20, min_periods=15).mean() >= LIQ) & (W["거래량"] > 0)).to_numpy(bool),
             dt=pd.to_datetime(idx), T0=int(np.searchsorted(idx, a.start)), T1=len(idx) - 2)
    cc, hh, ll, vv = F["c"], F["h"], F["l"], W["거래량"]
    top = np.maximum(W["시가"].fillna(cc), cc)
    smart = sum(W[k].fillna(0) for k in ("수급_외국인", "수급_기관합계", "수급_기타법인") if k in W)
    G["wick"] = (((hh - top) / (hh - ll).replace(0, np.nan) >= 0.5) & (hh / cc.shift(1) - 1 >= 0.05) & (vv >= F["v50"] * 2)).to_numpy(bool)
    G["smart"] = (smart.rolling(20).sum() > 0).to_numpy(bool) if hasattr(smart, "rolling") else np.zeros(G["c"].shape, bool)
    with mp.get_context("fork").Pool(os.cpu_count()) as pool:
        rows = [r for x in pool.imap_unordered(one, range(G["c"].shape[1]), chunksize=20) for r in x]
    T = pd.DataFrame(rows, columns=["방식", "t", "col", "k0", "진입가", "ds", "d1", "d2", "수익률", "R", "보유일", "청산", "윗꼬리", "수급"])
    T = T.sort_values(["t", "col"]).reset_index(drop=True)
    T["신호일"] = idx.to_numpy()[T["t"]]
    down = SL._down_days(idx)
    res = {}
    todo = [(k, nm, T[T["방식"] == k]) for k, nm in ARMS.items()]
    for k, w, q, nm in COMBO:
        x = T[T["방식"] == k]
        if w is not None:
            x = x[x["윗꼬리"] == bool(w)]
        if q is not None:
            x = x[x["수급"] == bool(q)]
        todo.append((f"{k}_w{w}_s{q}", nm, x))
    for arm, nm, t in todo:
        if len(t) < 20:
            res[arm] = {"이름": nm, "성적": {"거래수": len(t)}}
            log(f"[진입시점] {nm}: 거래 {len(t)}건뿐")
            continue
        b = baseline(t)
        m, mb = SL.metrics(t), SL.metrics(b)
        win = {k: {"기대값": x["기대값"], "승률": x["승률"], "거래수": x["거래수"]} for k, x in SL.by_window(t).items()}
        d = {}
        if down is not None:
            dn = down.to_numpy()[t["t"]].astype(bool)
            d = {"하락장": SL.metrics(t[dn]), "하락장 아님": SL.metrics(t[~dn])}
        res[arm] = {"이름": nm, "성적": m, "기준선": mb, "초과": round(m["기대값"] - mb["기대값"], 4), "플러스확률": boot(t), "구간": win, "국면": d,
                    "청산": t["청산"].value_counts(normalize=True).round(3).to_dict(), "손절폭_중앙": round(float(t["ds"].median()), 4),
                    "1차목표_중앙": round(float(t["d1"].median()), 4), "중앙값": round(float(t["수익률"].median()), 4)}
        log(f"[진입시점] {nm}: {json.dumps({k: v for k, v in res[arm].items() if k not in ('이름', '국면', '구간')}, ensure_ascii=False)}")
        log(f"   구간 {json.dumps({k: [x['기대값'], x['거래수']] for k, x in win.items()}, ensure_ascii=False)}")
        log(f"   국면 {json.dumps({k: [x.get('기대값'), x.get('승률'), x['거래수']] for k, x in d.items()}, ensure_ascii=False)}")
    cur = res["throw"].get("성적", {}).get("기대값", 0) or 0
    for arm in [k for k in res if k not in ("throw", "chase") and "_w0" not in k]:
        x = res[arm]
        if "기준선" not in x:
            x["판정"] = "표본 부족"
            continue
        pos = sum(v["기대값"] > 0 for k, v in x["구간"].items() if k != "최근 6개월")
        x["판정"] = "통과" if (x["성적"]["거래수"] >= 100 and x["성적"]["기대값"] > max(0, cur) and x["초과"] >= 0.005
                            and x["플러스확률"] >= 0.9 and pos >= 3) else "미통과"
        log(f"[판정] {x['이름']}: {x['판정']}")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "early.json").write_text(json.dumps({"기간": [a.start, a.end], "방식": res}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
