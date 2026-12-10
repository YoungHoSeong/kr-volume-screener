"""
주도주와 테마

주도주
- RS 점수(오닐/IBD 방식): 0.4×3개월 + 0.2×6개월 + 0.2×9개월 + 0.2×12개월 수익률을 전 종목 중 백분위(1~99)로.
- 미너비니 트렌드 템플릿: 종가 > 50일선 > 150일선 > 200일선, 200일선 1개월 이상 상승,
  52주 저점 대비 +30% 이상, 52주 고점 대비 -25% 이내.
- 트렌드 템플릿 충족 + RS 80 이상 → 주도주.

테마
- 네이버 금융 테마 분류(테마명·소속 종목)를 가져와, 소속 종목의 1·5·20일 평균 등락률, 거래대금 증가,
  주도주 비율로 테마 강도를 매긴다. 테마 안 대장주 = RS·거래대금 상위.
- 네이버 페이지 구조가 바뀌면 테마는 비어 있게 된다(다른 기능에는 영향 없음).
"""
from __future__ import annotations

import re
import sys
import time

import numpy as np
import pandas as pd

UA = {"User-Agent": "Mozilla/5.0 (kr-volume-screener; personal research)"}


def rs_raw(c: pd.Series) -> float | None:
    """IBD 방식 가중 수익률 (거래일 기준 63/126/189/252일)"""
    c = c.dropna()
    if len(c) < 253:
        return None
    r = lambda n: float(c.iloc[-1] / c.iloc[-1 - n] - 1)  # noqa: E731
    return 0.4 * r(63) + 0.2 * r(126) + 0.2 * r(189) + 0.2 * r(252)


def trend_template(h: pd.DataFrame) -> dict:
    c = h["종가"].astype(float)
    if len(c) < 260:
        return {"트렌드템플릿": False, "TT_충족": 0}
    ma50, ma150, ma200 = (c.rolling(n).mean() for n in (50, 150, 200))
    close = c.iloc[-1]
    hi52, lo52 = float(h["고가"].tail(250).max()), float(h["저가"].tail(250).min())
    checks = {
        "종가>150·200일선": close > ma150.iloc[-1] and close > ma200.iloc[-1],
        "150일선>200일선": ma150.iloc[-1] > ma200.iloc[-1],
        "200일선 1개월 상승": ma200.iloc[-1] > ma200.iloc[-22],
        "50일선>150·200일선": ma50.iloc[-1] > ma150.iloc[-1] and ma50.iloc[-1] > ma200.iloc[-1],
        "종가>50일선": close > ma50.iloc[-1],
        "52주 저점+30%↑": close >= lo52 * 1.30,
        "52주 고점-25% 이내": close >= hi52 * 0.75,
    }
    n_ok = sum(bool(v) for v in checks.values())
    return {"트렌드템플릿": n_ok == len(checks), "TT_충족": n_ok, "TT_미충족": [k for k, v in checks.items() if not v],
            "52주고점대비": round(close / hi52 - 1, 4)}


def rank_rs(raw: dict[str, float]) -> dict[str, int]:
    s = pd.Series({k: v for k, v in raw.items() if v is not None})
    if s.empty:
        return {}
    pr = s.rank(pct=True)
    return {k: int(max(1, min(99, round(v * 99)))) for k, v in pr.items()}


# ---------------------------------------------------------------- 테마 (네이버 금융)
def fetch_themes(max_pages: int = 8, sleep: float = 0.3) -> dict[str, list[str]]:
    """{테마명: [종목코드,...]}  실패하면 빈 dict"""
    import requests
    out: dict[str, list[str]] = {}
    try:
        links = []
        for page in range(1, max_pages + 1):
            r = requests.get(f"https://finance.naver.com/sise/theme.naver?&page={page}", headers=UA, timeout=15)
            r.encoding = "euc-kr"
            found = re.findall(r'href="/sise/sise_group_detail\.naver\?type=theme&no=(\d+)"[^>]*>([^<]+)</a>', r.text)
            if not found:
                break
            links += found
            time.sleep(sleep)
        seen = set()
        for no, name in links:
            if no in seen:
                continue
            seen.add(no)
            r = requests.get(f"https://finance.naver.com/sise/sise_group_detail.naver?type=theme&no={no}", headers=UA, timeout=15)
            r.encoding = "euc-kr"
            codes = list(dict.fromkeys(re.findall(r'/item/main\.naver\?code=(\d{6})', r.text)))
            if codes:
                out[name.strip()] = codes
            time.sleep(sleep)
    except Exception as e:  # noqa: BLE001
        print(f"  테마 수집 실패: {e!r}", file=sys.stderr)
    return out


def theme_strength(themes: dict[str, list[str]], rows: dict[str, dict], top: int = 30) -> tuple[list[dict], dict[str, list[str]]]:
    """테마별 강도와 종목별 소속 테마"""
    by_stock: dict[str, list[str]] = {}
    res = []
    for name, codes in themes.items():
        mem = [rows[c] for c in codes if c in rows]
        for c in codes:
            by_stock.setdefault(c, []).append(name)
        if len(mem) < 3:
            continue
        g = lambda k: [m.get(k) for m in mem if m.get(k) is not None]  # noqa: E731
        d1 = np.mean(g("등락률")) / 100 if g("등락률") else None
        d5, d20 = (np.mean(g(k)) if g(k) else None for k in ("수익률_5일", "수익률_20일"))
        act = np.mean(g("거래대금_5대60")) if g("거래대금_5대60") else None
        lead = sum(1 for m in mem if m.get("주도주"))
        ranked = sorted(mem, key=lambda m: (-(m.get("RS") or 0), -(m.get("거래대금") or 0)))
        res.append({"테마": name, "종목수": len(mem), "등락_1일": round(float(d1), 4) if d1 is not None else None,
                    "수익률_5일": round(float(d5), 4) if d5 is not None else None,
                    "수익률_20일": round(float(d20), 4) if d20 is not None else None,
                    "거래대금_5대60": round(float(act), 2) if act is not None else None, "주도주수": lead,
                    "대장주": " · ".join(f"{m['종목명']}({m['종목코드']}) RS{m.get('RS') or '-'}" for m in ranked[:3]),
                    "점수": round(float((d5 or 0) * 100 + (d20 or 0) * 50 + ((act or 1) - 1) * 5 + lead * 2), 2)})
    res.sort(key=lambda x: -x["점수"])
    return res[:top], by_stock
