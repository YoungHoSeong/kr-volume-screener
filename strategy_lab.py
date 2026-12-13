"""전문가 매매 기법 검증실 (strategy lab)

보관해 둔 KRX 원데이터(cache/krx, cache/dart)만으로 돌아간다. KRX에는 접속하지 않는다.
알려진 전문가 기법을 '오늘 종가에 판단 → 다음날 시가 매수' 규칙으로 바꾸고, 같은 청산 규칙으로 거래를 재현해
기대값(승률 × 평균이익 − 패률 × 평균손실)을 잰다. 같은 청산 규칙을 무작위 진입에 적용한 결과(기준선)와 비교해야
'그 기법의 진입'이 정말 우위가 있는지 알 수 있다.

기법 (일봉으로 옮길 수 있는 핵심만, 원저자의 모든 조건을 재현하지는 못함):
  52주신고가   : 52주 최고가 돌파 + 거래량 증가 (모멘텀; 52-week high 효과)
  미너비니     : 추세 템플릿(종가>50>150>200일선, 200일선 상승, 52주 저점 대비 +30%, 고점 대비 −25% 이내, 상대강도 상위 30%)
                 + 변동성 수축(VCP: 최근 10일 폭이 50일 폭의 절반 이하, 거래량 마름) 후 10일 고점 돌파
  오닐         : 추세 템플릿 + 7주 이상 베이스(깊이 ≤ 33%) 상단 돌파 + 거래량 50일 평균의 1.5배 이상
  와인스타인   : 2단계 진입 — 30주(150일)선 위로 돌파, 150일선 기울기 상승 전환, 거래량 2배
  와이코프     : 횡보(60일 폭 ≤ 25%) 동안 외국인+기관 누적 순매수 증가 → 60일 고점 돌파 (매집 후 상승 신호)
  다바스       : 52주 신고가 뒤 3일 이상 새 고점 없이 만든 박스의 상단 돌파
  수급동반     : 외국인과 연기금(없으면 기관합계)이 3일 연속 동시 순매수, 5일 합이 시총의 0.3% 이상, 20일선 위
  숏커버링     : 공매도 잔고 비중 상위 20% 종목이 잔고 감소 중에 20일 고점 돌파 (공매도 데이터가 있을 때)
  공시호재     : 자사주 매입·공급계약·무상증자 공시 다음날, 20일선 위 (공시 데이터가 있을 때)
  연기금·투신·사모매집 : 20일 누적 순매수가 시총 0.5% 이상·20일 중 12일 이상 순매수, 횡보 중 20일 고점 돌파 (국내 수급 연구 반영)
  개인역지표   : 개인 5일 연속 순매도를 외국인+기관(연기금)이 받아 가는 중 10일 고점 돌파
  윗꼬리매집 : 최근 20일 거래량 2배 이상·장중 +5% 이상 오른 뒤 밀린 윗꼬리(꼬리 ≥ 하루 폭의 50%) 2~3회 이상, 그 저가는 안 깨짐,
               50일선 위에서 거래량 줄며 20일선 ±4%로 눌릴 때 매수 (수급 조건 붙인 변형 포함)
  윗꼬리매집_바닥 : 같은 윗꼬리가 바닥(120일 −20% 이하 또는 52주 저가 +30% 이내, 60일 폭 35% 이내)에서 나온 경우 — 눌림 매수 / 20일 고점 돌파 매수
  윗꼬리_고점 : 60일 +40% 급등 뒤의 윗꼬리 (설거지 가설 비교용)
  하락장_* : 코스피 하락장 날에만 — 역행 강세주(상대강도 상위 10%·정배열·52주 고점 근처), 과매도 반등(5일 −15%·투매 거래량, 외국인+연기금 순매수 변형),
              하락장 연기금 매집. 같은 하락장의 무작위 진입(하락장_기준선)과 비교
  박스권하단 : 상승 박스(60일 폭 12~40%, 저점 상승·50일선 상승) 하단 25% 안에서 반등한 날 매수,
              손절 = 20일 저점 −2%, 목표 = 박스 상단 −2% (전용 청산, 최대 30일)
  박스권하단(2B) : 박스 하단을 장중에 깨고 종가로 되찾은 날 (스페란데오·래쉬키의 2B/터틀수프)
  코너스RSI2 : 200일선 위 종목의 2일 RSI 10(또는 5) 미만 과매도 → 5일선 위 마감 다음날 매도 (손절 없음, 최대 10일)
  홀리그레일 : 강한 추세에서 20일선 첫 눌림 → 전날 고점 돌파 매수 (래쉬키, ADX 대신 20일선 기울기로 근사)
  ※ 숏커버링은 공매도 전면 금지 기간(2023-11-06 ~ 2025-03-30)을 뺀다

청산(모든 기법 공통, 우리 단기 운영 규칙과 같은 뼈대):
  손절 = max(진입가 × (1 − 최대손실), min(직전 10일 저가, 진입가 − 2×ATR20))   (오닐의 7~8% 손절 상한)
  +1R 도달 → 손절을 본전으로, +2R 도달 → 절반 익절, 나머지는 종가가 추세선(10/20일선) 아래면 다음날 시가 청산
  10거래일 뒤에도 진입가 아래면 정리, 최대 보유 40거래일. 왕복 비용 0.3%.

목표 먼저 도달 확률(몬테카를로): 직전 60일 수익률로 경로를 만들어 '손절 전에 +2R에 닿을 확률'을 예측하고,
  예측 구간별 실제 적중률·브라이어 점수로 믿을 만한지 검사한다 (추세 포함 / 추세 제거 두 방식).

출력: results/lab/summary.json (기법·변형별 거래수, 승률, 평균이익/손실, 손익비, 기대값(%·R), PF, 구간별·연도별,
      워크포워드(앞 12개월로 변형 선택 → 다음 3개월 검증) 결과)과 trades.csv.gz
사용: python strategy_lab.py [--start 20190603] [--end 20261231] [--out results/lab]
"""
from __future__ import annotations

import argparse
import warnings
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import krx_cache as C

warnings.filterwarnings("ignore")
COST = 0.003
MIN_VALUE = 3_000_000_000
WINDOWS = [
    ("코로나 급락·반등", "20200201", "20201231"),
    ("2021 고점권", "20210101", "20211231"),
    ("2022 하락장", "20220101", "20221231"),
    ("2023~24 테마·박스권", "20230101", "20241231"),
    ("2025~26 상승장", "20250101", "20261231"),
]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ── 데이터 ────────────────────────────────────────────────────────────────────
def _all(kind: str, cols: list[str]) -> pd.DataFrame:
    files = sorted((C.ROOT / kind).glob("*.enc"))
    parts = [x for x in (C._read(f, cols) for f in files) if not x.empty]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)


def is_common(code: str, name: str) -> bool:
    if not code.endswith("0"):
        return False                                   # 우선주(끝자리 5,7,9 등)
    bad = ("스팩", "리츠", "ETN", "ETF", "인프라", "선박", "기업인수목적")
    return not any(b in (name or "") for b in bad)


