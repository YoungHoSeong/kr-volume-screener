"""
9:30 시초 30분 돌파 관찰 (장중 단타 참고, 규칙 밖)

전날 밤 미국장에서 강했던 업종(반도체 등)과 스크리너 후보를 모아, 9:30 시점의
'첫 30분 고가·저가'(= 당일 고가·저가)를 본다.
  · 시가에 따라 사지 않는다 (7년 검증: 시가 추격 −15%, 지정가 대기 +25%)
  · 진입 = 첫 30분 고가 + 1호가 위 돌파 시 (스탑 지정가), 손절 = 첫 30분 저가, 당일 15:20 전 정리
  · 갭 +8% 이상, 시가 아래로 밀린 종목, 범위가 5% 넘게 넓은 종목, 거래대금이 적은 종목은 뺀다
분봉 검증 데이터가 없어 백테스트로 확인되지 않은 방식이다 → 비중 절반.

출력: results/<최신일>/ai_brief.md 맨 앞 (대시보드 AI 브리핑), results/morning/opening.json,
      /tmp/opening_telegram.txt (텔레그램). 로그에는 개수만 남긴다 (공개 저장소).
    python opening.py [--wait HH:MM] [--dry]
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

KST = timezone(timedelta(hours=9))
RESULTS = Path("results")
MARK = "<!-- opening -->"
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.naver.com/"}
MIN_VALUE = 5_000_000_000          # 9:30까지 거래대금 50억 이상
MAX_GAP, MAX_RANGE, NEAR = 0.08, 0.05, 0.015


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def tick(p: float) -> int:
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if p < lim:
            return t
    return 1000


def up_tick(p: float) -> int:
    t = tick(p)
    return int(math.floor(p / t) * t + t)


def num(x):
    if x is None:
        return None
    try:
        return float(str(x).replace(",", ""))
    except ValueError:
        return None


def fetch_quotes(codes: list[str]) -> dict[str, dict]:
    """네이버 실시간 시세 {코드: {이름, 현재, 시가, 고가, 저가, 전일, 거래대금, 일자}}"""
    out: dict[str, dict] = {}
    for i in range(0, len(codes), 20):                       # 1) 묶음 조회
        q = ",".join(codes[i:i + 20])
        try:
            r = requests.get(f"https://polling.finance.naver.com/api/realtime?query=SERVICE_ITEM:{q}", headers=UA, timeout=10)
            for d in r.json()["result"]["areas"][0]["datas"]:
                out[d["cd"]] = {"이름": d.get("nm"), "현재": num(d.get("nv")), "시가": num(d.get("ov")), "고가": num(d.get("hv")),
                                "저가": num(d.get("lv")), "전일": num(d.get("pcv")),
                                "거래대금": (num(d.get("aa")) or 0) * (1_000_000 if (num(d.get("aa")) or 0) < 1e9 else 1)}
        except Exception as e:  # noqa: BLE001
            log(f"  묶음 조회 실패: {type(e).__name__}")
        time.sleep(0.2)
    for c in [c for c in codes if c not in out]:              # 2) 종목별 조회
        try:
            r = requests.get(f"https://polling.finance.naver.com/api/realtime/domestic/stock/{c}", headers=UA, timeout=10)
            d = r.json()["datas"][0]
            out[c] = {"이름": d.get("stockName"), "현재": num(d.get("closePriceRaw") or d.get("closePrice")),
                      "시가": num(d.get("openPriceRaw") or d.get("openPrice")), "고가": num(d.get("highPriceRaw") or d.get("highPrice")),
                      "저가": num(d.get("lowPriceRaw") or d.get("lowPrice")),
                      "전일": None, "거래대금": (num(d.get("accumulatedTradingValueRaw")) or 0),
                      "일자": str(d.get("localTradedAt") or "")[:10].replace("-", "")}
            ch = num(d.get("compareToPreviousClosePriceRaw") or d.get("compareToPreviousClosePrice"))
            if ch is not None and out[c]["현재"]:
                sign = -1 if str((d.get("compareToPreviousPrice") or {}).get("code")) in ("4", "5") else 1
                out[c]["전일"] = out[c]["현재"] - sign * abs(ch)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.15)
    return out


def latest_day_dir() -> Path | None:
    ds = sorted(p for p in RESULTS.glob("2*") if p.is_dir())
    return ds[-1] if ds else None


def read(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, dtype={"종목코드": str}) if p.exists() and p.stat().st_size > 5 else pd.DataFrame()


def universe(day: Path) -> tuple[dict[str, dict], list[dict]]:
    """{코드: {출처, 그룹, 1차저항}} — 미국장 강세 업종·테마 종목 + 스크리너 후보"""
    import groups as G
    strong: list[dict] = []
    mj = RESULTS / "morning" / "latest.json"
    if mj.exists():
        m = json.loads(mj.read_text(encoding="utf-8"))
        strong = [s for s in (m.get("미장") or {}).get("섹터", []) if (s.get("등락") or 0) >= G.US_STRONG]
    kws = {s["그룹"]: kw for s in strong for g, _, kw in G.US_LINKS if g == s["그룹"]}
    u: dict[str, dict] = {}

    def add(code, src, grp=None, res=None):
        code = str(code).zfill(6)
        e = u.setdefault(code, {"출처": [], "그룹": grp, "1차저항": res})
        if src not in e["출처"]:
            e["출처"].append(src)
        e["그룹"] = e["그룹"] or grp
        e["1차저항"] = e["1차저항"] or res

    sm = read(day / "sector_members.csv")
    for _, r in sm.iterrows():
        for g, kw in kws.items():
            if any(k in str(r.get("업종키")) for k in kw):
                add(r["종목코드"], "미장강세 업종", g, num(r.get("1차저항")))
    th = read(day / "themes.csv")
    for _, r in th.iterrows():
        for g, kw in kws.items():
            if any(k in str(r.get("테마")) for k in kw):
                for c in re.findall(r"\((\d{6})\)", str(r.get("대장주"))):
                    add(c, "미장강세 테마", g)
    for f in sorted(day.glob("candidates*.csv")):
        df = read(f)
        for _, r in df.iterrows():
            g = (G.link_groups([str(r.get("업종") or ""), str(r.get("테마") or "")]) or [None])[0]
            add(r["종목코드"], "스크리너 후보", g, num(r.get("1차저항")))
    return u, strong


def judge(code: str, q: dict, meta: dict, strong_groups: dict) -> dict | None:
    o, h, l, c, p, v = (q.get(k) for k in ("시가", "고가", "저가", "현재", "전일", "거래대금"))
    if not all([o, h, l, c, p]) or v < MIN_VALUE:
        return None
    gap, rng = o / p - 1, (h - l) / l
    if gap >= MAX_GAP or gap < -0.02 or c < o or rng > MAX_RANGE or c < h * (1 - NEAR):
        return None
    entry, stop = up_tick(h), l
    risk = (entry - stop) / entry
    if risk <= 0.003:
        return None
    t1, t2 = entry * (1 + risk), entry * (1 + 2 * risk)
    res = meta.get("1차저항")
    if res and entry < res < t1:                     # 바로 위 저항이 1R보다 가까우면 먹을 폭이 작다
        return None
    gv = strong_groups.get(meta.get("그룹"))
    score = (2 if gv else 0) + (c - o) / o * 50 + math.log10(v / 1e9) - (h - c) / h * 100
    return {"종목코드": code, "종목명": q.get("이름"), "그룹": meta.get("그룹"), "미장등락": gv, "출처": ", ".join(meta["출처"]),
            "전일대비": round(c / p - 1, 4), "갭": round(gap, 4), "현재": c, "첫30분_고가": h, "첫30분_저가": l,
            "진입": entry, "손절": stop, "목표1": up_tick(t1), "목표2": up_tick(t2), "위험": round(risk, 4),
            "거래대금": v, "점수": round(score, 2)}


def won(x: float) -> str:
    return f"{x / 10000:,.1f}만 원"


def write(picks: list[dict], strong: list[dict], now: datetime, total: int, day: Path | None):
    head = f"## ⏱ 9:30 첫 30분 돌파 관찰 ({now:%m/%d %H:%M} 기준, 규칙 밖 단타)"
    us = ", ".join(f"{s['그룹']} {s['등락'] * 100:+.1f}%" for s in strong) or "강세 업종 없음"
    lines = [head, "", f"어젯밤 미국장 강세: {us} · 살펴본 종목 {total}개 → 조건 맞는 종목 {len(picks)}개", ""]
    if not picks:
        lines += ["**오늘은 첫 30분 돌파 자리가 없습니다.** 시초에 따라 사지 말고 기다리세요."]
    else:
        lines += ["**사는 방법:** 아래 '진입가'에 **스탑 지정가(돌파 시 매수)** 를 걸고, 안 닿으면 사지 않습니다. "
                  "손절가 이탈 시 바로 정리, 목표1에서 절반, 나머지는 목표2 또는 **15:20 전 전량 정리**. 비중은 평소 절반.", ""]
        for i, x in enumerate(picks, 1):
            r = x["위험"]
            lines += [f"**{i}. {x['종목명']}** ({x['종목코드']}) — {x['그룹'] or '후보'}"
                      + (f" · 미장 {x['미장등락'] * 100:+.1f}%" if x["미장등락"] else ""),
                      f"- 지금 {x['현재']:,.0f}원 (전일 대비 {x['전일대비'] * 100:+.1f}%, 갭 {x['갭'] * 100:+.1f}%)",
                      f"- 진입 {x['진입']:,}원 · 손절 {x['손절']:,.0f}원 · 목표1 {x['목표1']:,}원 · 목표2 {x['목표2']:,}원",
                      f"- 100만 원이면: 손절 시 **−{won(r * 1e6)}**, 목표1 **+{won(r * 1e6)}**, 목표2 **+{won(2 * r * 1e6)}**",
                      ""]
    lines += ["_분봉 검증이 안 된 방식(참고용). 시가 추격은 7년 검증에서 손실이었습니다._"]
    body = "\n".join(lines)
    tg = body.replace("**", "").replace("## ", "").replace("_", "")
    Path("/tmp/opening_telegram.txt").write_text(tg[:3800], encoding="utf-8")
    d = RESULTS / "morning"
    d.mkdir(parents=True, exist_ok=True)
    (d / "opening.json").write_text(json.dumps({"작성시각": now.isoformat(timespec="seconds"), "미장강세": strong,
                                                "살펴본종목": total, "후보": picks}, ensure_ascii=False, indent=1, default=str),
                                    encoding="utf-8")
    if day is not None:
        p = day / "ai_brief.md"
        old = p.read_text(encoding="utf-8") if p.exists() else ""
        old = re.sub(re.escape(MARK) + r".*?" + re.escape(MARK) + r"\n*", "", old, flags=re.S)
        p.write_text(f"{MARK}\n{body}\n{MARK}\n\n{old.lstrip()}", encoding="utf-8")


def main():
    args = sys.argv[1:]
    dry = "--dry" in args
    if "--wait" in args:
        hh, mm = map(int, args[args.index("--wait") + 1].split(":"))
        now = datetime.now(KST)
        t = now.replace(hour=hh, minute=mm, second=5, microsecond=0)
        if t > now:
            log(f"  {hh:02d}:{mm:02d} 까지 대기 {int((t - now).total_seconds())}초")
            time.sleep((t - now).total_seconds())
    now = datetime.now(KST)
    oj = RESULTS / "morning" / "opening.json"
    if not dry and "--force" not in args and oj.exists() and \
            json.loads(oj.read_text(encoding="utf-8")).get("작성시각", "")[:10] == now.strftime("%Y-%m-%d"):
        log("  오늘 이미 실행됨 — 생략 (--force 로 다시)")
        Path("/tmp/opening_telegram.txt").unlink(missing_ok=True)
        return
    day = latest_day_dir()
    if day is None:
        raise SystemExit("results/ 없음")
    u, strong = universe(day)
    codes = list(u)[:120]
    q = fetch_quotes(codes)
    log(f"[시세] 대상 {len(codes)} · 조회 {len(q)} · 미장강세 {len(strong)}")
    sg = {s["그룹"]: s["등락"] for s in strong}
    picks = sorted((x for c in codes if c in q for x in [judge(c, q[c], u[c], sg)] if x), key=lambda x: -x["점수"])[:6]
    log(f"[결과] 조건 통과 {len(picks)}종목")
    if dry:
        ok = sum(1 for v in q.values() if v.get("시가") and v.get("고가") and v.get("전일"))
        log(f"[점검] 시가·고가·전일 모두 읽힌 종목 {ok}/{len(q)}")
        return
    write(picks, strong, now, len(q), day)
    log("  ai_brief.md 맨 앞 · opening.json · 텔레그램 문구 작성")


if __name__ == "__main__":
    main()
