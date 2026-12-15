"""쌍바닥 '완성 직전' 탐지·추격 제외·진입 시점 비교 검증 (합성 데이터)"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import early_lab as E, patterns as P, strategy_lab as SL

L = np.linspace
seg = np.r_[L(230, 100, 260), L(100, 122, 20)[1:], L(122, 101, 20)[1:], L(101, 106, 5)[1:], L(106, 121, 12)[1:], [126, 128, 127, 126, 125], L(125, 150, 60)]
n = len(seg); v = np.full(n, 1e6); v[255:265] = 3e6
k2 = 260 + 19 + 19 - 1                       # 두 번째 바닥
brk = int(np.argmax((np.arange(n) > k2) & (seg > 123))); v[brk] = 5e6
ix = pd.bdate_range("2024-01-01", periods=n)
H = pd.DataFrame({"시가": np.r_[seg[0], seg[:-1]], "고가": np.maximum(seg, np.r_[seg[0], seg[:-1]]) * 1.003,
                  "저가": np.minimum(seg, np.r_[seg[0], seg[:-1]]) * .997, "종가": seg, "거래량": v}, index=ix)
days = [t for t in range(200, n) if P.forming_bottom(H.iloc[:t + 1])]
assert days and k2 + 2 <= days[0] <= k2 + 5 and days[-1] < brk, (k2, brk, days)
r = P.forming_bottom(H.iloc[:days[0] + 1]); assert r["무효화"] < r["진입참고"] < r["1차저항"] < r["2차저항"] and r["손익비_진입참고"] >= 1.5
assert P.double_bottom(H.iloc[:brk + 1], within=1), "돌파일 탐지"
# 미래 데이터를 바꿔도 판정이 같아야 한다 (미리보기 방지)
lo, hi, c, vv = (H[k].values.astype(float) for k in ("저가", "고가", "종가", "거래량")); t = days[0]
x = P.forming_at(lo, hi, c, vv, t); lo2, hi2, c2, v2 = (q.copy() for q in (lo, hi, c, vv))
for q in (lo2, hi2, c2, v2): q[t + 1:] = 1
assert P.forming_at(lo2, hi2, c2, v2, t) == x
# 추격 제외: 2연속 상한가 / 정상
up = pd.Series(list(L(100, 103, 20)) + [133.9, 174, 190, 180, 170, 165, 164, 163])
assert P.chase_reason(up) and P.chase_reason(pd.Series(L(100, 105, 30))) is None
# 거래 계산: 1차 목표 절반 + 2차 목표 / 손절
o = np.array([100., 100, 110, 121]); h = np.array([100., 111, 122, 122]); l = np.array([100., 99, 109, 120]); cc = np.array([100., 110, 121, 121]); w = np.ones(4)
assert abs(E.trade(o, h, l, cc, w, 1, 100, 95, 110, 120)[0] - (.15 - E.COST)) < 1e-9
assert abs(E.trade(o, h, np.array([100., 94, 1, 1]), cc, w, 1, 100, 95, 110, 120)[0] - (-.05 - E.COST)) < 1e-9
# 전체 흐름
m = 30; rng = np.random.default_rng(1); cols = [f"{i:05d}0" for i in range(m)]; ds = ix.strftime("%Y%m%d")
W = {k: pd.DataFrame({z: H[k].values * (1 if k == "거래량" else 100 * (1 + i / 100)) for i, z in enumerate(cols)}, index=ds) for k in H}
W["거래대금"] = W["종가"] * W["거래량"]; W["시가총액"] = W["종가"] * 1e7
SL.load = lambda a, b: W; SL._down_days = lambda i: None
sys.argv = ["x", "--start", ds[0], "--end", ds[-1], "--out", "/tmp/early_out"]; E.main()
import json; R = json.load(open("/tmp/early_out/early.json"))["방식"]
assert R["early"]["성적"]["거래수"] == m and R["early"]["성적"]["기대값"] > 0, R["early"]
print("ok early")
