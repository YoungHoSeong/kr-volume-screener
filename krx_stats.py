"""보관된 원데이터 점검: 연도별 거래일 수, 하루 종목 수(최소·평균·최대), 상장폐지 포함 여부 등 집계만 출력한다.
사용 (data-cache 브랜치를 cache/ 에 두고):
  git worktree add cache origin/data-cache
  DASHBOARD_PASSWORD='비밀번호' python krx_stats.py
"""
from __future__ import annotations

import argparse
import json
import sys

import pandas as pd

import krx_cache as C


def _all(kind, cols):
    parts = [C._read(f, cols) for f in sorted((C.ROOT / kind).glob("*.enc"))]
    parts = [p for p in parts if not p.empty]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="집계를 JSON 파일로도 저장 (대시보드 '데이터 현황' 카드용)")
    a = ap.parse_args()
    if not C.enabled():
        sys.exit("DASHBOARD_PASSWORD 와 cache/ 폴더가 필요합니다.")
    J = {"시세": [], "수급": [], "공매도": None, "지수": None, "종목": None}
    px = _all("price", C.PRICE_COLS)
    px["연"] = px["날짜"].astype(str).str[:4]
    g = px.groupby(["연", "날짜"]).size().groupby(level=0)
    print("[시세] 연도 · 거래일 · 하루 종목 수(최소/평균/최대)")
    for y, s in g:
        print(f"  {y} · {len(s)}일 · {s.min()}/{int(s.mean())}/{s.max()}")
        J["시세"].append({"연": y, "거래일": int(len(s)), "최소": int(s.min()), "평균": int(s.mean()), "최대": int(s.max())})
    first = px.groupby("종목코드")["날짜"].agg(["min", "max"])
    last_day = px["날짜"].max()
    J["종목"] = {"전체": int(len(first)), "현재상장": int((first["max"] == last_day).sum()),
                "중간에사라짐": int((first["max"] < last_day).sum()), "시작": str(px["날짜"].min()), "끝": str(last_day)}
    print(f"[종목] 전체 {len(first)}개 · 지금 상장 {int((first['max'] == last_day).sum())}개 · "
          f"중간에 사라진 종목(상장폐지 등) {int((first['max'] < last_day).sum())}개")
    fl = _all("flow", C.FLOW_COLS)
    if not fl.empty:
        print("[수급] 투자자 · 거래일 수 · 하루 평균 종목 수")
        for inv, x in fl.groupby("투자자"):
            print(f"  {inv} · {x['날짜'].nunique()}일 · {int(x.groupby('날짜').size().mean())}")
            J["수급"].append({"투자자": inv, "거래일": int(x["날짜"].nunique()), "하루평균종목": int(x.groupby("날짜").size().mean())})
    sh = _all("short", C.SHORT_COLS)
    if not sh.empty:
        print(f"[공매도] {sh['날짜'].nunique()}일 · 하루 평균 {int(sh.groupby('날짜').size().mean())}종목")
        J["공매도"] = {"거래일": int(sh["날짜"].nunique()), "하루평균종목": int(sh.groupby("날짜").size().mean())}
    ix = _all("index", C.INDEX_COLS)
    if not ix.empty:
        print(f"[지수] {ix['지수코드'].nunique()}개 · {ix['날짜'].min()}~{ix['날짜'].max()}")
        J["지수"] = {"개수": int(ix["지수코드"].nunique()), "시작": str(ix["날짜"].min()), "끝": str(ix["날짜"].max())}
    dp = C.ROOT.parent / "dart"
    ev = [C._read(f, ["접수일", "종목코드", "회사명", "시장", "보고서명", "접수번호", "분류", "성격", "정정"]) for f in sorted(dp.glob("*.enc"))]
    ev = [e for e in ev if not e.empty]
    if ev:
        e = pd.concat(ev, ignore_index=True)
        J["공시"] = {"건수": int(len(e)), "분류별": {k: int(v) for k, v in e[e["분류"] != "기타"]["분류"].value_counts().head(12).items()}}
        print(f"[공시] {len(e)}건")
    if a.json:
        from pathlib import Path
        import provenance as PV
        J["_meta"] = PV.meta("data_status", J["종목"]["끝"] if J["종목"] else "")
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps(J, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
