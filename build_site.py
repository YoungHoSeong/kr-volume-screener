"""
results/<기준일>/ 들을 모아 GitHub Pages 용 site/data.json 생성

    python build_site.py            # site/ 에 data.json 작성 (index.html 은 레포에 고정)
"""
from __future__ import annotations

import json
import os
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import regime as RG

RESULTS = Path("results")
SITE = Path("site")
KEEP_DAYS = 120          # 최근 N거래일만 페이지에 노출

CATS = [("거래량배수", "거래량 부족"), ("5일 누적", "5일 상승 과다"), ("20일 누적", "20일 상승 과다"),
        ("테마성", "테마성 급등"), ("최근 5일 내", "5일 내 급등일"), ("52주", "52주 신고가 근접"),
        ("신규상장", "이력 부족"), ("시세 없음", "거래정지 등"), ("데이터 이상", "데이터 이상")]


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


STRATS = [("surge", "candidates.csv"), ("quiet", "candidates_quiet.csv"), ("dryup", "candidates_dryup.csv"),
          ("reversal", "candidates_reversal.csv"), ("pullback", "candidates_pullback.csv"),
          ("shot", "candidates_shot.csv"), ("shotwatch", "candidates_shotwatch.csv"), ("bottom", "candidates_bottom.csv"),
          ("forming", "candidates_forming.csv"), ("wick", "candidates_wick.csv")]


def records(df: pd.DataFrame) -> list[dict]:
    return [{k: clean(v) for k, v in row.items()} for row in df.to_dict("records")]