def load(start: str, end: str) -> dict:
    """넓은 표(날짜 × 종목)로 수정 시세·수급·공매도를 만든다. 지표 계산을 위해 start 1년 전부터 읽는다."""
    pre = (pd.Timestamp(start) - pd.Timedelta(days=400)).strftime("%Y%m%d")
    px = _all("price", C.PRICE_COLS)
    px["날짜"] = px["날짜"].astype(str)
    px["종목코드"] = px["종목코드"].astype(str).str.zfill(6)
    px = px[(px["날짜"] >= pre) & (px["날짜"] <= end)]
    names = C.load_names()
    px = px[[is_common(c, names.get(c, "")) for c in px["종목코드"]]]
    f = C.adjust_factors(px)
    px = px.merge(f, on=["날짜", "종목코드"], how="left")
    W_adj = f
    for c in ("시가", "고가", "저가", "종가"):
        px[c] = px[c].astype(float) * px["수정비율"].fillna(1.0)
    px.loc[px["거래량"] <= 0, ["시가", "고가", "저가"]] = np.nan          # 거래정지일
    W = {c: px.pivot(index="날짜", columns="종목코드", values=c).sort_index()
         for c in ("시가", "고가", "저가", "종가", "거래량", "거래대금", "시가총액")}
    W["거래량"] = W["거래량"].fillna(0)
    W["거래대금"] = W["거래대금"].fillna(0)
    fl = _all("flow", C.FLOW_COLS)
    if not fl.empty:
        fl["날짜"] = fl["날짜"].astype(str)
        fl["종목코드"] = fl["종목코드"].astype(str).str.zfill(6)
        fl = fl[(fl["날짜"] >= pre) & (fl["날짜"] <= end)]
        for inv in fl["투자자"].unique():
            W["수급_" + inv] = (fl[fl["투자자"] == inv].pivot_table(index="날짜", columns="종목코드", values="순매수거래대금",
                                                                    aggfunc="last").reindex_like(W["종가"]).fillna(0))
    sh = _all("short", C.SHORT_COLS)
    if not sh.empty:
        sh["날짜"] = sh["날짜"].astype(str)
        sh["종목코드"] = sh["종목코드"].astype(str).str.zfill(6)
        W["공매도잔고금액"] = (sh.pivot_table(index="날짜", columns="종목코드", values="공매도잔고금액", aggfunc="last")
                         .reindex_like(W["종가"]))
    ev = _all_dart(pre, end)
    W["공시"] = ev
    W["names"] = names
    W["수정검사"] = adjust_check(W_adj, ev)
    log(f"[데이터] {W['종가'].index[0]}~{W['종가'].index[-1]} · {W['종가'].shape[1]}종목 · "
        f"수급 {[k[3:] for k in W if k.startswith('수급_')]} · 공매도 {'있음' if '공매도잔고금액' in W else '없음'} · "
        f"공시 {len(ev)}건")
    return W


def adjust_check(f: pd.DataFrame, ev: pd.DataFrame) -> dict:
    """등락률로 찾은 기준가 변경일이 실제 공시(분할·병합·무상증자·감자·유증·합병·분할)와 맞는지 대조"""
    f = f.sort_values(["종목코드", "날짜"])
    chg = f[f.groupby("종목코드")["수정비율"].diff(-1).fillna(0).abs() > 1e-9]   # 이 날 이후 비율이 바뀜 → 다음 거래일이 변경일
    nxt = f.groupby("종목코드")["날짜"].shift(-1)
    days = pd.DataFrame({"종목코드": chg["종목코드"], "변경일": nxt.loc[chg.index]}).dropna()
    if days.empty:
        return {"보정건수": 0}
    kinds = {"주식분할", "주식병합", "무상증자", "감자", "유상증자", "합병", "분할"}
    e = ev[ev["분류"].isin(kinds)][["종목코드", "접수일", "분류"]] if not ev.empty else pd.DataFrame(columns=["종목코드", "접수일", "분류"])
    hit, by = 0, {}
    for t, d in zip(days["종목코드"], days["변경일"]):
        lo = (pd.Timestamp(d) - pd.Timedelta(days=180)).strftime("%Y%m%d")
        m = e[(e["종목코드"] == t) & (e["접수일"] >= lo) & (e["접수일"] <= d)]
        if len(m):
            hit += 1
            k = m.iloc[-1]["분류"]
            by[k] = by.get(k, 0) + 1
    return {"보정건수": int(len(days)), "공시일치": hit, "일치율": round(hit / len(days), 3), "공시종류별": by,
            "설명": "변경일 전 180일 안에 같은 종목의 분할·병합·무상증자·감자·유증·합병·분할 공시가 있으면 일치"}


def _all_dart(pre: str, end: str) -> pd.DataFrame:
    cols = ["접수일", "종목코드", "회사명", "시장", "보고서명", "접수번호", "분류", "성격", "정정"]
    files = sorted((C.ROOT.parent / "dart").glob("*.enc"))
    parts = [x for x in (C._read(f, cols) for f in files) if not x.empty]
    if not parts:
        return pd.DataFrame(columns=cols)
    ev = pd.concat(parts, ignore_index=True)
    ev["접수일"] = ev["접수일"].astype(str)
    ev["종목코드"] = ev["종목코드"].astype(str).str.zfill(6)
    return ev[(ev["접수일"] >= pre) & (ev["접수일"] <= end)]


# ── 지표 ──────────────────────────────────────────────────────────────────────
def features(W: dict) -> dict:
    c, h, l, v, val = W["종가"], W["고가"], W["저가"], W["거래량"], W["거래대금"]
    c = c.ffill()
    F = {"c": c, "h": h.fillna(c), "l": l.fillna(c), "v": v, "val": val}
    for n in (10, 20, 50, 150, 200):
        F[f"ma{n}"] = c.rolling(n, min_periods=int(n * 0.8)).mean()
    F["v50"] = v.rolling(50, min_periods=40).mean()
    F["v10"] = v.rolling(10, min_periods=8).mean()
    F["hi250"] = F["h"].rolling(250, min_periods=200).max().shift(1)          # 어제까지 52주 최고
    F["lo250"] = F["l"].rolling(250, min_periods=200).min()
    F["hi10"] = F["h"].rolling(10).max().shift(1)
    F["hi20"] = F["h"].rolling(20).max().shift(1)
    F["hi60"] = F["h"].rolling(60).max().shift(1)
    F["lo60"] = F["l"].rolling(60).min().shift(1)
    F["lo10"] = F["l"].rolling(10).min()
    tr = pd.concat([F["h"] - F["l"], (F["h"] - c.shift()).abs(), (F["l"] - c.shift()).abs()]).groupby(level=0).max()
    tr = tr.reindex(c.index)
    F["atr"] = tr.rolling(20, min_periods=15).mean()
    rng10 = F["h"].rolling(10).max() - F["l"].rolling(10).min()
    rng50 = F["h"].rolling(50).max() - F["l"].rolling(50).min()
    F["contract"] = rng10 / rng50
    ret250 = c / c.shift(250) - 1
    F["rs"] = ret250.rank(axis=1, pct=True)                                    # 상대강도 백분위
    F["liquid"] = val.rolling(20, min_periods=15).mean() >= MIN_VALUE
    F["trend"] = ((c > F["ma50"]) & (F["ma50"] > F["ma150"]) & (F["ma150"] > F["ma200"]) &
                  (F["ma200"] > F["ma200"].shift(20)) & (c >= F["lo250"] * 1.3) & (c >= F["hi250"] * 0.75) &
                  (F["rs"] >= 0.7))
    return F


# ── 진입 신호 (변형별) ────────────────────────────────────────────────────────
def _down_days(idx: pd.Index) -> pd.Series | None:
    """코스피 하락장 날짜 (종가 < 60일선 이고 20일선 < 60일선)"""
    try:
        ix = C.load_index()
    except Exception:  # noqa: BLE001
        return None
    if ix.empty:
        return None
    k = ix[ix["지수코드"].astype(str) == "1001"].set_index("날짜")["종가"].astype(float).sort_index()
    k = k[~k.index.duplicated()]
    m20, m60 = k.rolling(20).mean(), k.rolling(60).mean()
    return ((k < m60) & (m20 < m60)).reindex(idx).fillna(False)


