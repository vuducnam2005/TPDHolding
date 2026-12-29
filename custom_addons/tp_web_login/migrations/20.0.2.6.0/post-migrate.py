# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""AUTH-RESET-REQUEST-001: Ensure auth_signup.reset_password is enabled so /quen-mat-khau is always accessible."""


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT id, value FROM ir_config_parameter WHERE key = 'auth_signup.reset_password'")
    row = cr.fetchone()
    if row is None:
        cr.execute(
            """
            INSERT INTO ir_config_parameter (key, value, create_uid, create_date, write_uid, write_date)
            VALUES ('auth_signup.reset_password', 'True', 1, (now() AT TIME ZONE 'utc'), 1, (now() AT TIME ZONE 'utc'))
            """,
        )
    elif (row[1] or '').strip().lower() not in ('true', '1'):
        cr.execute(
            """
            UPDATE ir_config_parameter
               SET value = 'True',
                   write_date = (now() AT TIME ZONE 'utc')
             WHERE id = %s
            """,
            (row[0],),
        )