def load_tickers() -> list:
    """보유 종목 검색용 [코드, 이름, 시장] 목록: 최신 결과의 tickers.csv, 없으면 pykrx 로 조회"""
    for d in sorted((p for p in RESULTS.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}", p.name)), reverse=True):
        f = d / "tickers.csv"
        if f.exists():
            df = pd.read_csv(f, dtype={"종목코드": str})
            return df[["종목코드", "종목명", "시장"]].values.tolist()
    if not (os.getenv("KRX_ID") and os.getenv("KRX_PW")):
        return []
    try:
        from pykrx import stock
        out = []
        for mkt in ("KOSPI", "KOSDAQ"):
            for t in stock.get_market_ticker_list(market=mkt):
                out.append([t, stock.get_market_ticker_name(t), mkt])
        return out
    except Exception as e:  # noqa: BLE001
        print(f"종목 목록 조회 실패: {e!r}")
        return []


def verdicts(sig_path: Path, bt: dict):
    """20일 기준선 대비 초과수익과 월별 일관성으로 전략별 판정"""
    msgs, monthly, passed = {}, {}, []
    sig = pd.read_csv(sig_path, dtype={"종목코드": str}) if sig_path.exists() else pd.DataFrame()
    for key, v in (bt.get("전략") or {}).items():
        x = sig[sig["전략"] == key].dropna(subset=["수익률_20일", "기준선_20일"]) if not sig.empty else sig
        st = (v or {}).get("20일")
        if x is None or len(x) < 30 or not st:
            msgs[key] = "표본 부족 — 판정 보류"
            continue
        ex = x["수익률_20일"] - x["기준선_20일"]
        m = ex.groupby(x["날짜"].astype(str).str[:6]).mean()
        ratio = round(float((m > 0).mean()), 2)
        monthly[key] = ratio
        b, idx = st["기준선대비"], st["지수대비"]
        if b is not None and b > 0.005 and ratio >= 0.6:
            passed.append(key)
            msgs[key] = (f"✅ 검증 통과 — 20일 기준 같은 날 무작위 선택보다 평균 {b:+.1%}, "
                         f"월별 {int(ratio * 100)}%가 우위. 다만 지수 대비 {idx:+.1%}로 지수 보유보다는 못했습니다.")
        elif b is not None and b < -0.005:
            msgs[key] = (f"❌ 검증 미통과 — 무작위 선택보다 평균 {b:+.1%}, 월별 우위 {int(ratio * 100)}%. "
                         f"이 신호만으로 매수하는 것은 과거에 불리했습니다.")
        else:
            msgs[key] = f"⚠️ 효과 불분명 — 무작위 선택 대비 {b:+.1%}, 월별 우위 {int(ratio * 100)}%."
    return msgs, monthly, passed


def main():
    days = []
    for d in sorted((p for p in RESULTS.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}", p.name)), reverse=True)[:KEEP_DAYS]:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        exc = read_csv(d / "excluded.csv")
        surge_ex = {}
        if not exc.empty:
            for r in exc["사유"]:
                k = next((v for key, v in CATS if key in r), "기타")
                surge_ex[k] = surge_ex.get(k, 0) + 1
        strat_meta = meta.get("전략", {})
        strategies = {}
        for key, fname in STRATS:
            p = d / fname
            strategies[key] = {
                "available": p.exists(),             # 전략 추가 이전 날짜는 False
                "candidates": records(read_csv(p)),
                "excluded_summary": dict(sorted(surge_ex.items(), key=lambda x: -x[1])) if key == "surge"
                else (strat_meta.get(key, {}).get("제외요약") or {}),
            }
        ai = d / "ai_brief.md"
        smp = d / "sector_members.csv"
        sp = d / "sectors.csv"
        days.append({"date": d.name, "meta": meta, "strategies": strategies,
                     "sectors": records(read_csv(sp)) if sp.exists() else None,
                     "ai_brief": ai.read_text(encoding="utf-8") if ai.exists() else None,
                     "sector_members": records(read_csv(smp)) if smp.exists() else None,
                     "leaders": records(read_csv(d / "leaders.csv")) if (d / "leaders.csv").exists() else None,
                     "themes": records(read_csv(d / "themes.csv")) if (d / "themes.csv").exists() else None,
                     "kq150": records(read_csv(d / "kq150_drawdown.csv")) if (d / "kq150_drawdown.csv").exists() else None,
                     "charts": json.loads((d / "charts.json").read_text(encoding="utf-8")) if (d / "charts.json").exists() else None})
    SITE.mkdir(exist_ok=True)
    kst = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
    bt_path = RESULTS / "backtest" / "summary.json"
    backtest = json.loads(bt_path.read_text(encoding="utf-8")) if bt_path.exists() else None
    pt = RESULTS / "backtest" / "portfolio_trades.csv"
    if backtest is not None and pt.exists():
        trd = pd.read_csv(pt, dtype={"종목코드": str, "신호일": str, "매수일": str, "매도일": str})
        backtest["포트폴리오_거래"] = json.loads(trd.sort_values("매수일", ascending=False).to_json(orient="records", force_ascii=False))
    if backtest:
        backtest["판정"], backtest["월별양수비율"], backtest["통과"] = verdicts(RESULTS / "backtest" / "signals.csv", backtest)
    gh_token = os.getenv("DASHBOARD_GH_TOKEN") or None
    try:
        my_seed = int(str(os.getenv("MY_SEED") or "").replace(",", "")) or None   # 내 시드 (Actions 변수 SEED)
    except ValueError:
        my_seed = None   # vault.py site 단계에서 통째로 암호화됨
    tickers = load_tickers()
    tp = RESULTS / "tracking" / "summary.json"
    tracking = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else None
    paper = None
    pp = RESULTS / "paper" / "summary.json"
    if pp.exists():
        paper = json.loads(pp.read_text(encoding="utf-8"))
        lp = RESULTS / "paper" / "ledger.csv"
        if lp.exists():                                  # 전체 장부: 대시보드에서 CSV 로 내려받아 따로 집계
            paper["장부"] = json.loads(read_csv(lp).to_json(orient="records", force_ascii=False))
    mp = RESULTS / "morning" / "latest.json"
    morning = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else None
    lab = json.loads((RESULTS / "lab" / "summary.json").read_text(encoding="utf-8")) if (RESULTS / "lab" / "summary.json").exists() else None
    data_status = json.loads((RESULTS / "data_status.json").read_text(encoding="utf-8")) if (RESULTS / "data_status.json").exists() else None
    (SITE / "data.json").write_text(json.dumps({"generated": kst, "days": days, "backtest": backtest, "lab": lab, "data_status": data_status, "morning": morning, "tracking": tracking, "paper": paper,
                                                "gh_token": gh_token, "tickers": tickers, "my_seed": my_seed,
                                                "매수패턴": list(RG.BUY_PATTERNS), "국면대응": RG.PLAYBOOK_TEXT},
                                               ensure_ascii=False), encoding="utf-8")
    print(f"site/data.json: {len(days)}일 · 종목 목록 {len(tickers)}개")


if __name__ == "__main__":
    main()
