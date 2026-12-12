"""KRX 지수 일별 데이터 보관: 코스피·코스닥의 모든 지수(종합·규모·업종 등)를 기간만큼 받아 cache/krx/index/YYYY.enc 에 저장.
사용: python krx_index_fill.py --start 20180101 --end 20261231
"""
from __future__ import annotations

import argparse
import sys

import pandas as pd

import krx_cache as C
import screener as S

COLMAP = {"시가": "시가", "고가": "고가", "저가": "저가", "종가": "종가", "거래량": "거래량", "거래대금": "거래대금"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    a = ap.parse_args()
    if not C.enabled():
        raise SystemExit("DASHBOARD_PASSWORD 와 cache/ 폴더가 있어야 보관할 수 있습니다.")
    md = S.MarketData(0.15)
    end = min(a.end, pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    last = md.history(a.start, end, "005930").index[-1].strftime("%Y%m%d")  # 지수 목록은 거래일 기준
    rows, fail = [], 0
    for mkt in ("KOSPI", "KOSDAQ"):
        codes = md.index_list(last, mkt)
        for t in codes:
            try:
                h = md.index_ohlcv(a.start, last, t)
            except Exception:  # noqa: BLE001
                fail += 1
                continue
            if h is None or h.empty:
                continue
            h = h[[c for c in COLMAP if c in h.columns]].copy()
            h.insert(0, "날짜", [x.strftime("%Y%m%d") for x in h.index])
            h.insert(1, "지수코드", str(t))
            try:
                nm = md.index_name(t)
            except Exception:  # noqa: BLE001
                nm = ""
            h.insert(2, "지수명", nm)
            h.insert(3, "시장", mkt)
            for c in C.INDEX_COLS:
                if c not in h.columns:
                    h[c] = pd.NA
            rows.append(h[C.INDEX_COLS])
        print(f"[지수] {mkt} {len(codes)}개", file=sys.stderr)
    df = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=C.INDEX_COLS)
    C.save_index(df)
    print(f"[지수 보관 완료] 지수 {df['지수코드'].nunique() if not df.empty else 0}개 · {len(df)}줄 · 실패 {fail}", file=sys.stderr)
    if df.empty:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
