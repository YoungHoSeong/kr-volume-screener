"""
5개 전략 백테스트 — 과거 각 거래일에 screener 와 동일한 조건을 적용해 신호를 만들고 이후 성과를 측정

    python backtest.py --end 20261208 --days 250

데이터
  - 일별 전종목 시세: KRX (pykrx get_market_ohlcv_by_ticker) → 상장폐지 종목 포함 (생존 편향 완화)
  - 수정주가: KRX 등락률을 연쇄해 액면분할·병합을 보정
  - 일별 외국인·기관 순매수: KRX
진입/청산
  - 신호일 다음 거래일 시가 진입
  - 5/10/20 거래일 보유 후 종가 청산
  - 손절 규칙: 보유 20일 중 신호일 기준 '최근 20일 저점' 이탈 시 청산 (시가가 이미 아래면 시가 청산)
비교 기준
  - 같은 날 시장 지수 (KOSPI / KOSDAQ) 같은 구간 수익률
  - 같은 날 거래대금 30억 이상 보통주 전체의 같은 구간 평균 (무작위 선택 기준선)
한계
  - DART 공시 필터 미반영, 체결 슬리피지·수수료·세금 미반영, 과거 관리종목 지정 여부 미반영
"""
from __future__ import annotations

import argparse
import warnings
import json
import os
import re

warnings.filterwarnings("ignore", category=RuntimeWarning)   # 0으로 나눔 경고 수십만 줄이 로그·속도를 잡아먹음
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import expert_rules as E
import leaders as LD
import levels as L
import leading as LG
import screener as S

HOLDS = (5, 10, 20)
DEDUP_DAYS = 10            # 같은 종목·같은 전략 신호는 10거래일 내 첫 신호만 집계
BASELINE_MIN_VALUE = 3_000_000_000


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ─────────────────────────────────────────────────────────────
# 데이터 수집
# ─────────────────────────────────────────────────────────────
def collect(md: S.MarketData, tdays: list[str], flow_days: list[str], deadline: float | None = None):
    """전 종목 일별 시세 + 외국인·기관 순매수. 보관해 둔 날짜(krx_cache)는 읽고, 없는 날짜만 KRX에서 받아 월 단위로 저장.
    deadline(time.time() 기준)이 지나면 받기를 멈추고 그때까지 받은 것만 돌려준다(캐시 채우기용)."""
    import krx_cache as C
    t0 = time.time()
    cached = C.load_price(tdays)
    have = set(cached["날짜"].astype(str)) if not cached.empty else set()
    miss = [d for d in tdays if d not in have]
    log(f"  시세 캐시 {len(have)}일 · 새로 받을 {len(miss)}일")
    snaps, buf, cur_m = [], [], None

    def flush():
        if buf:
            C.save_price(pd.concat(buf, ignore_index=True))
            buf.clear()

    for i, d in enumerate(miss):
        if deadline and time.time() > deadline:
            log("  시간 한도 도달 — 시세 받기 중단")
            break
        if cur_m and d[:6] != cur_m:
            flush()
        cur_m = d[:6]
        for mkt in ("KOSPI", "KOSDAQ"):
            try:
                df = md.snapshot(d, mkt).copy()
            except Exception as e:  # noqa: BLE001
                log(f"  스냅샷 실패 {d} {mkt}: {e!r}")
                continue
            if df.empty:
                continue
            if "시가총액" not in df.columns:
                try:
                    df = df.join(md.market_cap(d, mkt)[["시가총액"]], how="left")
                except Exception as e:  # noqa: BLE001
                    log(f"  시총 실패 {d} {mkt}: {e!r}")
                    df["시가총액"] = np.nan
            df["시장"] = mkt
            df["날짜"] = d
            df = df.reset_index().rename(columns={df.index.name or "index": "종목코드", "티커": "종목코드"})
            snaps.append(df)
            buf.append(df)
        if i % 25 == 0:
            log(f"  시세 {i + 1}/{len(miss)} ({time.time() - t0:.0f}s)")
    flush()
    parts = ([cached] if not cached.empty else []) + snaps
    panel = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=C.PRICE_COLS)
    if "종목코드" not in panel.columns:
        panel = panel.rename(columns={panel.columns[0]: "종목코드"})
    panel["종목코드"] = panel["종목코드"].astype(str).str.zfill(6)
    panel["날짜"] = panel["날짜"].astype(str)

    cf = C.load_flow(flow_days)
    longs = [cf] if not cf.empty else []
    fbuf, cur_m = [], None

    def fflush():
        if fbuf:
            C.save_flow(pd.concat(fbuf, ignore_index=True))
            fbuf.clear()

    for inv in ("외국인", "기관합계"):
        have_f = set(cf.loc[cf["투자자"] == inv, "날짜"].astype(str)) if not cf.empty else set()
        fmiss = [d for d in flow_days if d not in have_f]
        log(f"  수급 {inv} 캐시 {len(have_f)}일 · 새로 받을 {len(fmiss)}일")
        cur_m = None
        for i, d in enumerate(fmiss):
            if deadline and time.time() > deadline:
                log("  시간 한도 도달 — 수급 받기 중단")
                break
            if cur_m and d[:6] != cur_m:
                fflush()
            cur_m = d[:6]
            for mkt in ("KOSPI", "KOSDAQ"):
                try:
                    sr = md.net_purchase(d, d, mkt, inv)["순매수거래대금"]
                except Exception as e:  # noqa: BLE001
                    log(f"  수급 실패 {d} {mkt} {inv}: {e!r}")
                    continue
                x = sr.rename("순매수거래대금").reset_index()
                x.columns = ["종목코드", "순매수거래대금"]
                x["날짜"], x["시장"], x["투자자"] = d, mkt, inv
                longs.append(x)
                fbuf.append(x)
            if i % 50 == 0:
                log(f"  수급 {inv} {i + 1}/{len(fmiss)} ({time.time() - t0:.0f}s)")
        fflush()
    lf = pd.concat(longs, ignore_index=True) if longs else pd.DataFrame(columns=C.FLOW_COLS)
    lf["종목코드"] = lf["종목코드"].astype(str).str.zfill(6)
    lf["날짜"] = lf["날짜"].astype(str)
    flows = {}
    for inv in ("외국인", "기관합계"):
        g = lf[lf["투자자"] == inv]
        flows[inv] = (g.pivot_table(index="종목코드", columns="날짜", values="순매수거래대금", aggfunc="sum")
                      if not g.empty else pd.DataFrame())   # 종목 x 날짜
    return panel, flows


