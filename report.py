"""
screener.py 결과 → 마크다운 리포트 + 텔레그램 알림

    python report.py out/20261208            # report.md 생성 (GitHub 요약에 사용)
    TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python report.py out/20261208 --telegram
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pandas as pd


def won(x) -> str:
    if x is None or pd.isna(x):
        return "확인 불가"
    return f"{x / 1e8:+,.0f}억"


def lv(x) -> str:
    return "-" if x is None or pd.isna(x) else f"{int(x):,}"


CATS = [("거래량배수", "거래량 부족"), ("5일 누적", "5일 상승 과다"), ("20일 누적", "20일 상승 과다"),
        ("테마성", "테마성 급등"), ("최근 5일 내", "5일 내 급등일"), ("52주", "52주 신고가 근접"),
        ("신규상장", "이력 부족"), ("시세 없음", "거래정지 등")]


def cat(reason: str) -> str:
    return next((v for k, v in CATS if k in reason), "기타")


def pct(x) -> str:
    return "확인 불가" if x is None or pd.isna(x) else f"{x:+.1%}"


def load(d: Path):
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    cand = pd.read_csv(d / "candidates.csv", dtype={"종목코드": str}) if (d / "candidates.csv").stat().st_size > 5 else pd.DataFrame()
    exc = pd.read_csv(d / "excluded.csv", dtype={"종목코드": str}) if (d / "excluded.csv").stat().st_size > 5 else pd.DataFrame()
    return meta, cand, exc


def markdown(meta, cand, exc) -> str:
    L = [f"# 거래량 급증 초기 종목 — 기준일 {meta['기준일']}", ""]
    if meta["시장_캘린더_경고"]:
        L += ["> ⚠️ " + " · ".join(meta["시장_캘린더_경고"]) + " — 이벤트성 거래량 가능성", ""]
    if cand.empty:
        L += ["**조건 충족 종목 없음**", ""]
    else:
        L += ["| 등급 | 종목 | 시장 | 총점 | 거래량배수 | 등락률 | 5일/20일 | 외국인5일 | 기관5일 | 공시 |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for _, r in cand.iterrows():
            L.append(f"| {r['제안등급']} | {r['종목명']}({r['종목코드']}) | {r['시장']} | {r['총점']} | "
                     f"{r['거래량배수']:.1f}x | {r['등락률']:+.2f}% | {pct(r['수익률_5일'])}/{pct(r['수익률_20일'])} | "
                     f"{won(r.get('외국인_5일'))} | {won(r.get('기관합계_5일'))} | {r.get('공시_리스크') or '-'} |")
        L.append("")
        L += ["## 종목별 레벨", ""]
        for _, r in cand.iterrows():
            L.append(f"- **{r['종목명']}** 종가 {r['종가']:,} · 매물대지지 {lv(r.get('매물대_지지'))} "
                     f"/ 20일저점 {lv(r['최근20일저점'])} · 매물대저항 {lv(r.get('매물대_저항'))} / 박스상단 {lv(r['20일_박스상단'])} "
                     f"· MA {r['MA배열']} · 종가위치 {r['종가위치_당일range']}")
        L.append("")
    if not exc.empty:
        kinds = exc["사유"].map(cat).value_counts()
        L += ["## 제외 사유", "", ", ".join(f"{k} {v}건" for k, v in kinds.items()), ""]
    L += [f"출처: {', '.join(f'{k}={v}' for k, v in meta['출처'].items())}", "",
          "_공개 데이터 기반 스크리닝 결과이며 투자 권유가 아닙니다._"]
    return "\n".join(L)


def telegram_text(meta, cand) -> str:
    head = f"📊 거래량 급증 스크리너 {meta['기준일']}"
    if meta["시장_캘린더_경고"]:
        head += "\n⚠️ " + " · ".join(meta["시장_캘린더_경고"])
    if cand.empty:
        return head + "\n\n조건 충족 종목 없음"
    lines = [head, ""]
    for _, r in cand.head(10).iterrows():
        lines.append(f"[{r['제안등급']}] {r['종목명']} {r['종목코드']} · {r['총점']}점\n"
                     f"  {r['종가']:,}원 {r['등락률']:+.2f}% · 거래량 {r['거래량배수']:.1f}x\n"
                     f"  외 {won(r.get('외국인_5일'))} / 기 {won(r.get('기관합계_5일'))} (5일)"
                     + (f"\n  공시: {r['공시_리스크']}" if isinstance(r.get('공시_리스크'), str) and r['공시_리스크'] and '확인 불가' not in r['공시_리스크'] else ""))
    if len(cand) > 10:
        lines.append(f"\n외 {len(cand) - 10}종목은 GitHub 결과 참고")
    return "\n".join(lines)[:4000]


def send_telegram(text: str) -> None:
    import requests
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("텔레그램 시크릿 없음 — 전송 생략", file=sys.stderr)
        return
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "disable_web_page_preview": True}, timeout=15)
    r.raise_for_status()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", nargs="?", help="out/<기준일> (생략 시 out/ 아래 최신)")
    ap.add_argument("--telegram", action="store_true")
    a = ap.parse_args()
    d = Path(a.dir) if a.dir else sorted(p for p in Path("out").iterdir() if p.is_dir())[-1]
    meta, cand, exc = load(d)
    md = markdown(meta, cand, exc)
    (d / "report.md").write_text(md, encoding="utf-8")
    print(md)
    if a.telegram:
        send_telegram(telegram_text(meta, cand))


if __name__ == "__main__":
    main()
