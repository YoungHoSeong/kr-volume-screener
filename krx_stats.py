"""보관된 원데이터 점검: 연도별 거래일 수, 하루 종목 수(최소·평균·최대), 상장폐지 포함 여부 등 집계만 출력한다.
사용 (data-cache 브랜치를 cache/ 에 두고):
  git worktree add cache origin/data-cache
  DASHBOARD_PASSWORD='비밀번호' python krx_stats.py
"""
from __future__ import annotations

import sys

import pandas as pd

import krx_cache as C


def _all(kind, cols):
    parts = [C._read(f, cols) for f in sorted((C.ROOT / kind).glob("*.enc"))]
    parts = [p for p in parts if not p.empty]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)


def main():
    if not C.enabled():
        sys.exit("DASHBOARD_PASSWORD 와 cache/ 폴더가 필요합니다.")
    px = _all("price", C.PRICE_COLS)
    px["연"] = px["날짜"].astype(str).str[:4]
    g = px.groupby(["연", "날짜"]).size().groupby(level=0)
    print("[시세] 연도 · 거래일 · 하루 종목 수(최소/평균/최대)")
    for y, s in g:
        print(f"  {y} · {len(s)}일 · {s.min()}/{int(s.mean())}/{s.max()}")
    first = px.groupby("종목코드")["날짜"].agg(["min", "max"])
    last_day = px["날짜"].max()
    print(f"[종목] 전체 {len(first)}개 · 지금 상장 {int((first['max'] == last_day).sum())}개 · "
          f"중간에 사라진 종목(상장폐지 등) {int((first['max'] < last_day).sum())}개")
    fl = _all("flow", C.FLOW_COLS)
    if not fl.empty:
        print("[수급] 투자자 · 거래일 수 · 하루 평균 종목 수")
        for inv, x in fl.groupby("투자자"):
            print(f"  {inv} · {x['날짜'].nunique()}일 · {int(x.groupby('날짜').size().mean())}")
    sh = _all("short", C.SHORT_COLS)
    if not sh.empty:
        print(f"[공매도] {sh['날짜'].nunique()}일 · 하루 평균 {int(sh.groupby('날짜').size().mean())}종목")
    ix = _all("index", C.INDEX_COLS)
    if not ix.empty:
        print(f"[지수] {ix['지수코드'].nunique()}개 · {ix['날짜'].min()}~{ix['날짜'].max()}")


if __name__ == "__main__":
    main()
