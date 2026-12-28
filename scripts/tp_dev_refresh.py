"""Guarded DEV/REVIEW database & filestore sanitization, PII anonymization, and review account setup.

IMPORTANT:
- This script NEVER connects to or modifies Production (`tp_tanphat_dev` / `tp-postgres` / port 5433).
- It has NO code path to push DEV data back to Production.
- Must be executed while `tp-dev-odoo` HTTP server is STOPPED (`--no-http --stop-after-init --max-cron-threads=0`).
"""
# ruff: noqa: T201, BLE001, EM101, EM102, PLC0415, COM812, C401
import json
import os
import secrets
import uuid
from pathlib import Path

FORBIDDEN_DB_NAMES = frozenset({'tp_tanphat_dev', 'postgres', 'template0', 'template1'})
FORBIDDEN_DB_HOSTS = frozenset({'tp-postgres'})
FORBIDDEN_DB_PORTS = frozenset({'5433', 5433})
ALLOWED_DEV_DB_NAMES = frozenset({'tp_tanphat_review'})


def assert_safe_dev_target(*, dbname, db_host, db_port, env_mode, filestore_root=''):
    """Raise RuntimeError immediately if any parameter points at Production or an unknown target."""
    clean_db = (dbname or '').strip()
    clean_host = (db_host or '').strip().lower()
    clean_port = str(db_port or '').strip()
    clean_mode = (env_mode or '').strip().lower()
    clean_fs = str(filestore_root or '').strip().lower()

    if not clean_db or clean_db in FORBIDDEN_DB_NAMES or 'prod' in clean_db.lower():
        raise RuntimeError(f'BLOCKED: Refusing to run DEV refresh against protected database "{clean_db}".')
    if clean_db not in ALLOWED_DEV_DB_NAMES:
        raise RuntimeError(f'BLOCKED: Database "{clean_db}" is not in ALLOWED_DEV_DB_NAMES {sorted(ALLOWED_DEV_DB_NAMES)}.')
    if clean_host in FORBIDDEN_DB_HOSTS or 'prod' in clean_host:
        raise RuntimeError(f'BLOCKED: Refusing to run DEV refresh against protected DB host "{clean_host}".')
    if clean_port in FORBIDDEN_DB_PORTS:
        raise RuntimeError(f'BLOCKED: Refusing to run DEV refresh on production DB port "{clean_port}".')
    if clean_mode in ('prod', 'production'):
        raise RuntimeError('BLOCKED: TP_ENV_MODE is production; DEV refresh is strictly forbidden.')
    if 'tanphat-prod' in clean_fs:
        raise RuntimeError(f'BLOCKED: Filestore path "{filestore_root}" points inside TANPHAT-prod.')


def _table_exists(cr, table_name):
    cr.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name=%s",
        [table_name],
    )
    return bool(cr.fetchone())


def _table_columns(cr, table_name):
    cr.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
        [table_name],
    )
    return {r[0] for r in cr.fetchall()}


