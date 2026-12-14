"""
가상 매매(모의 계좌): 매일 '매수 후보'를 정해진 규칙대로 사고팔아 거래 장부와 자산 곡선을 남긴다.
실전 추적(tracker.py)이 종목 하나하나의 결과를 채점한다면, 이 모듈은 돈·종목 수·비중 제약이 있는 '계좌' 성과를 기록한다.

장부는 매번 처음부터 다시 계산한다(리플레이). 주문 목록(orders.csv)은 신호일에 고정해 쌓기만 하고,
체결·청산은 그 뒤의 실제 일봉으로 계산하므로 같은 입력이면 언제 돌려도 같은 결과가 나온다.

규칙
- 대상: 검증 통과 패턴(regime.BUY_PATTERNS) 중 손익비 1.5 이상 통과 종목. 같은 날 여러 개면 총점 높은 순.
- 주문: 신호 다음 거래일부터 진입가 지정가로만 10거래일 대기 (운영 규칙 18-A, 2026-12-14부터).
        진입가까지 내려와야 체결, 시가가 진입가 아래면 시가에 체결. 시가가 손절 이하이면 취소.
        (예전 규칙은 신호 종가가 진입가 +3% 이내면 다음날 시가에 바로 샀음 — 7년 검증에서 추격 매수가 손실의 원인)
- 수량: 계좌 위험 2%(= 총자산 × 2% ÷ (체결가 − 손절)), 국면별 비중 상한, 남은 현금 중 가장 작은 값. 최대 6종목(집중 운용).
- 청산 (운영 규칙 = 단기 스윙 A): 손절 = 계획 손절과 (체결가 − ATR22) 중 높은 값, 체결일 장 마감 후 체결일 저가 −0.5% 로 한 번 더 좁힘.
        5거래일 안 +1R 도달 → 절반 익절·남은 물량 손절 본전 → 종가가 10일선(상승장 신호는 20일선) 아래면 정리.
        5거래일째 종가가 체결가 이하면 정리(시간 손절), 최대 20거래일. 시가가 손절 이하면 시가. 같은 날 손절·익절 둘 다면 손절.
- 비용: 왕복 0.3%(수수료·세금·슬리피지) 를 매도 시 반영.
- 계좌 두 개를 같이 기록한다.
    규칙대로: 지수가 하락장이면 신규 매수 안 함 (운영 규칙)
    섹터·테마 기준: 종목의 업종 추세가 상승이거나 소속 테마 하나라도 상승일 때만 매수, 지수 국면은 비중만 (하락장 10%)

python paper.py --date 20261210   # 그날 후보를 주문에 등록하고 전체 장부 재계산
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

import regime as RG

OUT, RES = Path("out"), Path("results")
PAPER = RES / "paper"
CAPITAL = 10_000_000   # 가상 매매 시작 총자산 1천만원
RISK, MAX_POS, WAIT, COST = RG.RISK_PER_TRADE, RG.MAX_POS, 10, 0.003     # 집중 운용: 최대 6종목, 1종목 손실 ≤ 2%
FILES = {"pullback": ("눌림목", "candidates_pullback.csv"), "dryup": ("거래량 고갈 후 첫 증가", "candidates_dryup.csv")}
ACCOUNTS = {
    "규칙대로": dict(RG.REGIME_PLAYBOOK),
    # 매수 여부를 종목의 업종·테마 추세로 결정(지수 국면은 비중만: 상승 20 · 횡보 15 · 하락 10%) — 백테스트 시나리오 20
    "섹터·테마 기준": {**RG.REGIME_PLAYBOOK, "하락장": {"mode": "target", "hold": 20, "slot": RG.DOWN_SLOT}, "_gate": "sector_theme"},
}
ORDER_COLS = ["신호일", "종목코드", "종목명", "시장", "업종", "전략", "전략명", "국면", "신호종가", "진입", "손절", "목표", "2차목표",
              "손익비", "진입근거", "진입상태", "고수조건", "총점", "RS", "주도주", "테마", "업종추세", "상승테마"]

# 장부(ledger.csv) 열 — 앱으로 옮길 때 그대로 테이블 스키마로 쓴다
LEDGER_COLS = ["상태", "사유", "주문방식", "비중상한", "체결일", "체결가", "수량", "매수금액", "체결시_총자산", "청산방식", "보유일",
               "현재손절", "익절1R", "남은수량", "절반익절일", "절반익절가", "MFE", "MAE", "청산일", "청산가", "청산사유", "평가가", "평가일", "손익금액", "수익률", "R", "지수수익률"]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def nz(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) or x == "" else x


# ───────────────────────── 주문 등록 ─────────────────────────
def load_orders() -> pd.DataFrame:
    p = PAPER / "orders.csv"
    if p.exists():
        return pd.read_csv(p, dtype={"종목코드": str, "신호일": str})
    return pd.DataFrame(columns=ORDER_COLS)


def register(orders: pd.DataFrame, day: str) -> pd.DataFrame:
    d = OUT / day if (OUT / day).exists() else RES / day
    if not d.exists():
        log(f"  {day} 결과 없음 — 주문 등록 생략")
        return orders
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8")) if (d / "meta.json").exists() else {}
    regimes = meta.get("국면") or {}
    new = []
    for key in RG.BUY_PATTERNS:
        name, f = FILES[key]
        p = d / f
        if not p.exists() or p.stat().st_size <= 5:
            continue
        df = pd.read_csv(p, dtype={"종목코드": str})
        for _, r in df.iterrows():
            if str(r.get("손익비_통과")) != "True":
                continue
            e, s, t = nz(r.get("진입참고")), nz(r.get("무효화")), nz(r.get("1차저항"))
            if e is None or s is None or t is None or not (s < e < t):
                continue
            new.append({"신호일": day, "종목코드": r["종목코드"], "종목명": r.get("종목명"), "시장": r.get("시장"),
                        "업종": nz(r.get("업종")), "전략": key, "전략명": name,
                        "국면": (regimes.get(r.get("시장")) or {}).get("국면"),
                        "신호종가": float(r["종가"]), "진입": float(e), "손절": float(s), "목표": float(t),
                        "2차목표": nz(r.get("2차저항")), "손익비": nz(r.get("손익비_진입참고")),
                        "진입근거": nz(r.get("진입근거")), "진입상태": nz(r.get("진입상태")),
                        "고수조건": nz(r.get("고수조건")), "총점": nz(r.get("총점")), "RS": nz(r.get("RS")),
                        "주도주": nz(r.get("주도주")), "테마": nz(r.get("테마")),
                        "업종추세": nz(r.get("업종추세")), "상승테마": nz(r.get("상승테마"))})
    orders = orders[orders["신호일"].astype(str) != day]                    # 같은 날 재실행은 덮어씀
    if new:
        nd = pd.DataFrame(new).sort_values("총점", ascending=False).drop_duplicates("종목코드")   # 한 종목은 점수 높은 전략 하나
        orders = pd.concat([orders, nd], ignore_index=True)
    log(f"[가상매매] {day} 주문 후보 {len(new)}건")
    return orders


# ───────────────────────── 리플레이 ─────────────────────────
def _atr(h: pd.DataFrame, k: int) -> float | None:
    seg = h.iloc[max(0, k - 22):k]
    if len(seg) < 5:
        return None
    pc = seg["종가"].shift(1)
    return float(pd.concat([seg["고가"] - seg["저가"], (seg["고가"] - pc).abs(), (seg["저가"] - pc).abs()], axis=1).max(axis=1).mean())


def replay(orders: pd.DataFrame, hist: dict, cal: list[str], playbook: dict, idx: dict | None = None,
           capital: float = CAPITAL) -> tuple[pd.DataFrame, pd.DataFrame]:
    """주문 목록을 날짜순으로 처리해 (장부, 자산곡선) 반환. 장부는 주문 1건당 1행."""
    idx = idx or {}
    ledger: dict[str, dict] = {}
    cash, pos, pend, curve = capital, {}, {}, []
    by_day = {d: g.sort_values("총점", ascending=False) for d, g in orders.groupby(orders["신호일"].astype(str))}

    def bar(t, d):
        h = hist.get(t)
        ts = pd.Timestamp(d)
        if h is None or ts not in h.index:
            return None
        return h.loc[ts]

    def last_close(t, d):
        h = hist.get(t)
        if h is None:
            return None
        s = h.loc[:pd.Timestamp(d), "종가"]
        return float(s.iloc[-1]) if len(s) else None

    def equity(d):
        return cash + sum(p["수량"] * (last_close(t, d) or p["체결가"]) for t, p in pos.items())

    for i, d in enumerate(cal):
        # 1) 대기 주문 체결
        for t in list(pend):
            o = pend[t]
            row = ledger[o["주문번호"]]
            if i > o["만료"]:
                row.update(상태="미체결", 사유="시가 다음날 체결 실패" if o["방식"] == "시가" else f"{WAIT}거래일 안에 진입가 미도달")
                del pend[t]; continue
            b = bar(t, d)
            if b is None:
                continue
            op, lo = float(b["시가"]), float(b["저가"])
            if o["방식"] == "지정가" and lo > o["진입"]:
                continue
            fill = op if o["방식"] == "시가" else min(op, o["진입"])
            del pend[t]
            if fill <= o["손절"]:
                row.update(상태="취소", 사유="시가가 손절 이하"); continue
            if fill >= o["목표"]:
                row.update(상태="취소", 사유="시가가 이미 목표 이상"); continue
            if len(pos) >= MAX_POS:
                row.update(상태="건너뜀", 사유="보유 종목 수 한도"); continue
            eq = equity(d)
            h = hist[t]
            k = h.index.get_loc(pd.Timestamp(d))
            atr = _atr(h, k)
            stop = max(o["손절"], fill - atr) if atr else o["손절"]          # 단기 스윙: 손절을 진입가 − ATR 로 좁힘
            amt = min(cash, eq * o["비중"], eq * RISK / (fill - stop) * fill)
            q = int(amt // fill)
            if q <= 0:
                row.update(상태="건너뜀", 사유="금액 부족"); continue
            cash -= q * fill
            pos[t] = {**o, "체결가": fill, "수량": q, "체결일": d, "보유일": 0, "ATR": atr, "최고가": fill, "최저가": fill,
                      "손절": stop, "현재손절": stop, "1R": fill + (fill - stop), "절반": False, "회수": 0.0, "원가": q * fill, "총수량": q}
            row.update(상태="보유", 체결일=d, 체결가=round(fill, 2), 수량=q, 매수금액=round(q * fill),
                       체결시_총자산=round(eq), 청산방식="단기 스윙 A", 현재손절=round(stop, 2), 익절1R=round(pos[t]["1R"], 2))
        # 2) 보유 종목 청산 (단기 스윙 A)
        for t in list(pos):
            p = pos[t]
            b = bar(t, d)
            if b is None:
                continue
            op, hi, lo, cl = (float(b[c]) for c in ("시가", "고가", "저가", "종가"))
            first = p["체결일"] == d
            out = None
            tag = "본전 손절" if p["절반"] else "손절"
            if not first and op <= p["현재손절"]:
                out = (op, tag + "(갭)")
            elif lo <= p["현재손절"]:
                out = (p["현재손절"], tag)
            else:
                if not p["절반"] and p["보유일"] < RG.SWING_TIME_STOP and hi >= p["1R"]:
                    sp = p["1R"] if first else max(op, p["1R"])
                    qh = p["수량"] // 2
                    if qh > 0:
                        cash += qh * sp * (1 - COST); p["회수"] += qh * sp * (1 - COST); p["수량"] -= qh
                    p["절반"] = True
                    p["현재손절"] = max(p["현재손절"], p["체결가"])
                    ledger[p["주문번호"]].update(절반익절일=d, 절반익절가=round(sp, 2))
                if first and lo * 0.995 < p["체결가"]:
                    p["현재손절"] = max(p["현재손절"], lo * 0.995)
                p["보유일"] += 1
                h = hist[t]; k = h.index.get_loc(pd.Timestamp(d))
                tn = RG.trail_ma(p.get("국면"))                  # 상승장 신호는 20일선, 그 밖은 10일선 (18-F)
                ma10 = float(h["종가"].iloc[max(0, k - tn + 1):k + 1].mean())
                if p["보유일"] >= RG.SWING_MAX_HOLD:
                    out = (cl, "기간만료")
                elif p["보유일"] == RG.SWING_TIME_STOP and not p["절반"] and cl <= p["체결가"]:
                    out = (cl, "시간 손절(5일 무반응)")
                elif p["절반"] and cl < ma10:
                    out = (cl, f"{tn}일선 이탈")
            p["최고가"], p["최저가"] = max(p["최고가"], hi), min(p["최저가"], lo)
            row = ledger[p["주문번호"]]
            row.update(보유일=p["보유일"], 현재손절=round(p["현재손절"], 2), 남은수량=p["수량"],
                       MFE=round(p["최고가"] / p["체결가"] - 1, 4), MAE=round(p["최저가"] / p["체결가"] - 1, 4))
            if out:
                px, why = out
                cash += p["수량"] * px * (1 - COST)
                back = p["회수"] + p["수량"] * px * (1 - COST)
                pnl = back - p["원가"]
                avg = back / (1 - COST) / p["총수량"]
                row.update(상태="청산", 청산일=d, 청산가=round(avg, 2), 청산사유=why + ("(절반 익절 후)" if p["절반"] and not why.startswith("본전") else ""),
                           손익금액=round(pnl), 수익률=round(back / p["원가"] - 1, 4),
                           R=round((avg - p["체결가"]) / (p["체결가"] - p["손절"]), 2), 평가가=round(px, 2), 평가일=d)
                ib = idx.get(p["시장"])
                if ib is not None:
                    try:
                        a = float(ib.loc[pd.Timestamp(p["체결일"]):, "시가"].iloc[0])
                        z = float(ib.loc[:pd.Timestamp(d), "종가"].iloc[-1])
                        row["지수수익률"] = round(z / a - 1, 4)
                    except Exception:  # noqa: BLE001
                        pass
                del pos[t]
        # 3) 오늘 신호 → 다음 거래일부터 주문
        for _, s in (by_day.get(d, pd.DataFrame()).iterrows()):
            t = s["종목코드"]
            oid = f"{d}-{t}-{s['전략']}"
            rg = s.get("국면") if isinstance(s.get("국면"), str) else "횡보장"
            pb = playbook.get(rg)
            row = {"주문번호": oid, **{k: (None if pd.isna(s.get(k)) else s.get(k)) for k in ORDER_COLS if k in s}}
            ledger[oid] = row
            gate = playbook.get("_gate")
            if gate:
                if not (s.get("업종추세") == "상승" or (isinstance(s.get("상승테마"), str) and s.get("상승테마"))):
                    row.update(상태="건너뜀", 사유="업종·테마 추세 상승 아님"); continue
            elif pb is None:
                row.update(상태="건너뜀", 사유=f"{rg} 신규 매수 중단"); continue
            if t in pos or t in pend:
                row.update(상태="건너뜀", 사유="이미 보유·대기 중"); continue
            if len(pos) + len(pend) >= MAX_POS:
                row.update(상태="건너뜀", 사유="보유 종목 수 한도"); continue
            wait = True     # 운영 규칙 18-A: 모든 후보를 진입가 지정가(10거래일)로만 — 다음날 시가 추격 매수 없음 (7년 검증 최선)
            pend[t] = {"주문번호": oid, "시장": s.get("시장"), "진입": float(s["진입"]), "손절": float(s["손절"]),
                       "목표": float(s["목표"]), "방식": "지정가" if wait else "시가", "만료": i + (WAIT if wait else 1),
                       "비중": pb["slot"]}
            row.update(상태="주문 대기", 주문방식=pend[t]["방식"], 비중상한=pb["slot"])
        stock = sum(p["수량"] * (last_close(t, d) or p["체결가"]) for t, p in pos.items())
        curve.append({"날짜": d, "현금": round(cash), "주식평가": round(stock), "총자산": round(cash + stock),
                      "보유수": len(pos), "대기주문": len(pend)})

    if cal:
        last = cal[-1]
        for t, p in pos.items():                                       # 보유 중: 최근 종가로 평가
            c = last_close(t, last) or p["체결가"]
            back = p["회수"] + p["수량"] * c * (1 - COST)
            ledger[p["주문번호"]].update(평가가=round(c, 2), 평가일=last, 손익금액=round(back - p["원가"]),
                                     수익률=round(back / p["원가"] - 1, 4),
                                     R=round((c - p["체결가"]) / (p["체결가"] - p["손절"]), 2))
    led = pd.DataFrame(list(ledger.values()))
    led = led.reindex(columns=["주문번호", *ORDER_COLS, *[c for c in LEDGER_COLS if c not in ORDER_COLS]])
    return led, pd.DataFrame(curve)


# ───────────────────────── 집계 ─────────────────────────
def _stats(df: pd.DataFrame) -> dict:
    x = df["수익률"].astype(float)
    win, loss = x[x > 0], x[x <= 0]
    return {"매매": int(len(df)), "승률": round(float((x > 0).mean()), 3) if len(x) else None,
            "평균수익률": round(float(x.mean()), 4) if len(x) else None,
            "평균이익": round(float(win.mean()), 4) if len(win) else None,
            "평균손실": round(float(loss.mean()), 4) if len(loss) else None,
            "손익금액": int(df["손익금액"].astype(float).sum()) if len(df) else 0,
            "평균R": round(float(df["R"].astype(float).mean()), 2) if len(df) else None,
            "PF": round(float(win.sum() / -loss.sum()), 2) if len(loss) and loss.sum() < 0 else None,
            "평균보유일": round(float(df["보유일"].astype(float).mean()), 1) if len(df) else None}


def summarize(ledger: pd.DataFrame, curve: pd.DataFrame, idx: dict, capital: float = CAPITAL) -> dict:
    out: dict = {"시작금액": capital}
    if curve.empty:
        return out
    eq = curve.set_index("날짜")["총자산"].astype(float)
    out.update({"시작일": curve["날짜"].iloc[0], "기준일": curve["날짜"].iloc[-1], "총자산": int(eq.iloc[-1]),
                "현금": int(curve["현금"].iloc[-1]), "주식평가": int(curve["주식평가"].iloc[-1]),
                "누적수익률": round(float(eq.iloc[-1] / capital - 1), 4), "손익금액": int(eq.iloc[-1] - capital),
                "최대낙폭": round(float((eq / eq.cummax() - 1).min()), 4)})
    for mkt, ib in idx.items():
        try:
            a = float(ib.loc[pd.Timestamp(out["시작일"]):, "종가"].iloc[0])
            b = float(ib.loc[:pd.Timestamp(out["기준일"]), "종가"].iloc[-1])
            out[f"{mkt}_같은기간"] = round(b / a - 1, 4)
        except Exception:  # noqa: BLE001
            pass
    if ledger.empty:
        return out
    st = ledger["상태"].value_counts().to_dict()
    out["주문"] = {k: int(v) for k, v in st.items()}
    out["건너뜀_사유"] = {k: int(v) for k, v in ledger[ledger["상태"].isin(["건너뜀", "미체결", "취소"])]["사유"].value_counts().items()}
    done = ledger[ledger["상태"] == "청산"].copy()
    out["청산"] = _stats(done) if len(done) else {"매매": 0}
    if len(done):
        done["월"] = done["청산일"].astype(str).str[:6]
        done["고수조건_유무"] = done["고수조건"].notna().map({True: "고수조건 있음", False: "없음"})
        done["주도주_여부"] = done["주도주"].astype(str).eq("True").map({True: "주도주", False: "일반"})
        for name, col in (("전략별", "전략명"), ("국면별", "국면"), ("청산사유별", "청산사유"), ("월별", "월"),
                          ("진입방식별", "주문방식"), ("고수조건별", "고수조건_유무"), ("주도주별", "주도주_여부"), ("시장별", "시장")):
            out[name] = {str(k): _stats(g) for k, g in done.groupby(col)}
    out["월별자산"] = {m: int(v) for m, v in eq.groupby(eq.index.astype(str).str[:6]).last().items()}
    keep = ["주문번호", "신호일", "종목코드", "종목명", "시장", "전략명", "국면", "상태", "사유", "주문방식", "진입", "손절", "현재손절",
            "익절1R", "남은수량", "절반익절일", "절반익절가",
            "목표", "손익비", "진입근거", "고수조건", "체결일", "체결가", "수량", "매수금액", "청산방식", "보유일", "청산일", "청산가",
            "청산사유", "평가가", "평가일", "손익금액", "수익률", "R", "MFE", "MAE", "지수수익률"]
    act = ledger[ledger["상태"].isin(["보유", "주문 대기"])]
    out["보유"] = [{k: _j(v) for k, v in r.items() if k in keep} for r in act.to_dict("records")]
    hist_rows = ledger[ledger["상태"].isin(["청산", "미체결", "취소", "건너뜀"])].sort_values("신호일", ascending=False).head(80)
    out["최근기록"] = [{k: _j(v) for k, v in r.items() if k in keep} for r in hist_rows.to_dict("records")]
    out["자산곡선"] = {d: int(v) for d, v in eq.items()}
    return out


def _j(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    return v.item() if hasattr(v, "item") else v


# ───────────────────────── 실행 ─────────────────────────
def main():
    import screener as S
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="주문에 등록할 스크리너 기준일 (기본: out/ 의 최신 날짜)")
    a = ap.parse_args()
    day = a.date
    if not day and OUT.exists():
        day = max((p.name for p in OUT.iterdir() if p.is_dir()), default=None)
    PAPER.mkdir(parents=True, exist_ok=True)
    orders = load_orders()
    if day:
        orders = register(orders, day)
    orders = orders.astype({"신호일": str, "종목코드": str})
    orders[[c for c in ORDER_COLS if c in orders]].to_csv(PAPER / "orders.csv", index=False, encoding="utf-8-sig")
    if orders.empty:
        log("[가상매매] 주문 없음")
        return
    md = S.MarketData(S.Config().request_sleep)
    today = datetime.now().strftime("%Y%m%d")
    start = min(orders["신호일"])
    st = (datetime.strptime(start, "%Y%m%d") - timedelta(days=50)).strftime("%Y%m%d")
    idx = {}
    for mkt, code in (("KOSPI", "1001"), ("KOSDAQ", "2001")):
        try:
            idx[mkt] = md.index_ohlcv(st, today, code)
        except Exception as e:  # noqa: BLE001
            log(f"  지수 실패 {code}: {type(e).__name__}")
    if not idx:
        log("[가상매매] 지수 일정 없음 — 중단")
        return
    ref = next(iter(idx.values()))
    cal = [d.strftime("%Y%m%d") for d in ref.index if d.strftime("%Y%m%d") >= start]
    hist = {}
    for t in sorted(set(orders["종목코드"])):
        try:
            hist[t] = S.sanitize(md.history(st, today, t))
        except Exception as e:  # noqa: BLE001
            log(f"  일봉 실패: {type(e).__name__}")
    summary, ledgers, curves = {"규칙": __doc__.split("규칙")[1].split("python paper.py")[0].strip(), "계좌": {}}, [], []
    for name, pb in ACCOUNTS.items():
        led, cur = replay(orders, hist, cal, pb, idx)
        summary["계좌"][name] = summarize(led, cur, idx)
        led.insert(0, "계좌", name); cur.insert(0, "계좌", name)
        ledgers.append(led); curves.append(cur)
    pd.concat(ledgers, ignore_index=True).to_csv(PAPER / "ledger.csv", index=False, encoding="utf-8-sig")
    pd.concat(curves, ignore_index=True).to_csv(PAPER / "equity.csv", index=False, encoding="utf-8-sig")
    summary["갱신"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    (PAPER / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for n, s in summary["계좌"].items():
        log(f"[가상매매] {n}: 주문 {sum((s.get('주문') or {}).values())}건 · 보유 {len(s.get('보유') or [])}")   # 금액·종목은 로그에 남기지 않음


if __name__ == "__main__":
    main()
