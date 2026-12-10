"""가상 매매 리플레이 오프라인 테스트"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import paper as P

idx = pd.bdate_range("2026-10-01", periods=60)
cal = [d.strftime("%Y%m%d") for d in idx]
def bars(path, n=60):
    c = np.array(list(path) + [path[-1]] * (n - len(path)), dtype=float)
    return pd.DataFrame({"시가": c, "고가": c * 1.01, "저가": c * 0.99, "종가": c, "거래량": 1e5}, index=idx[:n])

pre = [100] * 30                                   # 30일 지난 뒤 신호 (ATR 계산용 이력)
sig = cal[29]
def order(code, **kw):
    o = {"신호일": sig, "종목코드": code, "종목명": code, "시장": "KOSPI", "전략": "pullback", "전략명": "눌림목", "국면": "횡보장",
         "신호종가": 100.0, "진입": 100.0, "손절": 95.0, "목표": 110.0, "진입상태": "지금 구간", "총점": 70}
    o.update(kw); return o

pb = P.ACCOUNTS["규칙대로"]
# 1) 시가 체결 → 목표 청산, 수량은 위험 2%·비중 7% 중 작은 쪽
orders = pd.DataFrame([order("A")])
led, cur = P.replay(orders, {"A": bars(pre + [100, 104, 111])}, cal, pb)
r = led.iloc[0]
assert r["상태"] == "청산" and r["청산사유"] == "목표", r.to_dict()
assert r["수량"] == 15000, r["수량"]               # 1천만 × 15% = 150만원 → 15,000주 (위험 2% 한도 40,000주보다 작음)
assert abs(r["수익률"] - (111 * 0.997 / 100 - 1)) < 1e-4   # 갭으로 목표 위 시가 → 시가 청산
assert cur["총자산"].iloc[-1] == round(10_000_000 + 15000 * (111 * 0.997 - 100))
# 2) 손절
led, _ = P.replay(pd.DataFrame([order("B")]), {"B": bars(pre + [100, 97, 94])}, cal, pb)
assert led.iloc[0]["청산사유"].startswith("손절") and led.iloc[0]["손익금액"] < 0, led.iloc[0].to_dict()
# 3) 하락장: 규칙대로는 건너뜀, 후보 전부는 체결
led, _ = P.replay(pd.DataFrame([order("C", 국면="하락장")]), {"C": bars(pre + [100, 102])}, cal, pb)
assert led.iloc[0]["상태"] == "건너뜀", led.iloc[0].to_dict()
led, _ = P.replay(pd.DataFrame([order("C", 국면="하락장")]), {"C": bars(pre + [100, 102])}, cal, P.ACCOUNTS["후보 전부"])
assert led.iloc[0]["청산사유"] == "기간만료" and led.iloc[0]["수량"] == 10000, led.iloc[0].to_dict()
# 4) 지정가 대기 미체결
led, _ = P.replay(pd.DataFrame([order("D", 신호종가=110.0, 진입상태="눌림 대기")]), {"D": bars(pre + [110] * 20)}, cal, pb)
assert led.iloc[0]["상태"] == "미체결", led.iloc[0].to_dict()
# 5) 상승장 추적 손절: 목표를 넘어도 팔지 않고, 꺾이면 추적 손절
up = pre + [100, 105, 112, 120, 128, 135, 120, 100]
led, _ = P.replay(pd.DataFrame([order("E", 국면="상승장")]), {"E": bars(up)}, cal, pb)
r = led.iloc[0]
assert r["청산사유"].startswith("추적 손절") and r["수익률"] > 0.1, r.to_dict()
# 6) 집계
led, cur = P.replay(pd.DataFrame([order("A"), order("B", 총점=60)]), {"A": bars(pre + [100, 104, 111]), "B": bars(pre + [100, 97, 94])}, cal, pb)
s = P.summarize(led, cur, {})
assert s["청산"]["매매"] == 2 and s["청산"]["승률"] == 0.5 and "전략별" in s and s["최대낙폭"] <= 0, s
print("ok")
