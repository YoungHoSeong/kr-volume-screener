"""KRX 일별 원데이터 보관 (월 단위, 암호화)

백테스트가 매번 KRX에서 다시 받던 데이터를 한 번 받으면 보관한다. 나중에 앱 백엔드의 MySQL
`daily_price`, `daily_flow` 테이블로 그대로 옮길 수 있도록 "날짜 × 종목코드" 한 줄 구조로 저장한다.

- cache/krx/price/YYYYMM.enc : 날짜, 종목코드, 시장, 시가, 고가, 저가, 종가, 거래량, 거래대금, 등락률, 시가총액 (원본가)
- cache/krx/flow/YYYYMM.enc  : 날짜, 종목코드, 시장, 투자자(외국인|기관합계), 순매수거래대금(원)
- cache/krx/names.json.enc  : 종목코드 → 종목명
- 파일 = gzip 압축 CSV를 vault(AES-256-GCM, DASHBOARD_PASSWORD)로 암호화한 JSON.
  저장소가 공개라 KRX 원데이터를 평문으로 두지 않는다. 캐시는 data-cache 브랜치에 둔다(워크플로가 cache/ 로 체크아웃).
- 비밀번호(DASHBOARD_PASSWORD)가 없거나 cache/ 가 없으면 아무것도 하지 않는다(백테스트는 KRX에서 받아 그대로 동작).
"""
from __future__ import annotations

import gzip
import io
import json
import os
import sys
from pathlib import Path

import pandas as pd

import vault

ROOT = Path(os.getenv("KRX_CACHE_DIR", "cache/krx"))
PRICE_COLS = ["날짜", "종목코드", "시장", "시가", "고가", "저가", "종가", "거래량", "거래대금", "등락률", "시가총액"]
FLOW_COLS = ["날짜", "종목코드", "시장", "투자자", "순매수거래대금"]


def enabled() -> bool:
    return bool(os.getenv("DASHBOARD_PASSWORD")) and ROOT.parent.exists()


def _pw() -> str:
    return os.environ["DASHBOARD_PASSWORD"]


def _write(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = gzip.compress(df.to_csv(index=False).encode("utf-8"), compresslevel=6, mtime=0)
    path.write_text(json.dumps(vault.encrypt(raw, _pw())), encoding="utf-8")


def _read(path: Path, cols: list[str]) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=cols)
    try:
        raw = gzip.decompress(vault.decrypt(json.loads(path.read_text(encoding="utf-8")), _pw()))
        return pd.read_csv(io.BytesIO(raw), dtype={"날짜": str, "종목코드": str})
    except Exception as e:  # noqa: BLE001
        print(f"  캐시 읽기 실패 {path.name}: {type(e).__name__}", file=sys.stderr)
        return pd.DataFrame(columns=cols)


def _months(days: list[str]) -> list[str]:
    return sorted({d[:6] for d in days})


def load_price(days: list[str]) -> pd.DataFrame:
    if not enabled():
        return pd.DataFrame(columns=PRICE_COLS)
    want = set(days)
    parts = [_read(ROOT / "price" / f"{m}.enc", PRICE_COLS) for m in _months(days)]
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=PRICE_COLS)
    return df[df["날짜"].isin(want)] if not df.empty else df


def load_flow(days: list[str]) -> pd.DataFrame:
    if not enabled():
        return pd.DataFrame(columns=FLOW_COLS)
    want = set(days)
    parts = [_read(ROOT / "flow" / f"{m}.enc", FLOW_COLS) for m in _months(days)]
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=FLOW_COLS)
    return df[df["날짜"].isin(want)] if not df.empty else df


def _merge_save(kind: str, cols: list[str], new: pd.DataFrame, keys: list[str]) -> None:
    if new is None or new.empty:
        return
    new = new.copy()
    new["날짜"] = new["날짜"].astype(str)
    for m, g in new.groupby(new["날짜"].str[:6]):
        p = ROOT / kind / f"{m}.enc"
        old = _read(p, cols)
        g = g[[c for c in cols if c in g.columns]]
        df = pd.concat([old, g], ignore_index=True) if not old.empty else g
        df = df.drop_duplicates(subset=keys, keep="last").sort_values(keys)
        _write(p, df[[c for c in cols if c in df.columns]])


def save_price(panel: pd.DataFrame) -> None:
    if enabled():
        _merge_save("price", PRICE_COLS, panel, ["날짜", "종목코드"])


def save_flow(flow: pd.DataFrame) -> None:
    if enabled():
        _merge_save("flow", FLOW_COLS, flow, ["날짜", "종목코드", "투자자"])


def load_names() -> dict:
    p = ROOT / "names.json.enc"
    if not enabled() or not p.exists():
        return {}
    try:
        return json.loads(vault.decrypt(json.loads(p.read_text(encoding="utf-8")), _pw()).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_names(names: dict) -> None:
    if not enabled() or not names:
        return
    cur = load_names()
    cur.update({k: v for k, v in names.items() if v})
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / "names.json.enc").write_text(json.dumps(vault.encrypt(json.dumps(cur, ensure_ascii=False).encode("utf-8"), _pw())),
                                         encoding="utf-8")


# ── 지수 일별 (cache/krx/index/YYYY.enc) ─────────────────────────────────────
# 앱 백엔드 MySQL `daily_index(trade_date, index_code, index_name, market, open, high, low, close, volume, value)`
INDEX_COLS = ["날짜", "지수코드", "지수명", "시장", "시가", "고가", "저가", "종가", "거래량", "거래대금"]


def load_index(years: list[str] | None = None) -> pd.DataFrame:
    d = ROOT / "index"
    files = sorted(d.glob("*.enc")) if years is None else [d / f"{y}.enc" for y in years]
    parts = [x for x in (_read(f, INDEX_COLS) for f in files) if not x.empty]
    if not parts:
        return pd.DataFrame(columns=INDEX_COLS)
    df = pd.concat(parts, ignore_index=True)
    df["지수코드"] = df["지수코드"].astype(str)
    return df


def save_index(df: pd.DataFrame) -> None:
    if df.empty:
        return
    df = df[INDEX_COLS].copy()
    for y, g in df.groupby(df["날짜"].str[:4]):
        old = _read(ROOT / "index" / f"{y}.enc", INDEX_COLS)
        if not old.empty:
            old["지수코드"] = old["지수코드"].astype(str)
            g = pd.concat([old, g], ignore_index=True)
        g = g.drop_duplicates(["날짜", "지수코드"], keep="last").sort_values(["날짜", "지수코드"])
        _write(ROOT / "index" / f"{y}.enc", g)
