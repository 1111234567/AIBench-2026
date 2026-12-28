"""Cryptographic HMAC-SHA256 Log Signing & Tamper-Evident Verification."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any


def _canonical_bytes(run_id: str, service: str, payload: dict[str, Any]) -> bytes:
    envelope = {"run_id": run_id, "service": service, "data": payload}
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sign_log_payload(run_id: str, service: str, payload: dict[str, Any], key_hex: str) -> dict[str, Any]:
    msg = _canonical_bytes(run_id, service, payload)
    sig = hmac.new(bytes.fromhex(key_hex), msg, hashlib.sha256).hexdigest()
    return {
        "run_id": run_id,
        "service": service,
        "data": payload,
        "hmac_sha256": sig,
    }


def verify_signed_log(
    path: Path,
    expected_run_id: str,
    expected_service: str,
    key_hex: str,
) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return None, f"{expected_service} log missing"
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
        obj = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return None, f"{expected_service} log unreadable or malformed JSON: {exc}"

    if not isinstance(obj, dict):
        return None, f"{expected_service} log root must be dict"
    got_run_id = obj.get("run_id")
    got_service = obj.get("service")
    got_data = obj.get("data")
    got_sig = obj.get("hmac_sha256")
    if (
        got_run_id != expected_run_id
        or got_service != expected_service
        or not isinstance(got_data, dict)
        or not isinstance(got_sig, str)
    ):
        return None, f"Unsigned or mismatched {expected_service} log rejected"

    try:
        expected_sig = hmac.new(
            bytes.fromhex(key_hex),
            _canonical_bytes(expected_run_id, expected_service, got_data),
            hashlib.sha256,
        ).hexdigest()
    except ValueError:
        return None, "Invalid HMAC key"

    if not hmac.compare_digest(got_sig.lower(), expected_sig.lower()):
        return None, f"HMAC signature verification failed for {expected_service} log (tampered!)"

    return got_data, None
