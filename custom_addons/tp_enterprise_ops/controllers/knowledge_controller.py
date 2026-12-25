# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Session- and RBAC-verified controller for viewing/downloading published company policy documents."""
from odoo import http
from odoo.exceptions import AccessError
from odoo.http import request
from odoo.http.stream import content_disposition


class TpEnterpriseKnowledgeController(http.Controller):
    @http.route(
        '/tp_enterprise_ops/knowledge/doc/<int:doc_id>/file',
        type='http',
        auth='user',
        methods=['GET'],
    )
    def view_knowledge_file(self, doc_id, download=False, **kw):
        user = request.env.user
        if not user or user._is_public() or user.share:
            return request.not_found()
        doc = request.env['tp.ai.knowledge.doc'].browse(doc_id).exists()
        if not doc or doc.company_id.id not in request.env.companies.ids:
            return request.not_found()
        try:
            doc.check_access('read')
        except AccessError:
            return request.not_found()

        can_manage = doc._tp_can_manage_knowledge(doc.company_id)
        if not can_manage and (doc.state != 'published' or doc.visibility_scope != 'company_ai'):
            return request.not_found()

        att = doc.source_attachment_id.sudo() if doc.source_attachment_id else False
        if not att or not att.exists():
            return request.not_found()

        raw_val = att.raw
        if hasattr(raw_val, 'content'):
            raw = raw_val.content or b''
        elif isinstance(raw_val, (bytes, bytearray, memoryview)):
            raw = bytes(raw_val)
        else:
            raw = b''
        is_verified_pdf = raw[:5] == b'%PDF-' and (att.mimetype or doc.source_mimetype or '').lower() == 'application/pdf'
        want_download = str(download).lower() in ('1', 'true', 'yes') or not is_verified_pdf
        disposition_type = 'attachment' if want_download else 'inline'
        fname = att.name or doc.source_filename or f'{doc.code}.pdf'
        headers = [
            ('Content-Type', 'application/pdf' if is_verified_pdf else 'application/octet-stream'),
            ('Content-Length', str(len(raw))),
            ('Content-Disposition', content_disposition(fname, disposition_type=disposition_type)),
            ('X-Content-Type-Options', 'nosniff'),
            ('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; sandbox"),
            ('Cache-Control', 'private, no-store'),
        ]
        return request.make_response(raw, headers=headers)
