"""DART 공시 이벤트 보관: 주요사항보고(B)·거래소공시(I) 목록을 기간별로 받아 분류해 cache/dart/YYYY.enc 에 저장.
사용: python dart_events.py --start 20180101 --end 20261231
MySQL `disclosure_event(rcept_dt, stock_code, corp_name, market, report_name, rcept_no, category, tone, is_amend)`

분류(category)와 성격(tone: 악재 -1 / 중립 0 / 호재 +1)은 보고서명 키워드로 붙인다. 정정 공시는 is_amend=1.
관리종목 지정·해제 이력도 거래소공시에서 함께 얻는다(관리종목 이력 = category '관리종목지정'/'관리종목해제').
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import pandas as pd
import requests

import krx_cache as C

BASE = "https://opendart.fss.or.kr/api/list.json"
ROOT = C.ROOT.parent / "dart"
COLS = ["접수일", "종목코드", "회사명", "시장", "보고서명", "접수번호", "분류", "성격", "정정"]

# (키워드, 분류, 성격) — 위에서부터 먼저 맞는 것
RULES = [
    ("관리종목지정해제", "관리종목해제", 1), ("관리종목 지정해제", "관리종목해제", 1), ("관리종목지정", "관리종목지정", -1),
    ("상장폐지", "상장폐지", -1), ("감사의견", "감사의견", -1), ("불성실공시", "불성실공시", -1),
    ("매매거래정지", "거래정지", -1), ("투자경고", "투자경고", -1), ("투자위험", "투자위험", -1), ("투자주의환기", "투자주의환기", -1),
    ("유상증자결정", "유상증자", -1), ("무상증자결정", "무상증자", 1), ("감자결정", "감자", -1),
    ("전환사채권발행결정", "CB발행", -1), ("신주인수권부사채권발행결정", "BW발행", -1), ("교환사채권발행결정", "EB발행", -1),
    ("자기주식취득결정", "자사주매입", 1), ("자기주식취득신탁계약체결", "자사주매입", 1), ("자기주식소각", "자사주소각", 1),
    ("자기주식처분결정", "자사주처분", -1),
    ("단일판매ㆍ공급계약체결", "공급계약", 1), ("단일판매·공급계약", "공급계약", 1), ("공급계약해지", "공급계약해지", -1),
    ("최대주주변경", "최대주주변경", 0), ("최대주주등소유주식변동", "최대주주지분변동", 0),
    ("회생절차", "회생절차", -1), ("부도발생", "부도", -1), ("영업정지", "영업정지", -1),
    ("소송등의제기", "소송", -1), ("횡령ㆍ배임", "횡령배임", -1), ("횡령·배임", "횡령배임", -1),
    ("주식분할결정", "주식분할", 0), ("주식병합결정", "주식병합", 0),
    ("회사합병결정", "합병", 0), ("회사분할결정", "분할", 0), ("영업양수", "영업양수", 0), ("타법인주식및출자증권취득결정", "타법인취득", 0),
    ("현금ㆍ현물배당결정", "배당", 1), ("현금·현물배당", "배당", 1),
    ("매출액또는손익구조", "실적변동", 0), ("영업(잠정)실적", "잠정실적", 0), ("잠정실적", "잠정실적", 0),
    ("풍문또는보도", "조회공시", 0), ("조회공시", "조회공시", 0),
]


def classify(name: str) -> tuple[str, int]:
    n = name.replace(" ", "")
    for k, cat, tone in RULES:
        if k.replace(" ", "") in n:
            return cat, tone
    return "기타", 0


def fetch(key: str, bgn: str, end: str, ty: str, s: requests.Session) -> list[dict]:
    out, page, total = [], 1, 1
    while page <= total:
        for t in range(4):
            try:
                r = s.get(BASE, params={"crtfc_key": key, "bgn_de": bgn, "end_de": end, "pblntf_ty": ty,
                                        "page_no": page, "page_count": 100, "last_reprt_at": "N"}, timeout=30)
                j = r.json()
                break
            except Exception:  # noqa: BLE001
                time.sleep(3 * (t + 1))
        else:
            raise RuntimeError("DART 응답 없음")
        st = j.get("status")
        if st == "013":       # 조회된 데이터 없음
            return out
        if st != "000":
            raise RuntimeError(f"DART status {st}")   # 키 오류·한도 초과 등은 숨기지 않는다
        total = int(j.get("total_page", 1))
        out += j.get("list", [])
        page += 1
        time.sleep(0.12)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    a = ap.parse_args()
    key = os.getenv("DART_API_KEY")
    if not key or not C.enabled():
        raise SystemExit("DART_API_KEY, DASHBOARD_PASSWORD, cache/ 가 필요합니다.")
    today = pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d")
    s = requests.Session()
    n_all = 0
    for y in range(int(a.start[:4]), int(min(a.end, today)[:4]) + 1):
        rows = []
        # 회사 지정 없이 조회하면 기간이 3개월로 제한돼 분기 단위로 받는다
        for q0, q1 in (("0101", "0331"), ("0401", "0630"), ("0701", "0930"), ("1001", "1231")):
            b, e = f"{y}{q0}", min(f"{y}{q1}", today)
            if b > today or e < a.start or b > a.end:
                continue
            for ty in ("B", "I"):
                rows += fetch(key, max(b, a.start), min(e, a.end), ty, s)
        df = pd.DataFrame(rows)
        if df.empty:
            continue
        df = df[df["stock_code"].fillna("").str.strip() != ""]  # 상장사만
        out = pd.DataFrame({
            "접수일": df["rcept_dt"], "종목코드": df["stock_code"].str.zfill(6), "회사명": df["corp_name"],
            "시장": df["corp_cls"].map({"Y": "KOSPI", "K": "KOSDAQ", "N": "KONEX"}).fillna(df["corp_cls"]),
            "보고서명": df["report_nm"].str.strip(), "접수번호": df["rcept_no"],
        })
        cl = out["보고서명"].map(classify)
        out["분류"], out["성격"] = cl.str[0], cl.str[1]
        out["정정"] = out["보고서명"].str.contains(r"^\[(?:기재)?정정\]|정정", regex=True).astype(int)
        p = ROOT / f"{y}.enc"
        old = C._read(p, COLS)
        if not old.empty:
            old["접수번호"] = old["접수번호"].astype(str)
            out = pd.concat([old, out], ignore_index=True)
        out = out.drop_duplicates("접수번호", keep="last").sort_values(["접수일", "종목코드"])
        C._write(p, out[COLS])
        n_all += len(out)
        top = out[out["분류"] != "기타"]["분류"].value_counts().head(6)
        print(f"[공시] {y}: {len(out)}건 · " + ", ".join(f"{k} {v}" for k, v in top.items()), file=sys.stderr)
    print(f"[공시 보관 완료] {n_all}건", file=sys.stderr)


if __name__ == "__main__":
    main()
