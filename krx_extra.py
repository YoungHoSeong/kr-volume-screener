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

import numpy as np
import pandas as pd

import krx_cache as C
import screener as S

INVESTORS = ["연기금", "투신", "사모", "금융투자", "개인", "기타법인"]
MKTS = ("KOSPI", "KOSDAQ")


def log(m: str) -> None:
    print(m, file=sys.stderr, flush=True)


class Guard:
    """KRX가 과호출로 막히면(JSON 대신 안내 페이지) 계속 두드리지 않는다.
    연속 실패 20번 → 10분 쉬고 다시, 쉰 뒤에도 연속 20번 실패면 받은 만큼 저장하고 중단(워크플로가 나중에 이어 받음)."""

    def __init__(self):
        self.streak, self.rested, self.total = 0, False, 0

    def ok(self):
        self.streak, self.rested = 0, False

    def fail(self) -> bool:
        """True면 중단"""
        self.streak += 1
        self.total += 1
        if self.streak < 20:
            return False
        if self.rested:
            log("  KRX 응답 거부가 계속됨 — 받은 만큼 저장하고 중단")
            return True
        log("  KRX 응답 거부 연속 20회 — 10분 쉬고 다시 시도")
        time.sleep(600)
        self.streak, self.rested = 0, True
        return False


def _code(s) -> pd.Series:
    return pd.Series(s).astype(str).str.zfill(6)


def short_day(md, d: str) -> pd.DataFrame:
    """공매도 거래대금·잔고. 두 조회는 따로 시도해 한쪽만 되어도 저장한다."""
    out, errs = [], []
    for mkt in MKTS:
        val = pd.Series(dtype=float)
        try:
            md._wait()
            v = md.stock.get_shorting_value_by_ticker(d, mkt)
            if v is not None and not v.empty:
                col = ("거래대금", "공매도") if ("거래대금", "공매도") in v.columns else next(
                    (c for c in v.columns if "공매도" in str(c) and "대금" in str(c)), None)
                if col is not None:
                    val = pd.to_numeric(v[col], errors="coerce")
                    val.index = _code(val.index).values
        except Exception as e:  # noqa: BLE001
            errs.append(f"거래 {type(e).__name__}: {str(e)[:80]}")
        bal = None
        try:
            md._wait()
            b = md.stock.get_shorting_balance_by_ticker(d, mkt)
            if b is not None and not b.empty:
                if "티커" in b.columns:
                    b = b.set_index("티커")
                b.index = _code(b.index).values
                qn = next((c for c in b.columns if "잔고" in str(c) and "금액" not in str(c)), None)
                an = next((c for c in b.columns if "금액" in str(c)), None)
                bal = pd.DataFrame({"공매도잔고수량": pd.to_numeric(b[qn], errors="coerce") if qn else np.nan,
                                    "공매도잔고금액": pd.to_numeric(b[an], errors="coerce") if an else np.nan}, index=b.index)
        except Exception as e:  # noqa: BLE001
            errs.append(f"잔고 {type(e).__name__}: {str(e)[:80]}")
        x = pd.DataFrame({"공매도거래대금": val})
        if bal is not None:
            x = x.join(bal, how="outer")
        if x.empty:
            continue
        x.index.name = "종목코드"
        x = x.reset_index()
        x["날짜"], x["시장"] = d, mkt
        out.append(x)
    if not out:
        raise RuntimeError(" / ".join(errs) or "빈 응답")
    if errs:
        log(f"    공매도 일부 실패 {d}: {errs[0]}")
    return pd.concat(out, ignore_index=True)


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
    md = S.MarketData(0.7)          # 시세 수집보다 호출이 많아 천천히 (과호출 차단 방지)
    g = Guard()
    stop = False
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
                if time.time() > deadline or stop:
                    break
                if cur and d[:6] != cur and buf:
                    C.save_flow(pd.concat(buf, ignore_index=True)); buf.clear()
                cur = d[:6]
                for mkt in MKTS:
                    try:
                        sr = md.net_purchase(d, d, mkt, inv)["순매수거래대금"]
                        g.ok()
                    except Exception:  # noqa: BLE001
                        fails += 1
                        stop = stop or g.fail()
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
            if time.time() > deadline or stop:
                log("  시간 한도 도달 또는 KRX 거부 — 다음 실행에서 이어서 받음")
                break

    if "short" in what and time.time() <= deadline and not stop:
        cs = C.load_short(days)
        have = set(cs["날짜"].astype(str)) if not cs.empty else set()
        miss = [d for d in days if d not in have]
        log(f"  공매도: 보관 {len(have)}일 · 받을 {len(miss)}일")
        buf, cur, sfail = [], None, 0
        for i, d in enumerate(miss):
            if time.time() > deadline or stop:
                log("  시간 한도 도달 또는 KRX 거부 — 다음 실행에서 이어서 받음")
                break
            if cur and d[:6] != cur and buf:
                C.save_short(pd.concat(buf, ignore_index=True)); buf.clear()
            cur = d[:6]
            try:
                x = short_day(md, d)
                sfail = 0
            except Exception as e:  # noqa: BLE001
                sfail += 1
                if sfail <= 3:
                    log(f"    공매도 실패 {d}: {str(e)[:200]}")
                if sfail >= 15:
                    log("  공매도 조회가 계속 실패 — 이번 실행은 공매도 건너뜀(원인 확인 필요)")
                    break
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
    if stop or fails > len(days):  # 막혔거나 대부분 실패 → 실패로 끝내 다시 돌릴 대상이 보이게
        raise SystemExit(1)


if __name__ == "__main__":
    main()
