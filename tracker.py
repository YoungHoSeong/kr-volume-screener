"""
실전 추적(포워드 테스트): 매일 스크리너가 낸 '손익비 통과' 종목을 기록하고, 이후 실제 시세로 결과를 채점한다.
백테스트(과거 재현)와 달리, 기록 시점 이후의 데이터만 쓰므로 사후 끼워맞추기가 없다.

규칙 (모든 전략 공통, 기록 시점에 고정)
- 진입: 대기형(현재가가 진입참고 +3% 위, 슈팅 전략 등)은 신호 후 10거래일 안에 저가가 진입참고 이하로 오면 체결
        (체결가 = min(시가, 진입참고)), 못 오면 '미체결'. 체결 전에 종가가 진입참고 +20%를 넘으면 그날 '미체결'(신호 무효)로 끝낸다. 그 외는 신호 다음 거래일 시가.
- 청산: 시가가 손절 이하 → 시가 청산, 장중 손절 터치 → 손절가, 고가가 목표 도달 → 목표가.
        같은 날 둘 다 닿으면 보수적으로 손절. 진입 후 20거래일째 종가로 기간만료.
- 비교: 같은 기간 해당 시장 지수 수익률.
수수료·세금·슬리피지는 반영하지 않는다.
- 바닥 윗꼬리 후 눌림(wick): 7년 검증과 같은 청산(손절 = 윗꼬리 저가 −2%·최대 −8%, 윗꼬리 고가에서 절반 익절 후 본전 손절, 2차 목표·40거래일).
복기: 끝난 매매마다 실패 이유를 정해진 기준으로 하나씩 붙여 쌓는다. 기록만 하고 매매 규칙은 자동으로 바꾸지 않는다.

python tracker.py --date 20261210   # 그날 스크리너 결과(out/20261210)를 등록하고 전체 채점
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

import regime as RG
import screener as S

OUT, RES = Path("out"), Path("results")
TRK = RES / "tracking"
WAIT_DAYS, HOLD_DAYS, DEDUP_DAYS = 10, 20, 10
RUNAWAY = 1.20   # 대기 중 종가가 진입가의 이 배수를 넘으면 신호 무효
REVIEW_MIN = 30     # 같은 전략이 이만큼 끝나기 전에는 규칙을 바꾸지 않는다
STRATS = [("wick", "바닥 윗꼬리 후 눌림", "candidates_wick.csv"), ("forming", "쌍바닥 완성 직전", "candidates_forming.csv"), ("bottom", "바닥 패턴 완성", "candidates_bottom.csv"), ("pullback", "눌림목", "candidates_pullback.csv"), ("surge", "거래량 급증", "candidates.csv"),
          ("quiet", "조용한 매집", "candidates_quiet.csv"), ("dryup", "거래량 고갈 후 첫 증가", "candidates_dryup.csv"),
          ("reversal", "추세 전환", "candidates_reversal.csv"), ("shot", "슈팅 후 첫 눌림", "candidates_shot.csv")]
COLS = ["신호일", "전략", "전략명", "구분", "국면", "청산방식", "종목코드", "종목명", "시장", "신호종가", "진입참고", "손절", "목표", "진입방식",
        "손익비", "고수조건", "총점", "상태", "체결일", "체결가", "청산일", "청산가", "청산사유", "수익률", "R", "지수수익률",
        "최근가", "최근일", "패턴손절", "최대상승", "최대하락", "복기", "복기확정"]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def nz(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) else x


def load() -> pd.DataFrame:
    p = TRK / "picks.csv"
    if p.exists():
        df = pd.read_csv(p, dtype={"종목코드": str, "신호일": str, "체결일": str, "청산일": str, "최근일": str})
    else:
        df = pd.DataFrame(columns=COLS)
    return df.astype({c: object for c in COLS if c in df})


def register(picks: pd.DataFrame, day: str) -> pd.DataFrame:
    d = OUT / day if (OUT / day).exists() else RES / day
    if not d.exists():
        log(f"  {day} 결과 없음 — 등록 생략")
        return picks
    new = []
    recent = {(r["전략"], r["종목코드"]): r["신호일"] for _, r in picks.iterrows()}
    tdays = sorted({*picks["신호일"].dropna().astype(str), day})
    for key, name, f in STRATS:
        p = d / f
        if not p.exists() or p.stat().st_size <= 5:
            continue
        df = pd.read_csv(p, dtype={"종목코드": str})
        if "손익비_통과" in df:
            df = df[df["손익비_통과"].astype(str).eq("True")]
        for _, r in df.iterrows():
            entry, stop, tgt = nz(r.get("진입참고")), nz(r.get("무효화")), nz(r.get("1차저항"))
            if entry is None or stop is None or tgt is None or not (stop < entry < tgt):
                continue
            prev = recent.get((key, r["종목코드"]))
            if prev and prev in tdays and tdays.index(day) - tdays.index(prev) < DEDUP_DAYS:
                continue
            if prev == day:
                continue
            if key == "wick" and str(r.get("신호첫날")) != "True":       # 윗꼬리 하나에 한 번만 (검증과 같게)
                continue
            close = float(r["종가"])
            new.append({"신호일": day, "전략": key, "전략명": name, "종목코드": r["종목코드"], "종목명": r["종목명"],
                        "시장": r["시장"], "신호종가": close, "진입참고": float(entry), "손절": float(stop),
                        "목표": float(tgt), "패턴손절": nz(r.get("패턴손절")), "진입방식": "대기" if close > entry * 1.03 else "다음날시가",
                        "손익비": nz(r.get("손익비_진입참고")), "고수조건": nz(r.get("고수조건")) or "",
                        "총점": nz(r.get("총점")), "상태": "대기"})
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        regs = {k: v.get("국면") for k, v in (meta.get("국면") or {}).items()}
    except Exception:  # noqa: BLE001
        regs = {}
    for r in new:
        rg = regs.get(r["시장"])
        r["국면"] = rg
        r["구분"] = "매수 후보" if r["전략"] in RG.BUY_PATTERNS else "관찰"
        r["청산방식"] = "윗꼬리" if r["전략"] == "wick" else "스윙A"                                   # 운영 청산 = 단기 스윙 A (이전 등록분은 기록된 방식 그대로 채점)
    log(f"  {day} 신규 등록 {len(new)}건")
    return pd.concat([picks, pd.DataFrame(new)], ignore_index=True) if new else picks


def _score_swing(r: dict, h: pd.DataFrame, ib, k0: int, px: float) -> dict:
    """단기 스윙 A 채점: 손절 = max(계획 손절, 체결가 − ATR22) → 체결일 저가 −0.5% 로 한 번 더 좁힘,
    5일 안 +1R 절반 익절·손절 본전 → 10일선 이탈 정리, 5일째 무반응 정리, 최대 20일. 수익률은 절반 익절을 반영한 평균."""
    seg = h.iloc[max(0, k0 - 22):k0]
    atr = None
    if len(seg) >= 5:
        pc = seg["종가"].shift(1)
        atr = float(pd.concat([seg["고가"] - seg["저가"], (seg["고가"] - pc).abs(), (seg["저가"] - pc).abs()], axis=1).max(axis=1).mean())
    stop0 = max(float(r["손절"]), px - atr) if atr else float(r["손절"])
    stop, R1, half, got, exit_ = stop0, px + (px - stop0), False, 0.0, None
    for i, k in enumerate(range(k0, min(k0 + 20, len(h)))):
        o, hi, lo, cl = (float(h[c].iloc[k]) for c in ("시가", "고가", "저가", "종가"))
        tag = "본전 손절" if half else "손절"
        if k > k0 and o <= stop:
            exit_ = (k, o, tag + "(갭)"); break
        if lo <= stop:
            exit_ = (k, stop, tag); break
        if not half and i < 5 and hi >= R1:
            half, got, stop = True, (R1 if k == k0 else max(o, R1)), max(stop, px)
        if k == k0 and lo * 0.995 < px:
            stop = max(stop, lo * 0.995)
        ma10 = float(h["종가"].iloc[max(0, k - 9):k + 1].mean())
        if i + 1 >= 20:
            exit_ = (k, cl, "기간만료"); break
        if i + 1 == 5 and not half and cl <= px:
            exit_ = (k, cl, "시간 손절(5일 무반응)"); break
        if half and cl < ma10:
            exit_ = (k, cl, "10일선 이탈(절반 익절 후)"); break
    last_k = exit_[0] if exit_ else len(h) - 1
    last_px = exit_[1] if exit_ else float(h["종가"].iloc[-1])
    avg = (got + last_px) / 2 if half else last_px
    r.update(손절=round(stop0, 2), 최근가=round(last_px, 2), 최근일=h.index[last_k].strftime("%Y%m%d"),
             수익률=round(avg / px - 1, 4), R=round((avg - px) / (px - stop0), 2) if px > stop0 else None)
    if exit_:
        r.update(상태="종료", 청산일=h.index[exit_[0]].strftime("%Y%m%d"), 청산가=round(avg, 2), 청산사유=exit_[2])
    if ib is not None and len(ib):
        try:
            a = float(ib["시가"].iloc[ib.index.searchsorted(h.index[k0])])
            b = float(ib["종가"].iloc[min(ib.index.searchsorted(h.index[last_k]), len(ib) - 1)])
            r["지수수익률"] = round(b / a - 1, 4)
        except Exception:  # noqa: BLE001
            pass
    return r


def _index_ret(r: dict, h, ib, k0: int, k1: int) -> None:
    if ib is None or not len(ib):
        return
    try:
        a = float(ib["시가"].iloc[ib.index.searchsorted(h.index[k0])])
        b = float(ib["종가"].iloc[min(ib.index.searchsorted(h.index[k1]), len(ib) - 1)])
        r["지수수익률"] = round(b / a - 1, 4)
    except Exception:  # noqa: BLE001
        pass


def _score_wick(r: dict, h: pd.DataFrame, ib, k0: int, px: float) -> dict:
    """early_lab.py 'wick' 과 같은 청산"""
    import patterns as PT
    prev = float(h["종가"].iloc[k0 - 1]) if k0 else px
    stop, t1 = max(float(r.get("패턴손절") or r["손절"]), px * 0.92), float(r["목표"])
    if px >= prev * 1.29 or not stop < px < t1:
        r.update(상태="미체결", 체결일=None, 체결가=None, 청산사유="시가가 상한가이거나 손절·목표 밖")
        return r
    x, k, why = PT.half_exit(*(h[q].to_numpy(float) for q in ("시가", "고가", "저가", "종가", "거래량")), k0, px, stop, t1, 2 * t1 - px)
    r.update(손절=round(stop, 2), 최근가=round(float(h["종가"].iloc[k]), 2), 최근일=h.index[k].strftime("%Y%m%d"),
             수익률=round(x / px - 1, 4), R=round((x - px) / (px - stop), 2))
    if why:
        r.update(상태="종료", 청산일=h.index[k].strftime("%Y%m%d"), 청산가=round(x, 2), 청산사유=why)
    _index_ret(r, h, ib, k0, k)
    return r


def review_one(r: dict, h: pd.DataFrame) -> dict:
    """끝난 매매의 복기. 위에서부터 처음 맞는 이유 하나만 붙인다 (기준은 고정)"""
    a, b = h.index.searchsorted(pd.Timestamp(str(r["체결일"]))), h.index.searchsorted(pd.Timestamp(str(r["청산일"])))
    px, ret, ix = float(r["체결가"]), float(r["수익률"]), nz(r.get("지수수익률"))
    seg, after = h.iloc[a:b + 1], h.iloc[b + 1:b + 11]
    up, dn = float(seg["고가"].max()) / px - 1, float(seg["저가"].min()) / px - 1
    if ret > 0:
        why = "수익"
    elif px > float(r["신호종가"]) * 1.03:
        why = "갭 추격(신호 종가보다 3% 넘게 비싸게 체결)"
    elif ix is not None and ix <= -0.03:
        why = "시장 하락(보유 중 지수 -3% 이하)"
    elif up >= 0.05:
        why = "수익 반납(+5% 넘게 올랐다가 손실)"
    elif str(r["청산사유"]).startswith("손절") and len(after) and float(after["고가"].max()) >= px * 1.05:
        why = "손절 뒤 반등(10일 안에 체결가 +5%)"
    elif up < 0.02:
        why = "진입 직후 하락(한 번도 +2%를 못 감)"
    else:
        why = "힘 부족(조금 오르다 밀림)"
    r.update(최대상승=round(up, 4), 최대하락=round(dn, 4), 복기=why, 복기확정=bool(len(after) >= 10))
    return r


def review(picks: pd.DataFrame, md: S.MarketData, today: str) -> pd.DataFrame:
    for c in ("최대상승", "최대하락", "복기", "복기확정"):
        if c not in picks:
            picks[c] = None
    picks = picks.astype({"복기": object, "복기확정": object})
    todo = picks[(picks["상태"] == "종료") & ~picks["복기확정"].astype(str).eq("True")]
    for t, g in todo.groupby("종목코드"):
        try:
            st = (datetime.strptime(min(g["신호일"].astype(str)), "%Y%m%d") - timedelta(days=5)).strftime("%Y%m%d")
            h = S.sanitize(md.history(st, today, t))
            for i, row in g.iterrows():
                r = review_one(row.to_dict(), h)
                for k in ("최대상승", "최대하락", "복기", "복기확정"):
                    picks.loc[i, k] = r[k]
        except Exception as e:  # noqa: BLE001
            log(f"  복기 실패 {t}: {type(e).__name__}")
    return picks


def review_summary(picks: pd.DataFrame) -> dict:
    d = picks[(picks["상태"] == "종료") & picks["복기"].notna()] if "복기" in picks else picks.iloc[:0]
    out = {"기준": f"전략마다 {REVIEW_MIN}건이 끝나기 전에는 규칙을 바꾸지 않고, 넘으면 7년 데이터로 확인한 뒤에만 바꿉니다.", "전략별": {}}
    for key, name, _ in STRATS:
        g = d[d["전략"] == key]
        if not len(g):
            continue
        bad = g[g["복기"] != "수익"]
        out["전략별"][key] = {"이름": name, "종료": int(len(g)), "손실": int(len(bad)), "검토가능": bool(len(g) >= REVIEW_MIN),
                           "이유": [{"이유": w, "건수": int(len(x)), "평균수익률": round(float(pd.to_numeric(x["수익률"]).mean()), 4)}
                                  for w, x in sorted(bad.groupby("복기"), key=lambda z: -len(z[1]))]}
    return out


def score_one(r: dict, h: pd.DataFrame, ib: pd.DataFrame | None) -> dict:
    sig = pd.Timestamp(r["신호일"])
    p = h.index.searchsorted(sig, side="right")
    if p >= len(h):
        return r
    entry, stop, tgt = r["진입참고"], r["손절"], r["목표"]
    fill = None
    if r["진입방식"] == "대기":
        for k in range(p, min(p + WAIT_DAYS, len(h))):
            if float(h["저가"].iloc[k]) <= entry:
                fill = (k, min(float(h["시가"].iloc[k]), entry))
                break
            if r.get("상태") == "대기" and float(h["종가"].iloc[k]) > entry * RUNAWAY:   # 안 사진 채 급등 → 신호 무효
                r.update(상태="미체결", 청산사유="체결 전 진입가 +20% 초과 급등 — 신호 무효",
                         최근가=round(float(h["종가"].iloc[-1]), 2), 최근일=h.index[-1].strftime("%Y%m%d"))
                return r
        if fill is None:
            r.update(최근가=round(float(h["종가"].iloc[-1]), 2), 최근일=h.index[-1].strftime("%Y%m%d"))   # 대기 중에도 현재가 표시
            if p + WAIT_DAYS <= len(h):
                r.update(상태="미체결", 청산사유=f"{WAIT_DAYS}일 안에 진입 구간 미도달")
            return r
    else:
        fill = (p, float(h["시가"].iloc[p]))
    k0, px = fill
    r.update(체결일=h.index[k0].strftime("%Y%m%d"), 체결가=round(px, 2), 상태="보유")
    if r.get("청산방식") == "윗꼬리":
        return _score_wick(r, h, ib, k0, px)
    if r.get("청산방식") == "스윙A":
        return _score_swing(r, h, ib, k0, px)
    trail = r.get("청산방식") == "추적"                         # 상승장: 샹들리에 추적 손절, 고정 목표 없음, 최대 40일
    hold = 40 if trail else HOLD_DAYS
    atr = None
    if trail:
        seg = h.iloc[max(0, k0 - 22):k0]
        if len(seg) >= 5:
            pc = seg["종가"].shift(1)
            atr = float(pd.concat([seg["고가"] - seg["저가"], (seg["고가"] - pc).abs(), (seg["저가"] - pc).abs()], axis=1).max(axis=1).mean())
    init_stop, peak = stop, px
    exit_ = None
    for k in range(k0, min(k0 + hold, len(h))):
        o, hi, lo = (float(h[c].iloc[k]) for c in ("시가", "고가", "저가"))
        tag = "손절" if stop <= init_stop else "추적손절"
        if k > k0 and o <= stop:
            exit_ = (k, o, tag + "(갭)"); break
        if lo <= stop:
            exit_ = (k, stop, tag); break
        if not (trail and atr) and hi >= tgt:
            exit_ = (k, max(o, tgt) if k > k0 else tgt, "목표"); break
        if trail and atr:
            peak = max(peak, hi)
            stop = max(stop, peak - 3 * atr)
    if exit_ is None and k0 + hold <= len(h):
        k = k0 + hold - 1
        exit_ = (k, float(h["종가"].iloc[k]), "기간만료")
    last_k = exit_[0] if exit_ else len(h) - 1
    last_px = exit_[1] if exit_ else float(h["종가"].iloc[-1])
    r.update(최근가=round(last_px, 2), 최근일=h.index[last_k].strftime("%Y%m%d"),
             수익률=round(last_px / px - 1, 4), R=round((last_px - px) / (px - stop), 2) if px > stop else None)
    if exit_:
        r.update(상태="종료", 청산일=h.index[exit_[0]].strftime("%Y%m%d"), 청산가=round(exit_[1], 2), 청산사유=exit_[2])
    if ib is not None and len(ib):
        try:
            a = float(ib["시가"].iloc[ib.index.searchsorted(h.index[k0])])
            b = float(ib["종가"].iloc[min(ib.index.searchsorted(h.index[last_k]), len(ib) - 1)])
            r["지수수익률"] = round(b / a - 1, 4)
        except Exception:  # noqa: BLE001
            pass
    return r


def grade(picks: pd.DataFrame, md: S.MarketData, today: str) -> pd.DataFrame:
    live = picks[~picks["상태"].isin(["종료", "미체결"])]
    if live.empty:
        return picks
    start = min(live["신호일"].astype(str))
    st = (datetime.strptime(start, "%Y%m%d") - timedelta(days=5)).strftime("%Y%m%d")
    idx = {}
    for mkt, code in (("KOSPI", "1001"), ("KOSDAQ", "2001")):
        try:
            idx[mkt] = md.index_ohlcv(st, today, code)
        except Exception as e:  # noqa: BLE001
            log(f"  지수 실패 {code}: {e!r}")
    cache: dict[str, pd.DataFrame] = {}
    for i, row in live.iterrows():
        t = row["종목코드"]
        try:
            if t not in cache:
                cache[t] = S.sanitize(md.history(st, today, t))
            r = score_one(row.to_dict(), cache[t], idx.get(row["시장"]))
            for k, v in r.items():
                if k in picks.columns or k in COLS:
                    picks.loc[i, k] = v
        except Exception as e:  # noqa: BLE001
            log(f"  채점 실패 {t}: {type(e).__name__}")
    return picks


def summarize(picks: pd.DataFrame) -> dict:
    def block(df: pd.DataFrame) -> dict:
        done = df[df["상태"] == "종료"]
        filled = df[df["상태"].isin(["보유", "종료"])]
        x = pd.to_numeric(done["수익률"], errors="coerce").dropna()
        rr = pd.to_numeric(done["R"], errors="coerce").dropna()
        ix = pd.to_numeric(done["지수수익률"], errors="coerce")
        return {"등록": int(len(df)), "체결": int(len(filled)), "미체결": int((df["상태"] == "미체결").sum()),
                "보유중": int((df["상태"] == "보유").sum()), "종료": int(len(done)),
                "승률": round(float((x > 0).mean()), 3) if len(x) else None,
                "평균수익률": round(float(x.mean()), 4) if len(x) else None,
                "평균R": round(float(rr.mean()), 2) if len(rr) else None,
                "지수대비": round(float((x - ix.loc[x.index]).mean()), 4) if len(x) and ix.loc[x.index].notna().any() else None,
                "목표도달": int((done["청산사유"] == "목표").sum()),
                "손절": int(done["청산사유"].astype(str).str.startswith("손절").sum())}

    out = {"갱신": datetime.now().isoformat(timespec="minutes"), "시작일": picks["신호일"].min() if len(picks) else None,
           "전체": block(picks), "전략별": {}, "고수조건별": {},
           "구분별": {g: block(picks[picks["구분"] == g]) for g in ("매수 후보", "관찰") if "구분" in picks and (picks["구분"] == g).any()},
           "국면별": {g: block(picks[picks["국면"] == g]) for g in ("상승장", "횡보장", "하락장") if "국면" in picks and (picks["국면"] == g).any()},
           "판단기준": "종료 30건 이상, 지수대비 +, 평균R +일 때 '실전 검증 통과'로 본다"}
    for key, name, _ in STRATS:
        sub = picks[picks["전략"] == key]
        if len(sub):
            b = block(sub)
            b["이름"] = name
            b["실전판정"] = ("표본 부족" if b["종료"] < 30 else
                         "통과" if (b["지수대비"] or 0) > 0 and (b["평균R"] or 0) > 0 else "미통과")
            out["전략별"][key] = b
    out["복기"] = review_summary(picks)
    tags = picks["고수조건"].fillna("").astype(str)
    for tag in sorted({t for s in tags for t in s.split(",") if t}):
        out["고수조건별"][tag] = block(picks[tags.str.split(",").apply(lambda z: tag in z)])
    keep = picks.sort_values(["신호일", "전략"], ascending=[False, True]).head(60)
    out["최근"] = json.loads(keep[[c for c in COLS if c in keep]].to_json(orient="records", force_ascii=False))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="등록할 스크리너 기준일 (기본: out/ 의 최신 날짜)")
    a = ap.parse_args()
    day = a.date
    if not day and OUT.exists():
        day = max((p.name for p in OUT.iterdir() if p.is_dir()), default=None)
    TRK.mkdir(parents=True, exist_ok=True)
    picks = load()
    if day:
        picks = register(picks, day)
    md = S.MarketData(S.Config().request_sleep)
    today = datetime.now().strftime("%Y%m%d")
    picks = grade(picks, md, today)
    picks = review(picks, md, today)
    picks[[c for c in COLS if c in picks]].to_csv(TRK / "picks.csv", index=False, encoding="utf-8-sig")
    summ = summarize(picks)
    (TRK / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    e = summ["전체"]
    log("[복기] " + " · ".join(f"{v['이름']} 종료 {v['종료']} 손실 {v['손실']}" for v in summ["복기"]["전략별"].values()))
    log(f"[추적] 등록 {e['등록']} · 체결 {e['체결']} · 종료 {e['종료']} · 보유 {e['보유중']}")


if __name__ == "__main__":
    main()
