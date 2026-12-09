"""
비밀번호 기반 암호화 (AES-256-GCM + PBKDF2-SHA256). 키는 환경변수 DASHBOARD_PASSWORD.

    python vault.py pack results results.enc          # results/ 폴더 → 암호화 아카이브
    python vault.py unpack results.enc results        # 복원 (results.enc 가 없으면 아무것도 안 함)
    python vault.py site site/data.json site/data.enc.json   # 대시보드 데이터 암호화 (원본 삭제)

브라우저(site/index.html)는 같은 형식을 WebCrypto 로 복호화한다.
형식: {"v":1,"kdf":"PBKDF2-SHA256","iter":N,"salt":b64,"iv":b64,"ct":b64}  (ct 끝 16바이트 = GCM 태그)
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITER = 600_000
AAD = b"kr-volume-screener:v1"


def _key(password: str, salt: bytes, iterations: int = ITER) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations).derive(
        password.encode("utf-8"))


def encrypt(data: bytes, password: str) -> dict:
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_key(password, salt)).encrypt(iv, data, AAD)
    b = lambda x: base64.b64encode(x).decode()  # noqa: E731
    return {"v": 1, "kdf": "PBKDF2-SHA256", "iter": ITER, "salt": b(salt), "iv": b(iv), "ct": b(ct)}


def decrypt(blob: dict, password: str) -> bytes:
    d = lambda k: base64.b64decode(blob[k])  # noqa: E731
    return AESGCM(_key(password, d("salt"), int(blob["iter"]))).decrypt(d("iv"), d("ct"), AAD)


def password() -> str:
    pw = os.getenv("DASHBOARD_PASSWORD", "")
    if len(pw) < 8:
        raise SystemExit("DASHBOARD_PASSWORD 시크릿이 없거나 8자 미만입니다. 평문 배포를 막기 위해 중단합니다.")
    return pw


def pack(src: Path, dst: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(src, arcname=src.name)
    dst.write_text(json.dumps(encrypt(buf.getvalue(), password())), encoding="utf-8")
    print(f"pack {src} → {dst} ({dst.stat().st_size:,} bytes)", file=sys.stderr)


def unpack(src: Path, dst: Path) -> None:
    if not src.exists():
        print(f"{src} 없음 — 복원 생략", file=sys.stderr)
        return
    raw = decrypt(json.loads(src.read_text(encoding="utf-8")), password())
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        members = []
        for m in tar.getmembers():                       # 경로 이탈 방지
            p = Path(m.name)
            if p.is_absolute() or ".." in p.parts or not (m.isfile() or m.isdir()):
                raise SystemExit(f"허용되지 않는 아카이브 항목: {m.name}")
            members.append(m)
        tar.extractall(dst.parent, members=members)
    print(f"unpack {src} → {dst}", file=sys.stderr)


def site(src: Path, dst: Path) -> None:
    dst.write_text(json.dumps(encrypt(src.read_bytes(), password())), encoding="utf-8")
    src.unlink()
    print(f"site {src} → {dst} (평문 삭제)", file=sys.stderr)


if __name__ == "__main__":
    cmd, a, b = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    {"pack": pack, "unpack": unpack, "site": site}[cmd](a, b)
