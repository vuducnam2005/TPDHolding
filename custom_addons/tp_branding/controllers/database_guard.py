# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Hard-block /web/database/* management, backup, drop, and master-password endpoints over HTTP."""
from werkzeug.exceptions import NotFound

from odoo import http
from odoo.addons.web.controllers.database import Database


class TpDatabaseRouteGuard(Database):

    @http.route()
    def selector(self, **kw):
        raise NotFound()

    @http.route()
    def manager(self, **kw):
        raise NotFound()

    @http.route()
    def create(self, master_pwd=None, name=None, lang=None, password=None, **post):
        raise NotFound()

    @http.route()
    def duplicate(self, master_pwd=None, name=None, new_name=None, neutralize_database=False, **kw):
        raise NotFound()

    @http.route()
    def drop(self, master_pwd=None, name=None, **kw):
        raise NotFound()

    @http.route()
    def rename(self, master_pwd=None, name=None, new_name=None, **kw):
        raise NotFound()

    @http.route()
    def backup(self, master_pwd=None, name=None, backup_format='zip', filestore=True, **kw):
        raise NotFound()

    @http.route()
    def restore(self, master_pwd=None, backup_file=None, name=None, copy=False, neutralize_database=False, **kw):
        raise NotFound()

    @http.route()
    def change_password(self, master_pwd=None, master_pwd_new=None, **kw):
        raise NotFound()

    @http.route()
    def list(self, **kw):
        raise NotFound()

    @http.route(
        ['/web/database', '/web/database/<path:subpath>'],
        type='http',
        auth='none',
        methods=['GET', 'POST', 'HEAD', 'PUT', 'DELETE'],
        csrf=False,
        sitemap=False,
    )
    def block_database_routes(self, subpath=None, **kw):
        raise NotFound()
