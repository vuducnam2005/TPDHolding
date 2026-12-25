# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Expose dynamic XML ID <-> Action ID route map and environment metadata in session_info."""

from markupsafe import escape
from werkzeug.exceptions import HTTPException
from werkzeug.wrappers import Response

from odoo import api, models
from odoo.http import request

from odoo.addons.tp_branding.brand_routes import get_all_action_xml_ids
from odoo.addons.tp_branding.brand_urls import BRAND_NAME
from odoo.addons.tp_branding.env_info import (
    check_dev_origin_access,
    get_tp_env_payload,
    is_dev_review_env,
    rewrite_export_content_disposition,
)
from odoo.addons.tp_branding.release_registry import (
    get_client_release_payload,
    is_feature_released,
    is_menu_xmlid_released,
    require_feature_released,
)


def _render_dev_access_denied_html(reason):
    safe_reason = escape(reason or 'Truy cập bị từ chối.')
    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <meta name="robots" content="noindex, nofollow, noarchive"/>
  <title>[DEV/REVIEW] Giới hạn truy cập | {BRAND_NAME}</title>
  <style>
    body {{ margin:0; font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:#0f172a; color:#f8fafc; display:flex; min-height:100vh; align-items:center; justify-content:center; padding:24px; }}
    .card {{ max-width:520px; width:100%; background:#1e293b; border:1px solid #f59e0b; border-radius:14px; padding:28px; box-shadow:0 16px 40px rgba(0,0,0,0.35); }}
    .badge {{ display:inline-block; background:#fef3c7; color:#92400e; font-weight:700; font-size:12px; padding:4px 10px; border-radius:999px; letter-spacing:0.04em; margin-bottom:14px; }}
    h1 {{ font-size:20px; margin:0 0 10px; color:#ffffff; }}
    p {{ font-size:14px; line-height:1.6; color:#cbd5e1; margin:0 0 16px; }}
    .hint {{ font-size:12.5px; color:#94a3b8; border-top:1px solid #334155; padding-top:12px; margin-top:16px; }}
  </style>
</head>
<body>
  <main class="card" role="alert">
    <div class="badge">MÔI TRƯỜNG PHÁT TRIỂN / REVIEW</div>
    <h1>Môi trường giới hạn quyền truy cập</h1>
    <p>{safe_reason}</p>
    <div class="hint">Nếu bạn là nhân viên sử dụng hệ thống chính thức, vui lòng truy cập <strong>https://tpdholding.vn</strong>.</div>
  </main>
</body>
</html>"""


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @api.model
    def _tp_env_info(self):
        return get_tp_env_payload(self.env)

    @api.model
    def _tp_brand_name(self):
        return BRAND_NAME

    @api.model
    def _tp_release_payload(self):
        return get_client_release_payload(self.env)

    @api.model
    def _tp_is_feature_released(self, feature_key):
        return is_feature_released(self.env, feature_key)

    @api.model
    def _tp_require_feature_released(self, feature_key):
        return require_feature_released(self.env, feature_key)

    @api.model
    def _tp_is_menu_released(self, xmlid):
        return is_menu_xmlid_released(self.env, xmlid)

    @classmethod
    def _pre_dispatch(cls, rule, args):
        from odoo.addons.tp_branding.controllers.external_hardening import enforce_production_canonical_host  # noqa: PLC0415

        enforce_production_canonical_host(request)
        if is_dev_review_env():
            allowed, reason = check_dev_origin_access(request.httprequest)
            if not allowed:
                resp = Response(
                    _render_dev_access_denied_html(reason),
                    status=403,
                    content_type='text/html; charset=utf-8',
                )
                resp.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
                resp.headers['Cache-Control'] = 'private, no-store'
                resp.headers['X-TP-Env'] = 'dev-review'
                exc = HTTPException(description=reason, response=resp)
                raise exc
        return super()._pre_dispatch(rule, args)

    @classmethod
    def _post_dispatch(cls, response):
        super()._post_dispatch(response)
        if response is None or not hasattr(response, 'headers'):
            return
        try:
            env = request.env if (request and getattr(request, 'db', None)) else None
        except Exception:  # noqa: BLE001
            env = None

        info = get_tp_env_payload(env)
        response.headers['X-TP-Env'] = 'dev-review' if info['is_dev_review'] else 'production'
        if info.get('short_sha'):
            response.headers['X-TP-Release'] = info['short_sha']

        path = request.httprequest.path if request and getattr(request, 'httprequest', None) else ''
        # Prevent shared proxies/CDNs from caching authenticated or login pages across users
        is_static_asset = path.startswith(('/web/assets/', '/web/static/')) or (
            path.startswith('/tp_') and '/static/' in path
        )
        if path and not is_static_asset and 'Cache-Control' not in response.headers:
            has_uid = bool(getattr(request, 'session', None) and request.session.uid)
            if has_uid or path in ('/dang-nhap', '/web/login', '/app') or path.startswith('/app/'):
                response.headers['Cache-Control'] = 'private, no-store'

        if info['is_dev_review']:
            response.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
            cd = response.headers.get('Content-Disposition')
            if cd:
                response.headers['Content-Disposition'] = rewrite_export_content_disposition(path, cd)

    def _tp_get_url_route_map(self):
        """Query actual numeric action IDs for all registered XML IDs in this DB."""
        xml_ids = get_all_action_xml_ids()
        if not xml_ids:
            return {'xml_to_id': {}, 'id_to_xml': {}}

        clauses = []
        params = []
        for xid in xml_ids:
            if '.' in xid:
                mod, name = xid.split('.', 1)
                clauses.append("(module = %s AND name = %s)")
                params.extend([mod, name])

        if not clauses:
            return {'xml_to_id': {}, 'id_to_xml': {}}

        query = f"""
            SELECT module || '.' || name, res_id
            FROM ir_model_data
            WHERE {' OR '.join(clauses)}
        """
        self.env.cr.execute(query, tuple(params))
        rows = self.env.cr.fetchall()

        xml_to_id = {r[0]: r[1] for r in rows}
        id_to_xml = {r[1]: r[0] for r in rows}
        return {
            'xml_to_id': xml_to_id,
            'id_to_xml': id_to_xml,
        }

    def session_info(self):
        res = super().session_info()
        try:
            res['tp_action_routes'] = self._tp_get_url_route_map()
        except Exception:  # noqa: BLE001
            res['tp_action_routes'] = {'xml_to_id': {}, 'id_to_xml': {}}
        try:
            res['tp_env'] = self._tp_env_info()
        except Exception:  # noqa: BLE001
            res['tp_env'] = get_tp_env_payload(None)
        try:
            res['tp_release'] = self._tp_release_payload()
        except Exception:  # noqa: BLE001
            res['tp_release'] = get_client_release_payload(None)
        res['tp_brand_name'] = BRAND_NAME
        return res
