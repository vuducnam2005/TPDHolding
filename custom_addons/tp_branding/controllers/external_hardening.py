# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-EXT-HARDEN-001: External black-box perimeter defenses.

1. Cloudflare Tunnel / Reverse-Proxy Real-IP & HTTPS scheme normalizer even when
   X-Forwarded-Host is absent (ensuring Secure session_id cookies and real client IPs).
2. Unauthenticated static source-code shield (/tp_*/static/src/* and */static/tests/*
   return 404 to anonymous callers while compiled /web/assets/* and brand images stay 200).
3. Canonical Host header enforcement in Production mode (blocking unlisted shadow hostnames).
4. Fingerprint & module-enumeration lockdown on /web/webclient/version_info,
   /web/bundle/*, /website/translations, and /web/webclient/translations.
"""

import ipaddress
from urllib.parse import urlsplit

from werkzeug.exceptions import HTTPException, NotFound
from werkzeug.wrappers import Response

import odoo.http.router as odoo_router
from odoo import http
from odoo.http import request
from odoo.tools import config

from odoo.addons.http_routing.controllers.main import Routing
from odoo.addons.tp_branding.env_info import PRODUCTION_MODE, _env_mode_from_os
from odoo.addons.web.controllers.utils import is_user_internal
from odoo.addons.web.controllers.webclient import WebClient

_INTERNAL_ALLOWED_HOSTS = frozenset({
    '127.0.0.1',
    'localhost',
    '::1',
    'odoo',
    'tp-prod-odoo',
    'tp-dev-odoo',
    'host.docker.internal',
})


def _parse_valid_ip(value: str) -> str | None:
    if not value or not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    try:
        ipaddress.ip_address(candidate)
        return candidate
    except ValueError:
        return None


def _is_trusted_proxy_peer(value: str) -> bool:
    parsed = _parse_valid_ip(value)
    if not parsed:
        return False
    addr = ipaddress.ip_address(parsed)
    return bool(addr.is_loopback or addr.is_private)


def _normalize_proxy_environ(environ: dict) -> None:
    """Restore true client IP and HTTPS scheme behind Cloudflared/local reverse proxies."""
    if not config.get('proxy_mode'):
        return

    peer = environ.get('REMOTE_ADDR', '')
    cf_ip = _parse_valid_ip((environ.get('HTTP_CF_CONNECTING_IP') or '').split(',')[0])
    trusted_peer = _is_trusted_proxy_peer(peer)

    # Note: If HTTP_X_FORWARDED_HOST was sent by client, odoo.http.server already ran ProxyFix
    # before Application.__call__. Prefer Cloudflare's edge-overwritten CF-Connecting-IP whenever
    # present under proxy_mode so a client cannot spoof X-Forwarded-For alongside X-Forwarded-Host.
    if cf_ip and (trusted_peer or environ.get('HTTP_X_FORWARDED_HOST') or environ.get('HTTP_X_FORWARDED_FOR')):
        environ['REMOTE_ADDR'] = cf_ip
    elif trusted_peer and not environ.get('HTTP_X_FORWARDED_HOST'):
        xff = environ.get('HTTP_X_FORWARDED_FOR') or ''
        if xff:
            rightmost = _parse_valid_ip(xff.split(',')[-1])
            if rightmost:
                environ['REMOTE_ADDR'] = rightmost

    if trusted_peer or cf_ip:
        xf_proto = (environ.get('HTTP_X_FORWARDED_PROTO') or '').split(',')[-1].strip().lower()
        cf_visitor = (environ.get('HTTP_CF_VISITOR') or '').lower()
        if xf_proto == 'https' or '"scheme":"https"' in cf_visitor.replace(' ', ''):
            environ['wsgi.url_scheme'] = 'https'


def enforce_production_canonical_host(req) -> None:
    """In production mode, reject requests whose Host header is not canonical or internal."""
    if _env_mode_from_os() != PRODUCTION_MODE:
        return
    raw_host = (req.httprequest.host or '').strip().lower()
    if not raw_host:
        return
    if raw_host.startswith('['):
        host_only = raw_host.split(']', 1)[0].lstrip('[')
    else:
        host_only = raw_host.split(':', 1)[0]
    if not host_only or host_only in _INTERNAL_ALLOWED_HOSTS:
        return

    allowed = set(_INTERNAL_ALLOWED_HOSTS)
    try:
        env = req.env if getattr(req, 'db', None) else None
        if env is not None:
            base_url = (env['ir.config_parameter'].sudo().get_str('web.base.url') or '').strip()
            base_host = (urlsplit(base_url).hostname or '').strip().lower()
            if base_host:
                allowed.add(base_host)
    except Exception:  # noqa: BLE001
        return

    if host_only not in allowed:
        if getattr(req, 'session', None) is not None:
            req.session.can_save = False
        resp = Response(
            'Misdirected Request\n',
            status=421,
            content_type='text/plain; charset=utf-8',
        )
        resp.headers['Cache-Control'] = 'no-store'
        raise HTTPException(description='Misdirected Request', response=resp)


def _harden_https_response_headers(environ: dict, headers: list) -> list:
    """Ensure session_id cookies carry Secure + SameSite=Lax and set HSTS on HTTPS responses."""
    if environ.get('wsgi.url_scheme') != 'https':
        return headers
    out = []
    has_hsts = False
    for name, val in headers:
        low_name = name.lower()
        if low_name == 'strict-transport-security':
            has_hsts = True
        elif low_name == 'set-cookie' and val.lstrip().startswith('session_id='):
            attrs = [seg.strip().lower() for seg in val.split(';')[1:]]
            if 'secure' not in attrs:
                val = f'{val}; Secure'
            if not any(a.startswith('samesite=') for a in attrs):
                val = f'{val}; SameSite=Lax'
        out.append((name, val))
    if not has_hsts:
        out.append(('Strict-Transport-Security', 'max-age=31536000'))
    return out


def _install_wsgi_and_static_guards() -> None:
    app_cls = odoo_router.Application
    if not getattr(app_cls, '_tp_ext_harden_installed', False):
        orig_call = app_cls.__call__

        def _tp_hardened_wsgi_call(self, environ, start_response):
            _normalize_proxy_environ(environ)

            def _hardened_start_response(status, headers, exc_info=None):
                hardened = _harden_https_response_headers(environ, list(headers))
                if exc_info is not None:
                    return start_response(status, hardened, exc_info)
                return start_response(status, hardened)

            return orig_call(self, environ, _hardened_start_response)

        app_cls.__call__ = _tp_hardened_wsgi_call
        app_cls._tp_ext_harden_installed = True

    if not getattr(odoo_router, '_tp_static_guard_installed', False):
        orig_serve_static = odoo_router.serve_static

        def _tp_guarded_serve_static(req):
            enforce_production_canonical_host(req)
            req_path = req.httprequest.path or ''
            uid = getattr(getattr(req, 'session', None), 'uid', None)
            if not uid:
                if '/static/tests/' in req_path or (
                    req_path.startswith('/tp_') and '/static/src/' in req_path
                ):
                    req.session.can_save = False
                    raise NotFound()
            return orig_serve_static(req)

        odoo_router.serve_static = _tp_guarded_serve_static
        odoo_router._tp_static_guard_installed = True


_install_wsgi_and_static_guards()


class TpExternalWebClient(WebClient):

    @http.route('/web/webclient/version_info', type='jsonrpc', auth='none')
    def version_info(self):
        return {
            'server_version': '1.0',
            'server_version_info': [1, 0, 0, 'final', 0, ''],
            'server_serie': '1.0',
        }

    @http.route('/web/bundle/<string:bundle_name>', auth='public', methods=['GET'], readonly=True)
    def bundle(self, bundle_name, **bundle_params):
        uid = request.session.uid
        if not uid or not is_user_internal(uid):
            raise NotFound()
        return super().bundle(bundle_name, **bundle_params)

    @http.route('/web/webclient/translations', type='http', auth='public', cors='*', readonly=True)
    def translations(self, hash=None, mods=None, lang=None):
        uid = request.session.uid
        if not uid or not is_user_internal(uid):
            allowed_frontend = set(request.env['ir.http'].sudo().get_translation_frontend_modules())
            if mods:
                filtered = [m for m in mods.split(',') if m in allowed_frontend]
                mods = ','.join(filtered) if filtered else ','.join(sorted(allowed_frontend))
            else:
                mods = ','.join(sorted(allowed_frontend))
        return super().translations(hash=hash, mods=mods, lang=lang)


class TpExternalRouting(Routing):

    @http.route('/website/translations', type='http', auth='public', readonly=True, sitemap=False)
    def get_website_translations(self, hash=None, lang=None, mods=None):
        uid = request.session.uid
        if not uid or not is_user_internal(uid):
            mods = None
        IrHttp = request.env['ir.http'].sudo()
        modules = IrHttp.get_translation_frontend_modules()
        if mods:
            modules += mods.split(',')
        return TpExternalWebClient().translations(hash, mods=','.join(modules), lang=lang)
