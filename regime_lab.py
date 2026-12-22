"""
국면별 기법 전환 검증 — 테스타의 "변화력": 시장이 바뀌면 쓰는 기법도 바꾼다

한 계좌(1천만 원, 최대 6종목)에서 그날 국면에 맞는 기법의 신호만 새로 산다. 이미 산 종목은 각 기법의 청산대로 끝까지.
  국면(코스피): 상승장 = 종가 > 60일선 · 20일선 > 60일선 / 하락장 = 종가 < 60일선 · 20일선 < 60일선 / 그 밖 = 횡보
  기법
    운영  = 18-F 운영 규칙 매매 목록 (backtest.py BT_DUMP_TRADES=18-F 로 저장된 results/lab/trades_18-F.csv.gz)
            18-F 자체가 하락장 신규 매수를 막으므로 상승장·횡보장 매매만 있다
    급락  = BNF 25일선 −30% · 손절 −15% · 25일선 복귀 (bnf_lab 계좌 최고 조건)
    지지  = 역매공파 지지 확인 (박스 20일·폭 15%·224일선·지지 확인·장기 보유, dante_lab 최고 조건)
  비중: 운영·지지 = 2% 위험(손절폭 기준), 종목당 최대 20% / 급락 = 1/6
  평가: 날마다 종가로 평가, 청산일에 실현. 절반 익절 시점은 매매 목록의 최종 수익률로 근사.
비교안
  A 운영만 · B 운영 + 하락장 급락 · C 운영 + 하락장 급락 + 상승장 지지 · D 상승장 지지 · 하락장 급락 · 횡보 운영
  E 하락장 급락만 · F 상승장 지지만
로그에는 집계만.
    python regime_lab.py --start 20190603 --out results/lab
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import bnf_lab as BL
import dante_lab as DL
import strategy_lab as SL

COST = SL.COST


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def regimes(idx) -> pd.Series:
    ix = SL.C.load_index()
    k = ix[ix["지수코드"].astype(str) == "1001"].set_index("날짜")["종가"].astype(float).sort_index()
    k = k[~k.index.duplicated()]
    m20, m60 = k.rolling(20).mean(), k.rolling(60).mean()
    r = pd.Series(np.where((k > m60) & (m20 > m60), "상승장", np.where((k < m60) & (m20 < m60), "하락장", "횡보장")), index=k.index)
    return r.reindex(idx).ffill().fillna("횡보장")


def trades_bnf(W, F, start, end) -> pd.DataFrame:
    """BNF 계좌 최고 조건의 신호 목록(빈 자리 제약 없이) — 다음날 시가 매수, 손절 −15%, 25일선 복귀 다음날 시가, 최대 5일"""
    c = F["c"]
    ma25 = c.rolling(25, min_periods=20).mean()
    dev = c / ma25 - 1
    val20 = W["거래대금"].rolling(20, min_periods=15).mean().shift(1)
    liq = ((val20 >= 5e9) & W["시가"].notna() & (W["거래량"] > 0)).fillna(False)
    sig = ((dev <= -0.30) & liq).fillna(False)
    o, h, l_, cl, m25 = (W["시가"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float),
                         c.to_numpy(float), ma25.to_numpy(float))
    idx, T, out, busy = c.index, len(c.index), [], {}
    rows, cols = np.nonzero(sig.to_numpy() & ((idx >= start) & (idx <= end))[:, None])
    for i, j in sorted(zip(rows, cols)):
        if busy.get(j, -1) >= i or i + 2 >= T:
            continue
        e = o[i + 1, j]
        if not np.isfinite(e) or e <= 0:
            continue
        sl, k, x = e * 0.85, i + 1, None
        while k < T:
            if np.isfinite(l_[k, j]) and l_[k, j] <= sl:
                x = sl if k == i + 1 or not np.isfinite(o[k, j]) else min(o[k, j], sl); break
            if (np.isfinite(m25[k, j]) and cl[k, j] >= m25[k, j]) or k - i >= 5:
                k += 1
                x = o[k, j] if k < T and np.isfinite(o[k, j]) else cl[k - 1, j]; break
            k += 1
        if x is None:
            continue
        out.append({"신호일": idx[i], "매수일": idx[i + 1], "매도일": idx[min(k, T - 1)], "종목코드": sig.columns[j],
                    "매수가": e, "수익률": x / e - 1 - COST, "위험": 0.15, "깊이": float(dev.iat[i, j])})
        busy[j] = k
    return pd.DataFrame(out)


def trades_dante(W, F, start, end) -> pd.DataFrame:
    ma10 = F["c"].rolling(10, min_periods=8).mean()
    ma60 = F["c"].rolling(60, min_periods=50).mean()
    sig, bl, liq = DL.signals(F, W, 20, 0.15, 3, 224)
    bh = F["h"].rolling(20, min_periods=20).max().shift(1)
    s2, sp = DL.retest(F, sig, bh, "지지")
    t = DL.sim(s2, sp, F, W, ma10, ma60, start, end, "L")
    if t.empty:
        return t
    idx = list(F["c"].index)
    pos = {d: i for i, d in enumerate(idx)}
    t["매수일"] = [idx[min(pos[d] + 1, len(idx) - 1)] for d in t["신호일"]]
    t["매도일"] = [idx[min(pos[d] + int(n), len(idx) - 1)] for d, n in zip(t["신호일"], t["보유일"])]
    t["매수가"] = t["진입가"]
    t["위험"] = (t["진입가"] - t["손절가"]) / t["진입가"]
    return t[["신호일", "매수일", "매도일", "종목코드", "매수가", "수익률", "위험"]]


def trades_ops(path: Path) -> pd.DataFrame | None:
    if not path.exists():
        return None
    t = pd.read_csv(path, dtype={"종목코드": str, "매수일": str, "매도일": str, "신호일": str})
    t = t[t["매수일"].notna() & t["수익률"].notna()].copy()
    t["위험"] = (t["수익률"] / t["R"]).where((t["R"].abs() > 0.05) & (t["수익률"] / t["R"] > 0)).fillna(0.05).clip(0.01, 0.30)
    t["매도일"] = t["매도일"].fillna(t["매수일"].max())
    return t[["신호일", "매수일", "매도일", "종목코드", "매수가", "수익률", "위험"]]


def account(trs: dict[str, pd.DataFrame], plan: dict[str, str], rg: pd.Series, F, start, end,
            slots=6, cap=10_000_000) -> dict:
    """plan: 국면 → 기법 이름(들, '+'로). 그날(매수일 전날 = 신호일) 국면에 해당하는 기법의 매매만 받는다."""
    c = F["c"]
    days = [d for d in c.index if start <= d <= end]
    allowed = []
    for name, t in trs.items():
        if t is None or t.empty:
            continue
        t = t.copy()
        t["기법"] = name
        t["국면"] = rg.reindex(t["신호일"]).to_numpy()
        ok = [name in plan.get(g, "").split("+") for g in t["국면"]]
        allowed.append(t[ok])
    if not allowed:
        return {"누적": 0, "최대낙폭": 0, "매매": 0, "연도별": {}, "기법별": {}}
    A = pd.concat(allowed, ignore_index=True)
    A = A[(A["매수일"] >= start) & (A["매수일"] <= end)]
    pr = A["기법"].map({"급락": 0, "지지": 1, "운영": 2})
    A = A.assign(_p=pr, _d=A.get("깊이", pd.Series(0, index=A.index)).fillna(0)).sort_values(["매수일", "_p", "_d"])
    by_day = {d: g for d, g in A.groupby("매수일")}
    C = c.to_numpy(float)
    col = {t: j for j, t in enumerate(c.columns)}
    di = {d: i for i, d in enumerate(c.index)}
    cash, open_, eqs, done = float(cap), [], [], []
    for d in days:
        i = di[d]
        keep = []
        for p in open_:
            if p["매도일"] <= d:
                cash += p["원금"] * (1 + p["수익률"])
                done.append((p["기법"], p["수익률"], p["원금"] * p["수익률"]))
            else:
                keep.append(p)
        open_ = keep
        mtm = sum(p["원금"] * (C[i, p["j"]] / p["매수가"] if np.isfinite(C[i, p["j"]]) and p["매수가"] > 0 else 1) for p in open_)
        eq = cash + mtm
        for _, r in by_day.get(d, pd.DataFrame()).iterrows():
            if len(open_) >= slots or r["종목코드"] not in col or any(p["종목코드"] == r["종목코드"] for p in open_):
                continue
            size = eq / slots if r["기법"] == "급락" else min(eq * 0.02 / max(r["위험"], 0.01), eq * 0.20)
            size = min(size, cash)
            if size <= eq * 0.01:
                continue
            cash -= size
            open_.append({**r.to_dict(), "원금": size, "j": col[r["종목코드"]]})
        mtm = sum(p["원금"] * (C[i, p["j"]] / p["매수가"] if np.isfinite(C[i, p["j"]]) and p["매수가"] > 0 else 1) for p in open_)
        eqs.append((d, cash + mtm))
    s = pd.Series([v for _, v in eqs], index=[k for k, _ in eqs])
    yr = s.groupby(s.index.str[:4]).agg(lambda x: x.iloc[-1] / x.iloc[0] - 1)
    D = pd.DataFrame(done, columns=["기법", "수익률", "손익"])
    return {"누적": round(float(s.iloc[-1] / cap - 1), 4), "최대낙폭": round(float((s / s.cummax() - 1).min()), 4),
            "매매": int(len(D)), "승률": round(float((D["수익률"] > 0).mean()), 3) if len(D) else None,
            "연도별": {k: round(float(v), 4) for k, v in yr.items()},
            "기법별": {k: {"매매": int(len(g)), "손익": int(g["손익"].sum()), "평균": round(float(g["수익률"].mean()), 4)}
                    for k, g in D.groupby("기법")}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20190603")
    ap.add_argument("--end", default=pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    ap.add_argument("--out", default="results/lab")
    a = ap.parse_args()
    W = SL.load("20180101", a.end)
    F = SL.features(W)
    rg = regimes(F["c"].index)
    cnt = rg[(rg.index >= a.start)].value_counts().to_dict()
    log(f"[국면] {cnt}")
    ops = trades_ops(Path(a.out) / "trades_18-F.csv.gz")
    if ops is None:
        log("[국면 전환] 운영 규칙 매매 목록 없음 — backtest 를 dump_trades=18-F 로 먼저 돌려야 합니다")
    trs = {"운영": ops, "급락": trades_bnf(W, F, a.start, a.end), "지지": trades_dante(W, F, a.start, a.end)}
    for k, t in trs.items():
        if t is not None:
            g = rg.reindex(t["신호일"]).value_counts().to_dict() if len(t) else {}
            log(f"[국면 전환] {k} 매매 후보 {0 if t is None else len(t)} · 신호일 국면 {g}")
    plans = {
        "A 운영만": {"상승장": "운영", "횡보장": "운영", "하락장": "운영"},
        "B 운영 + 하락장 급락": {"상승장": "운영", "횡보장": "운영", "하락장": "급락"},
        "C 운영 + 하락장 급락 + 상승장 지지": {"상승장": "운영+지지", "횡보장": "운영", "하락장": "급락"},
        "D 상승장 지지 · 하락장 급락 · 횡보 운영": {"상승장": "지지", "횡보장": "운영", "하락장": "급락"},
        "E 하락장 급락만": {"하락장": "급락"},
        "F 상승장 지지만": {"상승장": "지지"},
    }
    res = {}
    for name, plan in plans.items():
        if ops is None and "운영" in "".join(plan.values()):
            continue
        r = res[name] = account(trs, plan, rg, F, a.start, a.end)
        log(f"[국면 전환 {name}] 누적 {r['누적']:+.1%} · MDD {r['최대낙폭']:+.1%} · 매매 {r['매매']} · 승률 {r['승률']} · "
            + " ".join(f"{y[2:]}:{v:+.0%}" for y, v in r["연도별"].items()) + " · "
            + " ".join(f"{k} {v['매매']}건 {v['손익'] / 1e4:+,.0f}만" for k, v in r["기법별"].items()))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "regime_switch.json").write_text(json.dumps({"국면일수": cnt, "결과": res}, ensure_ascii=False, indent=1, default=str),
                                            encoding="utf-8")


if __name__ == "__main__":
    main()
