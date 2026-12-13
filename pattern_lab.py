"""과거 사례 기반 확률 + 연도별 패턴 유행 분석 (pattern lab)

보관된 원데이터만 읽는다(KRX 접속 없음). 결과는 집계만 로그에 남기고 상세는 results/pattern_lab/ 에 암호화 저장.

1) 과거 사례 기반 '목표 먼저 도달' 확률
   매일 장 마감 기준으로 종목마다 특성(장세·추세·거래량·투자 주체별 수급·공매도·공시·매물대·변동성)을 만들고,
   다음날 시가에 샀을 때 손절(최대 8%, 10일 저가·2ATR) 전에 +2R에 닿았는지(=1) / 손절이 먼저였는지(=0)를 정답으로 둔다.
   몬테카를로(경로 무작위 생성) 대신, 비슷했던 과거 사례들이 실제로 어떻게 끝났는지를 학습한다.
   워크포워드: 반년씩 앞으로 가며 그 이전 데이터만으로 학습(정답 기간 20거래일만큼 간격을 둠) → 다음 반년에 시험.
   평가: AUC(높게 예측한 쪽이 실제로 더 자주 맞는가, 0.5 = 동전 던지기), 보정(40%라 하면 실제 40%인가),
         상위 10% 종목의 실제 적중률·기대값(2R 목표라 본전 적중률은 33.3%).

2) 상승 패턴 유행(연도별)
   정답 = 다음 20거래일 안에 고가가 다음날 시가 대비 +20% 이상.
   연도마다 각 특성 상위 20% 구간의 '향상도'(그 구간에서 오를 확률 ÷ 그해 평균 확률)를 계산해 순위가 어떻게 바뀌는지 본다.
   또 '최근 1년만 학습' vs '쌓인 전체 학습' 모델의 다음 반년 AUC를 비교해, 유행을 따라가는 게 나은지 판단한다.

사용: python pattern_lab.py [--start 20190603] [--out results/pattern_lab] [--sample 0.35]
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

import krx_cache as C
import strategy_lab as L

warnings.filterwarnings("ignore")
HOLD = 20


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ── 특성 ──────────────────────────────────────────────────────────────────────
def _events(W: dict, like: pd.DataFrame, tone: int, win=20) -> pd.DataFrame:
    """최근 win 거래일 안의 호재(tone=+1) / 악재(-1) 공시 건수"""
    ev = W.get("공시")
    m = pd.DataFrame(0.0, index=like.index, columns=like.columns)
    if ev is None or ev.empty:
        return m
    e = ev[(ev["성격"].astype(int) == tone) & (ev["정정"].astype(int) == 0)]
    cols = {c: k for k, c in enumerate(like.columns)}
    arr = m.to_numpy()
    for d, t in zip(e["접수일"], e["종목코드"]):
        j = cols.get(t)
        if j is None:
            continue
        p = like.index.searchsorted(d)
        if p < len(like.index):
            arr[p, j] += 1
    m = pd.DataFrame(arr, index=like.index, columns=like.columns)
    return m.rolling(win, min_periods=1).sum()


def _index_regime(idx: pd.Index) -> dict:
    out = {}
    try:
        ix = C.load_index()
    except Exception:  # noqa: BLE001
        return out
    if ix.empty:
        return out
    for code, nm in (("1001", "코스피"), ("2001", "코스닥")):
        s = ix[ix["지수코드"].astype(str) == code].set_index("날짜")["종가"].astype(float).sort_index()
        s = s[~s.index.duplicated()].reindex(idx).ffill()
        out[f"{nm}_60일선대비"] = s / s.rolling(60, min_periods=40).mean() - 1
        out[f"{nm}_200일선대비"] = s / s.rolling(200, min_periods=150).mean() - 1
        out[f"{nm}_20일수익"] = s / s.shift(20) - 1
    return out


def build_features(W: dict, F: dict) -> tuple[dict, dict]:
    c, v = F["c"], F["v"]
    mc = W["시가총액"].ffill()
    X = {
        "수익5일": c / c.shift(5) - 1, "수익20일": c / c.shift(20) - 1, "수익60일": c / c.shift(60) - 1,
        "상대강도": F["rs"],
        "52주고가대비": c / F["hi250"] - 1, "52주저가대비": c / F["lo250"] - 1,
        "정배열": ((c > F["ma20"]) & (F["ma20"] > F["ma50"]) & (F["ma50"] > F["ma200"])).astype(float),
        "20일선대비": c / F["ma20"] - 1, "50일선대비": c / F["ma50"] - 1, "200일선대비": c / F["ma200"] - 1,
        "20일선기울기": F["ma20"] / F["ma20"].shift(5) - 1,
        "거래량배수": v / F["v50"], "거래량수축": F["v10"] / F["v50"],
        "변동폭수축": F["contract"], "ATR비율": F["atr"] / c,
        "60일고점까지": F["hi60"] / c - 1, "60일폭": (F["hi60"] - F["lo60"]) / c,
        "시총(로그)": np.log(mc.clip(lower=1)), "거래대금20일(로그)": np.log(F["val"].rolling(20, min_periods=10).mean().clip(lower=1)),
    }
    for k in [x for x in W if x.startswith("수급_")]:
        nm = k[3:]
        X[f"{nm}5일/시총"] = W[k].rolling(5).sum() / mc
        X[f"{nm}20일/시총"] = W[k].rolling(20).sum() / mc
    if "공매도잔고금액" in W:
        r = W["공매도잔고금액"].ffill(limit=5) / mc
        X["공매도잔고비율"] = r
        X["공매도잔고10일변화"] = r - r.shift(10)
    X["호재공시20일"] = _events(W, c, 1)
    X["악재공시20일"] = _events(W, c, -1)
    G = _index_regime(c.index)          # 날짜마다 하나 (모든 종목 공통)
    return X, G


# ── 정답 ──────────────────────────────────────────────────────────────────────
def rows_and_labels(F: dict, W: dict, start: str, end: str, sample: float, seed=5):
    c = F["c"]
    idx = c.index
    T, N = c.shape
    o, hi, lo = W["시가"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float)
    atr, lo10 = F["atr"].to_numpy(float), F["lo10"].to_numpy(float)
    ok = F["liquid"].to_numpy(bool) & np.isfinite(c.to_numpy(float))
    di = np.where((idx >= start) & (idx <= end))[0]
    di = di[di + HOLD + 1 < T]
    rng = np.random.default_rng(seed)
    I, J = [], []
    for i in di:
        js = np.where(ok[i])[0]
        if len(js) == 0:
            continue
        js = js[rng.random(len(js)) < sample]
        I.append(np.full(len(js), i))
        J.append(js)
    I, J = np.concatenate(I), np.concatenate(J)
    e = o[I + 1, J]
    good = np.isfinite(e) & (e > 0)
    I, J, e = I[good], J[good], e[good]
    s_atr = np.where(np.isfinite(atr[I, J]), e - 2 * atr[I, J], e * 0.92)
    stop = np.maximum(e * 0.92, np.minimum(lo10[I, J], s_atr))
    stop = np.where(stop >= e, e * 0.92, stop)
    R = e - stop
    tgt = e + 2 * R
    first_t = np.full(len(I), 10 ** 6)
    first_s = np.full(len(I), 10 ** 6)
    mx = np.full(len(I), -np.inf)
    for k in range(1, HOLD + 1):
        hk, lk = hi[I + k, J], lo[I + k, J]
        hk = np.where(np.isfinite(hk), hk, -np.inf)
        lk = np.where(np.isfinite(lk), lk, np.inf)
        first_s = np.where((first_s == 10 ** 6) & (lk <= stop), k, first_s)
        first_t = np.where((first_t == 10 ** 6) & (hk >= tgt), k, first_t)
        mx = np.maximum(mx, hk)
    decided = (first_t < 10 ** 6) | (first_s < 10 ** 6)
    y_tgt = np.where(decided, (first_t < first_s).astype(float), np.nan)    # 같은 날 둘 다면 손절(보수적)
    y_up = (mx / e - 1 >= 0.20).astype(float)
    return I, J, y_tgt, y_up, R / e


def matrix(X: dict, G: dict, I, J, idx) -> pd.DataFrame:
    cols = {}
    for k, df in X.items():
        a = df.to_numpy(float)
        cols[k] = a[I, J]
    for k, s in G.items():
        cols[k] = s.to_numpy(float)[I]
    M = pd.DataFrame(cols)
    M = M.replace([np.inf, -np.inf], np.nan)
    M.insert(0, "_date", idx.to_numpy()[I])
    return M


# ── 학습·평가 ─────────────────────────────────────────────────────────────────
def _model():
    from sklearn.ensemble import HistGradientBoostingClassifier
    return HistGradientBoostingClassifier(max_iter=250, learning_rate=0.05, max_leaf_nodes=31,
                                          min_samples_leaf=300, l2_regularization=1.0, random_state=0)


def fit_predict(Xtr, ytr, Xte):
    """앞 80%로 학습, 뒤 20%로 등위(isotonic) 보정 → 시험 구간 확률"""
    from sklearn.isotonic import IsotonicRegression
    n = len(Xtr)
    cut = int(n * 0.8)
    m = _model().fit(Xtr[:cut], ytr[:cut])
    iso = IsotonicRegression(out_of_bounds="clip").fit(m.predict_proba(Xtr[cut:])[:, 1], ytr[cut:])
    return iso.predict(m.predict_proba(Xte)[:, 1]), m


def evaluate(p, y, rr_breakeven=1 / 3) -> dict:
    from sklearn.metrics import roc_auc_score
    ok = np.isfinite(y) & np.isfinite(p)
    p, y = p[ok], y[ok]
    if len(y) < 200 or y.min() == y.max():
        return {"건수": int(len(y))}
    base = float(y.mean())
    q = np.quantile(p, 0.9)
    top = y[p >= q]
    bins = [0, 0.2, 0.3, 0.4, 0.5, 0.6, 1.01]
    cal = []
    for a, b in zip(bins[:-1], bins[1:]):
        m = (p >= a) & (p < b)
        if m.sum() >= 50:
            cal.append({"예측": f"{a:.0%}~{min(b, 1):.0%}", "건수": int(m.sum()), "예측평균": round(float(p[m].mean()), 3),
                        "실제": round(float(y[m].mean()), 3)})
    return {
        "건수": int(len(y)), "평균": round(base, 3), "AUC": round(float(roc_auc_score(y, p)), 3),
        "브라이어": round(float(((p - y) ** 2).mean()), 4), "기준브라이어": round(float(((base - y) ** 2).mean()), 4),
        "상위10%_실제": round(float(top.mean()), 3), "상위10%_건수": int(len(top)),
        "상위10%_기대값R": round(float(top.mean() * 2 - (1 - top.mean())), 3),      # +2R / −1R (비용 제외)
        "본전적중률": round(rr_breakeven, 3), "보정": cal,
    }


def walk_forward(M: pd.DataFrame, y: np.ndarray, feats: list, first_test="20210101", step_m=6, recent_years=None):
    dates = pd.to_datetime(M["_date"])
    end = dates.max()
    cur = pd.Timestamp(first_test)
    P = np.full(len(M), np.nan)
    blocks = []
    imp = None
    while cur <= end:
        te_end = cur + pd.DateOffset(months=step_m)
        tr_end = cur - pd.Timedelta(days=35)                       # 정답 기간(20거래일)만큼 띄움
        tr = (dates < tr_end) & np.isfinite(y)
        if recent_years:
            tr &= dates >= tr_end - pd.DateOffset(years=recent_years)
        te = (dates >= cur) & (dates < te_end)
        if tr.sum() > 5000 and te.sum() > 500:
            p, m = fit_predict(M.loc[tr, feats].to_numpy(float), y[tr], M.loc[te, feats].to_numpy(float))
            P[te.to_numpy()] = p
            ev = evaluate(p, y[te.to_numpy()])
            ev["시험"] = f"{cur:%Y.%m}~{(te_end - pd.Timedelta(days=1)):%Y.%m}"
            blocks.append(ev)
            imp = m
        cur = te_end
    return P, blocks, imp


def year_lifts(M: pd.DataFrame, y: np.ndarray, feats: list) -> dict:
    """연도별: 특성 상위 20% 구간의 향상도(오를 확률 ÷ 그해 평균). 높을수록 그해 '상승 전에 잘 보이던' 신호"""
    yrs = pd.to_datetime(M["_date"]).dt.year.to_numpy()
    out = {}
    for yr in sorted(set(yrs)):
        m = yrs == yr
        base = np.nanmean(y[m])
        if not np.isfinite(base) or base <= 0 or m.sum() < 2000:
            continue
        row = {}
        for f in feats:
            x = M.loc[m, f].to_numpy(float)
            ok = np.isfinite(x)
            if ok.sum() < 1000 or np.nanstd(x) == 0:
                continue
            hi_ = x >= np.nanquantile(x[ok], 0.8)
            row[f] = round(float(np.nanmean(y[m][hi_]) / base), 2)
        out[str(yr)] = {"기준확률": round(float(base), 3), "향상도": dict(sorted(row.items(), key=lambda kv: -kv[1]))}
    return out


def drift_summary(lifts: dict) -> dict:
    yrs = list(lifts)
    corr = {}
    for a, b in zip(yrs[:-1], yrs[1:]):
        fa, fb = lifts[a]["향상도"], lifts[b]["향상도"]
        ks = [k for k in fa if k in fb]
        if len(ks) > 5:
            corr[f"{a}→{b}"] = round(float(pd.Series([fa[k] for k in ks]).corr(pd.Series([fb[k] for k in ks]), method="spearman")), 2)
    top = {y: list(lifts[y]["향상도"])[:5] for y in yrs}
    return {"연도간_순위상관": corr, "연도별_상위5": top,
            "설명": "순위상관이 1에 가까우면 해마다 같은 신호가 통함, 0에 가까우면 유행이 바뀜"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20190603")
    ap.add_argument("--end", default=pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    ap.add_argument("--out", default="results/pattern_lab")
    ap.add_argument("--sample", type=float, default=0.35)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    W = L.load(a.start, a.end)
    F = L.features(W)
    X, G = build_features(W, F)
    I, J, y_tgt, y_up, risk = rows_and_labels(F, W, a.start, a.end, a.sample)
    M = matrix(X, G, I, J, F["c"].index)
    M["손절폭"] = risk
    feats = [k for k in M.columns if not k.startswith("_")]
    log(f"[사례] {len(M):,}건 · 특성 {len(feats)}개 · 목표먼저 판정 {np.isfinite(y_tgt).sum():,}건 (적중 {np.nanmean(y_tgt):.3f}) · "
        f"20일 +20% 상승 비율 {np.nanmean(y_up):.3f}")

    # 1) 목표 먼저 도달 확률
    P, blocks, model = walk_forward(M, y_tgt, feats)
    dates = pd.to_datetime(M["_date"])
    test = np.isfinite(P)
    pooled = evaluate(P[test], y_tgt[test])
    log(f"[목표먼저 확률] 표본밖 {json.dumps({k: v for k, v in pooled.items() if k != '보정'}, ensure_ascii=False)}")
    log(f"[목표먼저 보정] {json.dumps(pooled.get('보정'), ensure_ascii=False)}")
    for b in blocks:
        log(f"  {b.get('시험')}: AUC {b.get('AUC')} · 상위10% 실제 {b.get('상위10%_실제')} (평균 {b.get('평균')})")
    imp = {}
    if model is not None:
        try:
            from sklearn.inspection import permutation_importance
            last = test & (dates >= dates[test].max() - pd.DateOffset(months=6)) & np.isfinite(y_tgt)
            Xs, ys = M.loc[last, feats].to_numpy(float), y_tgt[last]
            if len(ys) > 3000:
                sel = np.random.default_rng(1).choice(len(ys), 3000, replace=False)
                Xs, ys = Xs[sel], ys[sel]
            r = permutation_importance(model, Xs, ys, n_repeats=3, random_state=0, scoring="roc_auc")
            imp = dict(sorted({f: round(float(v), 4) for f, v in zip(feats, r.importances_mean)}.items(), key=lambda kv: -kv[1])[:12])
            log(f"[중요 특성] {json.dumps(imp, ensure_ascii=False)}")
        except Exception as e:  # noqa: BLE001
            log(f"  중요도 계산 실패 {type(e).__name__}")

    # 2) 상승 패턴 유행
    lifts = year_lifts(M, y_up, feats)
    drift = drift_summary(lifts)
    log(f"[연도별 상위 신호] {json.dumps(drift['연도별_상위5'], ensure_ascii=False)}")
    log(f"[연도간 순위상관] {json.dumps(drift['연도간_순위상관'], ensure_ascii=False)}")
    Pa, ba, _ = walk_forward(M, y_up, feats)
    Pr, br, _ = walk_forward(M, y_up, feats, recent_years=1)
    t2 = np.isfinite(Pa) & np.isfinite(Pr)
    cmp_ = {"전체학습": evaluate(Pa[t2], y_up[t2], rr_breakeven=0), "최근1년학습": evaluate(Pr[t2], y_up[t2], rr_breakeven=0)}
    for k in cmp_:
        cmp_[k].pop("보정", None)
        cmp_[k].pop("상위10%_기대값R", None)
        cmp_[k].pop("본전적중률", None)
    log(f"[유행 따라가기] 전체학습 AUC {cmp_['전체학습'].get('AUC')} 상위10% {cmp_['전체학습'].get('상위10%_실제')} · "
        f"최근1년학습 AUC {cmp_['최근1년학습'].get('AUC')} 상위10% {cmp_['최근1년학습'].get('상위10%_실제')} · "
        f"평균 {cmp_['전체학습'].get('평균')}")
    per_block = [{"시험": x.get("시험"), "전체학습AUC": x.get("AUC"), "최근1년AUC": y_.get("AUC")} for x, y_ in zip(ba, br)]

    import provenance as PV
    summary = {
        "_meta": PV.meta("pattern_lab", a.end, start=a.start, sample=a.sample),
        "설명": {
            "목표먼저": "다음날 시가 매수 → 손절 전에 +2R 도달 = 1. 2R 목표라 본전 적중률은 33.3%(비용 제외)",
            "AUC": "높게 예측한 종목이 실제로 더 자주 맞는 정도. 0.5 = 동전 던지기, 0.6 이상이면 쓸모 있는 구별력",
            "향상도": "그 신호 상위 20% 구간에서 20일 안에 +20% 오를 확률 ÷ 그해 평균 확률",
        },
        "목표먼저": {"표본밖": pooled, "구간별": blocks, "중요특성": imp},
        "상승패턴": {"연도별": lifts, "변화": drift, "유행따라가기": cmp_, "구간별": per_block},
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log("[패턴 분석 완료]")


if __name__ == "__main__":
    main()