def signals(F: dict, W: dict) -> dict[str, dict[str, pd.DataFrame]]:
    c, v, liq = F["c"], F["v"], F["liquid"]
    S: dict[str, dict[str, pd.DataFrame]] = {}

    def add(name, var, m):
        S.setdefault(name, {})[var] = (m & liq).fillna(False)

    for k in (1.5, 2.0):
        add("52주신고가", f"거래량{k}배", (c > F["hi250"]) & (v >= F["v50"] * k))
    vcp = F["trend"].shift(1) & (F["contract"].shift(1) <= 0.5) & (F["v10"].shift(1) <= F["v50"].shift(1) * 0.8)
    for k in (1.3, 1.8):
        add("미너비니", f"VCP돌파·거래량{k}배", vcp & (c > F["hi10"]) & (v >= F["v50"] * k))
    hi35 = F["h"].rolling(35).max().shift(1)
    lo35 = F["l"].rolling(35).min().shift(1)
    base = (hi35 - lo35) / hi35 <= 0.33
    for k in (1.5, 2.0):
        add("오닐", f"베이스돌파·거래량{k}배", F["trend"].shift(1) & base & (c > hi35) & (v >= F["v50"] * k))
    slope_up = (F["ma150"] > F["ma150"].shift(10))
    cross = (c > F["ma150"]) & (c.shift(1) <= F["ma150"].shift(1))
    for k in (1.5, 2.0):
        add("와인스타인", f"30주선돌파·거래량{k}배", cross & slope_up & (v >= F["v50"] * k))
    side = (F["hi60"] - F["lo60"]) / F["hi60"] <= 0.25
    inst = W.get("수급_연기금", W.get("수급_기관합계"))
    if "수급_외국인" in W and "수급_기관합계" in W:
        smart = (W["수급_외국인"] + W["수급_기관합계"]).rolling(40, min_periods=30).sum()
        for k in (0.0, 0.005):
            add("와이코프", f"매집후돌파·누적{k:.1%}", side & (smart > W["시가총액"] * k) & (c > F["hi60"]) & (v >= F["v50"] * 1.5))
    newhi = c > F["hi250"]
    lastnew = newhi.where(newhi).ffill(limit=15).notna() & ~newhi
    box_top = F["h"].rolling(4).max().shift(1)
    for k in (1.3, 1.8):
        add("다바스", f"박스돌파·거래량{k}배", lastnew.shift(1).fillna(False) & (c > box_top) & (F["h"].shift(1) < box_top) &
            (v >= F["v50"] * k))
    if inst is not None and "수급_외국인" in W:
        both = (W["수급_외국인"] > 0) & (inst > 0)
        run3 = both & both.shift(1) & both.shift(2)
        s5 = (W["수급_외국인"] + inst).rolling(5).sum()
        nm = "연기금" if "수급_연기금" in W else "기관"
        for k in (0.002, 0.004):
            add("수급동반", f"외국인+{nm}·5일합{k:.1%}", run3 & (s5 >= W["시가총액"] * k) & (c > F["ma20"]))
    for inv in ("연기금", "투신", "사모"):
        if f"수급_{inv}" in W:
            x = W[f"수급_{inv}"]
            s20 = x.rolling(20, min_periods=15).sum()
            # 조용한 매집: 20일 누적 순매수가 시총의 0.5% 이상, 20일 중 12일 이상 순매수, 주가는 60일 폭 25% 안 → 20일 고점 돌파
            add(f"{inv}매집", "20일누적·횡보돌파",
                (s20 >= W["시가총액"] * 0.005) & ((x > 0).rolling(20).sum() >= 12) & side & (c > F["hi20"]))
    if "수급_개인" in W and inst is not None:
        # 개인 역지표: 개인이 5일 연속 순매도하는 동안 기관(연기금)·외국인이 받아 가고 20일선 위
        ind = W["수급_개인"]
        sell5 = (ind < 0).rolling(5).sum() == 5
        take = (W["수급_외국인"] + inst).rolling(5).sum() > 0
        add("개인역지표", "개인5일순매도·외국인+기관흡수", sell5 & take & (c > F["ma20"]) & (c > F["hi10"]))
    if "공매도잔고금액" in W:
        ratio = W["공매도잔고금액"].ffill(limit=5) / W["시가총액"]
        # 2023-11-06 ~ 2025-03-30 공매도 전면 금지 기간은 잔고가 줄기만 해 신호가 왜곡되므로 제외
        ban = (ratio.index >= "20231106") & (ratio.index <= "20250330")
        ratio.loc[ban] = np.nan
        top = ratio.rank(axis=1, pct=True) >= 0.8
        down = ratio < ratio.shift(10)
        for k in (20, 60):
            add("숏커버링", f"잔고상위·{k}일고점", top & down & (c > F[f"hi{k}"]))
    ev = W.get("공시")
    if ev is not None and not ev.empty:
        good = ev[(ev["성격"].astype(int) > 0) & (ev["정정"].astype(int) == 0)]
        for cats, var in ((["자사주매입", "자사주소각"], "자사주"), (["공급계약"], "공급계약"), (["무상증자"], "무상증자")):
            g = good[good["분류"].isin(cats)]
            m = pd.DataFrame(False, index=c.index, columns=c.columns)
            for d, t in zip(g["접수일"], g["종목코드"]):
                if t in m.columns:
                    p = m.index.searchsorted(d)                                   # 장중·장후 공시 → 그날 종가 판단
                    if p < len(m.index):
                        m.iat[p, m.columns.get_loc(t)] = True
            add("공시호재", var, m & (c > F["ma20"]))
    # 윗꼬리 매집(사용자 기법): 최근 20일 안에 '장중 크게 올랐다 밀린' 거래량 실린 윗꼬리가 여러 번 + 저점은 안 깨짐
    #   → 조정(거래량 줄며 20일선 근처로 눌림) 때 매수. 윗꼬리 = 물량 테스트(매집) 해석을 검증한다.
    #   같은 윗꼬리라도 설거지(분산)일 수 있어, 수급 조건을 붙인 변형과 비교한다.
    o_ = W["시가"].ffill()
    rng_ = (F["h"] - F["l"]).replace(0, np.nan)
    body_top = np.maximum(o_, c)
    wick = (F["h"] - body_top) / rng_                                    # 윗꼬리가 하루 폭에서 차지하는 비율
    spike = F["h"] / c.shift(1) - 1                                       # 장중 최고 상승률
    wick_day = (wick >= 0.5) & (spike >= 0.05) & (v >= F["v50"] * 2)
    n_w = wick_day.rolling(20).sum()
    first_low = F["l"].where(wick_day).ffill(limit=20)                    # 가장 최근 윗꼬리 날의 저가
    hold_low = F["l"].rolling(5).min() > first_low * 0.97                 # 그 저가를 깨지 않음
    pullback = (c <= F["ma20"] * 1.04) & (c >= F["ma20"] * 0.96) & (F["v10"] < F["v50"]) & (c < c.shift(3))
    for k in (2, 3):
        base_m = (n_w >= k) & hold_low & pullback & (c > F["ma50"])
        add("윗꼬리매집", f"윗꼬리{k}회+·조정매수", base_m)
        if "수급_외국인" in W:
            inst2 = W.get("수급_기관합계", 0) + W.get("수급_기타법인", 0)
            smart20 = (W["수급_외국인"] + inst2).rolling(20).sum() > 0
            add("윗꼬리매집", f"윗꼬리{k}회+·조정매수·외국인기관순매수", base_m & smart20)
    # 위치별 비교: 같은 윗꼬리라도 바닥(오래 빠진 뒤·52주 저점 근처)은 매집, 고점(급등 뒤)은 설거지일 가능성이 높다는 가설
    #   바닥 = 120일 수익 −20% 이하이거나 52주 저가 대비 +30% 이내, 그리고 최근 60일 폭 35% 이내(바닥 다지기)
    #   고점 = 60일 수익 +40% 이상
    r120, r60 = c / c.shift(120) - 1, c / c.shift(60) - 1
    bottom = ((r120 <= -0.20) | (c <= F["lo250"] * 1.30)) & ((F["hi60"] - F["lo60"]) / F["lo60"] <= 0.35)
    top_ = r60 >= 0.40
    hold_or_rise = hold_low & (c >= F["ma20"] * 0.96)                     # 바닥에선 50일선 위 조건 대신 저점·20일선 지지
    for k in (2, 3):
        add("윗꼬리매집_바닥", f"바닥·윗꼬리{k}회+·눌림매수", (n_w >= k) & bottom & hold_or_rise & (F["v10"] < F["v50"]) & (c < c.shift(3)))
        add("윗꼬리매집_바닥", f"바닥·윗꼬리{k}회+·돌파매수", (n_w >= k) & bottom & hold_low & (c > F["hi20"]))
        add("윗꼬리_고점", f"고점·윗꼬리{k}회+·눌림매수(비교용)", (n_w >= k) & top_ & hold_low & (c < c.shift(3)))
    # 상승 박스권 하단 매수(사용자 기법): 60일 안에서 오르내리는 박스, 저점은 높아지는 중, 박스 하단 25% 안에서 반등한 날
    #   손절 = 최근 20일 저점 −2%, 목표 = 박스 상단(60일 고점) −2% → 전용 청산(simulate_box)으로 따로 잰다
    hi60, lo20 = F["hi60"], F["l"].rolling(20).min()
    width = (hi60 - lo20) / lo20
    rising = (lo20 > F["l"].rolling(60).min().shift(20)) & (F["ma50"] > F["ma50"].shift(20))
    near_bottom = c <= lo20 + 0.25 * (hi60 - lo20)
    bounce = (c > c.shift(1)) & (c > lo20 * 1.01)
    rr_ok = (hi60 * 0.98 - c) >= 2 * (c - lo20 * 0.98)
    box = (width >= 0.12) & (width <= 0.40) & rising & near_bottom & bounce
    add("박스권하단", "상승박스 하단 반등", box)
    add("박스권하단", "상승박스 하단 반등·손익비 2 이상", box & rr_ok)
    add("박스권하단", "상승박스 하단 반등·손익비 2 이상·거래량 줄어든 눌림", box & rr_ok & (F["v10"] < F["v50"]))
    # 전문가 박스·눌림 기법 추가
    #   2B / 터틀수프(Victor Sperandeo, Linda Raschke): 박스 하단을 장중에 깼다가 종가로 되찾은 날 = 실패한 이탈 → 반대 방향
    prev_lo20 = F["l"].rolling(20).min().shift(1)
    two_b = (F["l"] < prev_lo20) & (c > prev_lo20) & (width.shift(1) >= 0.12) & (width.shift(1) <= 0.40)
    add("박스권하단", "하단 이탈 후 종가 복귀(2B·터틀수프)", two_b)
    #   래리 코너스 RSI(2): 200일선 위 장기 상승 종목이 2일 RSI 10 아래로 과매도 → 5일선 위 마감 때 청산(전용 청산)
    d1 = c.diff()
    up_, dn_ = d1.clip(lower=0), (-d1).clip(lower=0)
    rsi2 = 100 - 100 / (1 + up_.ewm(alpha=1 / 2, adjust=False).mean() / dn_.ewm(alpha=1 / 2, adjust=False).mean().replace(0, np.nan))
    add("코너스RSI2", "200일선 위·RSI(2)<10", (c > F["ma200"]) & (rsi2 < 10))
    add("코너스RSI2", "200일선 위·RSI(2)<5", (c > F["ma200"]) & (rsi2 < 5))
    #   린다 래쉬키 '홀리 그레일'(근사): 강한 추세(20일선 20일 기울기 +8% 이상)에서 20일선까지 첫 눌림 → 전날 고점 돌파 때 매수
    strong = F["ma20"] / F["ma20"].shift(20) - 1 >= 0.08
    touch = (F["l"] <= F["ma20"] * 1.01) & (c >= F["ma20"] * 0.98)
    add("홀리그레일", "강한 추세 20일선 눌림 후 전날 고점 돌파", strong.shift(1) & touch.shift(1) & (F["h"] > F["h"].shift(1)) & (c > F["ma20"]))
    # ── 하락장 전용 후보 (지수 하락장 = 종가 < 60일선 이고 20일선 < 60일선, regime.py 와 같은 정의) ──
    #   하락장에서만 신호를 내고, 같은 하락장의 무작위 진입과 비교한다.
    down = _down_days(c.index)
    if down is not None:
        D = pd.DataFrame(np.broadcast_to(down.to_numpy()[:, None], c.shape), index=c.index, columns=c.columns)
        # 1) 시장 역행 강세주: 지수는 하락장인데 종목은 정배열·상대강도 상위 10%·52주 고점 15% 이내
        rs_strong = (F["rs"] >= 0.9) & (c > F["ma20"]) & (F["ma20"] > F["ma50"]) & (c >= F["hi250"] * 0.85)
        add("하락장_역행강세", "상대강도 상위10%·정배열", D & rs_strong)
        add("하락장_역행강세", "상대강도 상위10%·정배열·20일 고점 돌파", D & rs_strong & (c > F["hi20"]))
        # 2) 과매도 반등: 5일 −15% 이상 급락 + 투매성 거래량 + 그날 외국인·연기금(기관) 순매수 (짧게 먹고 나오기)
        r5 = c / c.shift(5) - 1
        capit = (r5 <= -0.15) & (v >= F["v50"] * 2)
        add("하락장_과매도반등", "5일 −15%·거래량 2배", D & capit)
        if "수급_외국인" in W:
            sm = W["수급_외국인"] + W.get("수급_연기금", W.get("수급_기관합계", 0))
            add("하락장_과매도반등", "5일 −15%·거래량 2배·외국인+연기금 순매수", D & capit & (sm > 0))
        # 3) 하락장의 연기금 매집 (연기금은 하락장에 사는 경향)
        if "수급_연기금" in W:
            x = W["수급_연기금"]
            add("하락장_연기금매집", "연기금 10일 누적 시총 0.3%+·10일 중 7일 순매수",
                D & (x.rolling(10).sum() >= W["시가총액"] * 0.003) & ((x > 0).rolling(10).sum() >= 7) & (c > F["ma20"]))
        # 4) 하락장 기준선: 하락장 날 무작위 진입 (위 하락장 규칙은 이것과 비교)
        rng2 = np.random.default_rng(9)
        add("하락장_기준선(무작위)", "하락장 무작위진입", D & pd.DataFrame(rng2.random(c.shape) < 0.01, index=c.index, columns=c.columns))
    # 대시보드 '관심 점수'(업종 카드) 6점 이상: 정배열2·MA20위1·MA20상승1·20일수익+1·외+기10일순매수1·저점상승1
    if "수급_외국인" in W and "수급_기관합계" in W:
        ma5, ma60 = c.rolling(5).mean(), c.rolling(60, min_periods=48).mean()
        sc = ((ma5 > F["ma20"]) & (F["ma20"] > ma60)).astype(int) * 2
        sc += (c >= F["ma20"]).astype(int) + (F["ma20"] > F["ma20"].shift(5)).astype(int)
        sc += (c > c.shift(20)).astype(int)
        sc += ((W["수급_외국인"] + W["수급_기관합계"]).rolling(10).sum() > 0).astype(int)
        sc += (F["l"].rolling(10).min() > F["l"].rolling(10).min().shift(10)).astype(int)
        first = (sc >= 6) & (sc.shift(1) < 6)                                 # 6점에 처음 올라선 날
        add("관심점수", "6점이상 진입", first)
        add("관심점수", "7점 진입", (sc == 7) & (sc.shift(1) < 7))
    # 기준선: 같은 청산 규칙으로 무작위 진입 (유동성 종목 중 매일 약 1%)
    rng = np.random.default_rng(7)
    rnd = pd.DataFrame(rng.random(c.shape) < 0.01, index=c.index, columns=c.columns)
    add("기준선(무작위)", "무작위진입", rnd & (c > 0))
    return S


