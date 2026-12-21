"""Full System Administrators use native platform rights across all departments (DEC-053)."""
from odoo import api, models
from odoo.fields import Domain


def other_domain(env, company_field, department_fields):
    return Domain.FALSE


def other_project(project, department=None, user=None, lock=False):
    return False


class Project(models.Model):
    _inherit = 'project.project'

    @api.model
    def _tp_delegated_domain(self):
        return Domain.FALSE