def adjusted_histories(panel: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """KRX 등락률 연쇄로 수정주가 (마지막 날 = 실제 가격) 를 만든다"""
    out = {}
    panel = panel.sort_values(["종목코드", "날짜"])
    for t, g in panel.groupby("종목코드", sort=False):
        g = g[g["종가"] > 0]
        if len(g) < 2:
            continue
        r = g["등락률"].astype(float).fillna(0).values / 100.0
        adj = np.cumprod(np.concatenate([[1.0], 1 + r[1:]])) * float(g["종가"].iloc[0])
        f = adj / g["종가"].astype(float).values
        f = f / f[-1]
        h = pd.DataFrame({
            "시가": g["시가"].astype(float).values * f,
            "고가": g["고가"].astype(float).values * f,
            "저가": g["저가"].astype(float).values * f,
            "종가": g["종가"].astype(float).values * f,
            "거래량": g["거래량"].astype(float).values / f,
        }, index=pd.to_datetime(g["날짜"].values, format="%Y%m%d"))
        out[t] = S.sanitize(h)
    return out


# ─────────────────────────────────────────────────────────────
# 신호 재현 (screener.run 과 같은 조건)
# ─────────────────────────────────────────────────────────────
class _SigCheckpoint:
    """백테스트 신호 체크포인트 (cache/btsig/<규칙 지문>.enc, data-cache 브랜치에 암호화 보관).
    규칙 지문 = 신호를 만드는 코드 파일들의 해시. 코드가 바뀌면 새 지문이라 옛 신호를 쓰지 않는다."""

    LEGACY: dict = {"90f15440648b": "3decbce29654", "25cb992837a6": "3decbce29654", "746a7a51be74": "3decbce29654", "16750f744dfe": "3decbce29654", "a49f17ac36ef": "3decbce29654", "15b64c8612f0": "3decbce29654", "83f6619bc87b": "3decbce29654"}   # 새 지문 → 같은 신호 코드의 옛 지문 (지문 계산 방식 변경 전 체크포인트 재사용)
    FILES = ("backtest.py", "screener.py", "expert_rules.py", "patterns.py", "levels.py", "groups.py", "fundamentals.py")

    def __init__(self):
        import hashlib
        h = hashlib.sha256()
        for f in self.FILES:
            p = Path(__file__).with_name(f)
            if p.exists():
                b = p.read_bytes()
                if f == "backtest.py":                      # 계좌 시뮬레이션(청산 규칙)은 신호와 무관 → 지문에서 뺀다
                    b = re.sub(rb"\ndef portfolio_sim\(.*?(?=\ndef )", b"\n", b, flags=re.S)
                    b = re.sub(rb"\n[^\n]*LEGACY: dict[^\n]*", b"", b)
                h.update(b)
        self.key = h.hexdigest()[:12]
        self.key = self.LEGACY.get(self.key, self.key)
        self.dir = Path("cache") / "btsig" / self.key
        self.path = self.dir / f"{os.getenv('BT_SHARD', 'main')}.enc"      # 병렬 잡마다 자기 조각 파일
        self.data: dict = {}
        self.dirty = False
        self.on = Path("cache").is_dir() and bool(os.getenv("DASHBOARD_PASSWORD"))

    def load(self) -> dict:
        """같은 규칙 지문의 조각 파일을 모두 합쳐 읽는다 (자기 조각은 이어 쓰기용으로 따로 보관)"""
        if not self.on or not self.dir.exists():
            return {}
        import gzip, pickle
        import vault
        allp = {}
        for f in sorted(self.dir.glob("*.enc")):
            try:
                raw = vault.decrypt(json.loads(f.read_text(encoding="utf-8")), os.environ["DASHBOARD_PASSWORD"])
                part = pickle.loads(gzip.decompress(raw))
            except Exception as e:  # noqa: BLE001
                log(f"  신호 체크포인트 읽기 실패 {f.name} {type(e).__name__}")
                continue
            allp.update(part)
            if f == self.path:
                self.data = dict(part)
        return allp

    def add(self, d: str, rows: list) -> None:
        if self.on:
            self.data[d] = rows
            self.dirty = True

    def flush(self) -> None:
        if not (self.on and self.dirty):
            return
        import gzip, pickle
        import vault
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = gzip.compress(pickle.dumps(self.data, protocol=4), compresslevel=6, mtime=0)
        self.path.write_text(json.dumps(vault.encrypt(raw, os.environ["DASHBOARD_PASSWORD"])), encoding="utf-8")
        self.dirty = False


def signals_for_day(d: str, day: pd.DataFrame, hist: dict, flows: dict, fdays: list[str], cfg: S.Config,
                    names: dict) -> list[dict]:
    ts = pd.Timestamp(d)
    fi = fdays.index(d) if d in fdays else None
    if fi is None or fi < 9:
        return []
    last10, last5 = fdays[fi - 9:fi + 1], fdays[fi - 4:fi + 1]
    fo, fk = flows["외국인"], flows["기관합계"]
    comb = fo.reindex(columns=last10).add(fk.reindex(columns=last10), fill_value=0)

    uni = day[(day["거래량"] > 0) & (day["시가"] > 0)]
    uni = uni[[S.is_common_stock(t, names.get(t, ""), cfg) for t in uni.index]]
    v, c = uni["거래대금"], uni["등락률"]
    pre = {
        "surge": uni[(v >= cfg.min_trading_value) & (c > cfg.chg_lower) & (c < cfg.chg_upper)].index,
        "dryup": uni[(v >= cfg.d_min_value) & (c > cfg.d_chg_lower) & (c < cfg.d_chg_upper)].index,
        "reversal": uni[(v >= cfg.r_min_value) & (c > cfg.r_chg_lower) & (c < cfg.r_chg_upper)].index,
        "pullback": uni[(v >= cfg.p_min_value) & (c > cfg.chg_lower) & (c < cfg.chg_upper)].index,
        "shot": uni[(v >= cfg.s_prefilter_value) & (c > cfg.s_chg_lower) & (c < cfg.s_chg_upper)].index,
    }
    streak = comb.apply(S.streak_from_end, axis=1)
    sum10 = comb.sum(axis=1)
    ratio = (sum10.reindex(uni.index) / uni["시가총액"].astype(float)).fillna(0)
    pre["bottom"] = uni[(v >= 1_000_000_000) & (c > -2)].index
    pre["lead"] = uni[(v >= 3_000_000_000) & (c > -3) & (c < 5)].index          # 선행 신호(VCP·스퀴즈·OBV): 큰 캔들 전 자리
    pre["quiet"] = uni[(v >= cfg.q_min_value) & (streak.reindex(uni.index).fillna(0) >= cfg.q_min_streak)
                       & (ratio >= cfg.q_min_flow_ratio)].index

    targets = set().union(*[set(x) for x in pre.values()])
    out = []
    rs_raw_d, tt_d = {}, {}
    for t in targets:
        h = hist.get(t)
        if h is None:
            continue
        pos = h.index.searchsorted(ts, side="right")
        if pos == 0 or h.index[pos - 1] != ts or pos < cfg.min_history:
            continue
        hh = h.iloc[:pos]
        s = uni.loc[t]
        try:
            m = S.compute_metrics(hh, cfg)
            ex = {**S.extra_metrics(hh), **S.trend_metrics(hh), **S.shot_metrics(hh, cfg)}
        except Exception:  # noqa: BLE001
            continue
        row = {"종목코드": t, "종목명": names.get(t, ""), "시장": s["시장"], "종가": float(hh["종가"].iloc[-1]),
               "등락률": float(s["등락률"]), "거래대금": float(s["거래대금"]),
               "회전율": float(s["거래대금"]) / float(s["시가총액"]) if s.get("시가총액") else None, **m, **ex}
        for inv, df in (("외국인", fo), ("기관합계", fk)):
            row[f"{inv}_당일"] = float(df.at[t, d]) if t in df.index and d in df.columns else None
            row[f"{inv}_5일"] = float(df.loc[t, last5].sum()) if t in df.index else None
        if t in comb.index:
            row["합산순매수_연속일"] = int(streak.get(t, 0))
            row["합산순매수_10일"] = float(sum10.get(t, 0))
            row["합산순매수_10일_시총비"] = float(ratio.get(t, 0))
            row["외국인_10일"] = float(fo.loc[t, last10].sum()) if t in fo.index else None
            row["기관합계_10일"] = float(fk.loc[t, last10].sum()) if t in fk.index else None

        try:
            flags = {f"조건_{k}": v for k, v in E.expert_flags(hh).items()}
        except Exception:  # noqa: BLE001
            flags = {}
        try:
            rs_raw_d[t] = LD.rs_raw(hh["종가"].astype(float))
            tt_d[t] = bool(LD.trend_template(hh)["트렌드템플릿"])
        except Exception:  # noqa: BLE001
            pass
        checks = {
            "surge": (lambda r: S.exclusion_reason(r, cfg), lambda r: S.score(r, r)),
            "quiet": (lambda r: S.quiet_reject(r, cfg), S.score_quiet),
            "dryup": (lambda r: S.dryup_reject(r, cfg), S.score_dryup),
            "reversal": (lambda r: S.reversal_reject(r, cfg), S.score_reversal),
            "pullback": (lambda r: S.pullback_reject(r, cfg), S.score_pullback),
            "shot": (lambda r: S.shot_reject(r, cfg), S.score_shot),
        }
        lv_cache = None
        try:                                                     # 과대낙폭: 20일 −25%↓ 또는 20일선 이격 85%↓ 또는 RSI(14) 25↓
            cc = hh["종가"].astype(float); dlt = cc.diff()
            up_, dn_ = dlt.clip(lower=0).rolling(14).mean(), (-dlt.clip(upper=0)).rolling(14).mean()
            rsi = float(100 - 100 / (1 + up_.iloc[-1] / dn_.iloc[-1])) if dn_.iloc[-1] > 0 else 100.0
            r20 = float(cc.iloc[-1] / cc.iloc[-21] - 1); gap20 = float(cc.iloc[-1] / cc.tail(20).mean())
            od = {"RSI14": round(rsi, 1), "이격20": round(gap20, 3),
                  "과대낙폭": bool(r20 <= -0.25 or gap20 <= 0.85 or rsi <= 25)}
        except Exception:  # noqa: BLE001
            od = {}
        if t in pre["bottom"]:                                   # 바닥 패턴: 돌파 당일 신호만 (within=1)
            try:
                import patterns as PT
                bp = PT.bottom_patterns(hh, cfg, within=1)
            except Exception:  # noqa: BLE001
                bp = {}
            for pk, p in bp.items():
                modes = [("bottom", "breakout"), ("bottom_tb", "throwback")] if pk in ("dbl", "ihs") else [("base", "breakout")]
                for skey, mode in modes:
                    blv = PT.levels(p, row["종가"], mode)
                    out.append({"날짜": d, "전략": skey, "종목코드": t, "종목명": row["종목명"], "시장": row["시장"],
                                "총점": 50, "신호종가": row["종가"], "손절가": float(blv["무효화"]), "패턴": p["패턴"],
                                "계획_진입": float(blv["진입참고"]), "계획_손절": float(blv["무효화"]),
                                "계획_목표": float(blv["1차저항"]), "계획_손익비": blv["손익비_진입참고"],
                                "계획_통과": bool(blv["손익비_통과"]), **flags})
        if t in pre["lead"]:                                     # 선행 신호 3종 (leading.py)
            for ld in LG.detect(hh):
                try:
                    r0 = {**row, **S.price_levels(row)}
                    r0["진입참고"], r0["무효화"] = row["종가"], ld["손절"]
                    plv = {**r0, **L.candidate_levels(hh, r0, cfg)}
                    plan = {"계획_진입": float(plv["진입참고"]), "계획_손절": float(plv["무효화"]),
                            "계획_목표": float(plv["1차저항"]) if plv.get("1차저항") else None,
                            "계획_손익비": plv.get("손익비_진입참고"), "계획_통과": bool(plv.get("손익비_통과"))}
                except Exception:  # noqa: BLE001
                    plan = {"계획_통과": False}
                out.append({"날짜": d, "전략": ld["전략"], "종목코드": t, "종목명": row["종목명"], "시장": row["시장"],
                            "총점": ld["점수"], "신호종가": row["종가"], "손절가": float(ld["손절"]), "패턴": ld["근거"],
                            **plan, **flags})
        for key, (rej, sc) in checks.items():
            if t not in pre[key]:
                continue
            try:
                if rej(row):
                    continue
                total = sc(row)["총점"]
            except Exception:  # noqa: BLE001
                continue
            # 스크리너와 같은 규칙의 진입·손절·목표 (그날까지의 데이터만 사용)
            try:
                if key == "shot":
                    plv = S.shot_levels(row)
                else:
                    r0 = {**row, **S.price_levels(row)}
                    r0.update(L.entry_plan(key, r0))                 # 스크리너와 같은 패턴별 진입 자리
                    plv = {**r0, **L.candidate_levels(hh, r0, cfg)}
                plan = {"계획_진입": float(plv["진입참고"]), "계획_손절": float(plv["무효화"]),
                        "계획_목표": float(plv["1차저항"]) if plv.get("1차저항") else None,
                        "계획_손익비": plv.get("손익비_진입참고"), "계획_통과": bool(plv.get("손익비_통과"))}
            except Exception:  # noqa: BLE001
                plan = {"계획_통과": False}
            out.append({"날짜": d, "전략": key, "종목코드": t, "종목명": row["종목명"], "시장": row["시장"],
                        "총점": total, "신호종가": row["종가"], **od,
                        "손절가": float(row["슈팅중간값"] if key == "shot" else row["최근20일저점"]),
                        **({"대기진입가": lv["진입참고"], "대기손절가": lv["무효화"], "목표가": lv["1차저항"],
                            "중간값": row["슈팅중간값"], "MA20": row["MA20"]}
                           if key == "shot" and (lv := S.shot_levels(row)) else {}), **plan, **flags})
    ranks = LD.rank_rs(rs_raw_d)
    for o in out:
        o["RS"] = ranks.get(o["종목코드"])
        o["주도주"] = bool(tt_d.get(o["종목코드"]) and (o["RS"] or 0) >= 80)
    return out


# ─────────────────────────────────────────────────────────────
# 성과 측정
# ─────────────────────────────────────────────────────────────
def forward(sig: pd.DataFrame, hist: dict, idx: dict, baseline: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for _, s in sig.iterrows():
        h = hist[s["종목코드"]]
        ts = pd.Timestamp(s["날짜"])
        p = h.index.searchsorted(ts, side="right")       # 다음 거래일 위치
        if p >= len(h):
            continue
        entry = float(h["시가"].iloc[p])
        if entry <= 0:
            continue
        r = dict(s)
        r["진입일"] = h.index[p].strftime("%Y%m%d")
        r["진입가"] = entry
        ib = idx.get(s["시장"])
        for n in HOLDS:
            e = p + n - 1
            if e < len(h):
                r[f"수익률_{n}일"] = float(h["종가"].iloc[e]) / entry - 1
                if ib is not None:
                    try:
                        i0 = ib.index.searchsorted(h.index[p])
                        i1 = ib.index.searchsorted(h.index[e])
                        r[f"지수_{n}일"] = float(ib["종가"].iloc[i1]) / float(ib["시가"].iloc[i0]) - 1
                    except Exception:  # noqa: BLE001
                        pass
                b = baseline.get(n)
                if b is not None and s["날짜"] in b.index:
                    r[f"기준선_{n}일"] = float(b.loc[s["날짜"]])
        # 손절 규칙 (20일)
        stop = float(s["손절가"])
        e = min(p + 19, len(h) - 1)
        if p + 19 < len(h):
            exit_px, hit = float(h["종가"].iloc[e]), False
            for k in range(p, e + 1):
                o, lo = float(h["시가"].iloc[k]), float(h["저가"].iloc[k])
                if o <= stop:
                    exit_px, hit = o, True
                    break
                if lo <= stop:
                    exit_px, hit = stop, True
                    break
            r["손절규칙_수익률"] = exit_px / entry - 1
            r["손절발동"] = hit
        r["손절폭"] = stop / entry - 1
        rows.append(r)
    return pd.DataFrame(rows)


def shot_zone(sig: pd.DataFrame, hist: dict, wait: int = 10, hold: int = 20) -> dict:
    """슈팅 전략 '대기 진입' 검증: 신호 후 wait일 안에 진입 구간 가격에 닿으면 체결(지정가),
    이후 hold일 안에 손절가 이탈 또는 목표가(슈팅 후 고점) 도달 시 청산, 아니면 hold일째 종가"""
    rows = []
    for _, s in sig[sig["전략"] == "shot"].iterrows():
        if pd.isna(s.get("대기진입가")):
            continue
        h = hist[s["종목코드"]]
        p = h.index.searchsorted(pd.Timestamp(s["날짜"]), side="right")
        entry, stop, tgt = float(s["대기진입가"]), float(s["대기손절가"]), float(s["목표가"])
        fill = None
        for k in range(p, min(p + wait, len(h))):
            o, lo = float(h["시가"].iloc[k]), float(h["저가"].iloc[k])
            if lo <= entry:
                fill = (k, min(o, entry))
                break
        if fill is None:
            rows.append({"체결": False})
            continue
        k0, px = fill
        if k0 + hold >= len(h):
            continue
        out, how = float(h["종가"].iloc[k0 + hold - 1]), "기간만료"
        for k in range(k0, k0 + hold):
            o, hi, lo = (float(h[c].iloc[k]) for c in ("시가", "고가", "저가"))
            if k > k0 and o <= stop:
                out, how = o, "손절"; break
            if lo <= stop:
                out, how = stop, "손절"; break
            if hi >= tgt:
                out, how = (max(o, tgt) if k > k0 else tgt), "목표"; break
        rows.append({"체결": True, "수익률": out / px - 1, "R": (out - px) / (px - stop) if px > stop else None, "청산": how})
    df = pd.DataFrame(rows)
    if df.empty:
        return {"신호": 0}
    f = df[df["체결"]]
    return {"신호": int(len(df)), "체결": int(len(f)), "체결률": round(len(f) / len(df), 3),
            "평균수익률": round(float(f["수익률"].mean()), 4) if len(f) else None,
            "승률": round(float((f["수익률"] > 0).mean()), 3) if len(f) else None,
            "평균R": round(float(f["R"].mean()), 2) if len(f) else None,
            "목표도달": int((f["청산"] == "목표").sum()), "손절": int((f["청산"] == "손절").sum()),
            "기간만료": int((f["청산"] == "기간만료").sum())}


def _exit(h: pd.DataFrame, k0: int, px: float, stop: float, tgt: float, hold: int):
    out, how = float(h["종가"].iloc[k0 + hold - 1]), "기간만료"
    for k in range(k0, k0 + hold):
        o, hi, lo = (float(h[c].iloc[k]) for c in ("시가", "고가", "저가"))
        if k > k0 and o <= stop:
            return o, "손절"
        if lo <= stop:
            return stop, "손절"
        if hi >= tgt:
            return (max(o, tgt) if k > k0 else tgt), "목표"
    return out, how


def shot_entry_variants(sig: pd.DataFrame, hist: dict, wait: int = 10, hold: int = 20) -> dict:
    """슈팅 전략 진입 방식 비교 (같은 신호, 같은 목표=슈팅 후 고점, 손절=중심값-3% 와 진입가-8% 중 가까운 값)
    A 중심값 대기: 진입가 = 중심값 근처(-8% 구간 상단) 지정가
    B 20일선 대기: 저가가 20일선 +3% 이하로 오면 체결
    C 5일선 회복 확인: 종가가 5일선을 다시 넘은 다음날 시가
    D 즉시: 신호 다음날 시가"""
    rows = []
    for _, s in sig[sig["전략"] == "shot"].iterrows():
        if pd.isna(s.get("중간값")) or pd.isna(s.get("목표가")):
            continue
        h = hist[s["종목코드"]]
        p = h.index.searchsorted(pd.Timestamp(s["날짜"]), side="right")
        if p + wait + hold >= len(h):
            continue
        mid, tgt, ma20 = float(s["중간값"]), float(s["목표가"]), float(s["MA20"])
        c = h["종가"].astype(float)
        ma5 = c.rolling(5).mean()
        fills = {}
        za = float(s["대기진입가"])
        for k in range(p, p + wait):
            if float(h["저가"].iloc[k]) <= za:
                fills["A 중심값 대기"] = (k, min(float(h["시가"].iloc[k]), za)); break
        zb = ma20 * 1.03
        for k in range(p, p + wait):
            if zb > mid and float(h["저가"].iloc[k]) <= zb:
                fills["B 20일선 대기"] = (k, min(float(h["시가"].iloc[k]), zb)); break
        for k in range(p - 1, p + wait - 1):                      # 5일선 아래 → 위로 다시 올라선 날의 다음날 시가
            if c.iloc[k] > ma5.iloc[k] and c.iloc[k - 1] <= ma5.iloc[k - 1]:
                fills["C 5일선 회복"] = (k + 1, float(h["시가"].iloc[k + 1])); break
        fills["D 즉시"] = (p, float(h["시가"].iloc[p]))
        base = {"폭발": bool(s.get("조건_키움_선취매_폭발")), "20일선": bool(s.get("조건_키움_눌림_20일선"))}
        for name in ("A 중심값 대기", "B 20일선 대기", "C 5일선 회복", "D 즉시"):
            if name not in fills:
                rows.append({"방식": name, "체결": False, **base}); continue
            k0, px = fills[name]
            stop = max(mid * 0.97, px * 0.92)
            if px <= stop or tgt <= px:
                rows.append({"방식": name, "체결": False, **base}); continue
            out, how = _exit(h, k0, px, stop, tgt, hold)
            rows.append({"방식": name, "체결": True, "수익률": out / px - 1, "R": (out - px) / (px - stop),
                         "청산": how, **base})
    df = pd.DataFrame(rows)
    res = {}
    if df.empty:
        return res

    def block(d):
        f = d[d["체결"]]
        return {"신호": int(len(d)), "체결": int(len(f)), "체결률": round(len(f) / len(d), 3) if len(d) else None,
                "승률": round(float((f["수익률"] > 0).mean()), 3) if len(f) else None,
                "평균수익률": round(float(f["수익률"].mean()), 4) if len(f) else None,
                "평균R": round(float(f["R"].mean()), 2) if len(f) else None,
                "ProfitFactor": round(float(f.loc[f["수익률"] > 0, "수익률"].sum() / -f.loc[f["수익률"] < 0, "수익률"].sum()), 2)
                if len(f) and (f["수익률"] < 0).any() else None,
                "목표도달": int((f["청산"] == "목표").sum()), "손절": int((f["청산"] == "손절").sum())}
    for name, d in df.groupby("방식"):
        res[name] = {"전체": block(d), "거래량10배 폭발 충족": block(d[d["폭발"]])}
    return res


PORTFOLIO_DAYS = 125   # 최근 6개월(약 125거래일)
COST_ROUNDTRIP = 0.003    # 수수료(양방향)·증권거래세·슬리피지 합산 가정 0.3%


def monthly(eq: pd.Series, capital: float) -> dict:
    me = eq.groupby(eq.index.str[:6]).last()
    prev = me.shift(1).fillna(capital)
    return {m: round(float(me[m] / prev[m] - 1), 4) for m in me.index}


from regime import REGIME_PLAYBOOK, market_regime, MAX_POS, RISK_PER_TRADE, SPREAD_SLOTS, DOWN_SLOT  # noqa: E402
import groups as G  # noqa: E402


def _slot_text(regime: bool, slots: dict | None, slot: float) -> str:
    if not regime:
        return f"종목당 평가금액의 {slot:.0%}"
    sl = slots or {k: v["slot"] for k, v in REGIME_PLAYBOOK.items() if v}
    return "종목당 최대 " + "·".join(f"{k} {v:.0%}" for k, v in sl.items())


def portfolio_sim(sig: pd.DataFrame, hist: dict, idx: dict, days: list[str], *, exclude: tuple = (),
                  only: tuple | None = None, mkt_ma: int | None = None, exits: dict | None = None,
                  regime: bool = False, rr_gate: bool = True, min_rs: int | None = None, leaders_only: bool = False,
                  split: bool = False, slots: dict | None = None, risk: float | None = None,
                  short: str | None = None, limit_all: bool = False, group_gate: str | None = None,
                  us_prio: bool = False, entry_close: bool = False, candle: str | None = None,
                  turn_try: bool = False, us_crash: bool = False, no_oversold: bool = False,
                  sup_stop: bool = False, fin: str | None = None,
                  trail_ma: int = 10, profit_ma: int | None = None, trail_up: int | None = None, day3: bool = False, stop_mode: str = "full",
                  capital: float = 10_000_000, slot: float = 0.10, max_pos: int = 10,
                  wait: int = 10, hold: int = 20) -> tuple[dict, pd.DataFrame]:
    """매일 '손익비 통과' 종목을 우리 규칙대로 사고팔았을 때의 계좌 시뮬레이션.
    - 진입: 신호 종가가 진입참고 +3% 위면 10거래일 지정가 대기, 아니면 다음날 시가 (시가가 손절 이하면 취소)
    - 청산: 시가 손절 이하 → 시가, 장중 손절 터치 → 손절가, 목표 도달 → 목표가, 20거래일째 종가
    - 자금: 시작 1,000만원, 신규 매수마다 평가금액의 10%, 최대 10종목, 같은 종목 중복 보유 없음
    - 하루 후보가 남는 슬롯보다 많으면 총점 높은 순
    - split=True: 분할 매수·매도 (오닐·미너비니 피라미딩)
        1차 60% 매수 → 종가가 1차 체결가 +3% 이상이면 다음 판단일 종가에 나머지 40% 추가, 손절을 1차 체결가(본전)로 올림.
        내려갈 때 추가매수(물타기)는 하지 않음.
        1차 저항 도달 시 절반 매도 + 손절 본전, 나머지는 추적 손절(최고가 − 3×ATR) 또는 보유 한도일 종가
    - short='A'/'B': 단기 스윙 (쿨라매기·미너비니식)
        손절 = 계획 손절과 (체결가 − ATR) 중 높은 값, 체결일 장 마감 후 체결일 저가 −0.5% 로 한 번 더 좁힘(더 높을 때만).
        수량은 이 짧은 손절 기준 손실 2% 로 계산. 5거래일째 종가가 체결가 이하면 정리(시간 손절).
        A: 5일 안에 +1R 도달 시 절반 익절·손절 본전, 나머지는 종가가 10일선 아래면 정리 (최대 20일)
        B: 1차 저항 전량 익절 (최대 20일)
    - limit_all=True: '지금 구간' 종목도 다음날 시가 대신 진입가 지정가(10거래일)로만 체결 — 갭상승 추격 매수 없음
    - group_gate='sector' / 'sector_theme': 매수 여부를 지수 국면 대신 종목의 업종(또는 업종·테마) 추세로 결정.
        업종 추세 상승(또는 소속 테마 하나라도 상승)일 때만 매수, 지수 국면은 비중만 조절(하락장도 10%로 매수)
    - us_prio=True: 같은 날 후보 중 전날 밤 미국 연결 섹터가 +1.5% 이상인 종목을 먼저 (그 다음 총점)
    - entry_close=True: 신호일 종가에 매수(종가베팅, 넥스트레이드 종가매매시장 가정). 다음날 시가부터 손절 판정
    - candle='음봉'/'양봉': 신호일 캔들이 음봉(종가<시가)·양봉인 후보만
    - sup_stop=True: 단기 스윙 손절을 진입가−ATR 대신 '돌파한 옛 고점·매물대' 지지 바로 아래(−0.3ATR, 0.5~2.5ATR 범위)로
    - short="M"/"L": 중기·장기 보유 규칙 (horizon_levels 손절·목표, 1/3씩 두 번 익절 후 본전 손절, 나머지는 20/60일선 종가 이탈)
    - fin="no_bad"/"good": 신호일에 공개된 최신 보고서 기준 재무 '주의' 제외 / '양호'만
    - no_oversold=True: 과대낙폭(20일 −25%↓, 20일선 이격 85%↓, RSI14 25↓ 중 하나) 후보 제외
    - short='C': 단기 스윙 손절·시간 손절은 A와 같고, 익절은 장대양봉(시가 대비 종가 +5%↑, 수익 중)인 날 종가에 전량
    - turn_try=True: 지수 하락장이어도 '전환 시도'(지수 > 20일선, 20일선이 5일 전보다 높음, 지수 < 60일선)면 눌림목만 비중 10%로 매수
    - us_crash=True: 전날 밤 미국(S&P500·나스닥 중 약한 쪽) −2%↓ 다음날, 업종·테마 상승 종목이 신호 종가보다 낮게(갭하락) 시작하면 시초가 매수"""
    exits = exits or {}
    gate = sig["계획_통과"].fillna(False).astype(bool) if rr_gate else pd.Series(True, index=sig.index)
    cand = sig[(sig["날짜"].isin(days)) & gate & (~sig["전략"].isin(exclude)) & sig["계획_목표"].notna()].copy()
    if only:
        cand = cand[cand["전략"].isin(only)]
    if min_rs is not None and "RS" in cand:
        cand = cand[cand["RS"].fillna(0) >= min_rs]
    if leaders_only and "주도주" in cand:
        cand = cand[cand["주도주"].fillna(False).astype(bool)]
    reg = {m: market_regime(ib) for m, ib in idx.items()} if regime else {}
    mkt_ok = {}
    if mkt_ma:                                                   # 시장 필터: 지수 종가 > 지수 N일선일 때만 신규 진입
        for mkt, ib in idx.items():
            c = ib["종가"].astype(float)
            ok = c > c.rolling(mkt_ma).mean()
            mkt_ok[mkt] = {d.strftime("%Y%m%d"): bool(v) for d, v in ok.items()}
    if fin and "재무등급" in cand:                                # 실적·재무 필터 (no_bad: '주의' 제외, good: '양호'만)
        cand = cand[cand["재무등급"] != "주의"] if fin == "no_bad" else cand[cand["재무등급"] == "양호"]
    if no_oversold and "과대낙폭" in cand:
        cand = cand[~cand["과대낙폭"].fillna(False).astype(bool)]
    if candle and "신호캔들" in cand:
        cand = cand[cand["신호캔들"] == candle]
    if us_crash:
        ok_u = cand.get("미장지수", pd.Series(index=cand.index, dtype=float)).astype(float) <= -0.02
        ok_u &= cand.get("업종추세", pd.Series(index=cand.index, dtype=object)).eq("상승") | \
            (cand.get("상승테마수", pd.Series(0, index=cand.index)).fillna(0).astype(float) > 0)
        cand = cand[ok_u]
    tt_map = {}
    if turn_try:
        for mkt, ib in idx.items():
            c = ib["종가"].astype(float); m20, m60 = c.rolling(20).mean(), c.rolling(60).mean()
            ok = (c > m20) & (m20 > m20.shift(5)) & (c < m60)
            tt_map[mkt] = {x.strftime("%Y%m%d"): bool(v) for x, v in ok.items()}
    if group_gate:
        ok_g = cand.get("업종추세", pd.Series(index=cand.index, dtype=object)).eq("상승")
        if group_gate == "sector_theme":
            ok_g |= cand.get("상승테마수", pd.Series(0, index=cand.index)).fillna(0).astype(float) > 0
        cand = cand[ok_g]
    if us_prio:
        cand["_us"] = (cand.get("미장등락", pd.Series(index=cand.index, dtype=float)).fillna(0) >= 0.015).astype(int)
        cand = cand.sort_values(["날짜", "_us", "총점"], ascending=[True, False, False])
    else:
        cand = cand.sort_values(["날짜", "총점"], ascending=[True, False])
    by_day = {d: g for d, g in cand.groupby("날짜")}
    cal = [d for d in days]
    cash, pos, pend, trades, curve = capital, {}, {}, [], []

    def px(t, d, col):
        h = hist.get(t)
        ts = pd.Timestamp(d)
        if h is None or ts not in h.index:
            return None
        return float(h.at[ts, col])

    def equity(d):
        v = cash
        for t, p in pos.items():
            c = px(t, d, "종가")
            v += p["수량"] * (c if c else p["매수가"])
        return v

    for i, d in enumerate(cal):
        # 1) 대기 주문 체결 확인
        for t in list(pend):
            o = pend[t]
            lo, op = px(t, d, "저가"), px(t, d, "시가")
            if lo is None:
                continue
            if i > o["만료"]:
                del pend[t]; continue
            if o["방식"] in ("시가", "종가", "갭하락시가") or lo <= o["진입"]:
                fill = op if o["방식"] in ("시가", "갭하락시가") else o["신호종가"] if o["방식"] == "종가" else min(op, o["진입"])
                del pend[t]
                if o["방식"] == "갭하락시가" and not (op < o["신호종가"]):
                    continue
                if fill <= o["손절"] or (o["목표"] and fill >= o["목표"]) or len(pos) >= max_pos:
                    continue
                atr0 = None
                h0 = hist[t]; k0 = h0.index.searchsorted(pd.Timestamp(d))
                seg0 = h0.iloc[max(0, k0 - 22):k0]
                if len(seg0) >= 5:
                    pc0 = seg0["종가"].shift(1)
                    atr0 = float(pd.concat([seg0["고가"] - seg0["저가"], (seg0["고가"] - pc0).abs(), (seg0["저가"] - pc0).abs()], axis=1).max(axis=1).mean())
                stop0 = o["손절"]
                hz = None
                if short in ("M", "L"):                           # 중기·장기 보유: 기간별 손절·목표 (horizon_levels, 전날까지 데이터)
                    if not atr0:
                        continue
                    hl = L.horizon_levels(h0.iloc[:k0], {"진입참고": fill, "1차저항": o.get("목표"), "무효화": o["손절"],
                                                         "스윙손절": fill - atr0, "ATR": atr0})
                    tag = "중기" if short == "M" else "장기"
                    st_, t2_ = hl.get(f"{tag}_손절"), hl.get(f"{tag}_목표")
                    t1_ = (o.get("목표") if short == "M" else hl.get("중기_목표"))
                    if not st_ or not t2_ or not t1_ or not (st_ < fill < t1_ < t2_):
                        continue
                    stop0, hz = float(st_), {"T1": float(t1_), "T2": float(t2_), "ma": 20 if short == "M" else 60,
                                             "한도": 60 if short == "M" else 250, "깊이": 0 if short == "M" else 1}
                elif short and atr0 and stop_mode != "plan":
                    stop0 = max(stop0, fill - (2 * atr0 if stop_mode == "atr2" else atr0))
                    if sup_stop:                                  # 돌파한 옛 고점·매물대 지지 바로 아래 (전날까지 데이터)
                        sp_, _ = L.support_stop(h0.iloc[:k0], fill, atr0, 0)
                        if sp_ and sp_ < fill:
                            stop0 = sp_
                amt = min(cash, equity(d) * o.get("비중", slot))
                if risk:                                         # 한 종목 손절 손실 ≤ 총자산 × risk
                    amt = min(amt, equity(d) * risk / (fill - stop0) * fill)
                q = int(amt // fill)
                if q <= 0:
                    continue
                q2 = 0
                if split:
                    q2 = q - int(q * 0.6); q -= q2
                    if q <= 0:
                        continue
                cash -= q * fill
                ex = o.get("청산규칙") or exits.get(o["전략"], {})
                atr = None
                if ex.get("mode") == "trail" or split:
                    h = hist[t]; k = h.index.searchsorted(pd.Timestamp(d))
                    seg = h.iloc[max(0, k - 22):k]
                    if len(seg) >= 5:
                        pc = seg["종가"].shift(1)
                        tr_ = pd.concat([seg["고가"] - seg["저가"], (seg["고가"] - pc).abs(), (seg["저가"] - pc).abs()], axis=1).max(axis=1)
                        atr = float(tr_.mean())
                if short:
                    o = {**o, "손절": stop0}
                    atr = atr0
                pos[t] = {**o, "매수가": fill, "수량": q, "매수일": d, "보유일": 0, "모드": ex.get("mode", "target"),
                          "보유한도": (3 if day3 else 20) if short else ex.get("hold", hold), "ATR": atr, "최고가": fill, "초기손절": o["손절"],
                          "추가수량": q2, "원가": q * fill, "회수": 0.0, "절반매도": False, "총수량": q,
                          "갭체크": o["방식"] == "종가", "hz": hz, "단계": 0}
                if hz:
                    pos[t]["보유한도"] = hz["한도"]
        # 2) 보유 종목 청산 확인 (체결 당일 포함)
        for t in list(pos):
            p = pos[t]
            op, hi, lo, cl = (px(t, d, c) for c in ("시가", "고가", "저가", "종가"))
            if op is None:
                continue
            out = None
            if short in ("M", "L") and p.get("hz"):              # 중기·장기 청산: 1/3씩 두 번 익절, 나머지는 20일선/60일선 종가 이탈
                z, first = p["hz"], p["매수일"] == d
                R = p["매수가"] - p["초기손절"]
                lab = "본전 손절" if p["손절"] >= p["매수가"] else ("추적손절" if p["손절"] > p["초기손절"] else "손절")
                if not first and op <= p["손절"]:
                    out = (op, lab + "(갭)")
                elif lo <= p["손절"]:
                    out = (p["손절"], lab)
                else:
                    for lvl_, stage in ((z["T1"], 1), (z["T2"], 2)):
                        if p["단계"] < stage and hi >= lvl_:
                            sp = lvl_ if first else max(op, lvl_)
                            qh = p["총수량"] // 3
                            qh = min(qh, p["수량"] - 1) if stage == 1 else min(qh, p["수량"] - 1)
                            if qh > 0:
                                cash += qh * sp * (1 - COST_ROUNDTRIP); p["회수"] += qh * sp * (1 - COST_ROUNDTRIP); p["수량"] -= qh
                            p["단계"] = stage
                            p["절반매도"] = True
                            p["손절"] = max(p["손절"], p["매수가"])        # 첫 익절 후 본전 위로
                    p["보유일"] += 1
                    h = hist[t]; k = h.index.get_loc(pd.Timestamp(d))
                    ma = float(h["종가"].iloc[max(0, k - z["ma"] + 1):k + 1].mean())
                    if p["단계"] >= 1 and p["보유일"] % 5 == 0 and p["ATR"]:   # 5일마다 돌파한 옛 고점·매물대 지지로 손절 올림
                        sp_, _ = L.support_stop(h.iloc[:k + 1], cl, p["ATR"], z["깊이"])
                        if sp_ and p["손절"] < sp_ < cl:
                            p["손절"] = sp_
                    if p["보유일"] >= p["보유한도"]:
                        out = (cl, "기간만료")
                    elif p["단계"] >= 1 and cl < ma:
                        out = (cl, f"{z['ma']}일선 이탈")
                if out:
                    back = p["회수"] + p["수량"] * out[0] * (1 - COST_ROUNDTRIP)
                    cash += p["수량"] * out[0] * (1 - COST_ROUNDTRIP)
                    r = back / p["원가"] - 1
                    avg_sell = back / (1 - COST_ROUNDTRIP) / p["총수량"]
                    trades.append({"신호일": p["신호일"], "매수일": p["매수일"], "매도일": str(d), "종목코드": t, "종목명": p["종목명"],
                                   "전략": p["전략"], "국면": p.get("국면"), "매수가": round(p["매수가"]), "매도가": round(avg_sell),
                                   "청산": out[1] + (f"(익절 {p['단계']}회 후)" if p["단계"] else ""),
                                   "수익률": round(r, 4), "R": round((avg_sell - p["매수가"]) / R, 2) if R > 0 else None})
                    del pos[t]
                continue
            if short:                                            # 단기 스윙 청산
                first = p["매수일"] == d and not p.get("갭체크")      # 종가 매수는 다음날 시가부터 갭 손절 판정
                R = p["매수가"] - p["초기손절"]
                if not first and op <= p["손절"]:
                    out = (op, "손절(갭)" if not p["절반매도"] else "본전 손절")
                elif lo <= p["손절"]:
                    out = (p["손절"], "손절" if not p["절반매도"] else "본전 손절")
                elif short == "B" and hi >= p["목표"]:
                    out = (p["목표"] if first else max(op, p["목표"]), "목표")
                elif short == "C" and op > 0 and cl / op - 1 >= 0.05 and cl > p["매수가"]:
                    out = (cl, "장대양봉 익절")
                else:
                    if day3 and short == "A" and hi >= p["매수가"] + R:      # 단타: +1R 에서 전량
                        out = (p["매수가"] + R if first else max(op, p["매수가"] + R), "단타 +1R 전량")
                    elif short == "A" and not p["절반매도"] and p["보유일"] < 5 and hi >= p["매수가"] + R:
                        sp = p["매수가"] + R if first else max(op, p["매수가"] + R)
                        qh = p["수량"] // 2
                        if qh > 0:
                            cash += qh * sp * (1 - COST_ROUNDTRIP); p["회수"] += qh * sp * (1 - COST_ROUNDTRIP); p["수량"] -= qh
                        p["절반매도"] = True
                        p["손절"] = max(p["손절"], p["매수가"])
                    if first and not p.get("갭체크") and stop_mode in ("full", "full_atr", "full_atr_nonup"):   # 체결일 저가로 손절 한 번 더 좁힘
                        nw = lo * 0.995
                        floor_ = stop_mode == "full_atr" or (stop_mode == "full_atr_nonup" and p.get("국면") != "상승장")
                        if floor_ and p.get("ATR"):          # 하루 평균 변동폭(ATR)보다 좁게는 안 좁힌다
                            nw = min(nw, p["매수가"] - p["ATR"])
                        p["손절"] = max(p["손절"], nw) if nw < p["매수가"] else p["손절"]
                    p["보유일"] += 1
                    h = hist[t]; k = h.index.get_loc(pd.Timestamp(d))
                    tm_ = trail_up if (trail_up and p.get("국면") == "상승장") else trail_ma
                    ma10 = float(h["종가"].iloc[max(0, k - tm_ + 1):k + 1].mean())
                    ma5_ = float(h["종가"].iloc[max(0, k - 4):k + 1].mean()) if day3 else None
                    map_ = float(h["종가"].iloc[max(0, k - profit_ma + 1):k + 1].mean()) if profit_ma else None
                    if out:
                        pass
                    elif p["보유일"] >= p["보유한도"]:
                        out = (cl, "기간만료")
                    elif day3 and cl < ma5_:
                        out = (cl, "단타 5일선 이탈")
                    elif p["보유일"] == 5 and not p["절반매도"] and cl <= p["매수가"]:
                        out = (cl, "시간 손절(5일 무반응)")
                    elif short == "A" and p["절반매도"] and cl < ma10:
                        out = (cl, f"{tm_}일선 이탈")
                    elif short == "A" and map_ and cl < map_ and cl > p["매수가"] * 1.003:
                        out = (cl, f"수익 중 {profit_ma}일선 이탈")       # 수익이 남아 있을 때 짧은 선 이탈이면 챙긴다
                if out:
                    back = p["회수"] + p["수량"] * out[0] * (1 - COST_ROUNDTRIP)
                    cost = p["원가"]
                    cash += p["수량"] * out[0] * (1 - COST_ROUNDTRIP)
                    r = back / cost - 1
                    avg_sell = back / (1 - COST_ROUNDTRIP) / p["총수량"]
                    trades.append({"신호일": p["신호일"], "매수일": p["매수일"], "매도일": str(d), "종목코드": t, "종목명": p["종목명"],
                                   "전략": p["전략"], "국면": p.get("국면"), "매수가": round(p["매수가"]), "매도가": round(avg_sell),
                                   "청산": out[1] + ("(절반 익절 후)" if p["절반매도"] and out[1] != "본전 손절" else ""),
                                   "수익률": round(r, 4), "R": round((avg_sell - p["매수가"]) / R, 2) if R > 0 else None})
                    del pos[t]
                continue
            trail = (p["모드"] == "trail" or p["절반매도"]) and p["ATR"]
            if split and not p["절반매도"] and p["매수일"] != d and hi >= p["목표"] and op > p["손절"] and lo > p["손절"]:
                sp = max(op, p["목표"])                         # 1차 저항: 절반 매도, 손절 본전
                qh = p["수량"] // 2
                if qh > 0:
                    cash += qh * sp * (1 - COST_ROUNDTRIP); p["회수"] += qh * sp * (1 - COST_ROUNDTRIP); p["수량"] -= qh
                p["절반매도"] = True
                p["손절"] = max(p["손절"], p["매수가"])
                p["최고가"] = max(p["최고가"], hi)
                trail = bool(p["ATR"])
            if out is None and p["매수일"] != d and op <= p["손절"]:
                out = (op, "손절(갭)" if p["손절"] <= p["초기손절"] else "추적손절")
            elif out is None and lo <= p["손절"]:
                out = (p["손절"], "손절" if p["손절"] <= p["초기손절"] else "추적손절")
            elif not trail and hi >= p["목표"]:
                out = (max(op, p["목표"]) if p["매수일"] != d else p["목표"], "목표")
            else:
                p["보유일"] += 1
                if p["보유일"] >= p["보유한도"]:
                    out = (cl, "기간만료")
                else:
                    if trail:                                   # 샹들리에: 보유 중 최고가 − 3×ATR, 올리기만
                        p["최고가"] = max(p["최고가"], hi)
                        p["손절"] = max(p["손절"], p["최고가"] - 3 * p["ATR"])
                    if split and p["추가수량"] and not p["절반매도"] and cl >= p["매수가"] * 1.03:   # 피라미딩 추가매수
                        q2 = min(p["추가수량"], int(cash // cl))
                        if q2 > 0:
                            cash -= q2 * cl; p["수량"] += q2; p["총수량"] += q2; p["원가"] += q2 * cl
                            p["손절"] = max(p["손절"], p["매수가"])
                        p["추가수량"] = 0
            if out:
                cash += p["수량"] * out[0] * (1 - COST_ROUNDTRIP)
                r = out[0] / p["매수가"] * (1 - COST_ROUNDTRIP) - 1
                if split:
                    back = p["회수"] + p["수량"] * out[0] * (1 - COST_ROUNDTRIP)
                    r = back / p["원가"] - 1
                    avg_sell = back / (1 - COST_ROUNDTRIP) / p["총수량"]
                    out = (avg_sell, out[1] + ("(절반 익절 후)" if p["절반매도"] else ""))
                trades.append({"신호일": p["신호일"], "매수일": p["매수일"], "매도일": str(d), "종목코드": t, "종목명": p["종목명"],
                               "전략": p["전략"], "국면": p.get("국면"), "매수가": round(p["원가"] / p["총수량"]) if split else round(p["매수가"]), "매도가": round(out[0]), "청산": out[1],
                               "수익률": round(r, 4), "R": round((out[0] - p["매수가"]) / (p["매수가"] - p["초기손절"]), 2)})
                del pos[t]
        # 3) 오늘 신호 → 내일부터 주문
        if d in by_day:
            for _, s in by_day[d].iterrows():
                t = s["종목코드"]
                if t in pos or t in pend or len(pos) + len(pend) >= max_pos:
                    continue
                if mkt_ma and not mkt_ok.get(s["시장"], {}).get(d, False):
                    continue
                rg = reg.get(s["시장"], {}).get(d) if regime else None
                if regime and rg is None:
                    continue
                if regime and REGIME_PLAYBOOK[rg] is None and not (group_gate or us_crash):
                    if not (turn_try and tt_map.get(s["시장"], {}).get(d) and s["전략"] == "pullback"):
                        continue
                pb_ = (REGIME_PLAYBOOK[rg] or {"mode": "target", "hold": 20, "slot": DOWN_SLOT}) if rg else None
                close = float(s["신호종가"])
                wait_mode = (limit_all or close > s["계획_진입"] * 1.03) and not (entry_close or us_crash)
                mode_ = "종가" if entry_close else "갭하락시가" if us_crash else ("지정가" if wait_mode else "시가")
                pend[t] = {"신호일": d, "종목명": s["종목명"], "전략": s["전략"], "진입": float(s["계획_진입"]),
                           "손절": float(s["계획_손절"]), "목표": float(s["계획_목표"]),
                           "방식": mode_, "만료": i + (wait if wait_mode else 1), "신호종가": close,
                           "국면": rg, **({"청산규칙": pb_, "비중": (slots or {}).get(rg, pb_["slot"])} if rg else {})}
        curve.append((d, equity(d)))

    last = cal[-1]
    for t, p in pos.items():                                   # 기간 끝 보유분은 평가만
        c = px(t, last, "종가") or p["매수가"]
        trades.append({"신호일": p["신호일"], "매수일": p["매수일"], "매도일": None, "종목코드": t, "종목명": p["종목명"],
                       "전략": p["전략"], "매수가": round(p["매수가"]), "매도가": round(c), "청산": "보유중(평가)",
                       "수익률": round(c / p["매수가"] * (1 - COST_ROUNDTRIP) - 1, 4),
                       "R": round((c - p["매수가"]) / (p["매수가"] - p["초기손절"]), 2)})
    tr = pd.DataFrame(trades)
    eq = pd.Series([v for _, v in curve], index=[d for d, _ in curve])
    out = {"기간": [cal[0], last], "시작금액": capital, "최종평가": round(float(eq.iloc[-1])),
           "누적수익률": round(float(eq.iloc[-1] / capital - 1), 4), "손익금액": round(float(eq.iloc[-1] - capital)),
           "최대낙폭": round(float((eq / eq.cummax() - 1).min()), 4),
           "가정": f"시작 {capital / 1e4:,.0f}만원, {_slot_text(regime, slots, slot)}" + (f", 1종목 손실 ≤ {risk:.0%}" if risk else "") + f", 최대 {max_pos}종목, 왕복 비용 {COST_ROUNDTRIP:.1%}"}
    for mkt, ib in idx.items():
        try:
            a = float(ib.loc[pd.Timestamp(cal[0]):, "종가"].iloc[0]); b = float(ib.loc[:pd.Timestamp(last), "종가"].iloc[-1])
            out[f"{mkt}_같은기간"] = round(b / a - 1, 4)
        except Exception:  # noqa: BLE001
            pass
    if len(tr):
        done = tr[tr["매도일"].notna()]
        x = done["수익률"]
        out.update({"매매수": int(len(tr)), "청산완료": int(len(done)), "보유중": int(tr["매도일"].isna().sum()),
                    "승률": round(float((x > 0).mean()), 3) if len(x) else None,
                    "평균수익률": round(float(x.mean()), 4) if len(x) else None,
                    "평균이익": round(float(x[x > 0].mean()), 4) if (x > 0).any() else None,
                    "평균손실": round(float(x[x < 0].mean()), 4) if (x < 0).any() else None,
                    "ProfitFactor": round(float(x[x > 0].sum() / -x[x < 0].sum()), 2) if (x < 0).any() else None,
                    "평균R": round(float(done["R"].mean()), 2) if len(done) else None,
                    "목표": int((done["청산"] == "목표").sum()), "손절": int(done["청산"].str.startswith("손절").sum()),
                    "추적손절": int((done["청산"] == "추적손절").sum()),
                    "기간만료": int((done["청산"] == "기간만료").sum()),
                    "국면별": {k: {"매매": int(len(g)), "승률": round(float((g["수익률"] > 0).mean()), 3),
                                 "평균수익률": round(float(g["수익률"].mean()), 4)} for k, g in done.groupby("국면")} if "국면" in done and done["국면"].notna().any() else {},
                    "전략별": {k: {"매매": int(len(g)), "승률": round(float((g["수익률"] > 0).mean()), 3),
                                 "평균수익률": round(float(g["수익률"].mean()), 4)} for k, g in done.groupby("전략")},
                    "월별수익률": monthly(eq, capital)})
    out["자산곡선"] = {d: round(float(v)) for d, v in eq.iloc[::5].items()}
    return out, tr



_SIM_SHARED = None


def _sim_task(t):
    """병렬 시나리오 한 칸 (구간, 시나리오) — fork 된 프로세스에서 공유 데이터로 실행"""
    allsig, hist, idx = _SIM_SHARED
    _, wdays, _, kw = t
    o, _ = portfolio_sim(allsig, hist, idx, wdays, **kw)
    o.pop("자산곡선", None)
    return o


def regime_of(res: pd.DataFrame, idx: dict) -> pd.Series:
    """신호일 시장 국면: 해당 지수 종가가 60일선 위면 상승장, 아래면 하락장"""
    out = []
    for _, r in res.iterrows():
        ib = idx.get(r["시장"])
        lab = None
        if ib is not None and len(ib):
            k = ib.index.searchsorted(pd.Timestamp(r["날짜"]), side="right")
            if k >= 60:
                cc = ib["종가"].iloc[:k]
                lab = "상승장" if float(cc.iloc[-1]) > float(cc.tail(60).mean()) else "하락장"
        out.append(lab)
    return pd.Series(out, index=res.index)


def condition_study(res: pd.DataFrame, min_n: int = 20) -> dict:
    """전략 × 고수 조건: 조건 충족 신호와 미충족 신호의 기준선 대비 초과수익 차이(lift)를 비교"""
    out = {}
    if res.empty:
        return out
    ex = {n: res[f"수익률_{n}일"] - res[f"기준선_{n}일"] for n in (10, 20)
          if f"수익률_{n}일" in res and f"기준선_{n}일" in res}
    if 10 not in ex:
        return out

    def cell(mask):
        x10, x20 = ex[10][mask].dropna(), ex.get(20, ex[10])[mask].dropna()
        r20 = res.loc[mask, "수익률_20일"].dropna() if "수익률_20일" in res else x20
        return {"표본": int(len(x10)), "초과_10일": round(float(x10.mean()), 4) if len(x10) else None,
                "초과_20일": round(float(x20.mean()), 4) if len(x20) else None,
                "승률_20일": round(float((r20 > 0).mean()), 3) if len(r20) else None}

    for key in sorted(res["전략"].unique()):
        sub = res["전략"] == key
        rows = {}
        for col in [c for c in res.columns if c.startswith("조건_")]:
            flag = res[col].fillna(False).astype(bool)
            on, off = cell(sub & flag), cell(sub & ~flag)
            lift10 = (on["초과_10일"] - off["초과_10일"]) if on["초과_10일"] is not None and off["초과_10일"] is not None else None
            lift20 = (on["초과_20일"] - off["초과_20일"]) if on["초과_20일"] is not None and off["초과_20일"] is not None else None
            by = {}
            for rg in ("상승장", "하락장"):
                m = sub & (res["국면"] == rg)
                a, b = cell(m & flag), cell(m & ~flag)
                if a["표본"] >= 10 and b["표본"] >= 10:
                    by[rg] = round(a["초과_10일"] - b["초과_10일"], 4)
            if on["표본"] < min_n or lift10 is None:
                verdict = "보류(표본 부족)"
            elif lift10 >= 0.01 and (lift20 or 0) >= 0 and on["초과_10일"] > 0:
                verdict = "채택"
            elif lift10 <= 0:
                verdict = "기각"
            else:
                verdict = "보류(효과 약함)"
            rows[col[3:]] = {"충족": on, "미충족": off, "lift_10일": round(lift10, 4) if lift10 is not None else None,
                             "lift_20일": round(lift20, 4) if lift20 is not None else None,
                             "국면별_lift_10일": by, "판정": verdict}
        out[key] = rows
    return out


def walk_forward_conditions(res: pd.DataFrame, train_m: int = 6, min_train: int = 15) -> dict:
    """워크포워드 조건 검증: 앞 train_m개월로 '채택' 여부를 정하고, 바로 다음 1개월(처음 보는 달)에서만 채점.
    한 달씩 밀며 반복. 고른 데이터로 채점하는 과최적화를 막는 실무 표준 방식."""
    out = {}
    if res.empty or "기준선_10일" not in res:
        return out
    r = res.dropna(subset=["수익률_10일", "기준선_10일"]).copy()
    r["초과"] = r["수익률_10일"] - r["기준선_10일"]
    r["월"] = r["날짜"].astype(str).str[:6]
    months = sorted(r["월"].unique())
    conds = [c for c in r.columns if c.startswith("조건_")]
    for key in sorted(r["전략"].unique()):
        sub = r[r["전략"] == key]
        rows = {}
        for col in conds:
            f = sub[col].fillna(False).astype(bool)
            oos, picked = [], 0
            for i in range(train_m, len(months)):
                tr = sub["월"].isin(months[i - train_m:i])
                te = sub["월"] == months[i]
                a, b = sub.loc[tr & f, "초과"], sub.loc[tr & ~f, "초과"]
                if len(a) < min_train or len(b) < min_train:
                    continue
                if a.mean() - b.mean() >= 0.01 and a.mean() > 0:          # 학습 구간에서 채택
                    picked += 1
                    ta, tb = sub.loc[te & f, "초과"], sub.loc[te & ~f, "초과"]
                    if len(ta) >= 3 and len(tb) >= 3:
                        oos.append(float(ta.mean() - tb.mean()))
            if not oos:
                verdict = "보류(검증 구간 부족)"
            else:
                hit = sum(x > 0 for x in oos) / len(oos)
                m = float(np.mean(oos))
                verdict = "채택" if len(oos) >= 3 and m > 0 and hit >= 0.6 else "기각" if m <= 0 else "보류(일관성 부족)"
            rows[col[3:]] = {"학습채택횟수": picked, "검증구간": len(oos),
                             "검증_평균lift": round(float(np.mean(oos)), 4) if oos else None,
                             "검증_우위비율": round(sum(x > 0 for x in oos) / len(oos), 2) if oos else None,
                             "판정": verdict}
        out[key] = rows
    return out


def pro_metrics(x: pd.Series) -> dict:
    """실무 성과 지표: 손익비(Profit Factor), 기대값, 순차 진입 가정 최대 낙폭"""
    x = x.dropna()
    if x.empty:
        return {}
    gain, loss = x[x > 0].sum(), -x[x < 0].sum()
    eq = (1 + x / 10).cumprod()            # 신호마다 자본의 10% 투입 가정
    return {"ProfitFactor": round(float(gain / loss), 2) if loss > 0 else None,
            "기대값": round(float(x.mean()), 4),
            "평균이익": round(float(x[x > 0].mean()), 4) if (x > 0).any() else None,
            "평균손실": round(float(x[x < 0].mean()), 4) if (x < 0).any() else None,
            "MDD_10%비중": round(float((eq / eq.cummax() - 1).min()), 4)}


def baseline_returns(hist: dict, day_rows: dict[str, pd.DataFrame], cfg: S.Config, names: dict) -> dict:
    """날짜별: 거래대금 30억 이상 보통주 전체의 n일 평균 수익률 (다음날 시가 진입)"""
    out = {n: {} for n in HOLDS}
    for d, day in day_rows.items():
        ts = pd.Timestamp(d)
        tick = [t for t in day.index[(day["거래대금"] >= BASELINE_MIN_VALUE) & (day["시가"] > 0)]
                if S.is_common_stock(t, names.get(t, ""), cfg)]
        acc = {n: [] for n in HOLDS}
        for t in tick:
            h = hist.get(t)
            if h is None:
                continue
            p = h.index.searchsorted(ts, side="right")
            if p >= len(h) or h["시가"].iloc[p] <= 0:
                continue
            for n in HOLDS:
                if p + n - 1 < len(h):
                    acc[n].append(float(h["종가"].iloc[p + n - 1]) / float(h["시가"].iloc[p]) - 1)
        for n in HOLDS:
            if acc[n]:
                out[n][d] = float(np.mean(acc[n]))
    return {n: pd.Series(v) for n, v in out.items()}


def dedup(sig: pd.DataFrame, tdays: list[str]) -> pd.DataFrame:
    pos = {d: i for i, d in enumerate(tdays)}
    keep, last = [], {}
    for i, s in sig.sort_values("날짜").iterrows():
        k = (s["전략"], s["종목코드"])
        p = pos[s["날짜"]]
        if k in last and p - last[k] < DEDUP_DAYS:
            continue
        last[k] = p
        keep.append(i)
    return sig.loc[keep]


def stats(df: pd.DataFrame) -> dict:
    o = {"신호수": int(len(df)), "종목수": int(df["종목코드"].nunique()) if len(df) else 0,
         "신호일수": int(df["날짜"].nunique()) if len(df) else 0}
    for n in HOLDS:
        col = f"수익률_{n}일"
        x = df[col].dropna() if col in df else pd.Series(dtype=float)
        o[f"{n}일"] = None if x.empty else {
            "표본": int(len(x)),
            "승률": round(float((x > 0).mean()), 4),
            "평균": round(float(x.mean()), 4),
            "중앙값": round(float(x.median()), 4),
            "최저": round(float(x.min()), 4),
            "최고": round(float(x.max()), 4),
            "지수대비": round(float((x - df.loc[x.index, f"지수_{n}일"]).mean()), 4)
            if f"지수_{n}일" in df and df.loc[x.index, f"지수_{n}일"].notna().any() else None,
            "기준선대비": round(float((x - df.loc[x.index, f"기준선_{n}일"]).mean()), 4)
            if f"기준선_{n}일" in df and df.loc[x.index, f"기준선_{n}일"].notna().any() else None,
        }
    y = df["손절규칙_수익률"].dropna() if "손절규칙_수익률" in df else pd.Series(dtype=float)
    o["손절규칙"] = None if y.empty else {
        "표본": int(len(y)),
        "승률": round(float((y > 0).mean()), 4),
        "평균": round(float(y.mean()), 4),
        "발동률": round(float(df.loc[y.index, "손절발동"].astype(bool).mean()), 4),
        "평균손절폭": round(float(df.loc[y.index, "손절폭"].mean()), 4),
        "손절없이_20일평균": round(float(df.loc[y.index, "수익률_20일"].mean()), 4)
        if "수익률_20일" in df else None,
    }
    return o


def annotate_groups(sig: pd.DataFrame, md: S.MarketData, hist: dict, start: str, end: str) -> dict:
    """신호에 신호일 기준 업종 추세·상승 테마 수·전날 밤 미국 연결 섹터 등락을 붙인다 (groups.py 기준과 같음)"""
    info = {"업종": 0, "테마": 0, "미국": 0}
    sec_lab, stock_sec, sec_name = {}, {}, {}
    for mkt in ("KOSPI", "KOSDAQ"):
        try:
            for it in md.index_list(end, mkt):
                name = md.index_name(it)
                try:
                    h = md.index_ohlcv(start, end, it)
                    if h.empty or len(h) < 100:
                        continue
                    lab = G.trend_labels(h["종가"])
                    sec_lab[it] = {d.strftime("%Y%m%d"): v for d, v in lab.items()}
                    sec_name[it] = name
                    mem = md.index_members(it, end)
                    for c in mem:                                    # 가장 세부적인 업종으로
                        if c not in stock_sec or len(mem) < stock_sec[c][1]:
                            stock_sec[c] = (it, len(mem))
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            log(f"  업종 목록 실패 {mkt}: {type(e).__name__}")
    info["업종"] = len(sec_lab)
    themes = {} if os.getenv("SKIP_THEMES") else LD.fetch_themes()
    th_lab, stock_th = {}, {}
    for name, codes in themes.items():
        gi = G.group_index(hist, codes)
        if gi is None:
            continue
        th_lab[name] = {d.strftime("%Y%m%d"): v for d, v in G.trend_labels(gi).items()}
        for c in codes:
            stock_th.setdefault(c, []).append(name)
    info["테마"] = len(th_lab)
    us = {} if os.getenv("SKIP_THEMES") else G.fetch_us(start, end)
    info["미국"] = len(us)
    us_cache: dict[str, dict] = {}

    def apply(df: pd.DataFrame) -> pd.DataFrame:
        sec_t, th_n, us_g, us_m = [], [], [], []
        for _, r in df.iterrows():
            d, t = r["날짜"], r["종목코드"]
            sc = stock_sec.get(t, (None,))[0]
            sec_t.append(sec_lab.get(sc, {}).get(d) if sc else None)
            ths = stock_th.get(t, [])
            th_n.append(sum(1 for n in ths if th_lab.get(n, {}).get(d) == G.UP))
            links = G.link_groups(([sec_name.get(sc)] if sc else []) + ths)
            g, m = None, None
            if links and us:
                mv = us_cache.setdefault(d, G.us_group_moves(us, d))
                vals = [(x, mv[x]) for x in links if x in mv]
                if vals:
                    g, m = max(vals, key=lambda x: abs(x[1]))
            us_g.append(g); us_m.append(m)
        df["업종추세"], df["상승테마수"], df["미장그룹"], df["미장등락"] = sec_t, th_n, us_g, us_m
        cdl, usi = [], []
        for _, r in df.iterrows():
            h = hist.get(r["종목코드"]); ts = pd.Timestamp(r["날짜"])
            if h is not None and ts in h.index:
                o_, c_ = float(h.loc[ts, "시가"]), float(h.loc[ts, "종가"])
                cdl.append("양봉" if c_ >= o_ else "음봉")
            else:
                cdl.append(None)
            v = None
            if us:
                rs_ = []
                for tk in ("^GSPC", "^IXIC"):
                    se = us.get(tk)
                    if se is None:
                        continue
                    k = se.index.searchsorted(ts.normalize(), side="right") - 1
                    if k >= 1 and (ts.normalize() - se.index[k]).days <= 4:
                        rs_.append(float(se.iloc[k] / se.iloc[k - 1] - 1))
                v = min(rs_) if rs_ else None
            usi.append(v)
        df["신호캔들"], df["미장지수"] = cdl, usi
        return df

    apply(sig)
    info["apply"] = apply
    return info


def annotate_fin(sig: pd.DataFrame) -> dict:
    """신호에 신호일 기준 '제출 기한이 지난' 최신 보고서의 재무 등급을 붙인다 (fundamentals.py 와 같은 기준)"""
    import fundamentals as FN
    if not os.getenv("DART_API_KEY"):
        return {"재무": "DART 키 없음"}
    fz = FN.Fundamentals(S.Dart(os.environ["DART_API_KEY"]))
    sig["재무등급"] = None
    groups: dict[tuple, list] = {}
    for d in sig["날짜"].unique():
        groups.setdefault(tuple(FN.report_for(str(d))), []).append(d)
    for _, days in groups.items():
        m = sig["날짜"].isin(days)
        fin = fz.get(sorted(sig.loc[m, "종목코드"].unique()), str(days[0]))
        sig.loc[m, "재무등급"] = sig.loc[m, "종목코드"].map(lambda t: (fin.get(t) or {}).get("등급"))
    fz.save()
    vc = sig["재무등급"].value_counts(dropna=False).to_dict()
    return {"재무": {str(k): int(v) for k, v in vc.items()}, "호출": fz.calls}


def group_study(res: pd.DataFrame) -> dict:
    """매수 패턴(눌림목·고갈 후 첫 증가) 손익비 통과 신호의 5·10일 성과를 업종·테마 추세, 전날 미국 섹터 등락으로 나눠 본다"""
    sub = res[res["전략"].isin(("pullback", "dryup"))]
    if "계획_통과" in sub:
        sub = sub[sub["계획_통과"].fillna(False).astype(bool)]
    out = {}
    def cell(m):
        x = sub[m]
        return {"건수": int(len(x)), **{f"평균_{n}일": round(float(x[f"수익률_{n}일"].mean()), 4) if len(x) else None for n in (5, 10)},
                "승률_10일": round(float((x["수익률_10일"] > 0).mean()), 3) if len(x) else None}
    if "업종추세" in sub:
        out["업종추세"] = {k: cell(sub["업종추세"] == k) for k in ("상승", "횡보", "하락")}
        out["업종또는테마_상승"] = {"예": cell((sub["업종추세"] == "상승") | (sub["상승테마수"] > 0)),
                                "아니오": cell(~((sub["업종추세"] == "상승") | (sub["상승테마수"] > 0)))}
    if "과대낙폭" in sub:
        ov = sub["과대낙폭"].fillna(False).astype(bool)
        out["과대낙폭"] = {"예": cell(ov), "아니오": cell(~ov)}
    if "재무등급" in sub:
        out["재무등급"] = {k: cell(sub["재무등급"] == k) for k in ("양호", "보통", "주의")} | {"정보 없음": cell(sub["재무등급"].isna())}
    if "신호캔들" in sub:
        out["신호일_캔들"] = {"음봉": cell(sub["신호캔들"] == "음봉"), "양봉": cell(sub["신호캔들"] == "양봉")}
    if "미장지수" in sub:
        mi = sub["미장지수"].astype(float)
        out["전날_미국지수"] = {"급락(−2%↓)": cell(mi <= -0.02), "보통": cell(mi.between(-0.02, 0.02)), "급등(+2%↑)": cell(mi >= 0.02)}
    if "미장등락" in sub:
        m = sub["미장등락"].astype(float)
        out["전날_미국_연결섹터"] = {"강세(+1.5%↑)": cell(m >= 0.015), "보통": cell(m.between(-0.015, 0.015)),
                                "약세(-1.5%↓)": cell(m <= -0.015), "연결 없음": cell(m.isna())}
    return out


def run(end: str, days: int, out_dir: Path, md: S.MarketData, cfg: S.Config, start_eval: str | None = None) -> dict:
    base = datetime.strptime(end, "%Y%m%d").date()
    if start_eval:                                  # 평가 시작일을 날짜로 지정 (여러 해 검증용)
        sd = datetime.strptime(start_eval, "%Y%m%d").date()
        days = max(1, int((base - sd).days * 245 / 365) + 5)
    start = (base - timedelta(days=int((days + 300) * 1.5))).strftime("%Y%m%d")
    ref = md.history(start, end, "005930")
    all_days = [x.strftime("%Y%m%d") for x in ref.index]
    if start_eval:
        days = len([x for x in all_days if x >= start_eval])
    need = days + 280                               # 지표 워밍업: 240일선·52주 신고가(고수 조건) + 여유
    tdays = all_days[-need:]
    test_days = tdays[-days:]
    flow_days = tdays[-(days + 10):]
    log(f"[1] 거래일 {len(tdays)} (평가 {test_days[0]}~{test_days[-1]})")

    panel, flows = collect(md, tdays, flow_days)
    import krx_cache as C
    names = C.load_names()
    for t in panel["종목코드"].unique():
        if names.get(t):
            continue
        try:
            names[t] = md.name(t)
        except Exception:  # noqa: BLE001
            names[t] = ""
    C.save_names(names)
    log(f"[2] 시세 {len(panel):,}행 · 종목 {panel['종목코드'].nunique():,}")

    hist = adjusted_histories(panel)
    day_rows = {d: g.set_index("종목코드") for d, g in panel.groupby("날짜")}

    idx = {}
    for mkt, code in (("KOSPI", "1001"), ("KOSDAQ", "2001")):
        try:
            idx[mkt] = md.index_ohlcv(start, end, code)
        except Exception as e:  # noqa: BLE001
            log(f"  지수 실패 {code}: {e!r}")

    sigs = []
    t0 = time.time()
    ck = _SigCheckpoint()                         # 날짜별 신호를 암호화 보관 → 시간 한도로 끊겨도 다음 실행이 이어서 계산
    done = ck.load()
    if done:
        log(f"  저장된 신호 {len(done)}일치 재사용 (규칙 지문 {ck.key})")
    only = os.getenv("BT_SIGNALS_ONLY", "")        # "A:B" → 그 기간 신호만 계산해 저장하고 끝 (병렬 잡용)
    lo_, hi_ = (only.split(":") + [""])[:2] if only else ("", "")
    for i, d in enumerate(test_days):
        if d not in day_rows:
            continue
        if only and not (lo_ <= d <= hi_):
            continue
        if d in done:
            sigs += done[d]
            continue
        day_sig = signals_for_day(d, day_rows[d], hist, flows, flow_days, cfg, names)
        sigs += day_sig
        ck.add(d, day_sig)
        if i % 25 == 0:
            log(f"  신호 {i + 1}/{len(test_days)} 누적 {len(sigs)} ({time.time() - t0:.0f}s)")
            ck.flush()
    ck.flush()
    if only:
        log(f"[신호만] {lo_}~{hi_} 계산·저장 완료 · {len(sigs)}건 ({time.time() - t0:.0f}s)")
        return {}
    sig = pd.DataFrame(sigs)
    log(f"[3] 원신호 {len(sig)}")
    if sig.empty:
        summary = {"기간": [test_days[0], test_days[-1]], "전략": {}, "메모": "신호 없음"}
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary
    sig = dedup(sig, tdays)
    log(f"[4] 중복 제거 후 {len(sig)}")
    gi = {}
    try:
        gi = annotate_groups(sig, md, hist, start, end)
        log(f"[4-1] 업종 {gi['업종']} · 테마 {gi['테마']} · 미국 지표 {gi['미국']} 연결")
    except Exception as e:  # noqa: BLE001
        log(f"  업종·테마·미국 연결 실패: {type(e).__name__}")
    try:
        fi = annotate_fin(sig)
        log(f"[4-2] 재무 등급 {fi}")
    except Exception as e:  # noqa: BLE001
        log(f"  재무 등급 실패: {type(e).__name__}")

    base_ret = baseline_returns(hist, {d: day_rows[d] for d in test_days if d in day_rows}, cfg, names)
    res = forward(sig, hist, idx, base_ret)

    summary = {
        "기간": [test_days[0], test_days[-1]],
        "생성시각": datetime.now().isoformat(timespec="seconds"),
        "방법": {
            "진입": "신호 다음 거래일 시가", "청산": "5/10/20 거래일째 종가",
            "손절규칙": "20일 보유 중 신호일 기준 최근 20일 저점(슈팅 전략은 장대양봉 중간값) 이탈 시 청산(시가가 이미 아래면 시가)",
            "중복제거": f"같은 전략·종목은 {DEDUP_DAYS}거래일 내 첫 신호만",
            "지수대비": "같은 구간 KOSPI/KOSDAQ 지수 수익률을 뺀 값의 평균",
            "기준선대비": "같은 날 거래대금 30억 이상 보통주 전체 평균(무작위 선택)을 뺀 값의 평균",
            "미반영": "수수료·세금·슬리피지, DART 공시 필터, 과거 관리종목 지정 (재무 등급은 신호일에 제출 기한이 지난 보고서 기준으로 반영)",
        },
        "기준선": {f"{n}일": round(float(v.mean()), 4) if len(v) else None for n, v in base_ret.items()},
        "전략": {},
    }
    for key in ("surge", "quiet", "dryup", "reversal", "pullback", "shot", "bottom", "bottom_tb", "base", "vcp", "squeeze", "obv"):
        sub = res[res["전략"] == key] if not res.empty else res
        st = stats(sub)
        if len(sub):
            st["실무지표_20일"] = pro_metrics(sub["수익률_20일"]) if "수익률_20일" in sub else {}
            st["실무지표_손절규칙"] = pro_metrics(sub["손절규칙_수익률"]) if "손절규칙_수익률" in sub else {}
        st["점수70이상"] = stats(sub[sub["총점"] >= 70]) if len(sub) else None
        st["점수70미만"] = stats(sub[sub["총점"] < 70]) if len(sub) else None
        summary["전략"][key] = st

    try:
        res["국면"] = regime_of(res, idx)
        summary["국면분포"] = res["국면"].value_counts().to_dict()
        summary["조건검증"] = condition_study(res)
        wf = walk_forward_conditions(res)
        for k, rows in wf.items():                                   # 최종 판정은 워크포워드 기준
            for c, w in rows.items():
                if k in summary["조건검증"] and c in summary["조건검증"][k]:
                    summary["조건검증"][k][c]["표본내_판정"] = summary["조건검증"][k][c]["판정"]
                    summary["조건검증"][k][c]["워크포워드"] = w
                    summary["조건검증"][k][c]["판정"] = w["판정"]
        summary["조건설명"] = {k: {"출처": a, "설명": b} for k, (a, b) in E.RULES.items()}
        adopted = [(k, c) for k, rows in summary["조건검증"].items() for c, r in rows.items() if r["판정"] == "채택"]
        log(f"[고수 조건] 채택 {len(adopted)}건: {adopted}")
    except Exception as e:  # noqa: BLE001
        log(f"  고수 조건 검증 실패: {e!r}")
    try:
        summary["업종테마미장"] = group_study(res)
        for k, rows_ in summary["업종테마미장"].items():           # 집계만 로그에
            log(f"[{k}] " + " · ".join(f"{n} {c['건수']}건 10일 {c['평균_10일'] if c['평균_10일'] is not None else '-'}" for n, c in rows_.items()))
    except Exception as e:  # noqa: BLE001
        log(f"  업종·테마·미국 성과 분석 실패: {type(e).__name__}")
    try:
        sim_days = test_days[-PORTFOLIO_DAYS:]
        allsig = pd.DataFrame(sigs)
        if gi.get("apply"):
            allsig = gi["apply"](allsig)
        TWO = ("pullback", "dryup")
        EX = {"pullback": {"mode": "trail", "hold": 40}, "dryup": {"mode": "target", "hold": 5}}
        LEAD = ("vcp", "squeeze", "obv")                       # 선행 신호는 28~31번에서만 (기존 시나리오 결과 유지)
        NB = ("bottom", "bottom_tb", "base") + LEAD
        scen = [("1 지금 규칙", {"exclude": NB}), ("2 슈팅 제외", {"exclude": ("shot",) + NB}),
                ("3 눌림목+고갈후증가", {"only": TWO}),
                ("4 3번+시장필터", {"only": TWO, "mkt_ma": 60}),
                ("5 4번+전략별 청산", {"only": TWO, "mkt_ma": 60, "exits": EX}),
                ("6 5번(시장필터 20일선)", {"only": TWO, "mkt_ma": 20, "exits": EX}),
                ("7 국면별 대응(눌림목+고갈후증가)", {"only": TWO, "regime": True, "slots": SPREAD_SLOTS}),
                ("8 국면별 대응(슈팅 제외 전체)", {"exclude": ("shot",) + NB, "regime": True, "slots": SPREAD_SLOTS}),
                ("8-분할 8번 + 분할 매수·매도", {"exclude": ("shot",) + NB, "regime": True, "split": True, "slots": SPREAD_SLOTS}),
                ("8-집중 8번 + 6종목 집중(20·15%, 손실 2%)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE}),
                ("8-집중분할 8-집중 + 분할 매수·매도", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "split": True}),
                ("7-집중 7번 + 6종목 집중", {"only": TWO, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE}),
                ("18 8-집중 + 진입가 지정가 통일", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "limit_all": True}),
                ("18-A 단기 스윙 A + 진입가 지정가 통일", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True}),
                ("18-B 18-A + 절반 익절 뒤 5일선 이탈 정리", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_ma": 5}),
                ("18-C 18-A + 수익 중 5일선 이탈이면 바로 정리", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "profit_ma": 5}),
                ("18-D 18-A + 둘 다(5일선)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_ma": 5, "profit_ma": 5}),
                ("18-F 18-A + 상승장에서만 20일선(그 밖은 10일선)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_up": 20}),
                ("18-G 18-F + 체결일 저가로 손절 좁히기 없음", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_up": 20, "stop_mode": "no_daylow"}),
                ("18-J 18-F + 저가로 좁히되 1×ATR보다 좁게는 안 함", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_up": 20, "stop_mode": "full_atr"}),
                ("18-K 18-F + 상승장 아닐 때만 손절 1×ATR 하한", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_up": 20, "stop_mode": "full_atr_nonup"}),
                ("18-H 18-F + 손절 = 진입가−2×ATR (저가 좁히기 없음)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_up": 20, "stop_mode": "atr2"}),
                ("18-I 18-F + 손절 = 계획 손절만", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_up": 20, "stop_mode": "plan"}),
                ("38 단타: 진입가 지정가 · 최대 3일 · +1R 전량 · 종가 5일선 이탈 정리", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "day3": True}),
                ("18-E 18-A + 절반 익절 뒤 20일선 이탈 정리", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "limit_all": True, "trail_ma": 20}),
                ("19 16번 + 업종 추세로 매수 결정(지수는 비중만)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "group_gate": "sector"}),
                ("20 16번 + 업종·테마 추세로 매수 결정(지수는 비중만)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "group_gate": "sector_theme"}),
                ("21 20번 + 전날 미장 강세 섹터 우선", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "group_gate": "sector_theme", "us_prio": True}),
                ("22 16번 + 신호일 종가 매수(종가베팅)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "entry_close": True}),
                ("23 16번 + 신호일 음봉만", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "candle": "음봉"}),
                ("24 16번 + 신호일 양봉만", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "candle": "양봉"}),
                ("25 단기 스윙 C (장대양봉 종가 전량 익절)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "C"}),
                ("26 16번 + 하락장 속 '전환 시도'면 눌림목 매수", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "turn_try": True}),
                ("27 미장 급락 다음날 갭하락 시초가 매수(업종·테마 상승)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "us_crash": True, "rr_gate": False}),
                ("32 16번 + 과대낙폭 후보 제외", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "no_oversold": True}),
                ("33 16번 + 지지(돌파한 옛 고점·매물대) 기준 손절", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "sup_stop": True}),
                ("34 16번 + 재무 '주의' 제외", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "fin": "no_bad"}),
                ("35 16번 + 재무 '양호'만", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A", "fin": "good"}),
                ("36 중기 보유 (중기 손절·1차 저항 1/3·중기 목표 1/3·20일선 이탈, 최대 60일)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "M"}),
                ("37 장기 보유 (장기 손절·중기 목표 1/3·52주 고가 1/3·60일선 이탈, 최대 250일)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "L"}),
                ("28 VCP(변동성 수축) 단기 스윙", {"only": ("vcp",), "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A"}),
                ("29 볼린저 스퀴즈 단기 스윙", {"only": ("squeeze",), "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A"}),
                ("30 OBV 매집 다이버전스 단기 스윙", {"only": ("obv",), "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A"}),
                ("31 16번 + 선행 신호 3종 추가", {"exclude": ("shot", "bottom", "bottom_tb", "base"), "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A"}),
                ("16 단기 스윙 A (8-집중 기반, +1R 절반·10일선)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A"}),
                ("17 단기 스윙 B (8-집중 기반, 1차 저항 전량)", {"exclude": ("shot",) + NB, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "B"}),
                ("16-7 단기 스윙 A (눌림목+고갈후증가)", {"only": TWO, "regime": True, "max_pos": MAX_POS, "risk": RISK_PER_TRADE, "short": "A"}),
                ("7-분할 7번 + 분할 매수·매도", {"only": TWO, "regime": True, "split": True, "slots": SPREAD_SLOTS}),
                ("9 쌍바닥·역H&S 돌파 진입", {"only": ("bottom",), "regime": True, "slots": SPREAD_SLOTS, "rr_gate": False}),
                ("10 쌍바닥·역H&S 넥라인 눌림 진입", {"only": ("bottom_tb",), "regime": True, "slots": SPREAD_SLOTS, "rr_gate": False}),
                ("11 슈팅 후 바닥 다짐", {"only": ("base",), "regime": True, "slots": SPREAD_SLOTS, "rr_gate": False}),
                ("9-1 돌파 진입(국면 무관)", {"only": ("bottom",), "rr_gate": False}),
                ("10-1 넥라인 눌림 진입(국면 무관)", {"only": ("bottom_tb",), "rr_gate": False}),
                ("11-1 바닥 다짐(국면 무관)", {"only": ("base",), "rr_gate": False}),
                ("12 8번 + 넥라인 눌림 진입", {"exclude": ("shot", "bottom", "base") + LEAD, "regime": True, "slots": SPREAD_SLOTS}),
                ("13 8번 + RS 70 이상만", {"exclude": ("shot",) + NB, "regime": True, "slots": SPREAD_SLOTS, "min_rs": 70}),
                ("14 8번 + 주도주만", {"exclude": ("shot",) + NB, "regime": True, "slots": SPREAD_SLOTS, "leaders_only": True}),
                ("15 7번 + RS 70 이상만", {"only": TWO, "regime": True, "slots": SPREAD_SLOTS, "min_rs": 70})]
        # 코스피 종가 고점을 기준으로 '하락 전 6개월(상승장)'과 '고점 이후(하락장)'로 나눈다
        kc = idx["KOSPI"]["종가"].astype(float)
        kc = kc[(kc.index >= pd.Timestamp(test_days[0])) & (kc.index <= pd.Timestamp(test_days[-1]))]
        peak = kc.idxmax().strftime("%Y%m%d")
        pi = test_days.index(peak) if peak in test_days else len(test_days) // 2
        windows = {f"하락 전 6개월 (~{peak[4:6]}/{peak[6:]} 고점)": test_days[max(0, pi - PORTFOLIO_DAYS + 1):pi + 1],
                   f"고점 이후 ({peak[4:6]}/{peak[6:]}~)": test_days[pi + 1:]}
        # 여러 해를 돌릴 때: 시장 구간별로도 나눠 본다 (평가 기간과 겹치는 구간만)
        for wname, a0, b0 in (("코로나 급락·반등 (2020.02~2020.12)", "20200201", "20201231"),
                              ("2021 고점권 (2021.01~2021.12)", "20210101", "20211231"),
                              ("2022 하락장 (2022.01~2022.12)", "20220101", "20221231"),
                              ("2023~24 테마·박스권 (2023.01~2024.12)", "20230101", "20241231"),
                              ("2025~26 상승장 (2025.01~코스피 고점)", "20250101", peak)):
            wd = [d for d in test_days if a0 <= d <= b0]
            if len(wd) >= 40:
                windows[wname] = wd
        if len(test_days) > 400:
            windows[f"전체 ({test_days[0][:4]}.{test_days[0][4:6]}~)"] = test_days
        summary["코스피_고점"] = {"날짜": peak, "종가": round(float(kc.max()), 2)}
        rk = market_regime(idx["KOSPI"])
        summary["코스피_국면분포"] = {w: pd.Series([rk.get(d) for d in wd]).value_counts().to_dict() for w, wd in windows.items()}
        summary["국면별_대응"] = {k: (v or "신규 매수 중단") for k, v in REGIME_PLAYBOOK.items()}
        log(f"  코스피 고점 {peak} {kc.max():,.0f}")
        only = [x.strip() for x in os.getenv("BT_SCENARIOS", "").split(",") if x.strip()]
        if only:                                        # 긴 기간은 시나리오를 골라 돌려 시간 한도를 넘지 않게
            scen = [x for x in scen if x[0].split()[0] in only]
            log(f"  시나리오 {len(scen)}개만: {', '.join(x[0] for x in scen)}")
        summary["포트폴리오_비교"] = {}
        # 구간 × 시나리오를 CPU 수만큼 동시에 (fork 로 신호·시세를 복사 없이 공유)
        global _SIM_SHARED
        _SIM_SHARED = (allsig, hist, idx)
        tasks = [(wname, wdays, sname, kw) for wname, wdays in windows.items() for sname, kw in scen]
        res_ = {}
        nproc = min(len(tasks), os.cpu_count() or 1)
        if nproc > 1:
            import multiprocessing as mp
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(nproc, mp_context=mp.get_context("fork")) as ex_:
                for (wn, sn), o in zip([(a, c) for a, _, c, _ in tasks], ex_.map(_sim_task, tasks)):
                    res_[(wn, sn)] = o
        else:
            for t_ in tasks:
                res_[(t_[0], t_[2])] = _sim_task(t_)
        if os.getenv("BT_DUMP_TRADES"):                 # 국면별 기법 전환 검증용: 지정 시나리오의 전체 기간 매매 목록 (암호화 결과에만 저장)
            for sname, kw in scen:
                if sname.split()[0] in os.getenv("BT_DUMP_TRADES").split(","):
                    _, tr_ = portfolio_sim(allsig, hist, idx, test_days, **kw)
                    dp = Path("results/lab"); dp.mkdir(parents=True, exist_ok=True)
                    pd.DataFrame(tr_).to_csv(dp / f"trades_{sname.split()[0]}.csv.gz", index=False, encoding="utf-8-sig")
                    log(f"[매매 목록] {sname.split()[0]} {len(tr_)}건 저장")
        for wname, wdays in windows.items():
            summary["포트폴리오_비교"][wname] = {}
            for sname, kw in scen:
                o = res_[(wname, sname)]
                summary["포트폴리오_비교"][wname][sname] = o
                log(f"[비교 {wname} {sname}] {o['누적수익률']:+.1%} · 승률 {o.get('승률')} · 매매 {o.get('매매수')} · MDD {o['최대낙폭']:+.1%}")
            k = summary["포트폴리오_비교"][wname].get("1 지금 규칙") or next(iter(summary["포트폴리오_비교"][wname].values()), {})
            log(f"  {wname} 지수: KOSPI {k.get('KOSPI_같은기간')} KOSDAQ {k.get('KOSDAQ_같은기간')}")
        summary["포트폴리오_6개월"] = {}
        trades_all = []
        for label, excl in (("전체 전략", ("bottom", "bottom_tb", "base")), ("바닥 슈팅 제외", ("shot", "bottom", "bottom_tb", "base"))):
            o, tr = portfolio_sim(allsig, hist, idx, sim_days, exclude=excl)
            summary["포트폴리오_6개월"][label] = o
            if len(tr):
                trades_all.append(tr.assign(시나리오=label))
            log(f"[계좌 시뮬 {label}] 누적 {o['누적수익률']:+.1%} · 승률 {o.get('승률')} · 매매 {o.get('매매수')} · "
                f"MDD {o['최대낙폭']:+.1%} · KOSPI {o.get('KOSPI_같은기간')} · KOSDAQ {o.get('KOSDAQ_같은기간')}")
        if trades_all:
            out_dir.mkdir(parents=True, exist_ok=True)
            pd.concat(trades_all).to_csv(out_dir / "portfolio_trades.csv", index=False, encoding="utf-8-sig")
    except Exception as e:  # noqa: BLE001
        import traceback; traceback.print_exc()
        log(f"  계좌 시뮬 실패: {e!r}")
    try:
        sig_flags = sig.merge(res[["날짜", "전략", "종목코드"] + [c for c in res.columns if c.startswith("조건_")]],
                              on=["날짜", "전략", "종목코드"], how="left", suffixes=("", "_r")) if "조건_키움_선취매_폭발" not in sig else sig
        summary["슈팅_진입방식"] = shot_entry_variants(sig_flags, hist)
        log(f"[슈팅 진입방식] " + " / ".join(f"{k}: R {v['전체']['평균R']} 승률 {v['전체']['승률']} 체결 {v['전체']['체결']}"
                                         for k, v in summary["슈팅_진입방식"].items()))
    except Exception as e:  # noqa: BLE001
        log(f"  슈팅 진입방식 비교 실패: {e!r}")
    try:
        summary["슈팅_대기진입"] = shot_zone(sig, hist)
        log(f"[슈팅 대기진입] {summary['슈팅_대기진입']}")
    except Exception as e:  # noqa: BLE001
        log(f"  슈팅 대기진입 검증 실패: {e!r}")
    out_dir.mkdir(parents=True, exist_ok=True)
    res.to_csv(out_dir / "signals.csv", index=False, encoding="utf-8-sig")
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[완료] {out_dir}")
    return summary


def reanalyze(out_dir: Path) -> None:
    """이미 저장된 signals.csv 로 조건 검증·워크포워드·실무 지표만 다시 계산 (시세 재수집 없음)"""
    res = pd.read_csv(out_dir / "signals.csv", dtype={"종목코드": str, "날짜": str})
    summ = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    for c in [c for c in res.columns if c.startswith("조건_")]:
        res[c] = res[c].astype(str).eq("True")
    if "국면" not in res:
        res["국면"] = None
    summ["조건검증"] = condition_study(res)
    for k, rows in walk_forward_conditions(res).items():
        for c, w in rows.items():
            if k in summ["조건검증"] and c in summ["조건검증"][k]:
                summ["조건검증"][k][c]["표본내_판정"] = summ["조건검증"][k][c]["판정"]
                summ["조건검증"][k][c]["워크포워드"] = w
                summ["조건검증"][k][c]["판정"] = w["판정"]
    summ["조건설명"] = {k: {"출처": a, "설명": b} for k, (a, b) in E.RULES.items()}
    for key in summ.get("전략", {}):
        sub = res[res["전략"] == key]
        if len(sub):
            summ["전략"][key]["실무지표_20일"] = pro_metrics(sub["수익률_20일"]) if "수익률_20일" in sub else {}
            summ["전략"][key]["실무지표_손절규칙"] = pro_metrics(sub["손절규칙_수익률"]) if "손절규칙_수익률" in sub else {}
    summ["재분석시각"] = datetime.now().isoformat(timespec="seconds")
    (out_dir / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")
    adopted = [(k, c) for k, rows in summ["조건검증"].items() for c, r in rows.items() if r["판정"] == "채택"]
    log(f"[재분석] 워크포워드 채택 {len(adopted)}건: {adopted}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", help="평가 마지막 신호일 YYYYMMDD (기본: 최근 영업일)")
    ap.add_argument("--reanalyze", action="store_true", help="저장된 신호로 조건 검증만 재계산")
    ap.add_argument("--days", type=int, default=250)
    ap.add_argument("--start", help="평가 시작일 YYYYMMDD (주면 --days 대신 사용, 예: 20190603)")
    ap.add_argument("--out", default="results/backtest")
    a = ap.parse_args()
    if a.reanalyze:
        reanalyze(Path(a.out))
        return
    if not (os.getenv("KRX_ID") and os.getenv("KRX_PW")):
        raise SystemExit("KRX_ID / KRX_PW 환경변수를 설정하세요.")
    cfg = S.Config()
    md = S.MarketData(0.15)
    now = datetime.now()
    # 장 마감(15:30) 전이면 오늘은 아직 확정 데이터가 아니므로 전 영업일까지
    ref_day = now if now.hour * 60 + now.minute >= 15 * 60 + 40 else now - timedelta(days=1)
    end = a.end or md.nearest_business_day(ref_day.strftime("%Y%m%d"))
    run(end, a.days, Path(a.out), md, cfg, start_eval=a.start)


if __name__ == "__main__":
    main()
