"""결과물 출처 기록 (LLM·앱 서비스용).

LLM이 숫자를 인용할 때 "언제, 어떤 규칙 버전으로, 어떤 데이터 기준일로 계산했는지"를 함께 말할 수 있도록
모든 결과 폴더·파일에 같은 형식의 meta 를 붙인다. 앱 DB에서는 모든 계산 결과 테이블이 run_id 로 이 행을 가리킨다.
MySQL `calc_run(run_id, kind, as_of_date, computed_at, code_sha, rule_version, params_json)`
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

# 매매 규칙이 바뀌면 올린다 (같은 숫자라도 규칙이 다르면 비교하면 안 되므로)
RULE_VERSION = "2026.12.14-18F-limit+trail10/20"


def code_sha() -> str:
    sha = os.getenv("GITHUB_SHA")
    if sha:
        return sha[:12]
    try:
        return subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def meta(kind: str, as_of: str, **params) -> dict:
    return {
        "run_id": f"{kind}-{as_of}-{code_sha()}",
        "kind": kind,                         # screener | morning | lab | backtest
        "as_of_date": as_of,                  # 데이터 기준일 (장 마감일)
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_sha": code_sha(),
        "rule_version": RULE_VERSION,
        "params": params,
    }


def write(out_dir: Path, kind: str, as_of: str, **params) -> dict:
    m = meta(kind, as_of, **params)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "provenance.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return m