# ── 거래 재현 ─────────────────────────────────────────────────────────────────
def simulate(mask: pd.DataFrame, F: dict, W: dict, start: str, end: str, *, max_loss=0.08, trail="ma20",
             hold=40, time_stop=10, be_mode="be") -> pd.DataFrame:
    """be_mode: +1R 도달 후 손절 처리 — "be" 본전(진입가+비용 0.3%) / "half" 진입가−0.5R / "none" 그대로"""
    o = W["시가"].to_numpy(float)
    hi = F["h"].to_numpy(float)
    lo = F["l"].to_numpy(float)
    cl = F["c"].to_numpy(float)
    tr = F[trail].to_numpy(float)
    atr = F["atr"].to_numpy(float)
    lo10 = F["lo10"].to_numpy(float)
    idx = mask.index
    m = mask.loc[(idx >= start) & (idx <= end)]
    rows, cols = np.nonzero(m.to_numpy())
    off = idx.get_loc(m.index[0]) if len(m) else 0
    out = []
    busy: dict[int, int] = {}                                                 # 종목별로 보유 중이면 새 신호 무시
    order = np.lexsort((cols, rows))
    T = len(idx)
    for r, j in zip(rows[order], cols[order]):
        i = r + off
        if busy.get(j, -1) >= i or i + 1 >= T:
            continue
        e = o[i + 1, j]
        if not np.isfinite(e) or e <= 0:
            continue
        stop = max(e * (1 - max_loss), min(lo10[i, j], e - 2 * atr[i, j]) if np.isfinite(atr[i, j]) else e * (1 - max_loss))
        if stop >= e:
            stop = e * (1 - max_loss)
        R = e - stop
        stop0 = stop
        half_done, be, px_half, k = False, False, 0.0, i + 1
        exit_px, why = None, ""
        while k < min(T, i + 1 + hold):
            hk, lk, ck = hi[k, j], lo[k, j], cl[k, j]
            if not np.isfinite(hk):
                k += 1
                continue
            ok = o[k, j] if np.isfinite(o[k, j]) else ck
            if lk <= stop:
                exit_px, why = (min(ok, stop) if k > i + 1 else stop), ("본전" if be else "손절")
                break
            if not half_done and hk >= e + 2 * R:
                half_done, px_half = True, max(ok, e + 2 * R)
            if not be and hk >= e + R and be_mode != "none":
                be, stop = True, max(stop, e * (1 + COST) if be_mode == "be" else e - 0.5 * R)
            if half_done and np.isfinite(tr[k, j]) and ck < tr[k, j] and k + 1 < T:
                nk = k + 1
                exit_px, why, k = (o[nk, j] if np.isfinite(o[nk, j]) else ck), "추세이탈", nk
                break
            if k - (i + 1) >= time_stop and ck < e and not half_done and k + 1 < T:
                nk = k + 1
                exit_px, why, k = (o[nk, j] if np.isfinite(o[nk, j]) else ck), "시간손절", nk
                break
            k += 1
        if exit_px is None:
            k = min(k, T - 1)
            exit_px, why = cl[k, j], ("기간만료" if k < T - 1 else "보유중")
        if why == "보유중":
            continue
        gross = (0.5 * px_half + 0.5 * exit_px) / e - 1 if half_done else exit_px / e - 1
        net = gross - COST
        out.append((idx[i], mask.columns[j], e, stop0, net, net / (R / e), k - i, why))
        busy[j] = k
    return pd.DataFrame(out, columns=["신호일", "종목코드", "진입가", "손절가", "수익률", "R", "보유일", "청산"])


