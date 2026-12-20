#!/usr/bin/env python3
"""Encrypt data/metrics.json with PBKDF2-SHA256 + AES-256-GCM into docs/data.enc.json.

Passcode is stored ONLY in macOS Keychain (service `lilhuh-radar-pass`, account `matthew`)
and ~/.config/lilhuh-radar/passcode.txt (chmod 600). Never printed to stdout or committed.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = Path(__file__).resolve().parent
METRICS_PATH = ROOT / "data" / "metrics.json"
ENC_PATH = ROOT / "docs" / "data.enc.json"
KEYCHAIN_SERVICE = "lilhuh-radar-pass"
KEYCHAIN_ACCOUNT = "matthew"
PASSCODE_FILE = Path.home() / ".config" / "lilhuh-radar" / "passcode.txt"
ITERATIONS = 200_000


def derive_key(passcode: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passcode.encode("utf-8"))


def save_passcode(passcode: str) -> None:
    PASSCODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(PASSCODE_FILE.parent, 0o700)
    PASSCODE_FILE.write_text(passcode, encoding="utf-8")
    os.chmod(PASSCODE_FILE, 0o600)
    subprocess.run(
        [
            "security",
            "add-generic-password",
            "-U",
            "-a",
            KEYCHAIN_ACCOUNT,
            "-s",
            KEYCHAIN_SERVICE,
            "-w",
            passcode,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def get_or_create_passcode() -> str:
    # 1. Try Keychain first
    proc = subprocess.run(
        ["security", "find-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", KEYCHAIN_SERVICE, "-w"],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    # 2. Fallback to chmod 600 file
    if PASSCODE_FILE.exists():
        val = PASSCODE_FILE.read_text(encoding="utf-8").strip()
        if val:
            return val
    # 3. Generate a clean memorable 16-char passcode (never printed!)
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    passcode = "lh-" + "-".join(parts)
    save_passcode(passcode)
    print(f"[ok] generated new passcode stored in Keychain service '{KEYCHAIN_SERVICE}' (value hidden)")
    return passcode


def encrypt_payload(raw_bytes: bytes, passcode: str) -> dict:
    salt = secrets.token_bytes(16)
    iv = secrets.token_bytes(12)
    key = derive_key(passcode, salt, ITERATIONS)
    ct = AESGCM(key).encrypt(iv, raw_bytes, None)
    # Self-verify decryption before returning
    dec = AESGCM(derive_key(passcode, salt, ITERATIONS)).decrypt(iv, ct, None)
    if dec != raw_bytes:
        raise RuntimeError("Encryption self-check failed")
    return {
        "v": 1,
        "alg": "PBKDF2-SHA256-AES256GCM",
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
        "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Encrypt Lil Huh Radar metrics and optionally push docs/")
    parser.add_argument("--set-passcode", action="store_true", help="Read a new passcode from stdin")
    parser.add_argument("--publish", action="store_true", help="Commit and push docs/ changes")
    args = parser.parse_args()

    if args.set_passcode:
        pw = sys.stdin.read().strip()
        if len(pw) < 6:
            print("[err] passcode must be at least 6 chars", file=sys.stderr)
            return 2
        save_passcode(pw)
        print(f"[ok] updated passcode in Keychain service '{KEYCHAIN_SERVICE}'")

    if not METRICS_PATH.exists():
        print(f"[err] missing {METRICS_PATH}; run collect.py first", file=sys.stderr)
        return 1

    passcode = get_or_create_passcode()
    raw = METRICS_PATH.read_bytes()
    enc = encrypt_payload(raw, passcode)
    ENC_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENC_PATH.write_text(json.dumps(enc, indent=2), encoding="utf-8")
    print(f"[ok] encrypted & self-verified -> {ENC_PATH} ({ENC_PATH.stat().st_size} bytes)")

    if args.publish:
        subprocess.run(["git", "add", "docs/"], cwd=ROOT, check=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
        if diff.returncode != 0:
            msg = f"Update encrypted radar snapshot ({enc['updated_at']})"
            subprocess.run(["git", "commit", "-m", msg], cwd=ROOT, check=True)
            subprocess.run(["git", "push"], cwd=ROOT, check=True)
            print("[ok] published encrypted snapshot to GitHub Pages")
        else:
            print("[ok] no docs/ changes to publish")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
