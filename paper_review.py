"""
가상매매 계좌 매매 복기 — 왜 빨리 들어가고 빨리 손절됐나 (집계만 로그에, 종목명은 남기지 않음)

각 체결 건마다
  진입: 신호일 → 체결일 걸린 날, 신호 종가 대비 체결가, 체결가가 20일선에서 얼마나 위/아래, 그날 코스피 국면
  손절: 처음 계획 손절폭, 실제 적용된 손절폭(체결 뒤 좁힌 값), 체결일 저가로 좁혀졌는지, 체결 후 며칠 만에 손절
  손절 뒤: 5·10·20거래일 뒤 종가가 손절가 대비 몇 %, 체결가를 다시 넘었는지, 20일선 위에 있는지 (= 털리고 오른 건지)
결과: results/paper/review.json (암호화 저장) · 로그에는 건수·평균만.
    python paper_review.py ["계좌 이름"]
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

PAPER = Path("results/paper")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def main():
    import screener as S
    acct = sys.argv[1] if len(sys.argv) > 1 else "섹터·테마 기준"
    led = pd.read_csv(PAPER / "ledger.csv", dtype=str)
    if "계좌" in led:
        led = led[led["계좌"] == acct]
    f = led[led["체결가"].notna()].copy()
    for c in ("체결가", "청산가", "손절", "현재손절", "신호종가", "진입", "수익률"):
        if c in f:
            f[c] = pd.to_numeric(f[c], errors="coerce")
    log(f"[복기] {acct} 주문 {len(led)} · 체결 {len(f)} · 청산 {int(f['청산일'].notna().sum())}")
    md = S.MarketData(S.Config().request_sleep)
    today = datetime.now().strftime("%Y%m%d")
    rows = []
    for _, r in f.iterrows():
        t, d0 = r["종목코드"].zfill(6), r["체결일"]
        st = (datetime.strptime(d0, "%Y%m%d") - timedelta(days=80)).strftime("%Y%m%d")
        try:
            h = S.sanitize(md.history(st, today, t))
        except Exception:  # noqa: BLE001
            continue
        if h is None or h.empty:
            continue
        h.index = [x.strftime("%Y%m%d") if hasattr(x, "strftime") else str(x) for x in h.index]
        c = h["종가"].astype(float)
        ma20 = c.rolling(20).mean()
        atr = (h["고가"].astype(float) - h["저가"].astype(float)).rolling(14).mean()
        e = float(r["체결가"])
        i0 = h.index.get_indexer([d0])[0] if d0 in h.index else None
        if i0 is None or i0 < 0:
            continue
        sig_d = r.get("신호일")
        gap = (h.index.get_indexer([sig_d])[0] if sig_d in h.index else i0)
        plan_stop, cur_stop = r.get("손절"), r.get("현재손절")
        row = {"체결까지_거래일": int(i0 - gap) if gap is not None and gap >= 0 else None,
               "신호종가대비_체결": (e / float(r["신호종가"]) - 1) if pd.notna(r.get("신호종가")) else None,
               "체결가_20일선대비": e / float(ma20.iloc[i0]) - 1 if np.isfinite(ma20.iloc[i0]) else None,
               "국면": r.get("국면"), "계획손절폭": (e - plan_stop) / e if pd.notna(plan_stop) else None,
               "적용손절폭": (e - cur_stop) / e if pd.notna(cur_stop) else None,
               "ATR_비율": float(atr.iloc[i0]) / e if np.isfinite(atr.iloc[i0]) else None,
               "청산사유": r.get("청산사유"), "수익률": r.get("수익률")}
        if pd.notna(r.get("청산일")) and r["청산일"] in h.index:
            j = h.index.get_loc(r["청산일"])
            x = float(r["청산가"])
            row["보유일"] = int(j - i0)
            for n in (5, 10, 20):
                if j + n < len(c):
                    row[f"청산후{n}일"] = float(c.iloc[j + n]) / x - 1
            after = c.iloc[j + 1:j + 21]
            row["청산후_체결가_회복"] = bool((after > e).any()) if len(after) else None
            row["지금_20일선위"] = bool(c.iloc[-1] > ma20.iloc[-1]) if np.isfinite(ma20.iloc[-1]) else None
            row["청산후_경과일"] = int(len(c) - 1 - j)
        rows.append(row)
    D = pd.DataFrame(rows)
    if D.empty:
        log("[복기] 분석할 체결 없음")
        return

    def m(k):
        v = pd.to_numeric(D.get(k), errors="coerce").dropna() if k in D else pd.Series(dtype=float)
        return (round(float(v.mean()), 4), round(float(v.median()), 4), int(len(v))) if len(v) else None

    stop = D[D["청산사유"].fillna("").str.contains("손절")]
    agg = {"체결": len(D), "손절": len(stop),
           "국면": D["국면"].value_counts().to_dict(),
           **{k: m(k) for k in ("체결까지_거래일", "신호종가대비_체결", "체결가_20일선대비", "계획손절폭", "적용손절폭", "ATR_비율",
                                "보유일", "청산후5일", "청산후10일", "청산후20일", "수익률")},
           "손절건_보유일_중앙": float(pd.to_numeric(stop.get("보유일"), errors="coerce").median()) if len(stop) else None,
           "손절건_적용손절폭_대_ATR": round(float((pd.to_numeric(stop["적용손절폭"], errors="coerce") /
                                              pd.to_numeric(stop["ATR_비율"], errors="coerce")).median()), 2) if len(stop) else None,
           "손절후_체결가_회복_비율": round(float(stop["청산후_체결가_회복"].dropna().mean()), 3) if len(stop) and "청산후_체결가_회복" in stop else None,
           "손절후_지금_20일선위_비율": round(float(stop["지금_20일선위"].dropna().mean()), 3) if len(stop) and "지금_20일선위" in stop else None,
           "청산사유": D["청산사유"].value_counts().to_dict()}
    for k, v in agg.items():
        log(f"[복기] {k}: {v}")
    PAPER.mkdir(parents=True, exist_ok=True)
    (PAPER / "review.json").write_text(json.dumps({"계좌": acct, "집계": agg, "건별": D.to_dict("records")},
                                                  ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
