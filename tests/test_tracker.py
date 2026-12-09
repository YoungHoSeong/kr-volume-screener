"""tracker 채점 로직 오프라인 테스트"""
import sys, shutil, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import tracker as T

idx = pd.bdate_range("2026-11-02", periods=40)
def bars(path):
    c = np.array(path, dtype=float)
    return pd.DataFrame({"시가": c, "고가": c * 1.01, "저가": c * 0.99, "종가": c, "거래량": 1e5}, index=idx[:len(c)])

base = {"신호일": "20261102", "시장": "KOSPI", "손절": 92.0, "목표": 115.0, "진입참고": 100.0}
# 1) 다음날시가 진입 후 목표 도달
r = T.score_one({**base, "진입방식": "다음날시가"}, bars([100, 100, 105, 110, 116] + [116] * 30), None)
assert r["상태"] == "종료" and r["청산사유"] == "목표" and abs(r["수익률"] - 0.16) < 1e-6  # 갭상승 시 시가 청산, r
# 2) 손절
r = T.score_one({**base, "진입방식": "다음날시가"}, bars([100, 100, 97, 93, 90] + [90] * 30), None)
assert r["청산사유"].startswith("손절") and r["수익률"] < 0, r
# 3) 대기 진입 미체결
r = T.score_one({**base, "진입방식": "대기"}, bars([110] * 30), None)
assert r["상태"] == "미체결", r
# 4) 대기 진입 체결 후 보유 중
r = T.score_one({**base, "진입방식": "대기"}, bars([110, 108, 101, 99.5, 104]), None)
assert r["상태"] == "보유" and r["체결가"] <= 100, r
# 5) 등록 + 요약
out = Path("out/20261102"); shutil.rmtree("out", ignore_errors=True); out.mkdir(parents=True)
pd.DataFrame([{"종목코드": "000100", "종목명": "테스트", "시장": "KOSPI", "종가": 101, "진입참고": 100, "무효화": 92,
               "1차저항": 115, "손익비_진입참고": 1.9, "손익비_통과": True, "고수조건": "시윤_수렴", "총점": 70},
              {"종목코드": "000200", "종목명": "미달", "시장": "KOSPI", "종가": 101, "진입참고": 100, "무효화": 92,
               "1차저항": 104, "손익비_진입참고": 0.5, "손익비_통과": False, "고수조건": "", "총점": 50}]
             ).to_csv(out / "candidates_pullback.csv", index=False)
p = T.register(T.load(), "20261102")
assert len(p) == 1 and p.iloc[0]["종목코드"] == "000100", p
p.loc[0, ["상태", "수익률", "R", "청산사유", "지수수익률"]] = ["종료", 0.1, 1.2, "목표", 0.02]
s = T.summarize(p)
assert s["전략별"]["pullback"]["종료"] == 1 and s["고수조건별"]["시윤_수렴"]["등록"] == 1
json.dumps(s, ensure_ascii=False, default=str)
shutil.rmtree("out")
print("ok tracker")