# ── 평가 ──────────────────────────────────────────────────────────────────────
def metrics(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"거래수": 0}
    w, l_ = t[t["수익률"] > 0], t[t["수익률"] <= 0]
    aw = float(w["수익률"].mean()) if len(w) else 0.0
    al = float(l_["수익률"].mean()) if len(l_) else 0.0
    gl = -float(l_["수익률"].sum())
    return {
        "거래수": int(len(t)), "승률": round(len(w) / len(t), 3),
        "평균이익": round(aw, 4), "평균손실": round(al, 4),
        "손익비": round(aw / -al, 2) if al < 0 else None,
        "기대값": round(float(t["수익률"].mean()), 4), "기대값R": round(float(t["R"].mean()), 3),
        "PF": round(float(w["수익률"].sum()) / gl, 2) if gl > 0 else None,
        "평균보유일": round(float(t["보유일"].mean()), 1),
        "월별양수비율": round(float((t.groupby(t["신호일"].str[:6])["수익률"].mean() > 0).mean()), 2),
    }


def by_window(t: pd.DataFrame) -> dict:
    out = {}
    if len(t):
        last = pd.Timestamp(str(t["신호일"].max()))
        a6 = (last - pd.Timedelta(days=182)).strftime("%Y%m%d")
        x = t[t["신호일"] >= a6]
        if len(x):
            out["최근 6개월"] = metrics(x)          # 9년 평균보다 확실히 나쁘면 신호가 죽어 가는 중
    for nm, a, b in WINDOWS:
        x = t[(t["신호일"] >= a) & (t["신호일"] <= b)]
        if len(x):
            out[nm] = metrics(x)
    return out


def walk_forward(trades: dict[str, pd.DataFrame], start: str, end: str, train_m=12, test_m=3, min_n=15) -> dict:
    """변형 여러 개 중 앞 train_m 개월 기대값이 가장 높은 것을 골라 다음 test_m 개월 거래만 모은다 (표본 밖 성적)."""
    s = pd.Timestamp(start)
    e = pd.Timestamp(end)
    cur = s + pd.DateOffset(months=train_m)
    oos, picks = [], []
    while cur < e:
        tr_a, tr_b = (cur - pd.DateOffset(months=train_m)).strftime("%Y%m%d"), (cur - pd.Timedelta(days=1)).strftime("%Y%m%d")
        te_b = min(cur + pd.DateOffset(months=test_m) - pd.Timedelta(days=1), e).strftime("%Y%m%d")
        best, bv = None, -9.0
        for var, t in trades.items():
            x = t[(t["신호일"] >= tr_a) & (t["신호일"] <= tr_b)]
            if len(x) >= min_n and x["수익률"].mean() > bv:
                best, bv = var, float(x["수익률"].mean())
        if best is not None and bv > 0:                                       # 훈련 구간에서 손해면 그 분기는 쉬기
            y = trades[best]
            oos.append(y[(y["신호일"] >= cur.strftime("%Y%m%d")) & (y["신호일"] <= te_b)])
        picks.append({"검증시작": cur.strftime("%Y%m%d"), "선택": best, "훈련기대값": round(bv, 4) if best else None})
        cur = cur + pd.DateOffset(months=test_m)
    t = pd.concat(oos, ignore_index=True) if oos else pd.DataFrame(columns=["신호일", "수익률", "R", "보유일"])
    return {"표본밖": metrics(t), "구간별": by_window(t) if len(t) else {}, "선택기록": picks}


