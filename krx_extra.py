"""KRX 추가 원데이터 보관: 세부 투자자 순매수 + 공매도 (거래대금·잔고). 일별 전 종목, 월 단위 암호화.
사용: python krx_extra.py --start 20180101 --end 20181231 [--budget-min 300] [--what investors,short]

- 세부 투자자: 연기금·투신·사모·금융투자·개인·기타법인 → cache/krx/flow/ (기존 외국인·기관합계와 같은 파일, 투자자 열로 구분)
- 공매도: 공매도거래대금, 공매도잔고수량·금액 → cache/krx/short/
이미 보관한 날짜·투자자는 건너뛰고, 시간 한도가 지나면 받은 만큼 저장하고 끝낸다(다시 돌리면 이어서 받음).
"""
from __future__ import annotations

import argparse
import sys
import time

import pandas as pd

import krx_cache as C
import screener as S

INVESTORS = ["연기금", "투신", "사모", "금융투자", "개인", "기타법인"]
MKTS = ("KOSPI", "KOSDAQ")


def log(m: str) -> None:
    print(m, file=sys.stderr, flush=True)


def _code(s) -> pd.Series:
    return pd.Series(s).astype(str).str.zfill(6)


def short_day(md, d: str) -> pd.DataFrame:
    out = []
    for mkt in MKTS:
        md._wait()
        v = md.stock.get_shorting_value_by_ticker(d, mkt)
        val = v[("거래대금", "공매도")] if v is not None and not v.empty else pd.Series(dtype=float)
        val.index = _code(val.index).values
        md._wait()
        b = md.stock.get_shorting_balance_by_ticker(d, mkt)
        if b is not None and not b.empty and "티커" in b.columns:
            b = b.set_index("티커")
        if b is not None and not b.empty:
            b.index = _code(b.index).values
        x = pd.DataFrame({"공매도거래대금": val})
        if b is not None and not b.empty:
            x = x.join(b[["공매도잔고", "공매도금액"]].rename(columns={"공매도잔고": "공매도잔고수량", "공매도금액": "공매도잔고금액"}),
                       how="outer")
        if x.empty:
            continue
        x.index.name = "종목코드"
        x = x.reset_index()
        x["종목코드"] = _code(x["종목코드"]).values
        x["날짜"], x["시장"] = d, mkt
        out.append(x)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=C.SHORT_COLS)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--budget-min", type=float, default=300)
    ap.add_argument("--what", default="investors,short")
    a = ap.parse_args()
    if not C.enabled():
        raise SystemExit("DASHBOARD_PASSWORD 와 cache/ 폴더가 있어야 보관할 수 있습니다.")
    what = set(a.what.split(","))
    deadline = time.time() + a.budget_min * 60
    md = S.MarketData(0.15)
    end = min(a.end, pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    days = [x.strftime("%Y%m%d") for x in md.history(a.start, end, "005930").index]
    log(f"[추가 보관] {a.start}~{end} 거래일 {len(days)}")
    fails = 0

    if "investors" in what:
        cf = C.load_flow(days)
        for inv in INVESTORS:
            have = set(cf.loc[cf["투자자"] == inv, "날짜"].astype(str)) if not cf.empty else set()
            miss = [d for d in days if d not in have]
            log(f"  {inv}: 보관 {len(have)}일 · 받을 {len(miss)}일")
            buf, cur = [], None
            for i, d in enumerate(miss):
                if time.time() > deadline:
                    break
                if cur and d[:6] != cur and buf:
                    C.save_flow(pd.concat(buf, ignore_index=True)); buf.clear()
                cur = d[:6]
                for mkt in MKTS:
                    try:
                        sr = md.net_purchase(d, d, mkt, inv)["순매수거래대금"]
                    except Exception:  # noqa: BLE001
                        fails += 1
                        continue
                    x = sr.reset_index()
                    x.columns = ["종목코드", "순매수거래대금"]
                    x["종목코드"] = _code(x["종목코드"]).values
                    x["날짜"], x["시장"], x["투자자"] = d, mkt, inv
                    buf.append(x)
                if i % 100 == 0:
                    log(f"    {inv} {i + 1}/{len(miss)}")
            if buf:
                C.save_flow(pd.concat(buf, ignore_index=True))
            if time.time() > deadline:
                log("  시간 한도 도달 — 다음 실행에서 이어서 받음")
                break

    if "short" in what and time.time() <= deadline:
        cs = C.load_short(days)
        have = set(cs["날짜"].astype(str)) if not cs.empty else set()
        miss = [d for d in days if d not in have]
        log(f"  공매도: 보관 {len(have)}일 · 받을 {len(miss)}일")
        buf, cur = [], None
        for i, d in enumerate(miss):
            if time.time() > deadline:
                log("  시간 한도 도달 — 다음 실행에서 이어서 받음")
                break
            if cur and d[:6] != cur and buf:
                C.save_short(pd.concat(buf, ignore_index=True)); buf.clear()
            cur = d[:6]
            try:
                x = short_day(md, d)
            except Exception:  # noqa: BLE001
                fails += 1
                continue
            if not x.empty:
                buf.append(x)
            if i % 100 == 0:
                log(f"    공매도 {i + 1}/{len(miss)}")
        if buf:
            C.save_short(pd.concat(buf, ignore_index=True))

    cf = C.load_flow(days)
    cs = C.load_short(days)
    parts = [f"{inv} {cf.loc[cf['투자자'] == inv, '날짜'].nunique()}일" for inv in INVESTORS] if not cf.empty else []
    log(f"[추가 보관 완료] 거래일 {len(days)} · " + " · ".join(parts) +
        f" · 공매도 {cs['날짜'].nunique() if not cs.empty else 0}일 · 실패 {fails}건")
    if fails > len(days):  # 대부분 실패면 재시도 루프가 다시 돌도록
        raise SystemExit(1)


if __name__ == "__main__":
    main()
