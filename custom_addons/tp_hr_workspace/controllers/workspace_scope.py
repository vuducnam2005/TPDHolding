from odoo import http

from odoo.addons.web.controllers.action import Action


class WorkspaceAction(Action):
    @http.route()
    def load(self, action_id, context=None):
        return super().load(action_id, context=context)
