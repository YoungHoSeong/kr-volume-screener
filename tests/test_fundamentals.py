import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fundamentals as F

assert F.report_for("20261211")[0][1] == "11014"
assert F.report_for("20261114")[0][1] == "11012"          # 기한 당일은 아직 미반영
assert F.report_for("20260401")[0] == ("2025", "11011", "2025 사업보고서")
f = F.parse([{"account_nm": "매출액", "fs_div": "CFS", "thstrm_amount": "100", "frmtrm_amount": "90",
              "thstrm_add_amount": "300", "frmtrm_add_amount": "250"},
             {"account_nm": "영업이익", "fs_div": "CFS", "thstrm_amount": "10", "frmtrm_amount": "-1"},
             {"account_nm": "부채총계", "fs_div": "CFS", "thstrm_amount": "50"},
             {"account_nm": "자본총계", "fs_div": "CFS", "thstrm_amount": "100"}])
assert f["매출"] == 300 and f["매출_전년"] == 250
g, why = F.grade(dict(f)); assert g == "양호", (g, why)
assert F.grade({"자본": 50, "자본금": 100, "부채": 10})[0] == "주의"
assert F.grade({"부채": 400, "자본": 100, "영업이익": 5, "영업이익_전년": 4})[0] == "주의"
assert F.grade({"매출": 100, "매출_전년": 100, "영업이익": 5, "영업이익_전년": 5, "부채": 10, "자본": 100})[0] == "보통"
print("ok")
