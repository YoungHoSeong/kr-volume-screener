"""차트 데이터 소급 생성: charts.json 이 없는 지난 날짜의 후보·관찰 종목 일봉을 만들어 넣는다.
스크리너를 다시 돌리지 않고, 그날 후보 CSV에 있는 종목만 그날까지의 일봉으로 계산한다(미래 데이터 없음).
사용: python charts_backfill.py [--days N]   (최근 N개 날짜, 기본 10)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

import charts as CH
import screener as S

RESULTS = Path("results")


def codes_of(d: Path) -> set[str]:
    out: set[str] = set()
    for f in d.glob("candidates*.csv"):
        try:
            df = pd.read_csv(f, dtype=str, encoding="utf-8-sig")
        except Exception:  # noqa: BLE001  빈 파일 등
            continue
        if "종목코드" in df:
            out |= {c.zfill(6) for c in df["종목코드"].dropna()}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=10)
    a = ap.parse_args()
    dirs = sorted((p for p in RESULTS.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}", p.name)), reverse=True)[:a.days]
    todo = [d for d in dirs if not (d / "charts.json").exists()]
    print(f"[차트 소급] 대상 {len(todo)}일: {', '.join(d.name for d in todo)}", file=sys.stderr)
    if not todo:
        return
    cfg = S.Config()
    md = S.MarketData(cfg.request_sleep)
    for d in todo:
        start = (datetime.strptime(d.name, "%Y%m%d") - timedelta(days=260)).strftime("%Y%m%d")
        ch = {}
        for t in sorted(codes_of(d)):
            try:
                h = md.history(start, d.name, t)
                if h.empty:
                    continue
                sr = CH.series(S.sanitize(h))
                if sr:
                    ch[t] = sr
            except Exception as e:  # noqa: BLE001
                print(f"  {d.name} {t} 실패: {type(e).__name__}", file=sys.stderr)
        (d / "charts.json").write_text(json.dumps(ch, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"  {d.name}: {len(ch)}종목", file=sys.stderr)


if __name__ == "__main__":
    main()
