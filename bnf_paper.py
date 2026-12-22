"""
급락 투매(BNF) 계좌 — 12/23부터 운영 규칙 B의 하락장 매수분(국면별 기법 전환 검증 regime_lab.py: 7년 +180%, 운영만 +44%).

규칙 (운영 규칙이 아닌 관찰용 계좌)
- 신호: 코스피가 하락장(종가 < 60일선, 20일선 < 60일선)인 날, 평소(직전 20일) 거래대금 50억 이상 보통주 중
        종가가 25일선보다 30% 이상 아래인 종목. 빈 자리만큼 가장 많이 빠진 순.
- 매수: 다음 거래일 시가, 종목당 총자산의 1/6, 최대 6종목.
- 손절: 체결가 −15% (장중, 시가가 그 아래면 시가).
- 매도: 종가가 25일선 이상이면 다음 거래일 시가, 아니면 5거래일 보유 후 다음 거래일 시가.
- 비용 왕복 0.3%. 7년 검증: +186% · 최대 낙폭 −33%, 수익은 급락장(2020, 2026)에 몰림.

전종목 일봉(KRX 원본가)은 results/paper/bnf_px.csv 에 쌓는다(결과와 함께 암호화). 액면분할 등으로 가격이
끊긴 종목은 25일 안에 기준가 변경이 있으면 신호에서 뺀다. 최근 3일 안에 거래정지(거래량 0)가 있던 종목도 뺀다. 장부는 매번 처음부터 다시 계산한다.
로그에는 개수만 (공개 저장소).
    python bnf_paper.py
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import paper as P

NAME = "급락 투매(BNF)"
START = "20261214"                  # 첫 신호일
BAND, STOP, SLOTS, HOLD, MIN_VAL = -0.30, -0.15, 6, 5, 5e9
# 12/23 운영 규칙 B 채택: 하락장 매수분. 실전 기록이 쌓일 때까지 종목당 1/12 (그 전 기록은 1/6)
B_FROM, B_WEIGHT = "20261223", 1 / 12


def weight(d: str) -> float:
    return B_WEIGHT if d >= B_FROM else 1 / SLOTS
PX = P.PAPER / "bnf_px.csv"
COST = P.COST


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def update_px(md, cal: list[str]) -> pd.DataFrame:
    old = pd.read_csv(PX, dtype={"종목코드": str, "날짜": str}) if PX.exists() else pd.DataFrame()
    if len(old) and "거래량" not in old:          # 12/15 이전 캐시엔 거래량이 없다 → 다시 받는다(거래정지 판별용)
        old = pd.DataFrame()
    have = set(old["날짜"]) if len(old) else set()
    parts, n = [old] if len(old) else [], 0
    for d in cal:
        if d in have:
            continue
        for mkt in ("KOSPI", "KOSDAQ"):
            try:
                s = md.snapshot(d, mkt)
            except Exception as e:  # noqa: BLE001
                log(f"  시세 실패 {d} {mkt}: {type(e).__name__}")
                continue
            if s is None or s.empty:
                continue
            s = s.reset_index().rename(columns={"티커": "종목코드"})
            s["종목코드"] = s["종목코드"].astype(str).str.zfill(6)
            s["날짜"], s["시장"] = d, mkt
            parts.append(s[["날짜", "종목코드", "시장", "시가", "고가", "저가", "종가", "거래량", "거래대금", "등락률"]])
            n += 1
    px = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    if len(px):
        px = px[px["날짜"] >= cal[0]].drop_duplicates(["날짜", "종목코드"], keep="last")
        px.to_csv(PX, index=False, encoding="utf-8-sig")
    log(f"[BNF 계좌] 전종목 일봉 {px['날짜'].nunique() if len(px) else 0}일 (새로 받은 시장·일 {n})")
    return px


def replay(px: pd.DataFrame, cal: list[str], down: dict, names) -> tuple[pd.DataFrame, pd.DataFrame]:
    W = {c: px.pivot(index="날짜", columns="종목코드", values=c).reindex(cal).astype(float)
         for c in ("시가", "고가", "저가", "종가", "거래량", "거래대금", "등락률")}
    c = W["종가"]
    ma25 = c.rolling(25, min_periods=25).mean()
    val20 = W["거래대금"].rolling(20, min_periods=15).mean().shift(1)
    # 기준가 변경(분할·병합·감자) 감지: 종가/전일종가 와 등락률이 1.5% 넘게 어긋나면 25일 동안 신호 제외
    brk = ((c / c.shift(1)) / (1 + W["등락률"] / 100) - 1).abs() > 0.015
    brk25 = brk.rolling(25, min_periods=1).max().astype(bool)
    common = [t for t in c.columns if t.endswith("0")]
    # 거래정지: 그날 거래량 0 또는 시가 0 → 신호에서 뺀다 (정지 종목은 실제로 살 수 없다)
    halted = (W["거래량"].fillna(0) <= 0) | (W["시가"].fillna(0) <= 0)
    halted3 = halted.rolling(3, min_periods=1).max().astype(bool)
    cash, pos, pend, rows, curve = float(P.CAPITAL), {}, [], [], []
    o, h, l_ = W["시가"], W["고가"], W["저가"]
    seq = 0
    for i, d in enumerate(cal):
        if d < START:
            continue
        # 1) 시가: 어제 결정한 매도 → 어제 신호 매수
        for t in [t for t, p in pos.items() if p.get("sell")]:
            p = pos.pop(t)
            x = o.at[d, t] if np.isfinite(o.at[d, t]) else c[t].loc[:d].dropna().iloc[-1]
            p["row"].update(상태="청산", 청산일=d, 청산가=round(x, 2), 청산사유=p["sell"])
            cash += p["q"] * x * (1 - COST / 2)
        for t, row in pend:
            if t in pos or len(pos) >= SLOTS:
                row.update(상태="건너뜀", 사유="빈 자리 없음")
                continue
            e = o.at[d, t] if t in o.columns else np.nan
            if not np.isfinite(e) or e <= 0 or not (W["거래량"].at[d, t] > 0):
                row.update(상태="미체결", 사유="거래정지")
                continue
            tot = cash + sum(pp["q"] * (c[k].loc[:cal[i - 1]].dropna().iloc[-1]) for k, pp in pos.items())
            q = int(min(tot * weight(d), cash) / (e * (1 + COST / 2)))
            if q <= 0:
                row.update(상태="건너뜀", 사유="현금 부족")
                continue
            cash -= q * e * (1 + COST / 2)
            row.update(상태="보유", 체결일=d, 체결가=round(e, 2), 수량=q, 매수금액=round(q * e), 손절=round(e * (1 + STOP), 2),
                       현재손절=round(e * (1 + STOP), 2), 체결시_총자산=round(tot), 주문방식="다음날 시가", 청산방식="25일선 복귀 · 5일")
            pos[t] = {"q": q, "e": e, "d": d, "n": 0, "row": row}
        pend = []
        # 2) 장중 손절 · 종가 판단
        for t in list(pos):
            p = pos[t]
            sl = p["e"] * (1 + STOP)
            lo, op = l_.at[d, t], o.at[d, t]
            if np.isfinite(lo) and lo <= sl:
                x = min(op, sl) if p["d"] != d and np.isfinite(op) else sl
                p["row"].update(상태="청산", 청산일=d, 청산가=round(x, 2), 청산사유="손절 −15%")
                cash += p["q"] * x * (1 - COST / 2)
                del pos[t]
                continue
            p["n"] += 1
            if np.isfinite(ma25.at[d, t]) and c.at[d, t] >= ma25.at[d, t]:
                p["sell"] = "25일선 복귀"
            elif p["n"] >= HOLD:
                p["sell"] = f"{HOLD}일 보유"
        # 3) 오늘 종가 신호 → 내일 시가
        if down.get(d) and len(pos) < SLOTS and i + 1 <= len(cal):
            dev = (c.loc[d] / ma25.loc[d] - 1)[common]
            ok = (dev <= BAND) & (val20.loc[d][common] >= MIN_VAL) & ~brk25.loc[d][common] & ~halted3.loc[d][common]
            cand = dev[ok].sort_values()
            for t, dv in cand.items():
                if t in pos:
                    continue
                nm = names(t)
                if "스팩" in (nm or ""):
                    continue
                seq += 1
                row = {"주문번호": f"BNF-{d}-{seq}", "신호일": d, "종목코드": t, "종목명": nm,
                       "시장": px.loc[(px["날짜"] == d) & (px["종목코드"] == t), "시장"].iloc[0], "전략": "bnf",
                       "전략명": NAME, "국면": "하락장", "신호종가": round(c.at[d, t], 2), "진입": None,
                       "손절": None, "목표": round(ma25.at[d, t], 2), "진입근거": f"25일선 대비 {dv:+.0%}",
                       "상태": "주문 대기", "사유": None, "주문방식": "다음날 시가", "비중상한": round(weight(d), 3)}
                rows.append(row)
                pend.append((t, row))
                if len(pend) >= SLOTS - len(pos):
                    break
        stock = sum(p["q"] * c[t].loc[:d].dropna().iloc[-1] for t, p in pos.items())
        curve.append({"날짜": d, "현금": round(cash), "주식평가": round(stock), "총자산": round(cash + stock),
                      "보유수": len(pos), "대기주문": len(pend)})
    last = cal[-1]
    for t, p in pos.items():
        cl = c[t].loc[:last].dropna().iloc[-1]
        p["row"].update(보유일=p["n"], 평가가=round(cl, 2), 평가일=last)
    for r in rows:
        if r.get("체결가"):
            x = r.get("청산가") or r.get("평가가")
            if x:
                ret = x / r["체결가"] * (1 - COST / 2) / (1 + COST / 2) - 1
                r.update(수익률=round(ret, 4), 손익금액=round(r["수량"] * r["체결가"] * ret), R=round(ret / -STOP, 2))
            if r.get("청산일"):
                r["보유일"] = cal.index(r["청산일"]) - cal.index(r["체결일"])
    led = pd.DataFrame(rows).reindex(columns=["주문번호", *P.ORDER_COLS, *[k for k in P.LEDGER_COLS if k not in P.ORDER_COLS]])
    return led, pd.DataFrame(curve)


def main():
    import screener as S
    md = S.MarketData(S.Config().request_sleep)
    today = datetime.now().strftime("%Y%m%d")
    st = (datetime.strptime(START, "%Y%m%d") - timedelta(days=150)).strftime("%Y%m%d")
    try:
        ix = md.index_ohlcv(st, today, "1001")
    except Exception as e:  # noqa: BLE001
        log(f"[BNF 계좌] 지수 실패 {type(e).__name__} — 중단")
        return
    k = ix["종가"].astype(float)
    m20, m60 = k.rolling(20).mean(), k.rolling(60).mean()
    down = {d.strftime("%Y%m%d"): bool(v) for d, v in ((k < m60) & (m20 < m60)).items()}
    cal_all = [d.strftime("%Y%m%d") for d in ix.index]
    i0 = max(0, next(i for i, d in enumerate(cal_all) if d >= START) - 45) if any(d >= START for d in cal_all) else 0
    cal = cal_all[i0:]
    if not any(d >= START for d in cal):
        log("[BNF 계좌] 시작일 전 — 대기")
        return
    P.PAPER.mkdir(parents=True, exist_ok=True)
    px = update_px(md, cal)
    if px.empty:
        return
    cache: dict[str, str] = {}

    def names(t):
        if t not in cache:
            try:
                cache[t] = md.name(t)
            except Exception:  # noqa: BLE001
                cache[t] = t
        return cache[t]

    led, cur = replay(px, cal, down, names)
    sp = P.PAPER / "summary.json"
    summary = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {"계좌": {}}
    summary.setdefault("계좌", {})[NAME] = P.summarize(led, cur, {"KOSPI": ix})
    summary["계좌"][NAME]["설명"] = __doc__.split("규칙 (운영 규칙이 아닌 관찰용 계좌)")[1].split("전종목 일봉")[0].strip()
    sp.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for fn, df in (("ledger.csv", led), ("equity.csv", cur)):
        p = P.PAPER / fn
        old = pd.read_csv(p, dtype=str) if p.exists() else pd.DataFrame()
        if len(old) and "계좌" in old:
            old = old[old["계좌"] != NAME]
        df = df.copy()
        df.insert(0, "계좌", NAME)
        pd.concat([old, df.astype(str).replace({"nan": None, "None": None})], ignore_index=True).to_csv(p, index=False, encoding="utf-8-sig")
    write_candidates(led, cal[-1], down.get(cal[-1], False))
    st_ = led["상태"].value_counts().to_dict() if len(led) else {}
    log(f"[BNF 계좌] 하락장 {'예' if down.get(cal[-1]) else '아니오'} · 주문 {len(led)}건 · 상태 {st_}")



def write_candidates(led: pd.DataFrame, day: str, is_down: bool):
    """운영 규칙 B: 하락장인 날의 급락 투매 후보를 그날 결과 폴더와 AI 브리핑 맨 앞에 남긴다(대시보드·아침 브리핑·텔레그램)"""
    out = P.RESULTS / day if hasattr(P, "RESULTS") else Path("results") / day
    out.mkdir(parents=True, exist_ok=True)
    c = led[(led["신호일"] == day) & (led["상태"] == "주문 대기")] if len(led) else led
    cols = ["종목코드", "종목명", "시장", "신호종가", "목표", "진입근거"]
    (c[cols] if len(c) else pd.DataFrame(columns=cols)).to_csv(out / "bnf_candidates.csv", index=False, encoding="utf-8-sig")
    mark = "<!-- bnf -->"
    p = out / "ai_brief.md"
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    import re as _re
    old = _re.sub(_re.escape(mark) + r".*?" + _re.escape(mark) + r"\n*", "", old, flags=_re.S)
    if not is_down:
        body = "## 🔻 하락장 급락 투매 (운영 규칙 B)\n\n오늘은 하락장이 아니라 급락 투매 매수는 쉽니다."
    elif not len(c):
        body = "## 🔻 하락장 급락 투매 (운영 규칙 B)\n\n하락장이지만 25일선보다 30% 넘게 빠진 종목(평소 거래대금 50억 이상)이 없습니다."
    else:
        L = ["## 🔻 하락장 급락 투매 후보 (운영 규칙 B)", "",
             f"**내일 시가에 종목당 총자산의 {B_WEIGHT:.0%}({1 / B_WEIGHT:.0f}분의 1)** · 손절 = 체결가 −15% · "
             "종가가 25일선 이상이면 다음날 시가 매도 · 아니면 5거래일 뒤 시가 매도. 7년 검증 최고 조건이라 실전은 더 낮을 수 있습니다.", ""]
        for _, r in c.iterrows():
            L.append(f"- **{r['종목명']}** ({r['종목코드']}) · 종가 {float(r['신호종가']):,.0f}원 · {r['진입근거']} · "
                     f"25일선 {float(r['목표']):,.0f}원(복귀 목표) · 100만 원이면 손절 시 −15만 원, 25일선 복귀 시 "
                     f"+{(float(r['목표']) / float(r['신호종가']) - 1) * 100:.0f}만 원 안팎")
        body = "\n".join(L)
    p.write_text(f"{mark}\n{body}\n{mark}\n\n{old.lstrip()}", encoding="utf-8")


if __name__ == "__main__":
    main()
