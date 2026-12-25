# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
from odoo.http import Controller, request, route
from odoo.http.stream import content_disposition

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FILTER_KEYS = (
    "period", "date", "scope", "category", "status", "department_id", "room_id", "host_id", "mine", "q",
)


class ScheduleExport(Controller):
    @route("/tp_personal_tools/schedule/export", type="http", auth="user", methods=["POST"], readonly=True)
    def export(self, **kwargs):
        """Official schedule as Excel, built with the caller's own rights (private slots stay masked)."""
        params = {key: kwargs[key] for key in FILTER_KEYS if kwargs.get(key)}
        name, content = request.env["calendar.event"]._tp_schedule_export_xlsx(params)
        return request.make_response(
            content,
            headers=[
                ("Content-Type", XLSX),
                ("Content-Disposition", content_disposition(name)),
                ("Cache-Control", "private, no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ],
        )
