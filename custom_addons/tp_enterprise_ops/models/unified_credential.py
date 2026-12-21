# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""J2: Unified Practicing Certificate on canonical hr.employee.skill."""
from datetime import timedelta

from odoo import api, fields, models


class HrEmployeeSkillPracticingCert(models.Model):
    _inherit = 'hr.employee.skill'

    tp_certificate_no = fields.Char(string='Số hiệu chứng chỉ hành nghề', index=True)
    tp_issuer_org = fields.Char(string='Cơ quan cấp chứng chỉ')
    tp_scope_of_practice = fields.Char(string='Lĩnh vực & Hạng hành nghề (Hạng I / II / III)')
    tp_valid_from = fields.Date(string='Ngày cấp')
    tp_valid_to = fields.Date(string='Ngày hết hạn', index=True)
    tp_expiry_state = fields.Selection(
        [
            ('unlimited', 'Không thời hạn / Chưa khai hạn'),
            ('valid', 'Còn hiệu lực'),
            ('expiring_soon', 'Sắp hết hạn (≤ 45 ngày)'),
            ('expired', 'Đã hết hạn'),
        ],
        compute='_compute_tp_expiry_state',
        store=True,
        string='Tình trạng hiệu lực',
    )
    tp_attachment_id = fields.Many2one('ir.attachment', string='Tệp scan chứng chỉ (ACL)', ondelete='set null')

    @api.depends('tp_valid_to')
    def _compute_tp_expiry_state(self):
        today = fields.Date.context_today(self)
        soon = today + timedelta(days=45)
        for rec in self:
            if not rec.tp_valid_to:
                rec.tp_expiry_state = 'unlimited'
            elif rec.tp_valid_to < today:
                rec.tp_expiry_state = 'expired'
            elif rec.tp_valid_to <= soon:
                rec.tp_expiry_state = 'expiring_soon'
            else:
                rec.tp_expiry_state = 'valid'
