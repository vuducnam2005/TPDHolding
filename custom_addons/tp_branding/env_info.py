# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Environment identity, export filename tagging, and DEV/REVIEW origin access gate."""

import hashlib
import hmac as py_hmac
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote

from odoo.tools import config

DEV_REVIEW_MODE = 'dev_review'
PRODUCTION_MODE = 'production'
DEV_REVIEW_LABEL = 'MÔI TRƯỜNG PHÁT TRIỂN / REVIEW'
DEV_TITLE_PREFIX = '[DEV/REVIEW] '
DEV_EXPORT_PREFIX = 'DEV-REVIEW_'

_RAW_ATTACHMENT_PATH_PREFIXES = (
    '/web/content',
    '/web/image',
    '/web/binary/',
    '/web/assets/',
    '/tp_digital_office/attachment/',
    '/tp_request/attachment/',
    '/tp_enterprise_ops/knowledge/doc/',
    '/tp_enterprise_governance/dossier/',
    '/tp/dossier/download/',
    '/tp_hr/my_contract/',
)

_EXPORT_EXTENSIONS = ('.xlsx', '.xls', '.csv', '.pdf', '.docx', '.ods')

_FILENAME_PLAIN_RE = re.compile(r'(filename\s*=\s*")([^"]+)(")', re.IGNORECASE)
_FILENAME_STAR_RE = re.compile(r"(filename\*\s*=\s*UTF-8'')([^;\s]+)", re.IGNORECASE)


def _env_mode_from_os():
    raw = (os.environ.get('TP_ENV_MODE') or '').strip().lower()
    if raw in ('dev', 'review', 'dev_review', 'staging'):
        return DEV_REVIEW_MODE
    if raw in ('prod', 'production'):
        return PRODUCTION_MODE
    return ''


def is_dev_review_env(env=None):
    """Return True strictly when running in the isolated DEV/REVIEW environment."""
    os_mode = _env_mode_from_os()
    if os_mode == PRODUCTION_MODE:
        return False
    if os_mode == DEV_REVIEW_MODE:
        return True
    if env is None:
        return False
    try:
        Param = env['ir.config_parameter'].sudo()
        explicit = (Param.get_str('tp_env.mode') or '').strip().lower()
        if explicit in ('dev', 'review', 'dev_review', 'staging'):
            return True
        if explicit in ('prod', 'production'):
            return False
        # During automated unit test suites, do not flip titles unless tp_env.mode is set explicitly.
        if config.get('test_enable'):
            return False
        neutralized = (Param.get_str('database.is_neutralized') or '').strip().lower()
        return neutralized in ('1', 'true', 'yes')
    except Exception:  # noqa: BLE001
        return False


def get_build_version(env=None):
    """Return human-readable release/commit label without exposing secrets."""
    ver = (os.environ.get('TP_BUILD_VERSION') or '').strip()
    sha = (os.environ.get('TP_GIT_SHA') or '').strip()
    if not ver and env is not None:
        try:
            ver = (env['ir.config_parameter'].sudo().get_str('tp_env.build_version') or '').strip()
        except Exception:  # noqa: BLE001
            ver = ''
    short_sha = sha[:8] if sha else ''
    if ver and short_sha and short_sha not in ver:
        return f'{ver} ({short_sha})'
    return ver or short_sha or 'local'


def get_tp_env_payload(env=None):
    """Structured environment metadata exposed to QWeb templates and OWL session_info."""
    dev = is_dev_review_env(env)
    version = get_build_version(env)
    sha_raw = (os.environ.get('TP_GIT_SHA') or '').strip()
    short_sha = sha_raw[:8] if sha_raw else version[:12]
    return {
        'mode': DEV_REVIEW_MODE if dev else PRODUCTION_MODE,
        'is_dev_review': dev,
        'label': DEV_REVIEW_LABEL if dev else '',
        'version': version,
        'short_sha': short_sha,
    }


def prefix_dev_export_filename(filename):
    """Prefix generated report/export filenames in DEV/REVIEW to prevent confusion with official records."""
    clean = (filename or '').strip()
    if not clean:
        return clean
    if clean.upper().startswith(('DEV-REVIEW_', 'DEV_REVIEW_', '[DEV')):
        return clean
    return f'{DEV_EXPORT_PREFIX}{clean}'


