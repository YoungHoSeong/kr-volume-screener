"""
아침 브리핑 (평일 08:00 KST): 전일 종가 기준
  1) 보유 종목 — 규칙 기반 손절·익절 참고 상태
  2) 미보유 — 스크리너 후보 중 주가가 '진입 참고' 가격대 근처인 종목
  3) AI 한 줄 체크포인트 (게이트웨이 또는 Anthropic API, 선택)

보유 종목은 Actions 변수 HOLDINGS (대시보드에서 편집, 커밋 없음). 시크릿 HOLDINGS 가 있으면 그쪽 우선,
둘 다 없으면 레포의 holdings.txt. 한 줄에 한 종목:
    종목코드,매수가[,수량][,메모]
    예) 475150,31200,50,SK이터닉스
결과: results/morning/<YYYYMMDD>.json, results/morning/latest.json (results 는 암호화 보관)
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import screener as S

KST = timezone(timedelta(hours=9))
RESULTS = Path("results")
NEAR_BAND = 0.03          # 진입 참고가 ±3%
STRAT_FILES = [("pullback", "눌림목", "candidates_pullback.csv"), ("surge", "거래량 급증", "candidates.csv"),
               ("quiet", "조용한 매집", "candidates_quiet.csv"), ("dryup", "거래량 고갈 후 첫 증가", "candidates_dryup.csv"),
               ("reversal", "추세 전환", "candidates_reversal.csv"), ("shot", "슈팅 후 첫 눌림", "candidates_shot.csv")]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def nz(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) else x


def parse_holdings(text: str) -> list[dict]:
    out = []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        code = parts[0].zfill(6) if parts[0].isdigit() else parts[0]
        try:
            buy = float(parts[1].replace("_", ""))
        except (IndexError, ValueError):
            log(f"  보유 종목 형식 오류(무시): {line!r}")
            continue
        qty = None
        if len(parts) > 2 and parts[2]:
            try:
                qty = float(parts[2])
            except ValueError:
                qty = None
        out.append({"종목코드": code, "매수가": buy, "수량": qty, "메모": parts[3] if len(parts) > 3 else ""})
    return out


def holding_status(r: dict) -> tuple[str, str]:
    close, stop, tgt = r["종가"], r["무효화"], r.get("1차저항")
    if close <= stop:
        return "stop", "손절 참고선 이탈 — 규칙상 손절 검토"
    if close <= stop * 1.03:
        return "near_stop", "손절 참고선 3% 이내 — 주의"
    if tgt and close >= tgt * 0.98:
        return "target", "1차 저항 도달 — 규칙상 익절·분할 검토"
    if r.get("MA배열") == "역배열" and close < (r.get("MA20") or close):
        return "weak", "역배열·MA20 아래 — 추세 약화"
    return "hold", "규칙상 보유 유지 구간"


def evaluate_holdings(hold: list[dict], md: S.MarketData, base: str, cfg: S.Config) -> list[dict]:
    out = []
    start = (datetime.strptime(base, "%Y%m%d") - timedelta(days=420)).strftime("%Y%m%d")
    for h in hold:
        t = h["종목코드"]
        row = dict(h)
        try:
            row["종목명"] = md.name(t) or h.get("메모") or t
        except Exception:  # noqa: BLE001
            row["종목명"] = h.get("메모") or t
        try:
            hist = S.sanitize(md.history(start, base, t))
            if len(hist) < cfg.min_history:
                raise ValueError(f"이력 {len(hist)}일")
            m = S.compute_metrics(hist, cfg)
            tm = S.trend_metrics(hist)
            close = float(hist["종가"].iloc[-1])
            r = {"종가": close, **m, **tm}
            lv = S.price_levels(r)
            row.update({
                "기준일": hist.index[-1].strftime("%Y%m%d"), "종가": round(close),
                "전일대비": round(close / float(hist["종가"].iloc[-2]) - 1, 4),
                "수익률": round(close / h["매수가"] - 1, 4),
                "평가손익": round((close - h["매수가"]) * h["수량"]) if h.get("수량") else None,
                "무효화": lv["무효화"], "1차저항": lv["1차저항"], "진입참고": lv["진입참고"],
                "손절까지": round(lv["무효화"] / close - 1, 4),
                "저항까지": lv["저항까지_현재가"],
                "MA배열": m["MA배열"], "MA20": m["MA20"], "MA60": m["MA60"],
                "20일고점대비": tm.get("20일고점대비"), "수익률_5일": m["수익률_5일"], "수익률_20일": m["수익률_20일"],
            })
            row["상태"], row["상태설명"] = holding_status(row)
        except Exception as e:  # noqa: BLE001
            row["상태"], row["상태설명"] = "error", f"데이터 확인 불가 ({e})"
        out.append(row)
    order = {"stop": 0, "near_stop": 1, "target": 2, "weak": 3, "hold": 4, "error": 5}
    return sorted(out, key=lambda x: order.get(x["상태"], 9))


def near_entry(day_dir: Path, held: set[str], passed: list[str], verdicts: dict) -> list[dict]:
    rows = []
    for key, name, f in STRAT_FILES:
        p = day_dir / f
        if not p.exists() or p.stat().st_size <= 5:
            continue
        df = pd.read_csv(p, dtype={"종목코드": str})
        if "진입참고" not in df:
            continue
        for _, r in df.iterrows():
            close, entry, stop = r["종가"], nz(r.get("진입참고")), nz(r.get("무효화"))
            if r["종목코드"] in held or entry is None or stop is None or close <= stop:
                continue
            gap = close / entry - 1
            if abs(gap) <= NEAR_BAND:
                rows.append({
                    "전략": key, "전략명": name, "검증통과": key in passed, "판정": verdicts.get(key, ""),
                    "종목코드": r["종목코드"], "종목명": r["종목명"], "시장": r["시장"], "업종": nz(r.get("업종")),
                    "종가": int(close), "진입참고": int(entry), "진입참고대비": round(gap, 4), "무효화": int(stop),
                    "1차저항": nz(r.get("1차저항")), "손익비_진입참고": nz(r.get("손익비_진입참고")),
                    "총점": int(r["총점"]), "공시_리스크": nz(r.get("공시_리스크")),
                })
    rows.sort(key=lambda x: (not x["검증통과"], -(x["손익비_진입참고"] or 0)))
    return rows


def ai_comment(payload: dict) -> str | None:
    try:
        import ai_brief as A
    except Exception:  # noqa: BLE001
        return None
    system = ("너는 국내 주식 브리핑 보조다. 입력 JSON 의 수치만 써서 장 시작 전 체크포인트를 한국어 평문 5줄 이내로 쓴다. "
              "매수·매도를 권하지 말고 '확인할 것' 위주로. 보유 종목 중 손절·익절 참고 상태가 있으면 먼저 언급. "
              "검증 미통과 전략 종목은 그렇다고 밝힌다. 마지막 줄: 규칙 기반 참고이며 투자 권유가 아닙니다.")
    user = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
    try:
        if A.GW_URL and os.getenv("LLM_API_KEY"):
            return A.call_gateway(system, user, max_tokens=1200).strip()
        if os.getenv("ANTHROPIC_API_KEY"):
            resp = A.call_claude({"model": A.MODEL, "max_tokens": 1200, "system": system,
                                  "messages": [{"role": "user", "content": user}]})
            return "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
    except Exception as e:  # noqa: BLE001
        log(f"  AI 코멘트 실패: {e!r}")
    return None


def latest_day_dir() -> Path | None:
    days = sorted(p for p in RESULTS.iterdir() if p.is_dir() and p.name.isdigit() and len(p.name) == 8)
    return days[-1] if days else None


def main():
    now = datetime.now(KST)
    day_dir = latest_day_dir()
    if day_dir is None:
        raise SystemExit("results/ 에 스크리너 결과가 없습니다.")
    base = day_dir.name
    cfg = S.Config()
    text = os.getenv("HOLDINGS") or (Path("holdings.txt").read_text(encoding="utf-8")
                                       if Path("holdings.txt").exists() else "")
    hold = parse_holdings(text)
    log(f"[1] 기준일 {base} · 보유 {len(hold)}종목")

    verdicts, passed = {}, []
    try:
        import build_site
        summ = RESULTS / "backtest" / "summary.json"
        if summ.exists():
            verdicts, _, passed = build_site.verdicts(RESULTS / "backtest" / "signals.csv",
                                                      json.loads(summ.read_text(encoding="utf-8")))
    except Exception as e:  # noqa: BLE001
        log(f"  판정 로드 실패: {e!r}")

    holdings = []
    if hold:
        md = S.MarketData(cfg.request_sleep)
        # 보유 종목은 오늘까지 조회: 장중이면 네이버 일봉의 오늘 봉(현재가)이 포함된다
        holdings = evaluate_holdings(hold, md, now.strftime("%Y%m%d"), cfg)
        for h in holdings:
            if h.get("기준일") == now.strftime("%Y%m%d"):
                h["가격기준"] = f"{now:%m/%d %H:%M} 장중" if now.hour * 60 + now.minute < 15 * 60 + 30 else f"{now:%m/%d} 종가"
            elif h.get("기준일"):
                h["가격기준"] = f"{h['기준일'][4:6]}/{h['기준일'][6:]} 종가"
    near = near_entry(day_dir, {h["종목코드"] for h in hold}, passed, verdicts)
    log(f"[2] 진입 참고가 근처 {len(near)}종목")

    meta = json.loads((day_dir / "meta.json").read_text(encoding="utf-8"))
    brief_head = None
    ai = day_dir / "ai_brief.md"
    if ai.exists():
        lines = [ln for ln in ai.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
        brief_head = lines[0] if lines else None

    out = {
        "작성시각": now.isoformat(timespec="seconds"), "작성일": now.strftime("%Y%m%d"), "기준일": base,
        "시장_캘린더_경고": meta.get("시장_캘린더_경고", []),
        "전일_브리핑_요약": brief_head,
        "보유": holdings, "진입참고_근처": near,
        "검증통과_전략": passed,
        "규칙": {"손절 참고": "최근 20일 저점(무효화)", "익절 참고": "현재가 위 최근접 저항(1차저항)",
                 "진입 참고 근처": f"전일 종가가 진입 참고가 ±{int(NEAR_BAND * 100)}% 이내, 무효화선 위"},
    }
    out["AI"] = ai_comment({k: out[k] for k in ("기준일", "시장_캘린더_경고", "전일_브리핑_요약", "검증통과_전략")}
                           | {"보유": [{k: h.get(k) for k in ("종목명", "수익률", "상태설명", "손절까지", "저항까지")}
                                       for h in holdings],
                              "진입참고_근처": [{k: n[k] for k in ("종목명", "전략명", "검증통과", "진입참고대비",
                                                                "손익비_진입참고")} for n in near[:8]]})
    d = RESULTS / "morning"
    d.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(out, ensure_ascii=False, indent=1, default=str)
    (d / f"{out['작성일']}.json").write_text(txt, encoding="utf-8")
    (d / "latest.json").write_text(txt, encoding="utf-8")
    log(f"[완료] {d / 'latest.json'}")


if __name__ == "__main__":
    main()
