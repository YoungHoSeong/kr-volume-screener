"""KRX 원데이터 보관소 채우기: 기간 안의 거래일 중 아직 보관하지 않은 날짜만 받아 cache/krx 에 월 단위로 저장.
사용: python krx_fill.py --start 20180101 --end 20181231 [--budget-min 320]
시간 한도가 지나면 그때까지 받은 것만 저장하고 끝난다(다시 돌리면 이어서 받음).
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import backtest as B
import krx_cache as C
import screener as S


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--budget-min", type=float, default=320)
    a = ap.parse_args()
    if not C.enabled():
        raise SystemExit("DASHBOARD_PASSWORD 와 cache/ 폴더가 있어야 보관할 수 있습니다.")
    if not (os.getenv("KRX_ID") and os.getenv("KRX_PW")):
        raise SystemExit("KRX_ID / KRX_PW 환경변수를 설정하세요.")
    md = S.MarketData(0.15)
    days = [x.strftime("%Y%m%d") for x in md.history(a.start, a.end, "005930").index]
    print(f"[보관] {a.start}~{a.end} 거래일 {len(days)}", file=sys.stderr)
    panel, flows = B.collect(md, days, days, deadline=time.time() + a.budget_min * 60)
    got = set(C.load_price(days)["날짜"]) if days else set()
    gf = C.load_flow(days)
    print(f"[보관 완료] 시세 {len(got)}/{len(days)}일 · 수급 외국인 {gf[gf['투자자'] == '외국인']['날짜'].nunique()}일 · "
          f"기관 {gf[gf['투자자'] == '기관합계']['날짜'].nunique()}일", file=sys.stderr)
    names = C.load_names()
    for t in panel["종목코드"].unique() if not panel.empty else []:
        if not names.get(t):
            try:
                names[t] = md.name(t)
            except Exception:  # noqa: BLE001
                names[t] = ""
    C.save_names(names)


if __name__ == "__main__":
    main()
