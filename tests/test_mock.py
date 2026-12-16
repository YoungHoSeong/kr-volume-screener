"""KRX 접속 없이 파이프라인 전체를 검증하는 목 테스트: python -I tests/test_mock.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

import screener as S

D = "20261208"
days = pd.bdate_range(end="2026-12-08", periods=280)
rng = np.random.default_rng(0)


def make(kind):
    n = len(days)
    c = 10000 * (1 + rng.normal(0, 0.005, n)).cumprod()
    v = np.full(n, 1_000_000.0)
    o = None
    if kind in ("good", "ref"):        # A: 횡보 + 당일 5배
        c[-60:] = 9000 * (1 + rng.normal(0, 0.004, 60)); c[:-60] *= 1.3
        v[-1] = 5_000_000; c[-1] = c[-2] * 1.01
    if kind == "ran":                  # A 제외: 20일 +15%
        c[-21:] = np.linspace(9000, 10500, 21); v[-1] = 4_000_000
    if kind == "low_vol":              # A 제외: 거래량 부족
        c[-60:] = 9000; v[-1] = 1_500_000
    if kind == "newhigh":              # A 제외: 52주 신고가
        c[-60:] = 9000; c[-1] = c[-2] * 1.02; c[:-60] = 7000; v[-1] = 6_000_000
    if kind == "quiet":                # B: 횡보 + 평이한 거래량 (수급은 net_purchase 목에서 부여)
        c[:-60] *= 1.4
        c[-60:] = 9000 * (1 + rng.normal(0, 0.003, 60))
        v[-1] = 1_200_000
    if kind == "dry":                  # C: 거래량 고갈 + 수축 후 첫 증가
        c[:-140] *= 1.4
        c[-140:-30] = 9000 * (1 + rng.normal(0, 0.01, 110))
        c[-30:] = 9000 * (1 + rng.normal(0, 0.0015, 30))
        v[-140:-20] = 1_000_000; v[-20:] = 400_000; v[-1] = 800_000; c[-1] = c[-2] * 1.015
        o = c.copy(); o[-1] = c[-2]
    if kind == "rev":                  # D: 280일 하락 후 바닥 다지고 MA20 상승 전환 (MA120 아래)
        c[:] = np.concatenate([np.linspace(20000, 9000, 230), np.linspace(9000, 8600, 30), np.linspace(8700, 9400, 20)])
        c *= (1 + rng.normal(0, 0.002, n))
        v[-5:] = 1_400_000
    if kind == "pull":                 # E: 강한 상승 후 20일 고점 대비 -9% 조정, MA20 근처, 거래량 감소
        c[:] = np.concatenate([np.full(185, 8000.0), np.linspace(8000, 14000, 80), np.linspace(14000, 13000, 15)])
        c *= (1 + rng.normal(0, 0.002, n))
        v[-25:-5] = 1_300_000; v[-5:] = 700_000
    if kind == "shot":                 # F: 긴 하락 → 8일 전 +25% 장대양봉(거래량 8배) → -10% 조정, 거래량 감소
        c[:] = np.concatenate([np.linspace(16000, 8000, 260), np.full(11, 8000.0), [10000.0],
                               np.linspace(10400, 9400, 8)])
        c *= (1 + rng.normal(0, 0.001, n))
        v[:] = 1_000_000; v[-9] = 8_000_000; v[-8:] = 1_500_000
        o = c.copy(); o[-9] = c[-10] * 1.01
    df = pd.DataFrame({"시가": o if o is not None else c, "고가": c * 1.004, "저가": c * 0.996, "종가": c,
                       "거래량": v}, index=days)
    return df


H = {"000010": make("good"), "000020": make("ran"), "000030": make("low_vol"), "000040": make("newhigh"),
     "000060": make("quiet"), "000070": make("dry"), "005930": make("ref"),
     "000080": make("rev"), "000090": make("pull"), "000100": make("shot")}
NAMES = {"000010": "좋은전자", "000020": "오른바이오", "000030": "조용화학", "000040": "신고가",
         "000050": "테스트스팩", "000055": "좋은전자우", "000060": "매집중공업", "000070": "고갈제약",
         "005930": "삼성전자", "000080": "전환화학", "000090": "눌림전자", "000100": "슈팅오피스"}
MKT = {"KOSPI": ["000010", "000020", "000030", "000040", "000060", "005930", "000080", "000090", "000100"],
       "KOSDAQ": ["000050", "000055", "000070"]}


class Mock:
    def snapshot(self, d, m):
        rows = []
        for t in MKT[m]:
            h = H.get(t, H["000010"]); last, prev = h.iloc[-1], h.iloc[-2]
            rows.append({"티커": t, "시가": last.시가, "고가": last.고가, "저가": last.저가, "종가": last.종가,
                         "거래량": last.거래량, "거래대금": last.종가 * last.거래량 * 3,
                         "등락률": (last.종가 / prev.종가 - 1) * 100, "시가총액": last.종가 * 1e7})
        return pd.DataFrame(rows).set_index("티커")

    def market_cap(self, d, m):
        s = self.snapshot(d, m)
        return pd.DataFrame({"시가총액": s["시가총액"] * 99, "상장주식수": 1e7}, index=s.index)  # 시가총액은 스냅샷 값이 우선

    def name(self, t): return NAMES[t]
    def history(self, a, b, t): return H[t]

    def net_purchase(self, a, b, m, inv):
        idx = MKT[m]
        val = [3_000_000_000 if t == "000060" and inv in ("외국인", "기관합계")
               else 500_000_000 if inv in ("외국인", "기관합계") and t in ("000010", "000070")
               else -5 for t in idx]
        return pd.DataFrame({"순매수거래대금": val}, index=idx)

    IDX = {"1001": ("코스피", "ref"), "2001": ("코스닥", "ref"), "1005": ("음식료품", "rev"), "1013": ("전기전자", "pull"),
           "1028": ("코스피 200", "ref"), "2012": ("제약", "dry")}

    def index_list(self, d, m):
        return [k for k in self.IDX if k.startswith("1" if m == "KOSPI" else "2")]

    def index_name(self, t): return self.IDX[t][0]

    def index_ohlcv(self, a, b, t):
        h = make(self.IDX[t][1]).copy(); h["거래대금"] = h["종가"] * h["거래량"]; return h

    def index_members(self, t, d):
        return {"1005": ["000080", "000060"], "1013": ["000090", "000010", "005930"], "2012": ["000070"],
                "2001": ["000070", "000050"]}.get(t, [])

    def nearest_business_day(self, d): return D


out = Path("/tmp/scr_out")
import shutil; shutil.rmtree(out, ignore_errors=True)   # 출력 폴더가 없을 때도 동작하는지 확인
S.run(D, out, S.Config(), Mock(), None)


def rd(f):
    p = out / f
    return pd.read_csv(p, dtype={"종목코드": str}) if p.stat().st_size > 5 else pd.DataFrame()


a, b, c, e = rd("candidates.csv"), rd("candidates_quiet.csv"), rd("candidates_dryup.csv"), rd("excluded.csv")
dd, pb, sec = rd("candidates_reversal.csv"), rd("candidates_pullback.csv"), rd("sectors.csv")
sh = rd("candidates_shot.csv")
print("F", sh[["종목명", "슈팅경과일", "슈팅상승률", "슈팅거래량배수", "슈팅후고점대비", "조정거래량비", "무효화", "1차저항", "총점"]].to_string() if not sh.empty else "없음")
print("F 제외", json.loads((out / "meta.json").read_text())["전략"]["shot"]["제외요약"])
assert "000100" in set(sh["종목코드"]), "F"
sw = rd("candidates_shotwatch.csv")
print("W", sw[["종목명", "감지상태", "슈팅경과일"]].to_string() if not sw.empty else "없음")
assert "000100" in set(sw["종목코드"]), "watch"
secs = rd("sectors.csv"); print(secs[["업종", "활성도", "거래대금증가_중앙값", "5일상승비율"]].to_string())
r_ = sh.set_index("종목코드").loc["000100"]; assert r_["무효화"] == round(r_["슈팅중간값"] * 0.97) and r_["진입참고"] > r_["무효화"] and r_["손익비_진입참고"] >= 1.5, r_[["무효화","슈팅중간값","진입참고","손익비_진입참고"]]
meta = json.loads((out / "meta.json").read_text())
print("A", list(a.get("종목명", [])), "B", list(b.get("종목명", [])), "C", list(c.get("종목명", [])))
print(e.to_string())
print(json.dumps(meta["전략"], ensure_ascii=False, indent=1))
if not b.empty:
    print(b[["종목명", "합산순매수_연속일", "합산순매수_10일_시총비", "20일_박스폭", "총점"]].to_string())
if not c.empty:
    print(c[["종목명", "거래량배수", "거래량_20대120", "BB폭_분위", "직전10일_1.5배일수", "총점"]].to_string())
print("D", list(dd.get("종목명", [])), "E", list(pb.get("종목명", [])))
print(sec[["업종", "상태", "수익률_20일", "시장대비_20일", "후보_reversal", "후보_pullback"]].to_string())
print(json.dumps({k: v["제외요약"] for k, v in meta["전략"].items() if k in ("reversal", "pullback")}, ensure_ascii=False))
assert "000080" in set(dd["종목코드"]), "D"
assert "000090" in set(pb["종목코드"]), "E"
assert set(sec["업종"]) == {"음식료품", "전기전자", "제약"}, "sector filter"
assert dd.set_index("종목코드").at["000080", "업종"] == "음식료품"
assert "_업종키" not in dd.columns
assert sec.set_index("업종").at["음식료품", "후보_reversal"] == 1
assert set(a["종목코드"]) == {"000010", "005930"}, "A"  # 005930 은 기준용으로 good 과 동일 패턴
assert "000060" in set(b["종목코드"]), "B"
assert "000070" in set(c["종목코드"]), "C"
sm = rd("sector_members.csv")
print(sm[["업종키", "종목명", "관심점수", "후보전략"]].to_string())
assert set(sm["업종키"]) <= {"음식료품|KOSPI", "전기전자|KOSPI", "제약|KOSDAQ", "코스닥|KOSDAQ"} and len(sm) > 0
assert sm.groupby("업종키").size().max() <= 8
# 이미 급등한 종목(2연속 상한가)은 관찰 목록 어디에도 남지 않고, 쌍바닥 완성 직전 종목은 새 목록에 잡힌다
assert (out / "candidates_forming.csv").exists()   # 다른 테스트가 쓰는 /tmp/scr_out 은 그대로 둔다
_h = H["000100"].copy(); _c = _h["종가"].values.astype(float); _c[-3:] = _c[-4] * np.array([1.299, 1.299 ** 2, 1.299 ** 2 * 1.05])
_h["종가"] = _c; _h["시가"] = _c * .99; _h["고가"] = _c * 1.004; _h["저가"] = _c * .98; H["000100"] = _h
L_ = np.linspace; _s = np.r_[L_(230, 100, len(_h) - 43), L_(100, 122, 20)[1:], L_(122, 101, 20)[1:], L_(101, 106, 6)[1:]][-len(_h):] * 100
_s = np.r_[np.full(len(_h) - len(_s), _s[0]), _s]; _v = np.full(len(_h), 1e6); _v[-48:-38] = 3e6; _o = np.r_[_s[0], _s[:-1]]
H["000090"] = pd.DataFrame({"시가": _o, "고가": np.maximum(_s, _o) * 1.003, "저가": np.minimum(_s, _o) * .997, "종가": _s, "거래량": _v}, index=_h.index)
out = Path("/tmp/scr_out2"); shutil.rmtree(out, ignore_errors=True); S.run(D, out, S.Config(), Mock(), None)
for _f in ("candidates.csv", "candidates_quiet.csv", "candidates_reversal.csv", "candidates_shot.csv", "candidates_shotwatch.csv", "candidates_bottom.csv", "candidates_forming.csv"):
    _d = rd(_f); assert _d.empty or "000100" not in set(_d["종목코드"]), _f
_f = rd("candidates_forming.csv"); assert "000090" in set(_f["종목코드"]), "forming"
_r = _f.set_index("종목코드").loc["000090"]; assert _r["무효화"] < _r["진입참고"] < _r["1차저항"]
print("OK")
