# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-EXT-HARDEN-001: Lock auth_signup.invitation_scope to b2b and ensure login rate-limit table."""


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        CREATE TABLE IF NOT EXISTS tp_gioi_han_dang_nhap (
            bucket_key VARCHAR(160) PRIMARY KEY,
            failures INTEGER NOT NULL DEFAULT 0,
            window_start TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
            last_failure TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
            blocked_until TIMESTAMP WITHOUT TIME ZONE
        )
        """
    )
    cr.execute("SELECT id, value FROM ir_config_parameter WHERE key = 'auth_signup.invitation_scope'")
    row = cr.fetchone()
    if row is None:
        cr.execute(
            """
            INSERT INTO ir_config_parameter (key, value, create_uid, create_date, write_uid, write_date)
            VALUES ('auth_signup.invitation_scope', 'b2b', 1, (now() AT TIME ZONE 'utc'), 1, (now() AT TIME ZONE 'utc'))
            """
        )
    elif (row[1] or '').strip().lower() == 'b2c':
        cr.execute(
            """
            UPDATE ir_config_parameter
               SET value = 'b2b',
                   write_date = (now() AT TIME ZONE 'utc')
             WHERE id = %s
            """,
            (row[0],),
        )
