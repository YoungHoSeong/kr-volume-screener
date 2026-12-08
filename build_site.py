"""
results/<기준일>/ 들을 모아 GitHub Pages 용 site/data.json 생성

    python build_site.py            # site/ 에 data.json 작성 (index.html 은 레포에 고정)
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

RESULTS = Path("results")
SITE = Path("site")
KEEP_DAYS = 120          # 최근 N거래일만 페이지에 노출

CATS = [("거래량배수", "거래량 부족"), ("5일 누적", "5일 상승 과다"), ("20일 누적", "20일 상승 과다"),
        ("테마성", "테마성 급등"), ("최근 5일 내", "5일 내 급등일"), ("52주", "52주 신고가 근접"),
        ("신규상장", "이력 부족"), ("시세 없음", "거래정지 등")]


def clean(v):
    if v is None:
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if hasattr(v, "item"):
        v = v.item()
        return None if isinstance(v, float) and math.isnan(v) else v
    return v


def read_csv(p: Path) -> pd.DataFrame:
    if not p.exists() or p.stat().st_size <= 5:
        return pd.DataFrame()
    return pd.read_csv(p, dtype={"종목코드": str})


def main():
    days = []
    for d in sorted((p for p in RESULTS.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}", p.name)), reverse=True)[:KEEP_DAYS]:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        cand = read_csv(d / "candidates.csv")
        exc = read_csv(d / "excluded.csv")
        summary = {}
        if not exc.empty:
            for r in exc["사유"]:
                k = next((v for key, v in CATS if key in r), "기타")
                summary[k] = summary.get(k, 0) + 1
        days.append({
            "date": d.name,
            "meta": meta,
            "candidates": [{k: clean(v) for k, v in row.items()} for row in cand.to_dict("records")],
            "excluded_summary": dict(sorted(summary.items(), key=lambda x: -x[1])),
        })
    SITE.mkdir(exist_ok=True)
    kst = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
    (SITE / "data.json").write_text(json.dumps({"generated": kst, "days": days}, ensure_ascii=False), encoding="utf-8")
    print(f"site/data.json: {len(days)}일")


if __name__ == "__main__":
    main()
