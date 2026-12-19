"""
역매공파 · 밥그릇 3번 자리 검증 (주식단테식 바닥 → 매집 → 횡보 → 돌파)

공개된 정의에는 숫자가 없어서, 전문가들이 쓰는 범위로 변형을 만들어 모두 시험한다.
  역  박스가 시작될 때 120일선이 20일 전보다 낮고(하락 중) 종가가 그 아래 (역배열에서 출발)
  매  박스 안에 거래량이 직전 20일 평균의 K배(3·5) 넘게 터진 날이 있다
  공  최근 W일(20·40·60) 고가·저가 폭이 R(15%·25%) 이내, 박스 마지막 20일에 저점을 더 낮추지 않음
  파  오늘 종가가 박스 고점을 넘고, 거래량이 20일 평균 2배 이상, 종가가 장기선(120일·224일) 위
  공통 평소 거래대금 30억 이상 보통주
진입 다음날 시가. 손절 ① 돌파한 날 저가 ② 박스 저점. 청산 A = 지금 운영 규칙(+1R 절반·본전·10일선, 최대 20일),
L = 장기(60일선 종가 이탈 또는 120일). 비용 왕복 0.3%.
기준선 = 같은 날 같은 유동성 아무 종목을 같은 손절폭·청산으로 샀을 때.
상위 변형은 6종목 · 2% 위험 계좌로도 굴린다. 로그에는 집계만.
    python dante_lab.py --start 20190603 --out results/lab
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import strategy_lab as SL

COST = SL.COST
_G = None


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def signals(F, W, w, rng, k, ma_n):
    c, h, l_, v = F["c"], F["h"], F["l"], W["거래량"].astype(float)
    v20 = v.rolling(20, min_periods=15).mean().shift(1)
    ma120 = c.rolling(120, min_periods=100).mean()
    mal = c.rolling(ma_n, min_periods=int(ma_n * 0.8)).mean()
    bh = h.rolling(w, min_periods=w).max().shift(1)
    bl = l_.rolling(w, min_periods=w).min().shift(1)
    last20_lo = l_.rolling(20, min_periods=20).min().shift(1)
    yeok = ((ma120 < ma120.shift(20)) & (c < ma120)).shift(w + 1)          # 박스 시작 시점에 역배열
    spike = ((v / v20) >= k).astype(float).rolling(w, min_periods=1).max().shift(1) > 0
    box = (bh / bl - 1 <= rng) & (last20_lo >= bl * 0.999)
    brk = (c > bh) & (v >= 2 * v20) & (c > mal)
    val20 = W["거래대금"].rolling(20, min_periods=15).mean().shift(1)
    liq = (val20 >= 3e9) & W["시가"].notna() & (v > 0)
    sig = (yeok.fillna(False).astype(bool) & spike.fillna(False) & box.fillna(False) & brk.fillna(False) & liq.fillna(False))
    return sig, bl, liq.fillna(False)


def sim(sig, stop_px, F, W, ma10, ma60, start, end, ex):
    o, h, l_, c = (W["시가"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float), F["c"].to_numpy(float))
    st, m10, m60 = stop_px.to_numpy(float), ma10.to_numpy(float), ma60.to_numpy(float)
    idx = sig.index
    T = len(idx)
    sel = (idx >= start) & (idx <= end)
    rows, cols = np.nonzero(sig.to_numpy() & sel[:, None])
    out, busy = [], {}
    for i, j in sorted(zip(rows, cols)):
        if busy.get(j, -1) >= i or i + 2 >= T:
            continue
        e, s = o[i + 1, j], st[i, j]
        if not (np.isfinite(e) and np.isfinite(s)) or e <= s or e <= 0:
            continue
        R = e - s
        rem, real, stop, half, k = 1.0, 0.0, s, False, i + 1
        lim = 20 if ex == "A" else 120
        while k < T:
            first = k == i + 1
            if np.isfinite(l_[k, j]) and l_[k, j] <= stop:
                px = stop if first or not np.isfinite(o[k, j]) else min(o[k, j], stop)
                real += rem * (px / e - 1); rem = 0; why = "손절" if not half else "본전"
                break
            if ex == "A" and not half and h[k, j] >= e + R:
                real += 0.5 * (R / e); rem = 0.5; half = True; stop = max(stop, e)
            n = k - i
            if ex == "A":
                if n == 5 and not half and c[k, j] <= e:
                    real += rem * (c[k, j] / e - 1); rem = 0; why = "5일 무반응"; break
                if half and np.isfinite(m10[k, j]) and c[k, j] < m10[k, j]:
                    real += rem * (c[k, j] / e - 1); rem = 0; why = "10일선"; break
            elif np.isfinite(m60[k, j]) and c[k, j] < m60[k, j] and n >= 3:
                real += rem * (c[k, j] / e - 1); rem = 0; why = "60일선"; break
            if n >= lim:
                real += rem * (c[k, j] / e - 1); rem = 0; why = "기간"; break
            k += 1
        if rem:
            real += rem * (c[min(k, T - 1), j] / e - 1); why = "미청산"
        r = real - COST
        out.append((idx[i], sig.columns[j], e, s, r, r / (R / e), k - i, why))
        busy[j] = k
    return pd.DataFrame(out, columns=["신호일", "종목코드", "진입가", "손절가", "수익률", "R", "보유일", "청산"])


def baseline(sig, liq, stop_px, F, W, ma10, ma60, start, end, ex, seed=5):
    """신호 난 날 같은 유동성 아무 종목 — 손절폭은 신호 종목과 같은 비율(진입가 대비)로"""
    rng = np.random.default_rng(seed)
    c = F["c"]
    rnd = pd.DataFrame(False, index=sig.index, columns=sig.columns)
    sp = pd.DataFrame(np.nan, index=sig.index, columns=sig.columns)
    S, L, C, SP = sig.to_numpy(), liq.to_numpy(), c.to_numpy(float), stop_px.to_numpy(float)
    for i in np.nonzero(S.any(axis=1))[0]:
        js = np.nonzero(S[i])[0]
        pool = np.nonzero(L[i])[0]
        if not len(pool):
            continue
        pick = rng.choice(pool, size=min(len(js), len(pool)), replace=False)
        for a, b in zip(pick, js):
            rnd.iat[i, a] = True
            sp.iat[i, a] = C[i, a] * (SP[i, b] / C[i, b]) if C[i, b] > 0 else np.nan
    return sim(rnd, sp, F, W, ma10, ma60, start, end, ex)


def _one(task):
    key, (w, rng, k, man), stop_kind, ex = task
    F, W, start, end, ma10, ma60 = _G
    sig, bl, liq = signals(F, W, w, rng, k, man)
    stop_px = F["l"] * 0.995 if stop_kind == "돌파봉저가" else bl * 0.995
    t = sim(sig, stop_px, F, W, ma10, ma60, start, end, ex)
    if len(t) < 30:
        return key, None, None
    b = baseline(sig, liq, stop_px, F, W, ma10, ma60, start, end, ex)
    yr = {y: round(float(g["수익률"].mean()), 4) for y, g in t.groupby(t["신호일"].str[:4])}
    return key, {"성적": SL.metrics(t), "기준선": SL.metrics(b), "연도별_평균": yr, "구간": SL.by_window(t),
                 "청산": t["청산"].value_counts().to_dict()}, t


def portfolio(t: pd.DataFrame, F, W, slots=6, risk=0.02, cap=10_000_000):
    """신호 목록(진입가·손절·수익률·보유일)으로 6종목·2% 위험 계좌: 같은 날 여러 개면 먼저 난 순, 자리 없으면 건너뜀"""
    idx = list(F["c"].index)
    pos = {i: d for i, d in enumerate(idx)}
    t = t.sort_values("신호일").reset_index(drop=True)
    eq, open_, curve, taken = float(cap), [], [], 0
    by_day = t.groupby("신호일")
    di = {d: i for i, d in enumerate(idx)}
    for d in idx:
        i = di[d]
        still = []
        for p in open_:
            if p["끝"] <= i:
                eq += p["손익"]
            else:
                still.append(p)
        open_ = still
        if d in by_day.groups:
            for _, r in by_day.get_group(d).iterrows():
                if len(open_) >= slots:
                    break
                rp = (r["진입가"] - r["손절가"]) / r["진입가"]
                size = min(eq * risk / rp if rp > 0 else 0, eq / slots * 2, eq)
                open_.append({"끝": i + 1 + int(r["보유일"]), "손익": size * r["수익률"]})
                taken += 1
        curve.append((d, eq + sum(0 for _ in open_)))
    s = pd.Series([v for _, v in curve], index=[k for k, _ in curve])
    s = s[s.index >= t["신호일"].min()] if len(t) else s
    yr = s.groupby(s.index.str[:4]).agg(lambda x: x.iloc[-1] / x.iloc[0] - 1) if len(s) else pd.Series(dtype=float)
    return {"누적": round(float(s.iloc[-1] / cap - 1), 4) if len(s) else 0,
            "최대낙폭": round(float((s / s.cummax() - 1).min()), 4) if len(s) else 0, "매매": taken,
            "연도별": {k: round(float(v), 4) for k, v in yr.items()}}


def retest(F, sig, bh, mode, n=10, zone=0.03):
    """돌파 뒤 지지 확인 신호.
    mode "지지": 돌파 후 n일 안에 저가가 박스 상단 +zone 안으로 되돌림이 오고, 그날 종가가 박스 상단 위(지지 확인).
                 그 사이 종가가 박스 안으로 다시 들어가면 실패로 버림. 신호일 = 지지 확인한 날 → 다음날 시가 매수,
                 손절 = 지지 확인한 날 저가 −0.5% 와 박스 상단 −3% 중 낮은 값.
    mode "3일":  돌파 후 3일 종가가 모두 박스 상단 위 → 3일째 신호, 손절 = 박스 상단 −3%."""
    c, l_ = F["c"].to_numpy(float), F["l"].to_numpy(float)
    S, B = sig.to_numpy(), bh.to_numpy(float)
    T, N = S.shape
    out = np.zeros_like(S, dtype=bool)
    stp = np.full(S.shape, np.nan)
    for i, j in zip(*np.nonzero(S)):
        top = B[i, j]
        if not np.isfinite(top):
            continue
        if mode == "3일":
            if i + 3 < T and np.all(c[i + 1:i + 4, j] >= top):
                out[i + 3, j] = True
                stp[i + 3, j] = top * 0.97
            continue
        for k in range(i + 1, min(T, i + 1 + n)):
            if c[k, j] < top:                                   # 박스 안으로 다시 들어감 = 가짜 돌파
                break
            if l_[k, j] <= top * (1 + zone):                    # 박스 상단까지 되돌림 + 종가는 위 = 지지
                out[k, j] = True
                stp[k, j] = min(l_[k, j] * 0.995, top * 0.97)
                break
    return (pd.DataFrame(out, index=sig.index, columns=sig.columns),
            pd.DataFrame(stp, index=sig.index, columns=sig.columns))


def _one_rt(task):
    key, (w, rng, k, man), mode, ex, up_only = task
    F, W, start, end, ma10, ma60 = _G
    sig, bl, liq = signals(F, W, w, rng, k, man)
    bh = F["h"].rolling(w, min_periods=w).max().shift(1)
    s2, sp = retest(F, sig, bh, mode)
    if up_only:                                                 # 지수가 하락장이 아닌 날만
        dn = SL._down_days(F["c"].index)
        if dn is not None:
            s2 = s2 & ~dn.reindex(s2.index).fillna(False).to_numpy()[:, None]
    n_brk = int(sig.loc[start:end].to_numpy().sum())
    t = sim(s2, sp, F, W, ma10, ma60, start, end, ex)
    if len(t) < 30:
        return key, None, None, n_brk
    b = baseline(s2, liq, sp, F, W, ma10, ma60, start, end, ex)
    yr = {y: round(float(g["수익률"].mean()), 4) for y, g in t.groupby(t["신호일"].str[:4])}
    return key, {"성적": SL.metrics(t), "기준선": SL.metrics(b), "연도별_평균": yr, "구간": SL.by_window(t),
                 "청산": t["청산"].value_counts().to_dict(), "돌파수": n_brk}, t, n_brk


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20190603")
    ap.add_argument("--end", default=pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    ap.add_argument("--out", default="results/lab")
    ap.add_argument("--retest", action="store_true", help="돌파 후 지지 확인 진입만 검증")
    a = ap.parse_args()
    W = SL.load("20180101", a.end)                  # 224일선·역배열 판단용 앞쪽 1년 반
    F = SL.features(W)
    ma10 = F["c"].rolling(10, min_periods=8).mean()
    ma60 = F["c"].rolling(60, min_periods=50).mean()
    global _G
    _G = (F, W, a.start, a.end, ma10, ma60)
    if a.retest:
        return run_retest(a, F, W)
    tasks = []
    for w in (20, 40, 60):
        for rng in (0.15, 0.25):
            for k in (3, 5):
                for man in (120, 224):
                    for sk in ("돌파봉저가", "박스저점"):
                        for ex in ("A", "L"):
                            tasks.append((f"박스{w}일·폭{int(rng*100)}%·거래량{k}배·{man}일선·손절{sk}·청산{ex}", (w, rng, k, man), sk, ex))
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    n = max(1, os.cpu_count() or 1)
    log(f"[단테] 변형 {len(tasks)}개 · 동시 {n}")
    res, trades = {}, {}
    with ProcessPoolExecutor(n, mp_context=mp.get_context("fork")) as ex_:
        for key, v, t in ex_.map(_one, tasks):
            if v is None:
                continue
            res[key], trades[key] = v, t
            mt, mb, yr = v["성적"], v["기준선"], v["연도별_평균"]
            log(f"[단테 {key}] 거래 {mt['거래수']} · 승률 {mt['승률']} · 평균 {mt['기대값']:+.2%} (기준선 {mb.get('기대값', 0):+.2%}) "
                f"· 플러스 연도 {sum(r > 0 for r in yr.values())}/{len(yr)} · PF {mt.get('PF')}")
    ok = []
    for k_, v in res.items():
        mt, mb, yr = v["성적"], v["기준선"], v["연도별_평균"]
        x = [r for y, r in yr.items() if y != "2020"]
        p = (mt["기대값"] - mb.get("기대값", 0) >= 0.003 and sum(r > 0 for r in yr.values()) >= len(yr) * 2 / 3
             and (np.mean(x) if x else -1) > 0 and mt["거래수"] >= 60)
        v["통과"] = bool(p)
        if p:
            ok.append((mt["기대값"], k_))
    ok.sort(reverse=True)
    log(f"[단테 판정] 통과 {len(ok)}/{len(res)}" + ("" if not ok else " · 최고 " + ", ".join(f"{k} {e:+.2%}" for e, k in ok[:3])))
    # 상위 변형(통과 상위 6, 없으면 기대값 상위 4) 계좌 시뮬레이션
    top = [k for _, k in ok[:6]] or [k for k, _ in sorted(res.items(), key=lambda kv: -kv[1]["성적"]["기대값"])[:4]]
    pf = {}
    for k_ in top:
        pf[k_] = portfolio(trades[k_], F, W)
        v = pf[k_]
        log(f"[단테 계좌 {k_}] 누적 {v['누적']:+.1%} · MDD {v['최대낙폭']:+.1%} · 매매 {v['매매']} · "
            + " ".join(f"{y[2:]}:{r:+.0%}" for y, r in v["연도별"].items()))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "dante.json").write_text(json.dumps({"기간": [a.start, a.end], "결과": res, "계좌": pf, "통과": [k for _, k in ok]},
                                               ensure_ascii=False, indent=1, default=str), encoding="utf-8")



def run_retest(a, F, W):
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    tasks = []
    for w in (20, 40, 60):
        for rng in (0.15, 0.25):
            for man in (120, 224):
                for mode in ("지지", "3일"):
                    for ex in ("A", "L"):
                        for up in (False, True):
                            tasks.append((f"박스{w}일·폭{int(rng*100)}%·{man}일선·{mode}확인·청산{ex}" + ("·하락장제외" if up else ""),
                                          (w, rng, 3, man), mode, ex, up))
    n = max(1, os.cpu_count() or 1)
    log(f"[단테 지지] 변형 {len(tasks)}개 · 동시 {n}")
    res, trades = {}, {}
    with ProcessPoolExecutor(n, mp_context=mp.get_context("fork")) as ex_:
        for key, v, t, nb in ex_.map(_one_rt, tasks):
            if v is None:
                log(f"[단테 지지 {key}] 돌파 {nb} · 지지 확인 30건 미만")
                continue
            res[key], trades[key] = v, t
            mt, mb, yr = v["성적"], v["기준선"], v["연도별_평균"]
            log(f"[단테 지지 {key}] 돌파 {nb} → 매수 {mt['거래수']} · 승률 {mt['승률']} · 평균 {mt['기대값']:+.2%} "
                f"(기준선 {mb.get('기대값', 0):+.2%}) · 플러스 연도 {sum(r > 0 for r in yr.values())}/{len(yr)} · PF {mt.get('PF')}")
    ok = []
    for k_, v in res.items():
        mt, mb, yr = v["성적"], v["기준선"], v["연도별_평균"]
        x = [r for y, r in yr.items() if y != "2020"]
        p = (mt["기대값"] - mb.get("기대값", 0) >= 0.003 and sum(r > 0 for r in yr.values()) >= len(yr) * 2 / 3
             and (np.mean(x) if x else -1) > 0 and mt["거래수"] >= 60)
        v["통과"] = bool(p)
        if p:
            ok.append((mt["기대값"], k_))
    ok.sort(reverse=True)
    log(f"[단테 지지 판정] 통과 {len(ok)}/{len(res)}" + ("" if not ok else " · 최고 " + ", ".join(f"{k} {e:+.2%}" for e, k in ok[:3])))
    top = [k for _, k in ok[:6]] or [k for k, _ in sorted(res.items(), key=lambda kv: -kv[1]["성적"]["기대값"])[:4]]
    pf = {}
    for k_ in top:
        pf[k_] = v = portfolio(trades[k_], F, W)
        log(f"[단테 지지 계좌 {k_}] 누적 {v['누적']:+.1%} · MDD {v['최대낙폭']:+.1%} · 매매 {v['매매']} · "
            + " ".join(f"{y[2:]}:{r:+.0%}" for y, r in v["연도별"].items()))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "dante_retest.json").write_text(json.dumps({"결과": res, "계좌": pf, "통과": [k for _, k in ok]},
                                                      ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
