"""Security utilities: HMAC signing, IP/serial allowlists, rate limiting, log redaction."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import secrets
import threading
import time
from collections import deque
from typing import Iterable


_REDACT_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;\"']+"),
    re.compile(r"(?i)((?:password|passwd|pwd|secret|token|signature|x-tp-signature|x-tp-gateway-token|api[_-]?key)\s*[:=]\s*[\"']?)[^\s,;\"'&]+"),
    re.compile(r"(?i)([?&](?:token|secret|password|key|sig)=)[^&\s]+"),
    re.compile(r"(?i)(data:image/[a-z0-9.+-]+;base64,)[A-Za-z0-9+/=]{16,}"),
    # Never leak biometric templates or base64 face photos into logs or errors
    re.compile(r"(?i)((?:content|tmp|facetmp|photo|photo_b64|image_b64|template_b64|biodata)\s*[:=]\s*[\"']?)[A-Za-z0-9+/=_\-]{24,}"),
    re.compile(r"(/iclock/photo/)[A-Za-z0-9_\-]{8,}"),
)

_SENSITIVE_KEY_WORDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "signature",
    "authorization",
    "cookie",
    "biometric",
    "face_template",
    "photo_b64",
    "image_b64",
    "template_b64",
    "command_text",
    "raw_tmp",
)


def redact_text(text: str) -> str:
    """Mask secrets, tokens, signatures and base64 image/template blobs before logging."""
    value = str(text or "")
    for pattern in _REDACT_PATTERNS:
        value = pattern.sub(r"\1[REDACTED]", value)
    if len(value) > 1200:
        value = value[:1200] + "...[truncated]"
    return value


def redact_mapping(data: dict) -> dict:
    """Return a copy of mapping with sensitive keys masked."""
    out = {}
    for key, val in (data or {}).items():
        low = str(key).lower()
        if any(word in low for word in _SENSITIVE_KEY_WORDS):
            out[key] = "[REDACTED]"
        elif isinstance(val, dict):
            out[key] = redact_mapping(val)
        elif isinstance(val, list):
            out[key] = [redact_mapping(i) if isinstance(i, dict) else (redact_text(i) if isinstance(i, str) else i) for i in val]
        elif isinstance(val, str):
            out[key] = redact_text(val)
        else:
            out[key] = val
    return out


def compute_signature(secret: str, timestamp: str, nonce: str, raw_body: bytes) -> str:
    """Compute HMAC-SHA256 over timestamp, nonce and SHA-256 of raw request body."""
    body_hash = hashlib.sha256(raw_body or b"").hexdigest()
    canonical = f"{timestamp}.{nonce}.{body_hash}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def build_signed_headers(gateway_id: str, secret: str, raw_body: bytes) -> dict[str, str]:
    """Generate signed headers for gateway -> Odoo HTTP calls."""
    ts = str(int(time.time()))
    nonce = secrets.token_hex(12)
    sig = compute_signature(secret, ts, nonce, raw_body)
    return {
        "Content-Type": "application/json; charset=utf-8",
        "X-TP-Gateway-Id": gateway_id,
        "X-TP-Timestamp": ts,
        "X-TP-Nonce": nonce,
        "X-TP-Signature": sig,
    }


_NONCE_LOCK = threading.Lock()
_SEEN_NONCES: dict[str, float] = {}
_MAX_NONCES = 4096


def verify_signed_request(
    valid_secrets: Iterable[str],
    timestamp: str,
    nonce: str,
    signature: str,
    raw_body: bytes,
    *,
    max_skew_sec: int = 300,
    now_epoch: float | None = None,
) -> tuple[bool, str]:
    """Verify HMAC-SHA256 signed request with anti-replay timestamp window, nonce cache, and dual-key rotation."""
    secrets_list = [s for s in valid_secrets if s]
    if not secrets_list:
        return False, "gateway_secret_not_configured"
    ts_clean = (timestamp or "").strip()
    nonce_clean = (nonce or "").strip()
    sig_clean = (signature or "").strip().lower()
    if not ts_clean or not nonce_clean or not sig_clean:
        return False, "missing_auth_headers"
    try:
        ts_val = int(ts_clean)
    except ValueError:
        return False, "invalid_timestamp"
    now = time.time() if now_epoch is None else now_epoch
    if abs(now - ts_val) > max_skew_sec:
        return False, "timestamp_out_of_window"
    matched = False
    for candidate_secret in secrets_list:
        expected = compute_signature(candidate_secret, ts_clean, nonce_clean, raw_body).lower()
        if hmac.compare_digest(expected, sig_clean):
            matched = True
            break
    if not matched:
        return False, "invalid_signature"
    nonce_key = f"{sig_clean}:{ts_clean}:{nonce_clean}"
    ttl = max(60, int(max_skew_sec) * 2)
    with _NONCE_LOCK:
        cutoff = now - ttl
        if len(_SEEN_NONCES) >= _MAX_NONCES:
            for k in [k for k, t in _SEEN_NONCES.items() if t < cutoff]:
                _SEEN_NONCES.pop(k, None)
            if len(_SEEN_NONCES) >= _MAX_NONCES:
                oldest = min(_SEEN_NONCES, key=_SEEN_NONCES.get)
                _SEEN_NONCES.pop(oldest, None)
        seen = _SEEN_NONCES.get(nonce_key)
        if seen is not None and seen >= cutoff:
            return False, "replayed_nonce"
        _SEEN_NONCES[nonce_key] = now
    return True, "ok"


def normalize_ip(raw_ip: str) -> str:
    """Normalize IPv4-mapped IPv6 addresses like ::ffff:192.168.1.74 -> 192.168.1.74."""
    clean = (raw_ip or "").strip()
    if not clean:
        return ""
    try:
        addr = ipaddress.ip_address(clean)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(addr)
    except ValueError:
        return clean


def is_ip_allowed(client_ip: str, allowlist: Iterable[str]) -> bool:
    """Strict allowlist check supporting single IPs and CIDRs. Empty allowlist fails closed."""
    rules = [item.strip() for item in allowlist if item and item.strip()]
    if not rules:
        return False
    norm = normalize_ip(client_ip)
    try:
        ip_obj = ipaddress.ip_address(norm)
    except ValueError:
        return False
    for rule in rules:
        if "/" in rule:
            try:
                if ip_obj in ipaddress.ip_network(rule, strict=False):
                    return True
            except ValueError:
                continue
        else:
            try:
                rule_ip = ipaddress.ip_address(normalize_ip(rule))
                if ip_obj == rule_ip:
                    return True
            except ValueError:
                continue
    return False


def is_serial_allowed(serial: str, allowlist: Iterable[str]) -> bool:
    """Exact case-sensitive match against configured device serial allowlist. Fails closed."""
    clean = (serial or "").strip()
    if not clean:
        return False
    allowed = {item.strip() for item in allowlist if item and item.strip()}
    return bool(allowed) and clean in allowed


class SlidingWindowRateLimiter:
    """Thread-safe per-IP sliding window rate limiter."""

    def __init__(self, max_requests: int = 120, window_seconds: int = 60):
        self._max = max(1, int(max_requests))
        self._window = max(1, int(window_seconds))
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self._window
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max:
                return False, len(bucket)
            bucket.append(ts)
            return True, len(bucket)
