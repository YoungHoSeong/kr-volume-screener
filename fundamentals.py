"""실적·재무 (DART 주요계정 + KRX PER/PBR)

- DART OpenAPI `fnlttMultiAcnt.json`(다중회사 주요계정, 한 번에 최대 100개사)으로 최근 보고서의
  매출액·영업이익·당기순이익(올해 누적 vs 전년 같은 기간 누적, 누적 필드가 없으면 이번 기간 vs 전기)과 부채총계·자본총계·자본금을 가져온다.
- 어느 보고서를 쓸지는 '법정 제출 기한이 지난 가장 최근 보고서'로 정한다(백테스트에서 미래 정보를 쓰지 않게).
    1분기(11013) 5/15, 반기(11012) 8/14, 3분기(11014) 11/14, 사업보고서(11011) 다음 해 3/31
  기한 전에 먼저 낸 회사도 있지만, 기한 기준이 보수적이고 날짜만으로 재현된다.
- 등급(참고용, 매수 규칙은 백테스트로 검증된 뒤에만 바꾼다)
    주의: 자본잠식(자본총계 ≤ 자본금 또는 ≤ 0) · 부채비율 300% 초과 · 영업적자 지속(올해·작년 같은 기간 모두 적자)이면서 매출 감소
    양호: 영업흑자 + (영업이익 전년비 +10% 이상 또는 흑자전환) + 매출 감소 아님 + 부채비율 200% 이하
    보통: 그 밖
- 결과는 results/fundamentals/cache.json 에 보고서 단위로 저장해 다시 묻지 않는다(지난 보고서는 바뀌지 않음).
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime
from pathlib import Path

CACHE = Path("results/fundamentals/cache.json")
REPORTS = [("11014", 11, 14, "3분기"), ("11012", 8, 14, "반기"), ("11013", 5, 15, "1분기")]
ANNUAL = ("11011", 3, 31, "사업보고서")
ACCOUNTS = {"매출액": "매출", "수익(매출액)": "매출", "영업수익": "매출", "영업이익": "영업이익",
            "영업이익(손실)": "영업이익", "당기순이익": "순이익", "당기순이익(손실)": "순이익",
            "부채총계": "부채", "자본총계": "자본", "자본금": "자본금"}


def report_for(d: str | date) -> list[tuple[str, str, str]]:
    """날짜 d 기준으로 제출 기한이 지난 보고서를 최신 순으로 (사업연도, 보고서코드, 이름) 4개."""
    if isinstance(d, str):
        d = datetime.strptime(d, "%Y%m%d").date()
    out = []
    for y in (d.year, d.year - 1, d.year - 2):
        for code, m, dd, nm in REPORTS:
            if d > date(y, m, dd):
                out.append((str(y), code, f"{y} {nm}"))
        if d > date(y + 1, ANNUAL[1], ANNUAL[2]):
            out.append((str(y), ANNUAL[0], f"{y} {ANNUAL[3]}"))
    order = {"11011": 4, "11014": 3, "11012": 2, "11013": 1}
    out.sort(key=lambda x: (int(x[0]), order[x[1]]), reverse=True)
    return out[:4]


def _num(v) -> float | None:
    try:
        s = str(v).replace(",", "").strip()
        return float(s) if s not in ("", "-", "None") else None
    except ValueError:
        return None


def parse(items: list[dict]) -> dict:
    """한 회사 한 보고서의 주요계정 → {매출, 매출_전년, 영업이익, 영업이익_전년, ...}. 연결(CFS) 우선."""
    by_fs: dict[str, dict] = {}
    for it in items:
        key = ACCOUNTS.get((it.get("account_nm") or "").replace(" ", ""))
        if not key:
            continue
        fs = it.get("fs_div") or "OFS"
        g = by_fs.setdefault(fs, {})
        if key in g:
            continue
        cur, prev = _num(it.get("thstrm_amount")), _num(it.get("frmtrm_amount"))
        if key in ("매출", "영업이익", "순이익"):
            # 분기·반기 보고서는 누적(올해 1월~) 대 전년 같은 기간 누적으로 비교: 필드가 있으면 그쪽을 쓴다
            ca, pa = _num(it.get("thstrm_add_amount")), _num(it.get("frmtrm_add_amount"))
            if ca is not None and pa is not None:
                cur, prev = ca, pa
            g[key + "_전년"] = prev
        g[key] = cur
    return by_fs.get("CFS") or by_fs.get("OFS") or {}


def grade(f: dict) -> tuple[str, list[str]]:
    """재무 등급과 근거."""
    why, bad = [], []
    rev, rev0 = f.get("매출"), f.get("매출_전년")
    op, op0 = f.get("영업이익"), f.get("영업이익_전년")
    debt, eq, cap = f.get("부채"), f.get("자본"), f.get("자본금")
    rev_yoy = (rev / rev0 - 1) if rev and rev0 and rev0 > 0 else None
    op_yoy = (op / op0 - 1) if op is not None and op0 and op0 > 0 else None
    dr = (debt / eq) if debt is not None and eq and eq > 0 else None
    f["매출_전년비"], f["영업이익_전년비"], f["부채비율"] = rev_yoy, op_yoy, dr
    if rev_yoy is not None:
        why.append(f"매출 {rev_yoy * 100:+.0f}%")
    if op is not None:
        if op0 is not None and op0 <= 0 < op:
            why.append("영업 흑자전환")
        elif op0 is not None and op <= 0 < op0:
            why.append("영업 적자전환")
        elif op <= 0:
            why.append("영업적자")
        elif op_yoy is not None:
            why.append(f"영업이익 {op_yoy * 100:+.0f}%")
    if dr is not None:
        why.append(f"부채비율 {dr * 100:.0f}%")
    if eq is not None and (eq <= 0 or (cap and eq < cap)):
        bad.append("자본잠식")
    if dr is not None and dr > 3:
        bad.append("부채비율 300% 초과")
    if op is not None and op0 is not None and op <= 0 and op0 <= 0 and (rev_yoy is None or rev_yoy < 0):
        bad.append("적자 지속·매출 감소")
    if bad:
        return "주의", bad + why
    turn = op is not None and op0 is not None and op0 <= 0 < op
    if (op is not None and op > 0 and (turn or (op_yoy is not None and op_yoy >= 0.10))
            and (rev_yoy is None or rev_yoy >= 0) and (dr is None or dr <= 2)):
        return "양호", why
    return "보통", why


class Fundamentals:
    BASE = "https://opendart.fss.or.kr/api"

    def __init__(self, dart):
        """dart: screener.Dart (corp_code 매핑과 API 키 재사용)"""
        self.dart = dart
        self.req = dart.req
        try:
            self.cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
        except Exception:  # noqa: BLE001
            self.cache = {}
        self.calls = 0

    def save(self):
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(self.cache, ensure_ascii=False), encoding="utf-8")

    def _fetch(self, corps: list[str], year: str, code: str, keep_none: bool = True):
        """다중회사 주요계정. 없는 회사는 None 으로 캐시해 다시 묻지 않는다(현재 연도 보고서는 제외)."""
        for i in range(0, len(corps), 100):
            chunk = corps[i:i + 100]
            try:
                r = self.req.get(f"{self.BASE}/fnlttMultiAcnt.json", params={
                    "crtfc_key": self.dart.key, "corp_code": ",".join(chunk),
                    "bsns_year": year, "reprt_code": code}, timeout=30)
                data = r.json()
                self.calls += 1
            except Exception as e:  # noqa: BLE001
                print(f"  재무 조회 실패: {type(e).__name__}", file=sys.stderr)
                continue
            got: dict[str, list] = {}
            if data.get("status") == "000":
                for it in data.get("list", []):
                    got.setdefault(it.get("corp_code"), []).append(it)
            elif data.get("status") not in ("013",):        # 013 = 조회된 데이터 없음
                print(f"  재무 조회 상태 {data.get('status')}", file=sys.stderr)
                continue
            for c in chunk:
                if c in got:
                    self.cache[f"{c}|{year}|{code}"] = parse(got[c])
                elif keep_none:                                   # 가장 최근 보고서는 늦게 내는 회사가 있어 '없음'을 저장하지 않음
                    self.cache[f"{c}|{year}|{code}"] = None
            time.sleep(0.2)

    def get(self, tickers: list[str], d: str) -> dict[str, dict]:
        """날짜 d 기준 종목별 최신 실적. {ticker: {보고서, 매출, ..., 등급, 근거}}"""
        cc = {t: self.dart.corp_code(t) for t in tickers}
        cc = {t: c for t, c in cc.items() if c}
        out: dict[str, dict] = {}
        for k, (year, code, nm) in enumerate(report_for(d)):
            todo = [t for t in cc if t not in out]
            if not todo:
                break
            need = [cc[t] for t in todo if f"{cc[t]}|{year}|{code}" not in self.cache
                    or (k == 0 and self.cache.get(f"{cc[t]}|{year}|{code}") is None)]
            if need:
                self._fetch(sorted(set(need)), year, code, keep_none=k > 0)
            for t in todo:
                f = self.cache.get(f"{cc[t]}|{year}|{code}")
                if f and (f.get("매출") is not None or f.get("영업이익") is not None):
                    f2 = dict(f)
                    g, why = grade(f2)
                    out[t] = {**f2, "보고서": nm, "등급": g, "근거": ", ".join(why)}
        return out


def krx_valuation(md, d: str) -> dict[str, dict]:
    """KRX PER·PBR·배당수익률 (pykrx get_market_fundamental_by_ticker)."""
    out = {}
    for mkt in ("KOSPI", "KOSDAQ"):
        try:
            md._wait()
            df = md.stock.get_market_fundamental_by_ticker(d, market=mkt)
        except Exception as e:  # noqa: BLE001
            print(f"  PER/PBR 조회 실패 {mkt}: {type(e).__name__}", file=sys.stderr)
            continue
        for t, r in df.iterrows():
            out[t] = {k: (float(r[k]) if k in r and r[k] == r[k] else None) for k in ("PER", "PBR", "DIV")}
    return out