def rewrite_export_content_disposition(request_path, content_disposition_header):
    """Rewrite Content-Disposition on generated exports while leaving user-uploaded attachments untouched."""
    if not content_disposition_header or not request_path:
        return content_disposition_header
    if any(request_path.startswith(prefix) for prefix in _RAW_ATTACHMENT_PATH_PREFIXES):
        return content_disposition_header

    updated = content_disposition_header

    def _repl_plain(match):
        fname = match.group(2)
        if not fname.lower().endswith(_EXPORT_EXTENSIONS):
            return match.group(0)
        return f'{match.group(1)}{prefix_dev_export_filename(fname)}{match.group(3)}'

    def _repl_star(match):
        decoded = unquote(match.group(2))
        if not decoded.lower().endswith(_EXPORT_EXTENSIONS):
            return match.group(0)
        return f"{match.group(1)}{quote(prefix_dev_export_filename(decoded), safe='')}"

    updated = _FILENAME_PLAIN_RE.sub(_repl_plain, updated)
    return _FILENAME_STAR_RE.sub(_repl_star, updated)


def _load_dev_access_policy():
    policy_path = (os.environ.get('TP_DEV_ACCESS_POLICY_FILE') or '').strip()
    if not policy_path:
        return None
    path = Path(policy_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return {'require_access': True, 'allowed_emails': []}


def check_dev_origin_access(httprequest):
    """Verify Cloudflare Access or reviewer gate for external requests reaching DEV/REVIEW.

    Loopback health checks and local origin verification (no ``CF-Connecting-IP`` header)
    are allowed so Docker healthchecks and host-local verification work without internet routing.
    External requests arriving through Cloudflare Tunnel MUST satisfy the configured allowlist.
    """
    if httprequest.path in ('/web/health', '/robots.txt', '/tp-dev-gate'):
        return True, ''

    # Requests directly to 127.0.0.1 without Cloudflare headers (Docker healthcheck / local verification)
    cf_ip = (httprequest.headers.get('CF-Connecting-IP') or '').strip()
    if not cf_ip:
        return True, ''

    policy = _load_dev_access_policy()
    if not policy or not policy.get('require_access', True):
        return True, ''

    # 1. Check Cloudflare Access authenticated identity headers
    cf_email = (httprequest.headers.get('Cf-Access-Authenticated-User-Email') or '').strip().lower()
    cf_jwt = (httprequest.headers.get('Cf-Access-Jwt-Assertion') or '').strip()
    allowed_emails = {str(e).strip().lower() for e in (policy.get('allowed_emails') or []) if str(e).strip()}
    allowed_domains = {str(d).strip().lower().lstrip('@') for d in (policy.get('allowed_domains') or []) if str(d).strip()}

    if cf_email and cf_jwt:
        if cf_email in allowed_emails:
            return True, cf_email
        if '@' in cf_email and cf_email.split('@', 1)[1] in allowed_domains:
            return True, cf_email
        return False, 'Tài khoản Cloudflare Access hiện tại chưa nằm trong danh sách được phép truy cập DEV/REVIEW.'

    # 2. Optional HMAC-verified reviewer gate cookie (if configured by administrator in server-local policy)
    gate_hash = (policy.get('gate_token_sha256') or '').strip().lower()
    cookie_secret = (policy.get('cookie_hmac_secret') or '').strip()
    if gate_hash and cookie_secret:
        cookie_val = (httprequest.cookies.get('tp_dev_review_gate') or '').strip()
        expected = py_hmac.new(cookie_secret.encode('utf-8'), gate_hash.encode('utf-8'), hashlib.sha256).hexdigest()
        if cookie_val and py_hmac.compare_digest(cookie_val, expected):
            return True, 'gate_cookie'

    return (
        False,
        'Môi trường DEV/REVIEW giới hạn người truy cập. Vui lòng đăng nhập qua Cloudflare Access bằng tài khoản đã được cấp quyền review.',
    )
