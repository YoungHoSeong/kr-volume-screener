"""
국내 고수 조건검색식의 조건을 일봉 기준 '확인 조건'으로 옮긴 것.
새 전략이 아니라 기존 전략 신호에 붙여서, 백테스트로 성과를 올리는 조건만 채택한다.

출처: 키움증권 투자대회 우승자 분석 검색식, 시윤주식, 하승훈, 돈깡 (공개된 조건검색식 정리 자료)
- 장중(분봉·동시간대) 조건과 주봉 장기 조건은 일봉 종가 시스템에서 재현할 수 없어 뺐다.
- 300억/500억/800억 같은 거래대금 절대 기준은 대형주 편향이라 '평소 대비 배수'로 바꿨다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# 조건 이름 → (출처, 설명)
RULES: dict[str, tuple[str, str]] = {
    "키움_선취매_폭발": ("키움 스윙 선취매", "10일 안에 전일 대비 거래량 10배↑ 폭발"),
    "키움_선취매_급감": ("키움 스윙 선취매", "현재 거래량 ≤ 최근 5일 최고 거래량의 10%"),
    "키움_선취매_5일선": ("키움 스윙 선취매", "종가 > 5일선"),
    "키움_눌림_장대양봉": ("키움 스윙 눌림목", "10일 안에 +10%↑ 상승일 + 그날 거래대금 평소 5배↑"),
    "키움_눌림_20일선": ("키움 스윙 눌림목", "종가가 20일선 ±3% 이내"),
    "시윤_눌림_정배열": ("시윤 눌림목", "5 > 20 > 60일선 정배열"),
    "시윤_눌림_이격": ("시윤 눌림목", "종가/20일선 100~105%"),
    "시윤_눌림_장기선위": ("시윤 눌림목", "종가 > 5일선, 종가 > 200일선"),
    "시윤_눌림_변동폭": ("시윤 눌림목", "5일 전까지 20일간 고저 변동폭 15%↑"),
    "시윤_수렴": ("시윤 이평선 수렴", "20·60·120일선 중 두 선의 간격 5% 이내"),
    "하승훈_대시세초입": ("하승훈 대시세 초입", "240일선 위 + 거래량 전일 5배↑ + +5%↑ + 60일 신고가"),
    "하승훈_일목눌림": ("하승훈 일목 기준선 눌림", "구름대 위, 기준선 1% 이내, 120·240일선 상승, 20일 안 120일 신고가"),
    "돈깡_신고가": ("돈깡", "20일 안에 52주 신고가"),
}


def _ma(x: np.ndarray, n: int) -> float | None:
    return float(x[-n:].mean()) if len(x) >= n else None


def expert_flags(h: pd.DataFrame) -> dict[str, bool]:
    """마지막 봉 기준으로 각 조건 충족 여부 (데이터 부족이면 False)"""
    o, hi, lo, c, v = (h[k].values.astype(float) for k in ("시가", "고가", "저가", "종가", "거래량"))
    n = len(c)
    f = {k: False for k in RULES}
    if n < 30:
        return f
    val = c * v
    prev_v = np.concatenate([[np.nan], v[:-1]])
    prev_c = np.concatenate([[np.nan], c[:-1]])
    chg = c / prev_c - 1
    ma5, ma20, ma60, ma120, ma200, ma240 = (_ma(c, k) for k in (5, 20, 60, 120, 200, 240))
    close = c[-1]

    # 키움 스윙 선취매
    f["키움_선취매_폭발"] = bool(np.nanmax((v / prev_v)[-10:]) >= 10)
    f["키움_선취매_급감"] = bool(v[-1] <= 0.10 * v[-5:].max())
    f["키움_선취매_5일선"] = bool(ma5 and close > ma5)

    # 키움 스윙 눌림목 (거래대금 800억 → 평소 60일 평균의 5배)
    base_val = np.nanmean(val[-70:-10]) if n >= 70 else np.nanmean(val[:-10])
    big = [(chg[i] >= 0.10 and val[i] >= 5 * base_val) for i in range(n - 10, n)]
    f["키움_눌림_장대양봉"] = bool(any(big))
    f["키움_눌림_20일선"] = bool(ma20 and abs(close / ma20 - 1) <= 0.03)

    # 시윤 눌림목
    f["시윤_눌림_정배열"] = bool(ma5 and ma20 and ma60 and ma5 > ma20 > ma60)
    f["시윤_눌림_이격"] = bool(ma20 and 1.00 <= close / ma20 <= 1.05)
    f["시윤_눌림_장기선위"] = bool(ma5 and ma200 and close > ma5 and close > ma200)
    if n >= 25:
        w_hi, w_lo = hi[-25:-5].max(), lo[-25:-5].min()
        f["시윤_눌림_변동폭"] = bool(w_lo > 0 and (w_hi - w_lo) / w_lo >= 0.15)

    # 시윤 이평선 수렴 (일봉 부분만)
    if ma20 and ma60 and ma120:
        pairs = [(ma20, ma60), (ma20, ma120), (ma60, ma120)]
        f["시윤_수렴"] = any(abs(a / b - 1) <= 0.05 for a, b in pairs)

    # 하승훈 대시세 초입 (일봉 종가 버전)
    if ma240 and n >= 61:
        f["하승훈_대시세초입"] = bool(close > ma240 and v[-1] >= 5 * prev_v[-1] and chg[-1] >= 0.05
                                  and hi[-1] >= hi[-60:-1].max())

    # 하승훈 일목 기준선 눌림
    if n >= 260:
        def mid(k, end):
            return (hi[end - k:end].max() + lo[end - k:end].min()) / 2
        tenkan = lambda e: mid(9, e)
        kijun_now = mid(26, n)
        e26 = n - 26                                     # 현재 구름 = 26봉 전에 계산된 선행스팬
        span1 = (tenkan(e26) + mid(26, e26)) / 2
        span2 = mid(52, e26)
        near = any(abs(x / kijun_now - 1) <= 0.01 for x in (c[-1], lo[-1], o[-1]))
        ma120_prev, ma240_prev = float(c[-125:-5].mean()), float(c[-245:-5].mean())
        f["하승훈_일목눌림"] = bool(
            c[-3] > tenkan(n - 2) and near and close > max(span1, span2) and o[-1] < c[-2]
            and ma120 > ma120_prev and ma240 > ma240_prev
            and any(hi[i] >= hi[i - 119:i].max() for i in range(n - 20, n)))

    # 돈깡 52주 신고가
    if n >= 270:
        f["돈깡_신고가"] = bool(any(hi[i] >= hi[i - 249:i].max() for i in range(n - 20, n)))
    return f


def matched(flags: dict[str, bool]) -> list[str]:
    return [k for k, ok in flags.items() if ok]
