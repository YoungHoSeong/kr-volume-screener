"""암호화·아침 브리핑 테스트: python -I tests/test_vault_morning.py"""
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["DASHBOARD_PASSWORD"] = "test-password-123"
import vault as V

# 1) 암복호화 왕복 + 틀린 비밀번호
blob = V.encrypt("안녕 data".encode(), "test-password-123")
assert V.decrypt(blob, "test-password-123").decode() == "안녕 data"
try:
    V.decrypt(blob, "wrong-password"); raise AssertionError("틀린 비번이 통과됨")
except Exception as e:
    assert "InvalidTag" in type(e).__name__, e

# 2) results 폴더 pack/unpack
W = Path("/tmp/vt"); shutil.rmtree(W, ignore_errors=True); (W / "results" / "20261208").mkdir(parents=True)
(W / "results" / "20261208" / "a.csv").write_text("x,y\n1,2\n")
V.pack(W / "results", W / "results.enc")
assert b"x,y" not in (W / "results.enc").read_bytes()
shutil.rmtree(W / "results")
V.unpack(W / "results.enc", W / "results")
assert (W / "results" / "20261208" / "a.csv").read_text() == "x,y\n1,2\n"

# 3) 아침 브리핑: 보유 파싱·상태·근처 목록
import morning as M
h = M.parse_holdings("# 주석\n251970,72000,10,펌텍\n11210 , 50000\n잘못된줄\n")
assert [x["종목코드"] for x in h] == ["251970", "011210"] and h[0]["수량"] == 10 and h[1]["수량"] is None
assert M.holding_status({"종가": 100, "무효화": 101, "1차저항": 120})[0] == "stop"
assert M.holding_status({"종가": 103, "무효화": 101, "1차저항": 120})[0] == "near_stop"
assert M.holding_status({"종가": 119, "무효화": 90, "1차저항": 120})[0] == "target"
assert M.holding_status({"종가": 110, "무효화": 90, "1차저항": 130, "MA배열": "정배열", "MA20": 105})[0] == "hold"
near = M.near_entry(Path("/tmp/scr_out"), set(), ["pullback"], {"pullback": "통과"})
print("near:", [(n["종목명"], n["전략"], n["진입참고대비"]) for n in near])
for n in near:
    assert abs(n["진입참고대비"]) <= M.NEAR_BAND and n["종가"] > n["무효화"]
print("OK")