def simulate_box(mask: pd.DataFrame, F: dict, W: dict, start: str, end: str, hold=30) -> pd.DataFrame:
    """박스권 매매: 손절 = 진입 전 20일 저점 −2%, 목표 = 60일 고점(박스 상단) −2%. 먼저 닿는 쪽, 최대 hold일."""
    o, hi, lo, cl = W["시가"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float), F["c"].to_numpy(float)
    lo20 = F["l"].rolling(20).min().to_numpy(float)
    hi60 = F["hi60"].to_numpy(float)
    idx = mask.index
    m = mask.loc[(idx >= start) & (idx <= end)]
    rows, cols = np.nonzero(m.to_numpy())
    off = idx.get_loc(m.index[0]) if len(m) else 0
    T = len(idx)
    out, busy = [], {}
    for r, j in sorted(zip(rows, cols)):
        i = r + off
        if busy.get(j, -1) >= i or i + 1 >= T:
            continue
        e = o[i + 1, j]
        stop, tgt = lo20[i, j] * 0.98, hi60[i, j] * 0.98
        if not (np.isfinite(e) and e > 0 and np.isfinite(stop) and np.isfinite(tgt)) or stop >= e or tgt <= e:
            continue
        x, k, why = None, i + 1, ""
        while k < min(T, i + 1 + hold):
            if not np.isfinite(hi[k, j]):
                k += 1
                continue
            ok_ = o[k, j] if np.isfinite(o[k, j]) else cl[k, j]
            if lo[k, j] <= stop:
                x, why = (min(ok_, stop) if k > i + 1 else stop), "손절"
                break
            if hi[k, j] >= tgt:
                x, why = max(ok_, tgt), "목표"
                break
            k += 1
        if x is None:
            if i + 1 + hold >= T:
                continue
            k = min(k, T - 1)
            x, why = cl[k, j], "기간만료"
        out.append((idx[i], mask.columns[j], e, stop, x / e - 1 - COST, (x / e - 1 - COST) / ((e - stop) / e), k - i, why))
        busy[j] = k
    return pd.DataFrame(out, columns=["신호일", "종목코드", "진입가", "손절가", "수익률", "R", "보유일", "청산"])


def simulate_ma_exit(mask: pd.DataFrame, F: dict, W: dict, start: str, end: str, ma=5, hold=10) -> pd.DataFrame:
    """코너스식 청산: 손절 없이, 종가가 ma일선 위로 마감한 다음날 시가에 매도 (최대 hold일)"""
    o, cl = W["시가"].to_numpy(float), F["c"].to_numpy(float)
    m_ = F["c"].rolling(ma).mean().to_numpy(float)
    idx = mask.index
    mm = mask.loc[(idx >= start) & (idx <= end)]
    rows, cols = np.nonzero(mm.to_numpy())
    off = idx.get_loc(mm.index[0]) if len(mm) else 0
    T = len(idx)
    out, busy = [], {}
    for r, j in sorted(zip(rows, cols)):
        i = r + off
        if busy.get(j, -1) >= i or i + 2 >= T:
            continue
        e = o[i + 1, j]
        if not np.isfinite(e) or e <= 0:
            continue
        k = i + 1
        while k < min(T - 1, i + 1 + hold) and not (np.isfinite(m_[k, j]) and cl[k, j] > m_[k, j]):
            k += 1
        if k >= T - 1:
            continue
        x = o[k + 1, j] if np.isfinite(o[k + 1, j]) else cl[k, j]
        out.append((idx[i], mask.columns[j], e, np.nan, x / e - 1 - COST, x / e - 1 - COST, k + 1 - i, "5일선 위"))
        busy[j] = k + 1
    return pd.DataFrame(out, columns=["신호일", "종목코드", "진입가", "손절가", "수익률", "R", "보유일", "청산"])


def simulate_plan(mask: pd.DataFrame, F: dict, W: dict, start: str, end: str, *, atr_k: float, max_loss: float,
                  parts: tuple, trail: str | None, hold: int) -> pd.DataFrame:
    """보유 기간별 실행 계획 재현 (중기·장기 비교용).
    손절 = 진입가 − atr_k×ATR (최대 max_loss), +1R 도달 시 본전(+비용)으로.
    parts = 분할 익절 R 배수들(각 1/3), 나머지는 종가가 trail 이동평균 아래면 다음날 시가 청산, 최대 hold 거래일.
    trail=None, parts=() 이면 손절 없이 hold일 뒤 시가 청산(그냥 들고 있기)."""
    o, hi, lo, cl = W["시가"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float), F["c"].to_numpy(float)
    atr = F["atr"].to_numpy(float)
    ma = F[trail].to_numpy(float) if trail else None
    idx = mask.index
    m = mask.loc[(idx >= start) & (idx <= end)]
    rows, cols = np.nonzero(m.to_numpy())
    off = idx.get_loc(m.index[0]) if len(m) else 0
    T = len(idx)
    out, busy = [], {}
    for r, j in sorted(zip(rows, cols)):
        i = r + off
        if busy.get(j, -1) >= i or i + 1 >= T:
            continue
        e = o[i + 1, j]
        if not np.isfinite(e) or e <= 0:
            continue
        if not trail and not parts:                       # 그냥 들고 있기
            k = min(T - 1, i + 1 + hold)
            if i + 1 + hold >= T:
                continue
            x = o[k, j] if np.isfinite(o[k, j]) else cl[k, j]
            if not np.isfinite(x):
                continue
            out.append((idx[i], mask.columns[j], x / e - 1 - COST, hold))
            busy[j] = k
            continue
        a = atr[i, j] if np.isfinite(atr[i, j]) else e * 0.03
        stop = max(e * (1 - max_loss), e - atr_k * a)
        R = e - stop
        left, got, done_parts, be = 1.0, 0.0, 0, False
        k, ended = i + 1, False
        while k < min(T, i + 1 + hold):
            hk, lk, ck = hi[k, j], lo[k, j], cl[k, j]
            if not np.isfinite(hk):
                k += 1
                continue
            ok_ = o[k, j] if np.isfinite(o[k, j]) else ck
            if lk <= stop:
                got += left * ((min(ok_, stop) if k > i + 1 else stop) / e)
                left, ended = 0.0, True
                break
            if not be and hk >= e + R:
                be, stop = True, max(stop, e * (1 + COST))
            while done_parts < len(parts) and hk >= e + parts[done_parts] * R and left > 1e-9:
                q = min(left, 1 / 3)
                got += q * max(ok_, e + parts[done_parts] * R) / e
                left -= q
                done_parts += 1
            if left > 1e-9 and done_parts > 0 and np.isfinite(ma[k, j]) and ck < ma[k, j] and k + 1 < T:
                nk = k + 1
                got += left * ((o[nk, j] if np.isfinite(o[nk, j]) else ck) / e)
                left, ended, k = 0.0, True, nk
                break
            k += 1
        if not ended:
            if k >= T - 1 and left > 1e-9 and i + 1 + hold >= T:
                continue                                   # 아직 보유 중 → 제외
            k = min(k, T - 1)
            got += left * (cl[k, j] / e)
        out.append((idx[i], mask.columns[j], got - 1 - COST, k - i))
        busy[j] = k
    df = pd.DataFrame(out, columns=["신호일", "종목코드", "수익률", "보유일"])
    df["R"] = df["수익률"]                                 # metrics 호환 (이 비교에서는 % 기준만 봄)
    return df


HORIZONS = [
    ("그냥 5일 보유", dict(atr_k=0, max_loss=1, parts=(), trail=None, hold=5)),
    ("그냥 20일 보유", dict(atr_k=0, max_loss=1, parts=(), trail=None, hold=20)),
    ("단기(현행·최대 40일)", None),
    ("중기 계획(최대 60일)", dict(atr_k=3, max_loss=0.15, parts=(2, 4), trail="ma20", hold=60)),
    ("장기 계획(최대 250일)", dict(atr_k=4, max_loss=0.25, parts=(3, 6), trail="ma50", hold=250)),
    ("그냥 60일 보유", dict(atr_k=0, max_loss=1, parts=(), trail=None, hold=60)),
    ("그냥 120일 보유", dict(atr_k=0, max_loss=1, parts=(), trail=None, hold=120)),
    ("그냥 250일 보유", dict(atr_k=0, max_loss=1, parts=(), trail=None, hold=250)),
]


