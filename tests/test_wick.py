"""윗꼬리 눌림: 스크리너 판정(wick_pullback 신호첫날)과 7년 검증(early_lab)의 신호·성적이 같은지 + 복기 분류"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import early_lab as E, patterns as P, strategy_lab as SL, tracker as T

rng = np.random.default_rng(5); n, m = 700, 60
ix = pd.bdate_range("2023-01-02", periods=n); ds = ix.strftime("%Y%m%d"); cols = [f"{i:05d}0" for i in range(m)]
X = {k: np.zeros((n, m)) for k in ("시가", "고가", "저가", "종가", "거래량")}
for j in range(m):
    c = 10000 * np.exp(np.cumsum(rng.normal(-0.0012, 0.018, n))); o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, .003, n))
    hi = np.maximum(o, c) * (1 + abs(rng.normal(0, .004, n))); lo = np.minimum(o, c) * (1 - abs(rng.normal(0, .004, n))); v = rng.uniform(.8, 1.2, n) * 2e6
    for d in rng.choice(np.arange(300, n - 5), 8, replace=False):
        hi[d] = max(o[d], c[d], c[d - 1]) * 1.13; v[d] *= 5
    for k, x in zip(X, (o, hi, lo, c, v)): X[k][:, j] = x
W = {k: pd.DataFrame(x, index=ds, columns=cols) for k, x in X.items()}
W["거래대금"] = W["종가"] * W["거래량"]; W["시가총액"] = W["종가"] * 1e7; W["수급_외국인"] = W["종가"] * 0 + 1
SL.load = lambda a, b: W; SL._down_days = lambda i: None
got = {}
E.boot = lambda t: 0.5; _b = E.baseline
def base(t): got.setdefault(t["방식"].iloc[0], t.copy()); return _b(t)
E.baseline = base
sys.argv = ["x", "--start", ds[0], "--end", ds[-1], "--out", "/tmp/early_out3"]; E.main()
lab = got["wick"]; assert len(lab) >= 30, len(lab)
H = {z: pd.DataFrame({k: W[k][z].values for k in X}, index=ix) for z in cols}
ok = 0
for x in lab.itertuples():
    z = cols[x.col]; w = P.wick_pullback(H[z].iloc[:x.t + 1]); assert w, (z, x.신호일)
    if not w["신호첫날"]:      # 검증은 앞 매매를 보유 중이면 끝날 때까지 미뤘다 사므로, 그 경우만 첫날이 아니어도 된다
        assert any(y.col == x.col and y.t < x.t and y.k0 + y.보유일 >= x.t - w["윗꼬리경과일"] for y in lab.itertuples()), (z, x.신호일, w)
    # 실전 추적 채점이 검증과 같은 수익률을 내는지
    r = T.score_one({"신호일": x.신호일, "진입참고": w["진입참고"], "손절": w["무효화"], "목표": H[z]["고가"].loc[pd.Timestamp(w["윗꼬리일"])], "패턴손절": H[z]["저가"].loc[pd.Timestamp(w["윗꼬리일"])] * .98,
                     "진입방식": "다음날시가", "청산방식": "윗꼬리", "신호종가": w["진입참고"]}, H[z], None)
    assert r["상태"] == "종료" and abs(r["수익률"] - E.COST - x.수익률) < 2e-4, (r, x); ok += 1
    assert T.review_one(dict(r), H[z])["복기"]
# 반대 방향: 스크리너가 첫 신호라고 한 날은 검증에도 있거나(보유 중 중복·체결 불가·기간 끝 제외) 그 종목을 보유 중이던 날
keys = {(x.col, x.t) for x in lab.itertuples()}; extra = 0; total = 0
for j in range(0, 12):
    hold = [(x.t, x.k0 + x.보유일) for x in lab.itertuples() if x.col == j]
    for t in range(300, n - 45):
        w = P.wick_pullback(H[cols[j]].iloc[:t + 1])
        if w and w["신호첫날"]:
            total += 1
            if (j, t) not in keys and not any(a < t <= b for a, b in hold): extra += 1
assert total and extra <= max(1, total * .1), (extra, total)
# 복기 분류
i2 = pd.bdate_range("2026-11-02", periods=30)
def rv(path, ret, why="손절", sig=100, ixr=0.0, out=4):
    c = np.array(path + [path[-1]] * (30 - len(path)), float); h = pd.DataFrame({"시가": c, "고가": c, "저가": c, "종가": c, "거래량": 1.}, index=i2)
    return T.review_one({"체결일": "20261102", "청산일": i2[out].strftime("%Y%m%d"), "체결가": 100, "수익률": ret, "신호종가": sig, "지수수익률": ixr, "청산사유": why}, h)["복기"]
assert rv([100, 110], .1) == "수익"
assert rv([100, 95, 92], -.08, sig=95).startswith("갭 추격")
assert rv([100, 95, 92], -.08, ixr=-.05).startswith("시장 하락")
assert rv([100, 107, 100, 95, 92], -.08).startswith("수익 반납")
assert rv([100, 98, 95, 93, 92, 100, 106], -.08).startswith("손절 뒤 반등")
assert rv([100, 98, 95, 93, 92], -.08).startswith("진입 직후")
assert rv([100, 103, 95, 93, 92], -.08).startswith("힘 부족")
print("ok wick", ok, total, extra)
