"""백테스트 목 테스트: python -I tests/test_backtest_mock.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

import backtest as B
import screener as S

END = "20261208"
DAYS = pd.bdate_range(end="2026-12-08", periods=520)
rng = np.random.default_rng(1)
N = 60
TICKERS = [f"{i:05d}0" for i in range(1, N + 1)]

# 종목별 원주가 경로 (일부는 2026-06 에 1:5 액면분할)
PX = {}
for i, t in enumerate(TICKERS):
    drift = rng.normal(0.0004, 0.0008)
    r = rng.normal(drift, 0.02, len(DAYS))
    c = 10000 * np.exp(np.cumsum(r))
    v = rng.lognormal(13.5, 0.4, len(DAYS))
    # 일부 종목에 거래량 급증 + 이후 상승 패턴 주입
    for k in rng.choice(range(250, 480), 3, replace=False):
        if i % 3 == 0:
            v[k] *= 4; c[k + 1:] *= 1.06
    raw = c.copy()
    split = i % 10 == 0
    if split:
        raw[DAYS >= "2026-06-01"] /= 5
        v = v.copy(); v[DAYS >= "2026-06-01"] *= 5
    PX[t] = (c, raw, v, split)


def chg(t, k):
    c = PX[t][0]
    return 0.0 if k == 0 else (c[k] / c[k - 1] - 1) * 100   # KRX 등락률은 수정 기준가 대비


class MockBT:
    def snapshot(self, d, m):
        k = DAYS.get_loc(pd.Timestamp(d))
        rows = []
        for j, t in enumerate(TICKERS):
            if (m == "KOSPI") != (j % 2 == 0):
                continue
            _, raw, v, _ = PX[t]
            rows.append({"티커": t, "시가": raw[k] * 0.998, "고가": raw[k] * 1.01, "저가": raw[k] * 0.99,
                         "종가": raw[k], "거래량": v[k], "거래대금": raw[k] * v[k] * 3,
                         "등락률": chg(t, k), "시가총액": raw[k] * 1e7})
        return pd.DataFrame(rows).set_index("티커")

    def net_purchase(self, a, b, m, inv):
        k = DAYS.get_loc(pd.Timestamp(a))
        idx = [t for j, t in enumerate(TICKERS) if (m == "KOSPI") == (j % 2 == 0)]
        return pd.DataFrame({"순매수거래대금": [((hash((t, k, inv)) % 7) - 3) * 1e8 for t in idx]}, index=idx)

    def history(self, a, b, t):
        return pd.DataFrame({"시가": 1, "고가": 1, "저가": 1, "종가": 1, "거래량": 1}, index=DAYS)

    def name(self, t): return f"종목{t}"

    def index_ohlcv(self, a, b, code):
        c = 2500 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, len(DAYS))))
        return pd.DataFrame({"시가": c, "고가": c, "저가": c, "종가": c}, index=DAYS)


out = Path("/tmp/bt_out")
cfg = S.Config()
cfg.min_trading_value = 10_000_000_000
sm = B.run(END, 120, out, MockBT(), cfg)
print(json.dumps({k: {"신호수": v["신호수"], "20일": v["20일"]} for k, v in sm["전략"].items()}, ensure_ascii=False, indent=1))
print("기준선", sm["기준선"])

# 액면분할 보정 확인: 수정주가 수익률이 원래 경로와 같아야 함
panel = pd.concat([MockBT().snapshot(d.strftime("%Y%m%d"), m).assign(시장=m, 날짜=d.strftime("%Y%m%d")).reset_index()
                   .rename(columns={"티커": "종목코드"}) for d in DAYS[-200:] for m in ("KOSPI",)], ignore_index=True)
h = B.adjusted_histories(panel)
t = TICKERS[0]  # split 종목
c = PX[t][0][-200:]
adj_ret = h[t]["종가"].iloc[-1] / h[t]["종가"].iloc[0]
assert abs(adj_ret - c[-1] / c[0]) < 1e-6, (adj_ret, c[-1] / c[0])
assert abs(h[t]["종가"].iloc[-1] - PX[t][1][-1]) < 1e-6
sig = pd.read_csv(out / "signals.csv", dtype={"종목코드": str})
assert {"수익률_5일", "진입가", "손절규칙_수익률"} <= set(sig.columns)
assert (sig["진입일"].astype(str) > sig["날짜"].astype(str)).all(), "진입은 신호 다음날"
print("OK", len(sig))
