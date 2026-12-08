"""
screener.py 결과 → 마크다운 리포트 + 텔레그램 알림 (전략 3종)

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

PAGE_URL = "https://younghoseong.github.io/kr-volume-screener/"
ORDER = [("surge", "거래량 급증", "candidates.csv"),
         ("quiet", "조용한 매집", "candidates_quiet.csv"),
         ("dryup", "거래량 고갈 후 첫 증가", "candidates_dryup.csv")]

CATS = [("거래량배수", "거래량 부족"), ("5일 누적", "5일 상승 과다"), ("20일 누적", "20일 상승 과다"),
        ("테마성", "테마성 급등"), ("최근 5일 내", "5일 내 급등일"), ("52주", "52주 신고가 근접"),
        ("신규상장", "이력 부족"), ("시세 없음", "거래정지 등"), ("데이터 이상", "데이터 이상")]


def nz(x) -> bool:
    return x is not None and not (isinstance(x, float) and pd.isna(x))


def won(x) -> str:
    if not nz(x):
        return "확인 불가"
    v = x / 1e8
    if abs(v) < 0.05:
        return "0억"
    return f"{v:+,.1f}억" if abs(v) < 10 else f"{v:+,.0f}억"


def pct(x) -> str:
    return f"{x:+.1%}" if nz(x) else "확인 불가"


def lv(x) -> str:
    return f"{int(x):,}" if nz(x) else "-"


def cat(reason: str) -> str:
    return next((v for k, v in CATS if k in reason), "기타")


def read(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, dtype={"종목코드": str}) if p.exists() and p.stat().st_size > 5 else pd.DataFrame()


def load(d: Path):
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    cands = {k: read(d / f) for k, _, f in ORDER}
    exc = read(d / "excluded.csv")
    return meta, cands, exc


def key_line(k: str, r) -> str:
    if k == "surge":
        return f"거래량 {r['거래량배수']:.1f}x · 5일 {pct(r['수익률_5일'])} · 외 {won(r.get('외국인_5일'))} / 기 {won(r.get('기관합계_5일'))}(5일)"
    if k == "quiet":
        return (f"합산순매수 {int(r['합산순매수_연속일'])}일 연속 · 10일 {won(r.get('합산순매수_10일'))} "
                f"(시총 {r['합산순매수_10일_시총비']:.2%}) · 박스폭 {r['20일_박스폭']:.1%}")
    return (f"거래량 {r['거래량배수']:.1f}x · 고갈 {r['거래량_20대120']:.2f} · "
            f"BB폭 하위 {r['BB폭_분위']:.0%} · {'양봉' if r['양봉여부'] else '음봉'}")


def markdown(meta, cands, exc) -> str:
    L = [f"# 초기 수급 스크리너 — 기준일 {meta['기준일']}", "", f"대시보드: {PAGE_URL}?d={meta['기준일']}", ""]
    if meta["시장_캘린더_경고"]:
        L += ["> ⚠️ " + " · ".join(meta["시장_캘린더_경고"]) + " — 이벤트성 거래량 가능성", ""]
    strat = meta.get("전략", {})
    for k, name, _ in ORDER:
        df = cands[k]
        L += [f"## {name} ({len(df)})", ""]
        if df.empty:
            L += ["조건 충족 종목 없음", ""]
        else:
            L += ["| 등급 | 종목 | 총점 | 종가 | 등락률 | 핵심 지표 | 공시 |", "|---|---|---|---|---|---|---|"]
            for _, r in df.iterrows():
                L.append(f"| {r['제안등급']} | {r['종목명']}({r['종목코드']}) {r['시장']} | {r['총점']} | {r['종가']:,} | "
                         f"{r['등락률']:+.2f}% | {key_line(k, r)} | {r.get('공시_리스크') if nz(r.get('공시_리스크')) else '-'} |")
            L.append("")
        if k == "surge" and not exc.empty:
            kinds = exc["사유"].map(cat).value_counts()
            L += ["제외: " + ", ".join(f"{a} {b}건" for a, b in kinds.items()), ""]
        elif strat.get(k, {}).get("제외요약"):
            L += ["제외: " + ", ".join(f"{a} {b}건" for a, b in strat[k]["제외요약"].items()), ""]
    L += [f"출처: {', '.join(f'{k}={v}' for k, v in meta['출처'].items())}", "",
          "_공개 데이터 기반 스크리닝 결과이며 투자 권유가 아닙니다._"]
    return "\n".join(L)


def telegram_text(meta, cands) -> str:
    lines = [f"📊 초기 수급 스크리너 {meta['기준일']}"]
    if meta["시장_캘린더_경고"]:
        lines.append("⚠️ " + " · ".join(meta["시장_캘린더_경고"]))
    for k, name, _ in ORDER:
        df = cands[k]
        lines += ["", f"■ {name} {len(df)}종목"]
        for _, r in df.head(5).iterrows():
            lines.append(f"[{r['제안등급']}] {r['종목명']} {r['종목코드']} · {r['총점']}점 · "
                         f"{r['종가']:,}원 {r['등락률']:+.2f}%\n  {key_line(k, r)}")
        if len(df) > 5:
            lines.append(f"  외 {len(df) - 5}종목")
    lines += ["", f"{PAGE_URL}?d={meta['기준일']}"]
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
    meta, cands, exc = load(d)
    md = markdown(meta, cands, exc)
    (d / "report.md").write_text(md, encoding="utf-8")
    print(md)
    if a.telegram:
        send_telegram(telegram_text(meta, cands))


if __name__ == "__main__":
    main()