def horizon_compare(SG: dict, F: dict, W: dict, start: str, end: str) -> dict:
    """같은 진입 신호를 보유 기간·청산 방식만 바꿔 비교. 기법별로 변형들을 합친 신호를 쓴다."""
    res = {}
    for name, vars_ in SG.items():
        pool = None
        for m in vars_.values():
            pool = m if pool is None else (pool | m)
        if pool is None:
            continue
        row = {}
        for hn, kw in HORIZONS:
            t = simulate(pool, F, W, start, end) if kw is None else simulate_plan(pool, F, W, start, end, **kw)
            mt = metrics(t)
            if len(t):
                mt["최악"] = round(float(t["수익률"].min()), 3)
                mt["구간별"] = {k: {"기대값": v.get("기대값"), "거래수": v.get("거래수")} for k, v in by_window(t).items()}
            row[hn] = mt
        res[name] = row
        log(f"  [보유기간] {name}: " + " · ".join(f"{h} {v.get('기대값')}({v.get('거래수', 0)})" for h, v in row.items()))
        for h in ("그냥 20일 보유", "그냥 60일 보유"):
            w = row.get(h, {}).get("구간별") or {}
            if w:
                log(f"    [구간] {name} · {h}: " + " · ".join(f"{k} {v.get('기대값')}({v.get('거래수')})" for k, v in w.items()))
    if "박스권하단" in SG:
        for var, m in SG["박스권하단"].items():
            t = simulate_box(m, F, W, start, end)
            if len(t):
                vc = t["청산"].value_counts(normalize=True).round(3).to_dict()
                log(f"    [박스 청산] {var}: 거래 {len(t)} · 상단 도달 {vc.get('목표', 0)} · 손절 {vc.get('손절', 0)} · 기간만료 {vc.get('기간만료', 0)} · 기대값 {round(float(t['수익률'].mean()), 4)}")
    # 지수 그냥 보유(같은 기간 코스피) 참고
    try:
        ix = C.load_index()
        k = ix[ix["지수코드"].astype(str) == "1001"].set_index("날짜")["종가"].astype(float).sort_index()
        k = k[(k.index >= start) & (k.index <= end)]
        res["_코스피_보유"] = {f"{h}일": round(float((k.shift(-h) / k - 1).dropna().mean()), 4) for h in (20, 60, 120, 250)}
    except Exception:  # noqa: BLE001
        pass
    return res


def mc_calibration(trades: pd.DataFrame, F: dict, W: dict, n_paths=2000, look=60, hold=20, max_n=20000, seed=11) -> dict:
    """'목표 먼저 도달 확률' 몬테카를로(영상 속 데이 트레이더 스킬 방식) 검증.
    신호마다 직전 60일 일간 수익률을 복원추출해 20일 경로 n_paths개를 만들고, 손절(초기) 전에 목표(진입+2R)에 닿는 비율 = 예측 확률.
    실제 결과는 다음날부터 20일 동안 고가·저가로 판정(같은 날 둘 다 닿으면 손절로 봄 — 보수적).
    두 방식: '추세 포함'(최근 60일 평균 상승을 그대로 연장) / '추세 제거'(평균을 0으로 맞춤).
    예측 구간별로 실제 적중률을 비교해 확률이 믿을 만한지(보정) 본다."""
    rng = np.random.default_rng(seed)
    t = trades.drop_duplicates(["신호일", "종목코드"])
    if len(t) > max_n:
        t = t.sample(max_n, random_state=seed)
    idx = F["c"].index
    cols = {c: k for k, c in enumerate(F["c"].columns)}
    cl, hi, lo = F["c"].to_numpy(float), F["h"].to_numpy(float), F["l"].to_numpy(float)
    rec = []
    for d, code, e, stop in zip(t["신호일"], t["종목코드"], t["진입가"], t["손절가"]):
        j = cols.get(code)
        i = idx.get_loc(d)
        if j is None or i < look + 1 or i + 1 + hold >= len(idx):
            continue
        R = e - stop
        if not (R > 0):
            continue
        tgt = e + 2 * R
        r = np.diff(np.log(cl[i - look:i + 1, j]))
        r = r[np.isfinite(r)]
        if len(r) < look * 0.8:
            continue
        hh, ll = hi[i + 1:i + 1 + hold, j], lo[i + 1:i + 1 + hold, j]
        up = np.where(hh >= tgt)[0]
        dn = np.where(ll <= stop)[0]
        u, dd = (up[0] if len(up) else 10 ** 9), (dn[0] if len(dn) else 10 ** 9)
        actual = 1 if u < dd else 0 if dd <= u and dd < 10 ** 9 else np.nan   # 20일 안에 둘 다 안 닿으면 제외
        out = {"신호일": d, "종목코드": code, "진입가": e, "손절가": stop, "목표가": tgt, "actual": actual}
        for nm, rr in (("추세포함", r), ("추세제거", r - r.mean())):
            sim = rng.choice(rr, size=(n_paths, hold), replace=True)
            path = e * np.exp(np.cumsum(sim, axis=1))
            ut = np.where((path >= tgt).any(1), (path >= tgt).argmax(1), 10 ** 9)
            dt = np.where((path <= stop).any(1), (path <= stop).argmax(1), 10 ** 9)
            hit = (ut < dt).sum()
            decided = ((ut < 10 ** 9) | (dt < 10 ** 9)).sum()
            out[nm] = hit / decided if decided else np.nan
        rec.append(out)
    df = pd.DataFrame(rec).dropna(subset=["actual"])
    res = {"표본": int(len(df)), "실제 목표먼저 비율": round(float(df["actual"].mean()), 3) if len(df) else None}
    bins = [0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 1.01]
    for nm in ("추세포함", "추세제거"):
        x = df.dropna(subset=[nm])
        if x.empty:
            continue
        g = x.groupby(pd.cut(x[nm], bins, right=False), observed=True)
        res[nm] = {
            "구간별": [{"예측": str(k), "건수": int(len(v)), "예측평균": round(float(v[nm].mean()), 3),
                      "실제": round(float(v["actual"].mean()), 3)} for k, v in g if len(v) >= 20],
            "브라이어점수": round(float(((x[nm] - x["actual"]) ** 2).mean()), 4),   # 낮을수록 좋음
            "60%이상": {"건수": int((x[nm] >= 0.6).sum()),
                       "실제": round(float(x.loc[x[nm] >= 0.6, "actual"].mean()), 3) if (x[nm] >= 0.6).any() else None},
        }
    base = df["actual"].mean() if len(df) else np.nan
    res["기준(항상 평균 비율로 예측)브라이어"] = round(float(((base - df["actual"]) ** 2).mean()), 4) if len(df) else None
    res["_cases"] = df
    return res


