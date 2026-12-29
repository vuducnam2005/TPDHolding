# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""BRAND-WHITELABEL-002 (CHG-20261117-002): TANPHAT ONE URLs on native controllers.

Every override is cooperative (``super()``) so the merged controller keeps the
behaviour of web, auth_signup, auth_totp(_mail), portal, mail and bus.

* GET/HEAD on a legacy path (``/odoo...``, ``/web``, ``/web/login...``) answers
  a temporary 302 to the branded path. Query string is kept raw and the
  browser keeps the ``#fragment`` because Location carries none.
* POST/RPC/upload/logout/assets are never redirected: the native endpoints
  keep answering on their native URL and CSRF stays enforced by the router.
* Location headers emitted by the native code are rebranded only when they are
  local relative URLs (see :mod:`..brand_urls`).
"""

import hashlib
import hmac as py_hmac
import logging
import re
from urllib.parse import quote
from werkzeug.exceptions import NotFound

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request
from odoo.tools.urls import urljoin

from odoo.addons.auth_signup.controllers.main import AuthSignupHome
from odoo.addons.auth_totp.controllers.home import Home as TotpHome
from odoo.addons.http_routing.controllers.main import SessionWebsite
from odoo.addons.portal.controllers.web import Home as PortalHome
from odoo.addons.tp_branding.brand_urls import (
    APP_PATH,
    BRAND_NAME,
    LEGACY_APP_PATH,
    LOGIN_PATH,
    RESET_PATH,
    SIGNUP_PATH,
    TOTP_PATH,
    brand_path,
    brand_url,
    is_app_path,
    is_local_url,
    native_url,
    url_path,
)
from odoo.addons.tp_branding.env_info import _load_dev_access_policy, is_dev_review_env
from odoo.addons.web.controllers.utils import is_user_internal
from odoo.addons.web.controllers.webmanifest import WebManifest

BRAND_NAVY = '#061b40'
BRAND_ICON_PATH = 'tp_branding/static/img/icon-192.png'
BRAND_OG_IMAGE = '/tp_web_home/static/img/brand/tp_logo_full.png'

# Characters kept literally when re-quoting a decoded request path.
_PATH_SAFE = "/:@!$&'()*+,;=-._~"

_logger = logging.getLogger(__name__)

_SW_SHARE_TARGET_NATIVE = 'Response.redirect("/odoo?share_target=trigger")'
_SW_SHARE_TARGET_BRANDED = 'Response.redirect("/app?share_target=trigger")'

_CTRL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+')
_ALL_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]+')

UNIFORM_RESET_REQUEST_MESSAGE = (
    'Yêu cầu cấp lại mật khẩu đã được gửi vào hệ thống. '
    'Nếu thông tin khớp với tài khoản đang hoạt động, Quản trị viên hệ thống sẽ xác minh '
    'và duyệt áp dụng mật khẩu mới bạn đã nhập.'
)


def _sanitize_public_reset_text(value, max_len, allow_newlines=False):
    if not isinstance(value, str):
        return ''
    if allow_newlines:
        cleaned = value.replace('\r\n', '\n').replace('\r', '\n')
        cleaned = _CTRL_CHARS_RE.sub(' ', cleaned)
        cleaned = '\n'.join(' '.join(line.split()) for line in cleaned.split('\n')).strip()
    else:
        cleaned = _ALL_CTRL_RE.sub(' ', value)
        cleaned = ' '.join(cleaned.split()).strip()
    return cleaned[:max_len]


def tp_legacy_redirect():
    """302 GET/HEAD requests on a legacy path to the TANPHAT ONE path."""
    httprequest = request.httprequest
    if httprequest.method not in ('GET', 'HEAD'):
        return None
    path = httprequest.path
    target = brand_path(path)
    if target == path:
        return None
    location = quote(target, safe=_PATH_SAFE)
    query_string = httprequest.query_string
    if query_string:
        location += '?' + query_string.decode('utf-8', 'replace')
    return request.redirect(location, code=302, local=True)


def tp_brand_location(response):
    """Rebrand the Location header of a native local redirect, in place."""
    status = getattr(response, 'status_code', None)
    if status and 300 <= status < 400:
        location = response.headers.get('Location')
        branded = brand_url(location)
        if branded != location:
            response.headers['Location'] = branded
    return response


class BrandHome(AuthSignupHome, TotpHome, PortalHome):

    # ------------------------------------------------------------------
    # Entry point and webclient
    # ------------------------------------------------------------------
    @http.route()
    def index(self, *args, **kw):
        uid = request.session.uid
        if uid and not is_user_internal(uid):
            # Portal user: native portal behaviour (/my).
            return super().index(*args, **kw)
        target = APP_PATH if uid else LOGIN_PATH
        return request.redirect_query(target, query=request.params)

    @http.route([
        '/web', '/odoo', '/odoo/<path:subpath>', '/scoped_app/<path:subpath>',
        APP_PATH, APP_PATH + '/<path:subpath>',
    ])
    def web_client(self, s_action=None, **kw):
        legacy = tp_legacy_redirect()
        if legacy:
            return legacy
        return tp_brand_location(super().web_client(s_action=s_action, **kw))

    # ------------------------------------------------------------------
    # Authentication pages
    # ------------------------------------------------------------------
    def _login_redirect(self, uid, redirect=None):
        if not redirect and uid and is_user_internal(uid):
            return '/app/trang-chu'
        return brand_url(super()._login_redirect(uid, redirect=redirect))

    @http.route(['/web/login', LOGIN_PATH])
    def web_login(self, redirect=None, **kw):
        legacy = tp_legacy_redirect()
        if legacy:
            return legacy
        # Native Open Graph logic only recognises /odoo deep links.
        native_redirect = redirect
        if is_local_url(redirect) and is_app_path(url_path(redirect)):
            native_redirect = native_url(redirect)
        response = super().web_login(redirect=native_redirect, **kw)
        qcontext = getattr(response, 'qcontext', None)
        if getattr(response, 'template', None) and isinstance(qcontext, dict):
            self._tp_brand_login_qcontext(qcontext, native_redirect)
        return tp_brand_location(response)

    def _tp_brand_login_qcontext(self, qcontext, native_redirect):
        if isinstance(qcontext.get('redirect'), str):
            qcontext['redirect'] = brand_url(qcontext['redirect'])
        if not qcontext.get('disable_opengraph'):
            return
        url_root = request.httprequest.url_root
        try:
            qcontext['og_url'] = urljoin(url_root, brand_url(native_redirect))
        except ValueError:
            qcontext['og_url'] = request.httprequest.url
        if qcontext.get('og_title') in (None, '', 'Odoo'):
            qcontext['og_title'] = BRAND_NAME
        qcontext['og_image_url'] = urljoin(url_root, BRAND_OG_IMAGE)

    @http.route(['/web/login/totp', TOTP_PATH])
    def web_totp(self, redirect=None, **kwargs):
        legacy = tp_legacy_redirect()
        if legacy:
            return legacy
        return tp_brand_location(super().web_totp(redirect=redirect, **kwargs))

    @http.route(['/web/signup', SIGNUP_PATH])
    def web_auth_signup(self, *args, **kw):
        legacy = tp_legacy_redirect()
        if legacy:
            return legacy
        # SEC-EXT-HARDEN-001: Strip signup_email login-disclosure vector and hard-block
        # uninvited public B2C self-registration; only valid invitation tokens may access signup.
        request.params.pop('signup_email', None)
        kw.pop('signup_email', None)
        token = (request.params.get('token') or request.session.get('auth_signup_token') or '').strip()
        if not token:
            raise NotFound()
        return tp_brand_location(super().web_auth_signup(*args, **kw))

    def get_auth_signup_config(self):
        cfg = super().get_auth_signup_config()
        # AUTH-RESET-REQUEST-001: Keep /quen-mat-khau entry point always active (internal admin request flow, 0 SMTP).
        cfg['reset_password_enabled'] = True
        return cfg

    @http.route(['/web/reset_password', RESET_PATH])
    def web_auth_reset_password(self, *args, **kw):
        legacy = tp_legacy_redirect()
        if legacy:
            return legacy
        # SEC-EXT-HARDEN-001 + AUTH-RESET-REQUEST-001:
        # Strip signup_email login-disclosure vector; replace legacy SMTP reset with
        # zero-enumeration internal Admin request flow (0 mail.mail rows).
        request.params.pop('signup_email', None)
        kw.pop('signup_email', None)
        token = (request.params.get('token') or request.session.get('auth_signup_token') or '').strip()
        if not token:
            qcontext = self.get_auth_signup_qcontext()
            qcontext['reset_password_enabled'] = True
            qcontext.pop('signup_email', None)
            login_val = _sanitize_public_reset_text(
                request.params.get('login') if 'login' in request.params else qcontext.get('login'),
                254,
            )
            contact_val = _sanitize_public_reset_text(request.params.get('contact_info'), 160)
            note_val = _sanitize_public_reset_text(request.params.get('note'), 300, allow_newlines=True)
            qcontext['login'] = login_val
            qcontext['contact_info'] = contact_val
            qcontext['note'] = note_val

            if request.httprequest.method == 'POST':
                raw_desired_pw = request.params.get('desired_password')
                raw_desired_confirm = request.params.get('desired_password_confirm')
                desired_pw = raw_desired_pw if isinstance(raw_desired_pw, str) else ''
                desired_confirm = raw_desired_confirm if isinstance(raw_desired_confirm, str) else ''
                # Never echo submitted passwords back into HTML context.
                qcontext.pop('desired_password', None)
                qcontext.pop('desired_password_confirm', None)
                min_len = max(
                    8,
                    request.env['ir.config_parameter'].sudo().get_int('auth_password_policy.minlength') or 8,
                )

                form_error = None
                if not login_val:
                    form_error = 'Vui lòng nhập tên đăng nhập hoặc email tài khoản.'
                elif not contact_val:
                    form_error = 'Vui lòng nhập họ tên và số điện thoại liên hệ xác nhận.'
                elif not desired_pw or not desired_pw.strip():
                    form_error = 'Vui lòng nhập mật khẩu mới mong muốn.'
                elif desired_pw != desired_pw.strip():
                    form_error = 'Mật khẩu mới không được bắt đầu hoặc kết thúc bằng khoảng trắng.'
                elif len(desired_pw) < min_len:
                    form_error = f'Mật khẩu mới phải có tối thiểu {min_len} ký tự.'
                elif desired_pw != desired_confirm:
                    form_error = 'Hai lần nhập mật khẩu mới chưa khớp nhau. Vui lòng kiểm tra lại.'
                else:
                    try:
                        # Structural password-strength check purely on visitor inputs (0 DB lookup -> 0 enumeration).
                        request.env['res.users']._tp_validate_password_strength(desired_pw, login=login_val)
                    except UserError as exc:
                        form_error = str(exc)

                if form_error:
                    qcontext['error'] = form_error
                else:
                    Users = request.env['res.users']
                    throttled = Users._tp_check_password_reset_rate_limit(login_val)
                    if not throttled and 'tp.request' in request.env:
                        try:
                            with request.env.cr.savepoint():
                                request.env['tp.request'].sudo()._tp_submit_public_password_reset_request(
                                    login=login_val,
                                    contact_info=contact_val,
                                    note=note_val,
                                    desired_password=desired_pw,
                                )
                        except Exception:  # noqa: BLE001
                            _logger.warning(
                                'AUTH-RESET-REQUEST-001: suppressed exception during public password reset submission',
                            )
                    desired_pw = ''
                    desired_confirm = ''
                    qcontext.pop('error', None)
                    qcontext['message'] = UNIFORM_RESET_REQUEST_MESSAGE

            response = request.render('auth_signup.reset_password', qcontext)
            response.headers['X-Frame-Options'] = 'SAMEORIGIN'
            response.headers['Content-Security-Policy'] = "frame-ancestors 'self'"
            response.headers['Cache-Control'] = 'no-store'
            return tp_brand_location(response)
        return tp_brand_location(super().web_auth_reset_password(*args, **kw))

    @http.route('/robots.txt', type='http', auth='none')
    def robots(self, **kwargs):
        if is_dev_review_env(request.env):
            return request.make_response(
                'User-agent: *\nDisallow: /\n',
                headers=[
                    ('Content-Type', 'text/plain; charset=utf-8'),
                    ('X-Robots-Tag', 'noindex, nofollow, noarchive'),
                ],
            )
        return super().robots(**kwargs)

    @http.route('/tp-dev-gate', type='http', auth='none', methods=['POST'], csrf=False)
    def tp_dev_gate_unlock(self, token='', redirect='/dang-nhap', **kwargs):
        if not is_dev_review_env(request.env):
            return request.not_found()
        policy = _load_dev_access_policy() or {}
        gate_hash = (policy.get('gate_token_sha256') or '').strip().lower()
        cookie_secret = (policy.get('cookie_hmac_secret') or '').strip()
        if not gate_hash or not cookie_secret or not token:
            return request.redirect('/dang-nhap')
        candidate = hashlib.sha256(token.strip().encode('utf-8')).hexdigest().lower()
        if not py_hmac.compare_digest(candidate, gate_hash):
            return request.make_response('Mã xác thực cổng review không hợp lệ.', status=403)
        target = redirect if is_local_url(redirect) else '/dang-nhap'
        resp = request.redirect(target, code=303, local=True)
        sig = py_hmac.new(cookie_secret.encode('utf-8'), gate_hash.encode('utf-8'), hashlib.sha256).hexdigest()
        resp.set_cookie(
            'tp_dev_review_gate',
            sig,
            max_age=86400 * 7,
            httponly=True,
            secure=request.httprequest.scheme == 'https',
            samesite='Lax',
        )
        return resp


class BrandSession(SessionWebsite):

    @http.route()
    def logout(self, redirect=LEGACY_APP_PATH):
        target = brand_url(redirect or LEGACY_APP_PATH)
        if target in (APP_PATH, APP_PATH + '/'):
            # The webclient would only bounce an anonymous visitor to login.
            target = LOGIN_PATH
        return super().logout(redirect=target)


class BrandWebManifest(WebManifest):

    def _get_webmanifest(self):
        manifest = super()._get_webmanifest()
        app_name = request.env['ir.config_parameter'].sudo().get_str('web.web_app_name')
        name = app_name if app_name and app_name not in ('Odoo', 'TANPHAT ONE') else BRAND_NAME
        manifest.update({
            # Keep the identity of PWAs installed while start_url was /odoo.
            'id': LEGACY_APP_PATH,
            'name': name,
            'short_name': name,
            'scope': APP_PATH,
            'start_url': APP_PATH,
            'background_color': BRAND_NAVY,
            'theme_color': BRAND_NAVY,
            'icons': [{
                'src': f'/tp_branding/static/img/icon-{size}.png',
                'sizes': f'{size}x{size}',
                'type': 'image/png',
                'purpose': 'any',
            } for size in (192, 512)],
        })
        for shortcut in manifest.get('shortcuts') or []:
            shortcut['url'] = brand_url(shortcut.get('url'))
        share_target = manifest.get('share_target')
        if share_target:
            share_target['action'] = brand_url(share_target.get('action'))
        return manifest

    @http.route()
    def service_worker(self):
        response = super().service_worker()
        # The worker is registered on /app; legacy /odoo registrations are
        # cleaned by the webclient patch, so allow both scopes.
        response.headers['Service-Worker-Allowed'] = '/'
        return response

    def _get_service_worker_content(self):
        body = super()._get_service_worker_content()
        # Share target lands on the branded app instead of a /odoo -> /app hop.
        return body.replace(_SW_SHARE_TARGET_NATIVE, _SW_SHARE_TARGET_BRANDED, 1)

    def _icon_path(self):
        return BRAND_ICON_PATH
