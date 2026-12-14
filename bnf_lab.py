"""
BNF(코테가와 다카시)식 25일선 괴리 역추세 검증

그의 반복 가능한 기법으로 알려진 것: 거래가 많은 종목이 25일 이동평균보다 20~35% 아래로 떨어졌을 때
(투매로 가격이 과하게 밀렸을 때) 사서, 며칠 안의 되돌림에서 판다. 하락장의 공포 투매에서 더 잘 통했다고 한다.

변형
  괴리   : 25일선 대비 −15% 이하 / −20% 이하 / −20~−35% / −30% 이하
  유동성 : 20일 평균 거래대금 50억 이상 / 200억 이상
  장세   : 전체 / 코스피 하락장 날만
  청산   : A 25일선 복귀(종가 ≥ 25일선) 다음날 시가, 최대 5일
           B +10% 익절 · −10% 손절 · 최대 5일
           C 다음날 종가 매도(하루짜리 반등)
진입은 신호 다음날 시가. 비용 왕복 0.3%. 기준선 = 같은 날 같은 유동성의 아무 종목을 같은 방식으로 샀을 때.
로그에는 집계만 (공개 저장소).
    python bnf_lab.py --start 20190603 --out results/lab
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import strategy_lab as SL

COST = SL.COST


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def sim(mask: pd.DataFrame, W: dict, F: dict, ma25: np.ndarray, start: str, end: str, exit_: str, hold=5) -> pd.DataFrame:
    o, h, l_, cl = (W["시가"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float), F["c"].to_numpy(float))
    idx = mask.index
    sel = (idx >= start) & (idx <= end)
    off = int(np.argmax(sel)) if sel.any() else 0
    rows, cols = np.nonzero(mask.loc[sel].to_numpy())
    T, out, busy = len(idx), [], {}
    for r, j in sorted(zip(rows, cols)):
        i = r + off
        if busy.get(j, -1) >= i or i + 2 >= T:
            continue
        e = o[i + 1, j]
        if not np.isfinite(e) or e <= 0:
            continue
        x, k, why = None, i + 1, ""
        if exit_ == "C":
            x, why = cl[i + 1, j], "다음날 종가"
        elif exit_ == "B":
            tp, sl = e * 1.10, e * 0.90
            while k < min(T - 1, i + 1 + hold):
                if np.isfinite(l_[k, j]) and l_[k, j] <= sl:
                    x, why = (min(o[k, j], sl) if k > i + 1 and np.isfinite(o[k, j]) else sl), "손절 −10%"
                    break
                if np.isfinite(h[k, j]) and h[k, j] >= tp:
                    x, why = (max(o[k, j], tp) if k > i + 1 and np.isfinite(o[k, j]) else tp), "익절 +10%"
                    break
                k += 1
            if x is None:
                x, why = cl[min(k, T - 1), j], "기간"
        else:                                                     # A
            while k < min(T - 2, i + hold) and not (np.isfinite(ma25[k, j]) and cl[k, j] >= ma25[k, j]):
                k += 1
            x = o[k + 1, j] if np.isfinite(o[k + 1, j]) else cl[k, j]
            why = "25일선 복귀" if np.isfinite(ma25[k, j]) and cl[k, j] >= ma25[k, j] else "기간"
            k += 1
        if not np.isfinite(x) or x <= 0:
            continue
        r_ = x / e - 1 - COST
        out.append((idx[i], mask.columns[j], e, np.nan, r_, r_ / 0.10, k - i, why))
        busy[j] = k
    return pd.DataFrame(out, columns=["신호일", "종목코드", "진입가", "손절가", "수익률", "R", "보유일", "청산"])


def baseline(liq: pd.DataFrame, mask: pd.DataFrame, W, F, ma25, start, end, exit_, seed=7, n=None) -> pd.DataFrame:
    """신호가 난 날, 같은 유동성 종목 중 무작위로 같은 수만큼 사서 같은 방식으로 판다"""
    rng = np.random.default_rng(seed)
    per_day = mask.sum(axis=1)
    rnd = pd.DataFrame(False, index=mask.index, columns=mask.columns)
    L = liq.to_numpy()
    for d, cnt in per_day[per_day > 0].items():
        i = mask.index.get_loc(d)
        pool = np.nonzero(L[i])[0]
        if len(pool):
            rnd.iloc[i, rng.choice(pool, size=min(int(cnt), len(pool)), replace=False)] = True
    return sim(rnd, W, F, ma25, start, end, exit_)


_G = None


def _one(task):
    key, m, pool_, ex = task
    W, F, ma25n, start, end = _G
    t = sim(m, W, F, ma25n, start, end, ex)
    if len(t) < 20:
        return key, None
    b = baseline(pool_, m, W, F, ma25n, start, end, ex)
    yr = {y: round(float(g["수익률"].mean()), 4) for y, g in t.groupby(t["신호일"].str[:4])}
    return key, {"성적": SL.metrics(t), "기준선": SL.metrics(b), "구간": SL.by_window(t), "연도별_평균": yr,
                 "청산사유": t["청산"].value_counts().to_dict()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20190603")
    ap.add_argument("--end", default=pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    ap.add_argument("--out", default="results/lab")
    a = ap.parse_args()
    W = SL.load(a.start, a.end)
    F = SL.features(W)
    c = F["c"]
    ma25 = c.rolling(25, min_periods=20).mean()
    dev = c / ma25 - 1
    val20 = W["거래대금"].rolling(20, min_periods=15).mean().shift(1)     # 급락 당일 거래대금이 아니라 평소 크기
    down = SL._down_days(c.index)
    down_m = None if down is None else pd.DataFrame(np.repeat(down.to_numpy()[:, None], c.shape[1], axis=1),
                                                     index=c.index, columns=c.columns)
    tradable = W["시가"].notna() & (W["거래량"] > 0)
    bands = {"−15% 이하": dev <= -0.15, "−20% 이하": dev <= -0.20, "−20~−35%": (dev <= -0.20) & (dev >= -0.35),
             "−30% 이하": dev <= -0.30}
    liqs = {"50억+": val20 >= 5e9, "200억+": val20 >= 2e10}
    ma25n = ma25.to_numpy(float)
    tasks = []
    for ln, lq in liqs.items():
        lq = (lq & tradable).fillna(False)
        for bn, bm in bands.items():
            for mk in ("전체", "하락장만"):
                if mk == "하락장만" and down_m is None:
                    continue
                m = (bm & lq).fillna(False)
                pool_ = lq
                if mk == "하락장만":
                    m, pool_ = m & down_m, lq & down_m
                for ex in ("A", "B", "C"):
                    tasks.append((f"{bn}·{ln}·{mk}·청산{ex}", m, pool_, ex))
    global _G
    _G = (W, F, ma25n, a.start, a.end)
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    import os
    n = max(1, os.cpu_count() or 1)
    log(f"[BNF] 변형 {len(tasks)}개 · 동시 {n}")
    with ProcessPoolExecutor(n, mp_context=mp.get_context("fork")) as ex_:
        outs = list(ex_.map(_one, tasks))
    res = {}
    for key, v in outs:
        if v is None:
            continue
        res[key] = v
        mt, mb, yr = v["성적"], v["기준선"], v["연도별_평균"]
        log(f"[BNF {key}] 거래 {mt['거래수']} · 승률 {mt['승률']} · 평균 {mt['기대값']:+.2%} "
            f"(기준선 {mb.get('기대값', 0):+.2%}) · 플러스 연도 {sum(r > 0 for r in yr.values())}/{len(yr)} · PF {mt.get('PF')}")
    # 판정: 기준선보다 0.3%p 이상 낫고, 연도 3분의 2 이상 플러스, 코로나 빼도 플러스
    best = []
    for k, v in res.items():
        mt, mb, yr = v["성적"], v["기준선"], v["연도별_평균"]
        x = {y: r for y, r in yr.items() if y != "2020"}
        ok = (mt["기대값"] - mb.get("기대값", 0) >= 0.003 and sum(r > 0 for r in yr.values()) >= len(yr) * 2 / 3
              and (np.mean(list(x.values())) if x else -1) > 0)
        v["통과"] = bool(ok)
        if ok:
            best.append((mt["기대값"], k))
    best.sort(reverse=True)
    log(f"[BNF 판정] 통과 {len(best)}/{len(res)}" + ("" if not best else " · 최고 " + ", ".join(f"{k} {e:+.2%}" for e, k in best[:3])))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "bnf.json").write_text(json.dumps({"기간": [a.start, a.end], "결과": res,
                                              "통과": [k for _, k in best]}, ensure_ascii=False, indent=1, default=str),
                                  encoding="utf-8")


if __name__ == "__main__":
    main()