def distribution_study(F: dict, W: dict, start: str, end: str) -> dict:
    """'설거지'(세력이 개인에게 물량을 넘기는 구간) 회피 필터 검증.
    급등 종목(5일 +30% 이상, 유동성 기준 통과) 가운데 아래를 모두 만족하면 '설거지 의심':
      거래량 50일 평균 3배 이상 + 5일 개인 순매수 > 0 + 5일 외국인+기관(+기타법인) 순매도
      + 직전 60일 안에 CB·BW·EB 발행, 유상증자, 최대주주 변경, 투자경고·위험 공시
    같은 급등 종목 중 의심 아님과 다음날 시가 매수 후 20일 수익률을 비교한다(같은 급등끼리 비교해야 공정)."""
    c, v = F["c"], F["v"]
    o = W["시가"]
    if "수급_개인" not in W or "수급_외국인" not in W:
        return {"설명": "개인 수급이 없어 건너뜀"}
    r5 = c / c.shift(5) - 1
    surge = (r5 >= 0.30) & F["liquid"] & (v >= F["v50"] * 3)
    smart = W["수급_외국인"] + W.get("수급_기관합계", 0) + W.get("수급_기타법인", 0)
    retail_buy = W["수급_개인"].rolling(5).sum() > 0
    smart_sell = smart.rolling(5).sum() < 0
    ev = W.get("공시")
    bad = pd.DataFrame(False, index=c.index, columns=c.columns)
    if ev is not None and not ev.empty:
        e = ev[ev["분류"].isin(["CB발행", "BW발행", "EB발행", "유상증자", "최대주주변경", "투자경고", "투자위험"]) & (ev["정정"].astype(int) == 0)]
        for d, t in zip(e["접수일"], e["종목코드"]):
            if t in bad.columns:
                p = bad.index.searchsorted(d)
                if p < len(bad.index):
                    bad.iloc[p:p + 60, bad.columns.get_loc(t)] = True                 # 공시 후 60거래일 동안 표시(과거만 봄)
    flag = surge & retail_buy & smart_sell & bad
    fwd = o.shift(-21) / o.shift(-1) - 1                                               # 다음날 시가 → 20거래일 뒤 시가
    rng_ = (c.index >= start) & (c.index <= end)
    def stat(m):
        x = fwd.where(m.fillna(False) & np.broadcast_to(rng_[:, None], m.shape)).stack().dropna()
        x = x[np.isfinite(x)]
        return {"건수": int(len(x)), "평균": round(float(x.mean()), 4) if len(x) else None,
                "중앙값": round(float(x.median()), 4) if len(x) else None,
                "−20%이하비율": round(float((x <= -0.2).mean()), 3) if len(x) else None}
    out = {"설거지의심": stat(flag), "급등중_의심아님": stat(surge & ~flag),
           "급등중_수급만(공시없음)": stat(surge & retail_buy & smart_sell & ~bad)}
    a, b = out["설거지의심"], out["급등중_의심아님"]
    if a["건수"] >= 30 and a["평균"] is not None and b["평균"] is not None:
        out["판정"] = "쓸모 있음(피할 가치)" if a["평균"] < b["평균"] - 0.02 else "차이 작음(버림)"
    else:
        out["판정"] = "보류(표본 부족)"
    return out


def verdict(m: dict, base: dict) -> str:
    if m.get("거래수", 0) < 30:
        return "보류(표본 부족)"
    ex = m["기대값"] - base.get("기대값", 0)
    if m["기대값"] > 0 and ex > 0.005 and m.get("월별양수비율", 0) >= 0.55:
        return "통과"
    if m["기대값"] <= 0 or ex < -0.002:
        return "미통과"
    return "불분명"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20190603")
    ap.add_argument("--end", default=pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d"))
    ap.add_argument("--out", default="results/lab")
    ap.add_argument("--horizon-only", action="store_true", help="보유 기간별 비교만 돌려 기존 summary.json 에 추가")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    W = load(a.start, a.end)
    F = features(W)
    SG = signals(F, W)
    if a.horizon_only:
        hz = horizon_compare(SG, F, W, a.start, a.end)
        sp = out / "summary.json"
        summ = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {"기간": [a.start, a.end], "기법": {}}
        summ["보유기간비교"] = hz
        sp.write_text(json.dumps(summ, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        log(f"[코스피 그냥 보유 평균] {json.dumps(hz.get('_코스피_보유'), ensure_ascii=False)}")
        log("[보유기간 비교 완료]")
        return
    res, all_trades = {}, []
    for name, vars_ in SG.items():
        tr = {}
        for var, m in vars_.items():
            if name == "코너스RSI2":                      # 코너스 전용 청산: 5일선 위 마감 → 다음날 매도
                t = simulate_ma_exit(m, F, W, a.start, a.end)
                t["기법"], t["변형"] = name, f"{var}·5일선 위 청산"
                tr[f"{var}·5일선 위 청산"] = t
                all_trades.append(t)
                continue
            if name == "박스권하단":                      # 박스 전용 청산: 하단 이탈 손절 / 상단 목표
                t = simulate_box(m, F, W, a.start, a.end)
                t["기법"], t["변형"] = name, f"{var}·박스 상단 목표"
                tr[f"{var}·박스 상단 목표"] = t
                all_trades.append(t)
                continue
            for trail in ("ma10", "ma20"):
                key = f"{var}·{'10일선' if trail == 'ma10' else '20일선'} 청산"
                t = simulate(m, F, W, a.start, a.end, trail=trail)
                t["기법"], t["변형"] = name, key
                tr[key] = t
                all_trades.append(t)
        res[name] = {"변형": {k: {**metrics(t), "구간별": by_window(t)} for k, t in tr.items()},
                     "워크포워드": walk_forward(tr, a.start, a.end)}
        best = max(res[name]["변형"].items(), key=lambda kv: kv[1].get("기대값", -9) if kv[1].get("거래수", 0) >= 30 else -9)
        log(f"  {name}: 변형 {len(tr)} · 최고 {best[0]} 기대값 {best[1].get('기대값')} (거래 {best[1].get('거래수')}) · "
            f"표본밖 {res[name]['워크포워드']['표본밖'].get('기대값')} (거래 {res[name]['워크포워드']['표본밖'].get('거래수', 0)})")
    base = res.get("기준선(무작위)", {}).get("워크포워드", {}).get("표본밖", {})
    base_dn = res.get("하락장_기준선(무작위)", {}).get("워크포워드", {}).get("표본밖", {})
    for name in res:
        res[name]["판정"] = verdict(res[name]["워크포워드"]["표본밖"], base_dn if name.startswith("하락장_") else base)
    log(f"[수정주가 대조] {json.dumps({k: v for k, v in W['수정검사'].items() if k != '설명'}, ensure_ascii=False)}")
    tall = pd.concat([t for t in all_trades if len(t)], ignore_index=True)
    # 본전 손절 방식 비교: 모든 기법 신호를 합쳐 20일선 청산으로, +1R 뒤 손절 처리만 바꿔 본다
    pool = None
    for name, vars_ in SG.items():
        if name.startswith("기준선"):
            continue
        for m in vars_.values():
            pool = m if pool is None else (pool | m)
    be_cmp = {}
    if pool is not None:
        for mode, nm in (("be", "본전(진입가+비용)"), ("half", "진입가−0.5R"), ("none", "올리지 않음")):
            be_cmp[nm] = {**metrics(simulate(pool, F, W, a.start, a.end, be_mode=mode)), }
        log(f"[본전 손절 비교] " + " · ".join(f"{k}: 기대값 {v.get('기대값')} 승률 {v.get('승률')} (거래 {v.get('거래수')})" for k, v in be_cmp.items()))
    dist = distribution_study(F, W, a.start, a.end)
    log(f"[설거지 필터] {json.dumps(dist, ensure_ascii=False)}")
    mc = mc_calibration(tall, F, W)
    mc.pop("_cases").to_csv(out / "mc_cases.csv.gz", index=False, compression="gzip")   # 사례별 예측·실제 (LLM이 '비슷한 과거 사례' 근거로 인용)
    log(f"[확률 대조] {json.dumps(mc, ensure_ascii=False)}")
    import provenance as PV
    summary = {
        "_meta": PV.meta("lab", a.end, start=a.start),
        "기간": [a.start, a.end], "비용": COST, "수정주가대조": W["수정검사"], "본전손절비교": be_cmp, "설거지필터": dist, "목표먼저확률_대조": mc,
        "설명": {
            "기대값": "거래 한 번당 평균 수익률(비용 차감). 승률 × 평균이익 − 패률 × 평균손실과 같다",
            "기대값R": "처음 위험(진입가−손절가) 대비 평균 손익. +0.3R이면 1을 걸어 평균 0.3을 번다는 뜻",
            "표본밖": "앞 12개월 성적으로 변형을 고르고 다음 3개월에 적용한 거래만 모은 성적 (과최적화 걸러내기)",
            "판정": "표본밖 기대값이 양수이고 무작위 진입(같은 청산 규칙)보다 0.5%p 이상 높으며 월별 양수 비율 55% 이상이면 통과",
        },
        "기법": res,
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    pd.concat(all_trades, ignore_index=True).to_csv(out / "trades.csv.gz", index=False, compression="gzip")
    log("[검증실 완료] " + " · ".join(f"{k} {v['판정']}" for k, v in res.items()))


if __name__ == "__main__":
    main()
