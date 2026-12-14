"""
코스닥150 낙폭 목록: 구성 종목 중 52주 고점보다 40% 이상 빠진 종목

열: 종목코드 종목명 종가 52주고점 고점일 고점대비 52주저점 저점대비반등 25일선괴리 60일선위 거래대금_20일 수익률_5일 수익률_20일 BNF신호
  · 가격은 수정주가(네이버) 기준이라 액면분할로 생긴 가짜 낙폭은 없다.
  · BNF신호 = 25일선 대비 −30% 이하(급락 투매 가상 계좌의 조건과 같은 기준, 하락장 여부는 따로 본다).
결과: results/<최신일>/kq150_drawdown.csv (암호화되어 저장). 로그에는 개수만.
    python kq150.py [--day YYYYMMDD] [--th 0.40]
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

RESULTS = Path("results")
KQ150 = "2203"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def main():
    import screener as S
    ap = argparse.ArgumentParser()
    ap.add_argument("--day")
    ap.add_argument("--th", type=float, default=0.40)
    a = ap.parse_args()
    days = sorted(p.name for p in RESULTS.glob("2*") if p.is_dir())
    day = a.day or (days[-1] if days else datetime.now().strftime("%Y%m%d"))
    md = S.MarketData(S.Config().request_sleep)
    try:
        codes = list(md.stock.get_index_portfolio_deposit_file(KQ150, day))
    except Exception as e:  # noqa: BLE001
        log(f"[코스닥150] 구성 종목 실패: {type(e).__name__}")
        return
    log(f"[코스닥150] 구성 {len(codes)}종목")
    st = (datetime.strptime(day, "%Y%m%d") - timedelta(days=380)).strftime("%Y%m%d")
    rows, fail = [], 0
    for t in codes:
        try:
            h = S.sanitize(md.history(st, day, t))
        except Exception:  # noqa: BLE001
            fail += 1
            continue
        if h is None or len(h) < 60:
            continue
        h = h.tail(250)
        c = h["종가"].astype(float)
        hi_i = h["고가"].astype(float).idxmax()
        hi = float(h["고가"].max())
        lo = float(h["저가"].astype(float).loc[hi_i:].min())        # 고점 이후 저점
        cl = float(c.iloc[-1])
        dd = cl / hi - 1
        ma25, ma60 = float(c.tail(25).mean()), float(c.tail(60).mean())
        val = (h["종가"] * h["거래량"]).astype(float).tail(20).mean() if "거래대금" not in h else float(h["거래대금"].tail(20).mean())
        try:
            nm = md.name(t)
        except Exception:  # noqa: BLE001
            nm = t
        rows.append({"종목코드": t, "종목명": nm, "종가": round(cl), "52주고점": round(hi), "고점일": hi_i.strftime("%Y%m%d"),
                     "고점대비": round(dd, 4), "고점후저점": round(lo), "저점대비반등": round(cl / lo - 1, 4) if lo else None,
                     "25일선괴리": round(cl / ma25 - 1, 4), "60일선위": bool(cl > ma60), "거래대금_20일": round(val),
                     "수익률_5일": round(cl / float(c.iloc[-6]) - 1, 4), "수익률_20일": round(cl / float(c.iloc[-21]) - 1, 4),
                     "BNF신호": bool(cl / ma25 - 1 <= -0.30)})
    df = pd.DataFrame(rows)
    out = RESULTS / day
    out.mkdir(parents=True, exist_ok=True)
    if len(df):
        df = df[df["고점대비"] <= -a.th].sort_values("고점대비")
    df.to_csv(out / "kq150_drawdown.csv", index=False, encoding="utf-8-sig")
    log(f"[코스닥150] 조회 {len(rows)} · 실패 {fail} · 고점 대비 −{a.th:.0%} 이상 {len(df)}종목 · BNF 조건 {int(df['BNF신호'].sum()) if len(df) else 0}")


if __name__ == "__main__":
    main()
