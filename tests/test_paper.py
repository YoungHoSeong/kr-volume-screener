"""가상 매매 리플레이 오프라인 테스트 (운영 규칙 = 집중 6종목 + 단기 스윙 A)"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import paper as P

idx = pd.bdate_range("2026-10-01", periods=70)
cal = [d.strftime("%Y%m%d") for d in idx]
def bars(path, n=70, rng=0.01):
    c = np.array(list(path) + [path[-1]] * (n - len(path)), dtype=float)
    return pd.DataFrame({"시가": c, "고가": c * (1 + rng), "저가": c * (1 - rng), "종가": c, "거래량": 1e5}, index=idx[:n])

pre = [100] * 30                                   # 30일 이력 → ATR22 = 2 (고가−저가 2%)
sig = cal[29]
def order(code, **kw):
    o = {"신호일": sig, "종목코드": code, "종목명": code, "시장": "KOSPI", "전략": "pullback", "전략명": "눌림목", "국면": "횡보장",
         "신호종가": 100.0, "진입": 100.0, "손절": 93.0, "목표": 110.0, "진입상태": "지금 구간", "총점": 70}
    o.update(kw); return o
pb = P.ACCOUNTS["규칙대로"]

# 1) 손절을 진입가 − ATR(=98)로 좁히고, 수량 = min(위험 2% → 200,000/2 = 100,000주, 비중 15% → 15,000주)
led, cur = P.replay(pd.DataFrame([order("A")]), {"A": bars(pre + [100, 101, 103, 103.5, 100, 97])}, cal, pb)
r = led.iloc[0]
assert r["수량"] == 15000, r.to_dict()
# +1R(102) 도달 → 절반 익절, 손절 본전(100) → 이후 100 이하로 내려와 본전 손절
assert r["상태"] == "청산" and str(r["절반익절일"]) != "nan" and r["청산사유"].startswith("본전 손절"), r.to_dict()
assert r["손익금액"] > 0, r.to_dict()
# 2) 바로 손절: 진입가 − ATR 아래로
led, _ = P.replay(pd.DataFrame([order("B")]), {"B": bars(pre + [100, 97.5, 96])}, cal, pb)
r = led.iloc[0]
assert r["청산사유"].startswith("손절") and -0.04 < r["수익률"] < 0, r.to_dict()
# 3) 5일 무반응 → 시간 손절
led, _ = P.replay(pd.DataFrame([order("C")]), {"C": bars(pre + [100] * 10, rng=0.004)}, cal, pb)
assert led.iloc[0]["청산사유"].startswith("시간 손절"), led.iloc[0].to_dict()
# 4) 하락장: 규칙대로는 건너뜀, 섹터·테마 기준은 업종·테마 상승일 때만 비중 10%로 체결
led, _ = P.replay(pd.DataFrame([order("D", 국면="하락장", 업종추세="상승")]), {"D": bars(pre + [100, 102])}, cal, pb)
assert led.iloc[0]["상태"] == "건너뜀", led.iloc[0].to_dict()
st = P.ACCOUNTS["섹터·테마 기준"]
led, _ = P.replay(pd.DataFrame([order("D", 국면="하락장", 업종추세="상승")]), {"D": bars(pre + [100, 102])}, cal, st)
assert led.iloc[0]["수량"] == 10000, led.iloc[0].to_dict()
led, _ = P.replay(pd.DataFrame([order("D", 국면="상승장", 업종추세="하락", 상승테마=None)]), {"D": bars(pre + [100, 102])}, cal, st)
assert led.iloc[0]["상태"] == "건너뜀" and "업종" in led.iloc[0]["사유"], led.iloc[0].to_dict()
led, _ = P.replay(pd.DataFrame([order("D", 국면="횡보장", 업종추세="횡보", 상승테마="보안주(정보)")]), {"D": bars(pre + [100, 102])}, cal, st)
assert led.iloc[0]["수량"] == 15000, led.iloc[0].to_dict()
# 5) 크게 오르면 절반 익절 후 10일선 이탈까지 보유
up = pre + [100, 103, 106, 110, 114, 118, 121, 123, 124, 124, 120, 115, 110]
led, _ = P.replay(pd.DataFrame([order("E")]), {"E": bars(up)}, cal, pb)
r = led.iloc[0]
assert r["청산사유"].startswith("10일선 이탈") and r["수익률"] > 0.05, r.to_dict()
# 6) 지정가 대기 미체결
led, _ = P.replay(pd.DataFrame([order("F", 신호종가=110.0, 진입상태="눌림 대기")]), {"F": bars(pre + [110] * 20)}, cal, pb)
assert led.iloc[0]["상태"] == "미체결", led.iloc[0].to_dict()
# 7) 집계
led, cur = P.replay(pd.DataFrame([order("A"), order("B", 총점=60)]),
                    {"A": bars(pre + [100, 101, 103, 103.5, 100, 97]), "B": bars(pre + [100, 97.5, 96])}, cal, pb)
s = P.summarize(led, cur, {})
assert s["청산"]["매매"] == 2 and "전략별" in s and s["최대낙폭"] <= 0, s
print("ok")