def run_dev_sanitization_in_odoo(
    env,
    *,
    filestore_root='/var/lib/odoo/filestore',
    accounts_out_path='',
    build_version='dev',
    anonymize_pii=False,
):
    """Isolate and neutralize a cloned DEV/REVIEW database from Production.

    By default (``anonymize_pii=False``, DEC-077 updated 2026-12-05), keeps an exact mirror of
    business records, employee profiles, attachments/filestore, and user accounts/passwords
    while rotating DB identity/sessions and neutralizing all external side effects (SMTP, ENTI,
    AI, webhooks, push, crons). Pass ``anonymize_pii=True`` when synthetic/anonymized data is needed.
    """
    from odoo.tools import config

    dbname = env.cr.dbname
    assert_safe_dev_target(
        dbname=dbname,
        db_host=config.get('db_host') or '',
        db_port=config.get('db_port') or '',
        env_mode=os.environ.get('TP_ENV_MODE') or 'dev_review',
        filestore_root=filestore_root,
    )

    cr = env.cr
    summary = {
        'dbname': dbname,
        'mode': 'anonymized' if anonymize_pii else 'mirror_isolated',
    }

    # 1. Rotate database identity & enforce DEV/REVIEW config parameters
    Param = env['ir.config_parameter'].sudo()
    set_cfg = getattr(Param, 'set_str', None) or getattr(Param, 'set_param')
    set_cfg('database.is_neutralized', 'True')
    set_cfg('database.secret', secrets.token_urlsafe(36))
    set_cfg('database.uuid', str(uuid.uuid4()))
    set_cfg('web.base.url', 'http://127.0.0.1:8079')
    set_cfg('web.base.url.freeze', 'True')
    set_cfg('tp_env.mode', 'dev_review')
    set_cfg('tp_env.build_version', build_version)
    set_cfg('tp_hr_attendance.enti_neutralized', 'True')
    set_cfg('tp_ai.enabled', 'False')
    set_cfg('tp_ai.neutralized', 'True')
    set_cfg('tp_personal_tools.gcal_neutralized', 'True')

    for secret_key in (
        'tp_hr_attendance.enti_phone',
        'tp_hr_attendance.enti_password',
        'tp_hr_attendance.enti_app_key',
        'tp_ai.api_key',
        'tp_personal_tools.gcal_refresh_token',
        'tp_personal_tools.gcal_client_secret',
        'tp_personal_tools.gcal_oauth_json',
        'google_calendar_client_id',
        'google_calendar_client_secret',
        'google_calendar_token',
        'google_calendar_rtoken',
        'mail.web_push_vapid_private_key',
        'mail.web_push_vapid_public_key',
        'mail.sfu_server_key',
    ):
        Param.search([('key', '=', secret_key)]).unlink()

    # 2. Wipe copied active web sessions, origin-bound passkeys, API keys & outbound mail/calendar queues
    always_clear_tables = (
        'tp_phien_dang_nhap_hieu_luc',
        'tp_user_active_session',  # before DB-VN-RENAME-001
        'auth_passkey_key',
        'res_users_apikeys',
        'mail_mail',
        'tp_hang_doi_google_calendar',
    )
    extra_anon_tables = (
        'tp_tin_nhan_tro_ly_ai',
        'tp_hoi_thoai_tro_ly_ai',
        'tp_nhat_ky_tro_ly_ai',
        'tp_ai_message',  # before DB-VN-RENAME-001
        'tp_ai_conversation',
        'tp_ai_audit_log',
    )
    for tbl in always_clear_tables + (extra_anon_tables if anonymize_pii else ()):
        if _table_exists(cr, tbl):
            cr.execute(f'DELETE FROM "{tbl}"')

    if anonymize_pii:
        if _table_exists(cr, 'auth_totp_device'):
            cr.execute('DELETE FROM "auth_totp_device"')
        if 'totp_secret' in _table_columns(cr, 'res_users'):
            cr.execute('UPDATE res_users SET totp_secret = NULL WHERE totp_secret IS NOT NULL')

    # 3. Disable outbound mail servers, webhooks, external crons, and ENTI live sources
    if _table_exists(cr, 'ir_mail_server'):
        cr.execute('UPDATE ir_mail_server SET active = false, smtp_user = NULL, smtp_pass = NULL')
        cr.execute(
            """
            INSERT INTO ir_mail_server (name, smtp_port, smtp_host, smtp_encryption, active, smtp_authentication)
            SELECT 'dev-review-sink', 9, '127.0.0.1', 'none', true, 'login'
            WHERE NOT EXISTS (SELECT 1 FROM ir_mail_server WHERE name = 'dev-review-sink')
            """
        )
    if _table_exists(cr, 'ir_act_server') and 'webhook_url' in _table_columns(cr, 'ir_act_server'):
        cr.execute("UPDATE ir_act_server SET webhook_url = 'http://127.0.0.1:9/disabled-dev-webhook' WHERE webhook_url IS NOT NULL")

    for source_table in ('tp_nguon_cham_cong', 'tp_hr_attendance_source'):  # new, pre-DB-VN-RENAME-001
        if _table_exists(cr, source_table):
            cr.execute(f"UPDATE {source_table} SET live_enabled = false, state = 'paused', credential_ref = NULL")

    if _table_exists(cr, 'calendar_event') and 'tp_gcal_event_id' in _table_columns(cr, 'calendar_event'):
        cr.execute(
            """
            UPDATE calendar_event
               SET tp_gcal_event_id = NULL,
                   tp_gcal_sync_state = 'none',
                   tp_gcal_last_error = NULL,
                   tp_gcal_recipient_count = 0
             WHERE tp_gcal_event_id IS NOT NULL
                OR COALESCE(tp_gcal_sync_state, 'none') != 'none'
                OR tp_gcal_last_error IS NOT NULL
            """
        )

    cr.execute(
        """
        UPDATE ir_cron
           SET active = false
         WHERE id NOT IN (
               SELECT res_id FROM ir_model_data
                WHERE model = 'ir.cron' AND module = 'base' AND name = 'autovacuum_job'
         )
        """
    )

    if not anonymize_pii:
        cr.execute('SELECT count(*) FROM hr_employee')
        summary['preserved_employees'] = cr.fetchone()[0]
        cr.execute('SELECT count(*) FROM res_users WHERE active = true')
        summary['preserved_active_users'] = cr.fetchone()[0]
        cr.execute('SELECT count(*) FROM ir_attachment')
        summary['preserved_attachments'] = cr.fetchone()[0]
        summary['scrubbed_attachments'] = 0
        summary['anonymized_employees'] = 0
        env.invalidate_all()
        cr.commit()
        return summary

    # 4. Scrub personal employee photos, user/partner avatars (non-company), ENTI images & HR contract files
    company_partner_ids = set(
        r[0] for r in (cr.execute('SELECT partner_id FROM res_company WHERE partner_id IS NOT NULL') or cr.fetchall())
    )
    for image_table in ('tp_anh_nhan_vien_may_cham_cong', 'tp_hr_attendance_enti_employee_image', 'tp_anh_khuon_mat_bao_ve'):
        if _table_exists(cr, image_table):
            cr.execute(f'DELETE FROM {image_table}')
    if _table_exists(cr, 'tp_du_lieu_khuon_mat'):
        cr.execute("UPDATE tp_du_lieu_khuon_mat SET has_stored_photo = false, photo_sha256 = NULL, sync_state = 'unverified'")
    if _table_exists(cr, 'tp_tac_vu_khuon_mat'):
        cr.execute("UPDATE tp_tac_vu_khuon_mat SET state = 'cancelled' WHERE state IN ('queued', 'sent', 'device_acked', 'verifying')")
    for contract_table in ('tp_hop_dong_nhan_su', 'tp_hr_contract_document'):  # new, pre-DB-VN-RENAME-001
        if _table_exists(cr, contract_table):
            if _table_exists(cr, 'hr_version') and 'tp_contract_document_id' in _table_columns(cr, 'hr_version'):
                cr.execute('UPDATE hr_version SET tp_contract_document_id = NULL WHERE tp_contract_document_id IS NOT NULL')
            cr.execute(f'DELETE FROM {contract_table}')

    cr.execute(
        """
        SELECT id, store_fname
          FROM ir_attachment
         WHERE res_model IN ('hr.employee', 'hr.employee.public', 'tp.hr.attendance.enti.employee.image', 'tp.hr.attendance.face.blob', 'tp.hr.attendance.face.profile', 'tp.hr.contract.document')
            OR (res_model IN ('res.users', 'res.partner') AND res_field LIKE 'image_%%'
                AND (res_model != 'res.partner' OR res_id != ALL(%s)))
        """,
        [list(company_partner_ids) or [0]],
    )
    removed_atts = cr.fetchall()
    removed_att_ids = [r[0] for r in removed_atts]
    candidate_fnames = {r[1] for r in removed_atts if r[1]}
    if removed_att_ids:
        cr.execute('UPDATE ir_attachment SET original_id = NULL WHERE original_id = ANY(%s)', [removed_att_ids])
        if _table_exists(cr, 'hr_employee') and 'message_main_attachment_id' in _table_columns(cr, 'hr_employee'):
            cr.execute('UPDATE hr_employee SET message_main_attachment_id = NULL WHERE message_main_attachment_id = ANY(%s)', [removed_att_ids])
        if _table_exists(cr, 'hr_employee_skill') and 'tp_attachment_id' in _table_columns(cr, 'hr_employee_skill'):
            cr.execute('UPDATE hr_employee_skill SET tp_attachment_id = NULL WHERE tp_attachment_id = ANY(%s)', [removed_att_ids])
        if _table_exists(cr, 'message_attachment_rel'):
            cr.execute('DELETE FROM message_attachment_rel WHERE attachment_id = ANY(%s)', [removed_att_ids])
        cr.execute('DELETE FROM ir_attachment WHERE id = ANY(%s)', [removed_att_ids])

    # Remove blob files on DEV filestore only if no remaining ir_attachment references them
    deleted_blobs = 0
    db_fs_dir = Path(filestore_root) / dbname
    if candidate_fnames and db_fs_dir.is_dir():
        cr.execute('SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname = ANY(%s)', [list(candidate_fnames)])
        still_used = {r[0] for r in cr.fetchall()}
        for rel in candidate_fnames - still_used:
            target_file = (db_fs_dir / rel).resolve()
            if str(target_file).startswith(str(db_fs_dir.resolve())) and target_file.is_file():
                target_file.unlink()
                deleted_blobs += 1
    summary['scrubbed_attachments'] = len(removed_att_ids)
    summary['deleted_filestore_blobs'] = deleted_blobs

    # 5. Anonymize employee PII, wages, CCCD, private addresses, bank accounts & ENTI mapping PII
    emp_cols = _table_columns(cr, 'hr_employee')
    cr.execute('SELECT id, coalesce(tp_employee_code, \'\'), user_id, work_contact_id FROM hr_employee ORDER BY id')
    emp_rows = cr.fetchall()
    emp_partner_map = {}
    emp_user_map = {}
    for emp_id, emp_code, user_id, contact_id in emp_rows:
        tag = emp_code.strip() if emp_code and emp_code.strip() else f'NV{emp_id:03d}'
        anon_name = f'Nhân sự thử nghiệm {tag}'
        anon_email = f'{tag.lower()}@dev-review.invalid'
        anon_phone = f'090000{emp_id:04d}'
        sets = ['name = %s', 'work_email = %s', 'work_phone = %s']
        vals = [anon_name, anon_email, anon_phone]
        for nul_col in ('mobile_phone', 'private_email', 'private_phone', 'place_of_birth', 'emergency_contact', 'emergency_phone'):
            if nul_col in emp_cols:
                sets.append(f'{nul_col} = NULL')
        if 'birthday' in emp_cols:
            sets.append("birthday = '1990-01-01'")
        vals.append(emp_id)
        cr.execute(f'UPDATE hr_employee SET {", ".join(sets)} WHERE id = %s', vals)
        if contact_id and contact_id not in company_partner_ids:
            emp_partner_map[contact_id] = (anon_name, anon_email, anon_phone)
        if user_id:
            emp_user_map[user_id] = (anon_name, anon_email)

    if _table_exists(cr, 'hr_version'):
        ver_cols = _table_columns(cr, 'hr_version')
        ver_sets = []
        for nul_col in ('identification_id', 'private_street', 'private_street2', 'private_city', 'private_zip'):
            if nul_col in ver_cols:
                ver_sets.append(f'{nul_col} = NULL')
        if 'wage' in ver_cols:
            ver_sets.append('wage = 0')
        if 'tp_wage_confirmed' in ver_cols:
            ver_sets.append('tp_wage_confirmed = false')
        if ver_sets:
            cr.execute(f'UPDATE hr_version SET {", ".join(ver_sets)}')

    # Anonymize non-company partners
    partner_cols = _table_columns(cr, 'res_partner')
    cr.execute('SELECT id FROM res_partner WHERE id != ALL(%s)', [list(company_partner_ids) or [0]])
    for (pid,) in cr.fetchall():
        if pid in emp_partner_map:
            pname, pemail, pphone = emp_partner_map[pid]
        else:
            pname, pemail, pphone = (f'Liên hệ thử nghiệm #{pid}', f'partner.{pid}@dev-review.invalid', None)
        psets = ['name = %s', 'email = %s', 'phone = %s']
        pvals = [pname, pemail, pphone]
        if 'complete_name' in partner_cols:
            psets.append('complete_name = %s')
            pvals.append(pname)
        if 'email_normalized' in partner_cols:
            psets.append('email_normalized = %s')
            pvals.append(pemail)
        for nul_col in ('street', 'street2', 'city', 'zip', 'vat'):
            if nul_col in partner_cols:
                psets.append(f'{nul_col} = NULL')
        pvals.append(pid)
        cr.execute(f'UPDATE res_partner SET {", ".join(psets)} WHERE id = %s', pvals)

    if _table_exists(cr, 'res_partner_bank'):
        cr.execute(
            """
            UPDATE res_partner_bank
               SET account_number = '000000' || id::text,
                   sanitized_account_number = '000000' || id::text,
                   holder_name = 'Tài khoản thử nghiệm #' || id::text,
                   note = NULL
             WHERE partner_id != ALL(%s)
            """,
            [list(company_partner_ids) or [0]],
        )

    if _table_exists(cr, 'tp_hr_attendance_enti_mapping'):
        mcols = _table_columns(cr, 'tp_hr_attendance_enti_mapping')
        msets = []
        for col, expr in (
            ('enti_name', "'Nhân sự ENTI thử nghiệm #' || id::text"),
            ('enti_phone', 'NULL'),
            ('enti_email', 'NULL'),
            ('raw_json', 'NULL'),
            ('metadata_json', 'NULL'),
        ):
            if col in mcols:
                msets.append(f'{col} = {expr}')
        if msets:
            cr.execute(f'UPDATE tp_hr_attendance_enti_mapping SET {", ".join(msets)}')

    summary['anonymized_employees'] = len(emp_rows)

    # 6. Clear ALL copied production user passwords so real employee credentials do not exist in DEV
    cr.execute('UPDATE res_users SET password = NULL')

    env.invalidate_all()

    # 7. Provision dedicated DEV/REVIEW role accounts (Supreme Admin password reset + 4 test accounts)
    supreme = env.ref('base.user_admin').sudo()
    sup_env = env(user=supreme.id, su=True)
    Users = sup_env['res.users']
    Employees = sup_env['hr.employee']
    Departments = sup_env['hr.department']
    company = sup_env.ref('base.main_company')

    def _gen_pw():
        return 'TpDev!' + secrets.token_urlsafe(12)

    # Preserve existing review passwords if refreshing, else generate fresh strong ones
    existing_creds = {}
    if accounts_out_path and Path(accounts_out_path).is_file():
        try:
            loaded = json.loads(Path(accounts_out_path).read_text(encoding='utf-8'))
            existing_creds = {a['login']: a['password'] for a in loaded.get('accounts', []) if a.get('login') and a.get('password')}
        except Exception:
            existing_creds = {}

    supreme_pw = existing_creds.get(supreme.login) or _gen_pw()
    supreme.with_user(supreme).sudo().write({'password': supreme_pw})

    # Pick or create a clean department for manager + staff review flows
    dept = Departments.search([('company_id', '=', company.id), ('active', '=', True)], order='id', limit=1)
    if not dept:
        dept = Departments.create({'name': 'Phòng Kỹ thuật (DEV)', 'company_id': company.id})

    base_user_group = sup_env.ref('base.group_user')

    def _ensure_review_actor(login, full_name, code, job_title):
        pw = existing_creds.get(login) or _gen_pw()
        user = Users.with_context(active_test=False).search([('login', '=', login)], limit=1)
        if not user:
            user = Users.with_context(no_reset_password=True, mail_create_nosubscribe=True).create({
                'name': full_name,
                'login': login,
                'email': f'{login}@dev-review.invalid',
                'company_id': company.id,
                'company_ids': [(6, 0, [company.id])],
                'group_ids': [(6, 0, [base_user_group.id])],
                'notification_type': 'inbox',
                'lang': 'vi_VN',
                'active': True,
            })
        else:
            user.write({
                'name': full_name,
                'active': True,
                'notification_type': 'inbox',
                'company_ids': [(4, company.id)],
            })
        user.write({'password': pw})

        emp = Employees.with_context(active_test=False).search([('user_id', '=', user.id), ('company_id', '=', company.id)], limit=1)
        if not emp:
            emp = Employees.create({
                'name': full_name,
                'tp_employee_code': code,
                'user_id': user.id,
                'company_id': company.id,
                'department_id': dept.id,
                'job_title': job_title,
                'work_email': f'{login}@dev-review.invalid',
            })
        else:
            emp.write({'name': full_name, 'department_id': dept.id, 'job_title': job_title, 'active': True})
        return user, emp, pw

    u_sys, e_sys, pw_sys = _ensure_review_actor('dev.sysadmin', 'Review Admin Hệ Thống', 'TP901', 'Quản trị hệ thống (Review)')
    u_adm, e_adm, pw_adm = _ensure_review_actor('dev.admin', 'Review Admin Nghiệp Vụ', 'TP902', 'Quản trị nghiệp vụ (Review)')
    u_mgr, e_mgr, pw_mgr = _ensure_review_actor('dev.manager', 'Review Trưởng Phòng', 'TP903', 'Trưởng phòng (Review)')
    u_stf, e_stf, pw_stf = _ensure_review_actor('dev.staff', 'Review Nhân Viên', 'TP904', 'Chuyên viên (Review)')

    dept.write({'manager_id': e_mgr.id})
    e_stf.write({'parent_id': e_mgr.id})

    # Apply official tp.admin.delegation grants as Supreme Admin so all capability hooks & groups match real runtime
    Delegation = env['tp.admin.delegation'].with_user(supreme).with_company(company)
    for target_emp, level, reason in (
        (e_sys, 'system_admin', 'Cấp tài khoản review Admin hệ thống cho môi trường DEV/REVIEW'),
        (e_adm, 'admin', 'Cấp tài khoản review Admin nghiệp vụ cho môi trường DEV/REVIEW'),
    ):
        live = env['tp.admin.delegation'].sudo().search([('user_id', '=', target_emp.user_id.id), ('state', '=', 'active')], limit=1)
        if not live:
            Delegation._change(
                target_emp.user_id,
                company,
                'grant',
                reason,
                admin_level=level,
                source='dev_refresh',
            )

    accounts_payload = {
        'environment': 'dev_review',
        'url': 'http://127.0.0.1:8079',
        'database': dbname,
        'note': 'DEV/REVIEW isolated accounts only. NEVER valid on Production.',
        'accounts': [
            {'role': 'supreme_admin', 'login': supreme.login, 'password': supreme_pw},
            {'role': 'system_admin', 'login': u_sys.login, 'password': pw_sys, 'employee_code': 'TP901'},
            {'role': 'admin', 'login': u_adm.login, 'password': pw_adm, 'employee_code': 'TP902'},
            {'role': 'department_manager', 'login': u_mgr.login, 'password': pw_mgr, 'employee_code': 'TP903', 'department': dept.name},
            {'role': 'staff', 'login': u_stf.login, 'password': pw_stf, 'employee_code': 'TP904', 'department': dept.name},
        ],
    }
    if accounts_out_path:
        out_p = Path(accounts_out_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(accounts_payload, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        try:
            os.chmod(out_p, 0o600)
        except OSError:
            pass

    cr.commit()
    summary['review_accounts_ready'] = [a['login'] for a in accounts_payload['accounts']]
    return summary
