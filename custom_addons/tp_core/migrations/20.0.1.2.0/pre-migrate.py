# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""KD-PRUNE-001 (DEC-094): completely retire and prune tp_kd_workspace schema & metadata.

Runs inside tp_core pre-migrate before downstream modules reload so a single-command
``odoo-bin -u tp_core,...`` removes all 41 KH-KD tables, 20 exclusive kd_* columns on
shared tables, and 100% of tp_kd_workspace ORM/UI/module metadata with zero blind
``DROP ... CASCADE`` and zero loss of surviving user permissions or HR/CRM data.

Preserved 100%:
- Shared Department Head ledger ``tp.kd.department.role`` & ``tp.kd.department.role.event``
  (tables ``tp_trach_nhiem_phong_kinh_doanh`` & ``tp_lich_su_trach_nhiem_phong_kinh_doanh``).
- Project assignments & grants (``tp_phan_cong_du_an``, ``tp_quyen_du_an``).
- CRM (``tp_partner``, ``crm``, ``tp_crm_project_bridge``) and ``tp_contract``.
- Real HR department, employees, accounts, attendance, face data, requests, and equipment.
- Surviving implied groups (``tp_core.group_user``, ``base.group_user``,
  ``base.group_allow_export``, ``tp_partner.group_partner_editor``) for any user whose
  direct membership previously came through ``tp_kd_workspace.group_scoped_staff``.
"""
import logging

_logger = logging.getLogger(__name__)

TAG = "KD-PRUNE-001"
KD_MODULE = "tp_kd_workspace"

PROTECTED_SHARED_MODELS = (
    "tp.kd.department.role",
    "tp.kd.department.role.event",
    "tp.project.assignment",
    "tp.project.grant",
)

PROTECTED_SHARED_TABLES = (
    "tp_trach_nhiem_phong_kinh_doanh",
    "tp_lich_su_trach_nhiem_phong_kinh_doanh",
    "tp_phan_cong_du_an",
    "tp_quyen_du_an",
)

KD_MODELS_TO_REMOVE = (
    "tp.acceptance",
    "tp.acceptance.amount",
    "tp.acceptance.event",
    "tp.acceptance.event.amount",
    "tp.allocation",
    "tp.allocation.amount",
    "tp.allocation.event",
    "tp.allocation.event.amount",
    "tp.bid.package",
    "tp.bid.package.amount",
    "tp.credential",
    "tp.credential.event",
    "tp.kd.amount.mixin",
    "tp.kd.dataset",
    "tp.kd.dataset.entry",
    "tp.kd.document",
    "tp.kd.event.mixin",
    "tp.kd.grant",
    "tp.kd.head.command",
    "tp.kd.head.event",
    "tp.kd.opportunity.money",
    "tp.kd.overview",
    "tp.kd.report.center",
    "tp.kd.review.document",
    "tp.kd.transition",
    "tp.obligation",
    "tp.obligation.event",
    "tp.payment.request",
    "tp.payment.request.amount",
    "tp.payment.request.event",
    "tp.payment.request.event.amount",
    "tp.periodic.plan",
    "tp.periodic.plan.amount",
    "tp.periodic.plan.event",
    "tp.periodic.plan.event.amount",
    "tp.production",
    "tp.production.amount",
    "tp.production.event",
    "tp.production.event.amount",
    "tp.project.command",
    "tp.project.participation",
    "tp.project.perspective",
    "tp.project.update",
    "tp.task.command",
    "tp.task.update",
)

TRANSIENT_OR_SYNTHETIC_KD_TABLES = frozenset({
    "tp_tam_tong_quan_kinh_doanh",
    "tp_tam_bao_cao_kinh_doanh",
    "tp_tam_dieu_hanh_phong_kinh_doanh",
    "tp_tam_chuyen_trang_thai_kinh_doanh",
    "tp_tam_gia_tri_co_hoi_kinh_doanh",
    "tp_tam_tong_quan_du_an",
    "tp_tam_cap_nhat_du_an",
    "tp_tam_cap_nhat_cong_viec",
    "tp_bo_du_lieu_mau_kinh_doanh",
    "tp_ban_ghi_du_lieu_mau_kinh_doanh",
})

# Exact 41 live KH-KD tables + 3 legacy dataset/relation tables if present on older DBs.
KD_TABLES_TO_DROP = (
    "tp_tam_tong_quan_kinh_doanh",
    "tp_tam_bao_cao_kinh_doanh",
    "tp_quyen_kinh_doanh",
    "tp_ho_so_kinh_doanh",
    "tp_lich_su_dieu_hanh_phong_kinh_doanh",
    "tp_tam_dieu_hanh_phong_kinh_doanh",
    "tp_tam_chuyen_trang_thai_kinh_doanh",
    "tp_tam_gia_tri_co_hoi_kinh_doanh",
    "tp_goi_thau",
    "tp_gia_tri_goi_thau",
    "tp_giao_khoan",
    "tp_gia_tri_giao_khoan",
    "tp_lich_su_giao_khoan",
    "tp_gia_tri_lich_su_giao_khoan",
    "tp_san_luong",
    "tp_gia_tri_san_luong",
    "tp_lich_su_san_luong",
    "tp_gia_tri_lich_su_san_luong",
    "tp_nghiem_thu",
    "tp_gia_tri_nghiem_thu",
    "tp_lich_su_nghiem_thu",
    "tp_gia_tri_lich_su_nghiem_thu",
    "tp_de_nghi_thanh_toan",
    "tp_gia_tri_de_nghi_thanh_toan",
    "tp_lich_su_de_nghi_thanh_toan",
    "tp_gia_tri_lich_su_de_nghi_thanh_toan",
    "tp_ke_hoach_dinh_ky",
    "tp_gia_tri_ke_hoach_dinh_ky",
    "tp_lich_su_ke_hoach_dinh_ky",
    "tp_gia_tri_lich_su_ke_hoach_dinh_ky",
    "tp_ho_so_nang_luc",
    "tp_lich_su_ho_so_nang_luc",
    "tp_nghia_vu_ho_so",
    "tp_lich_su_nghia_vu_ho_so",
    "tp_ben_tham_gia_du_an",
    "tp_nhat_ky_du_an",
    "tp_lich_su_cong_viec",
    "tp_tam_tong_quan_du_an",
    "tp_tam_cap_nhat_du_an",
    "tp_tam_cap_nhat_cong_viec",
    "tp_lk_co_hoi_ho_so_nang_luc",
    "tp_lk_cong_viec_nguoi_thuc_hien_kd",
    "tp_ban_ghi_du_lieu_mau_kinh_doanh",
    "tp_bo_du_lieu_mau_kinh_doanh",
)

# Exact 20 exclusive kd_* columns on shared standard tables (kd_package_id first to drop FK to tp_goi_thau).
KD_COLUMNS_TO_DROP = (
    ("crm_lead", "kd_package_id"),
    ("crm_lead", "kd_bid_state"),
    ("crm_lead", "kd_checklist"),
    ("crm_lead", "kd_deadline"),
    ("crm_lead", "kd_head_version"),
    ("crm_lead", "kd_receipt"),
    ("crm_lead", "kd_route"),
    ("crm_lead", "kd_scope"),
    ("crm_lead", "kd_source"),
    ("crm_team", "kd_department_id"),
    ("ir_attachment", "kd_head_archived"),
    ("project_project", "kd_deadline"),
    ("project_project", "kd_investor_id"),
    ("project_project", "kd_lifecycle"),
    ("project_project", "kd_scope"),
    ("project_project", "kd_version"),
    ("project_task", "kd_command_version"),
    ("project_task", "kd_contract_id"),
    ("project_task", "kd_deliverable"),
    ("project_task", "kd_responsible_id"),
)

assert not (set(KD_MODELS_TO_REMOVE) & set(PROTECTED_SHARED_MODELS))
assert not (set(KD_TABLES_TO_DROP) & set(PROTECTED_SHARED_TABLES))


def _q(ident):
    return '"' + ident.replace('"', '""') + '"'


def _table_exists(cr, name):
    cr.execute("SELECT to_regclass(%s) IS NOT NULL", [name])
    return bool(cr.fetchone()[0])


def _column_exists(cr, table, column):
    cr.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s",
        [table, column],
    )
    return bool(cr.fetchone())


def _delete_tree_leaves_first(cr, table, parent_col, ids):
    remaining = set(ids)
    while remaining:
        cr.execute(
            f"DELETE FROM {_q(table)} t "
            f"WHERE t.id = ANY(%s) "
            f"AND NOT EXISTS (SELECT 1 FROM {_q(table)} c WHERE c.{_q(parent_col)} = t.id) "
            f"RETURNING t.id",
            [list(remaining)],
        )
        deleted = {r[0] for r in cr.fetchall()}
        if not deleted:
            raise RuntimeError(f"{TAG}: cyclic or external child rows prevented deleting {table} ids={sorted(remaining)}")
        remaining -= deleted


def migrate(cr, version):
    if not version:
        return

    cr.execute("SET LOCAL lock_timeout = '30s'")

    # ------------------------------------------------------------------
    # 1. Preserve surviving implied permissions for users holding group_scoped_staff
    # ------------------------------------------------------------------
    cr.execute(
        "SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'res.groups'",
        [KD_MODULE],
    )
    kd_gids = sorted({r[0] for r in cr.fetchall()})
    preserved_links = 0
    if kd_gids:
        cr.execute(
            """
            WITH RECURSIVE implied(hid) AS (
                SELECT hid FROM res_groups_implied_rel WHERE gid = ANY(%s)
                UNION
                SELECT r.hid FROM res_groups_implied_rel r JOIN implied i ON r.gid = i.hid
            )
            SELECT DISTINCT hid FROM implied WHERE NOT (hid = ANY(%s))
            """,
            [kd_gids, kd_gids],
        )
        surviving_hids = sorted({r[0] for r in cr.fetchall()})
        cr.execute("SELECT DISTINCT uid FROM res_groups_users_rel WHERE gid = ANY(%s)", [kd_gids])
        affected_uids = sorted({r[0] for r in cr.fetchall()})
        for uid in affected_uids:
            for hid in surviving_hids:
                cr.execute(
                    "INSERT INTO res_groups_users_rel (gid, uid) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    [hid, uid],
                )
                preserved_links += cr.rowcount
        _logger.info(
            "%s: preserved %d direct surviving group links across %d user(s) from kd_gids=%s -> surviving_hids=%s",
            TAG, preserved_links, len(affected_uids), kd_gids, surviving_hids,
        )

    # ------------------------------------------------------------------
    # 2. Safety gate: verify 0 persistent business rows & 0 persistent attachments
    # ------------------------------------------------------------------
    existing_kd_tables = [t for t in KD_TABLES_TO_DROP if _table_exists(cr, t)]
    if "tp_bo_du_lieu_mau_kinh_doanh" in existing_kd_tables:
        cr.execute('SELECT namespace FROM "tp_bo_du_lieu_mau_kinh_doanh"')
        sample_ns = [r[0] for r in cr.fetchall() if r[0]]
        if sample_ns:
            cr.execute("DELETE FROM ir_model_data WHERE module = ANY(%s)", [sample_ns])
            _logger.info("%s: cleaned %d legacy sample dataset xmlids (%s)", TAG, cr.rowcount, sample_ns)

    non_empty_business = {}
    for tbl in existing_kd_tables:
        if tbl in TRANSIENT_OR_SYNTHETIC_KD_TABLES:
            continue
        cr.execute(f"SELECT count(*) FROM {_q(tbl)}")
        cnt = cr.fetchone()[0]
        if cnt:
            non_empty_business[tbl] = cnt
    if non_empty_business:
        raise RuntimeError(
            f"{TAG}: persistent KH-KD tables contain business rows {non_empty_business}; "
            "export/backup and confirm before dropping."
        )

    persistent_kd_models = [
        m for m in KD_MODELS_TO_REMOVE
        if m not in ("tp.kd.overview", "tp.kd.report.center", "tp.kd.transition", "tp.kd.head.command",
                     "tp.kd.opportunity.money", "tp.project.perspective", "tp.project.command", "tp.task.command")
    ]
    if _table_exists(cr, "ir_attachment"):
        cr.execute(
            "SELECT res_model, count(*) FROM ir_attachment WHERE res_model = ANY(%s) GROUP BY res_model",
            [persistent_kd_models],
        )
        att_refs = dict(cr.fetchall())
        if att_refs:
            raise RuntimeError(f"{TAG}: persistent attachments still reference KH-KD models: {att_refs}")
        cr.execute("DELETE FROM ir_attachment WHERE res_model = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])

    # ------------------------------------------------------------------
    # 3. Clean Actions, Menus, Views, Filters, Mail, Access Rules & Groups
    # ------------------------------------------------------------------
    cr.execute("SELECT id FROM ir_model WHERE model = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])
    removed_mids = sorted({r[0] for r in cr.fetchall()})

    # 3a. Window, Client & Server Actions
    cr.execute(
        "SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.actions.act_window'",
        [KD_MODULE],
    )
    act_win_ids = {r[0] for r in cr.fetchall()}
    cr.execute("SELECT id FROM ir_act_window WHERE res_model = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])
    act_win_ids.update(r[0] for r in cr.fetchall())
    if removed_mids:
        cr.execute("SELECT id FROM ir_act_window WHERE binding_model_id = ANY(%s)", [removed_mids])
        act_win_ids.update(r[0] for r in cr.fetchall())
    if act_win_ids:
        act_win_list = sorted(act_win_ids)
        action_refs = [f"ir.actions.act_window,{aid}" for aid in act_win_list]
        cr.execute("UPDATE ir_ui_menu SET action = NULL WHERE action = ANY(%s)", [action_refs])
        if _table_exists(cr, "ir_act_window_view"):
            cr.execute("DELETE FROM ir_act_window_view WHERE act_window_id = ANY(%s)", [act_win_list])
        if _table_exists(cr, "ir_act_window_group_rel"):
            cr.execute("DELETE FROM ir_act_window_group_rel WHERE act_id = ANY(%s)", [act_win_list])
        if _table_exists(cr, "ir_actions_todo"):
            cr.execute("DELETE FROM ir_actions_todo WHERE action_id = ANY(%s)", [act_win_list])
        cr.execute("DELETE FROM ir_act_window WHERE id = ANY(%s)", [act_win_list])

    cr.execute(
        "SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.actions.client'",
        [KD_MODULE],
    )
    act_cli_ids = {r[0] for r in cr.fetchall()}
    if removed_mids and _table_exists(cr, "ir_act_client"):
        cr.execute("SELECT id FROM ir_act_client WHERE binding_model_id = ANY(%s)", [removed_mids])
        act_cli_ids.update(r[0] for r in cr.fetchall())
    if act_cli_ids:
        act_cli_list = sorted(act_cli_ids)
        action_refs = [f"ir.actions.client,{aid}" for aid in act_cli_list]
        cr.execute("UPDATE ir_ui_menu SET action = NULL WHERE action = ANY(%s)", [action_refs])
        if _table_exists(cr, "ir_actions_todo"):
            cr.execute("DELETE FROM ir_actions_todo WHERE action_id = ANY(%s)", [act_cli_list])
        cr.execute("DELETE FROM ir_act_client WHERE id = ANY(%s)", [act_cli_list])

    cr.execute(
        "SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.actions.server'",
        [KD_MODULE],
    )
    act_srv_ids = {r[0] for r in cr.fetchall()}
    if removed_mids and _table_exists(cr, "ir_act_server"):
        cr.execute(
            "SELECT id FROM ir_act_server WHERE model_id = ANY(%s) OR binding_model_id = ANY(%s) "
            "OR crud_model_id = ANY(%s) OR update_related_model_id = ANY(%s)",
            [removed_mids, removed_mids, removed_mids, removed_mids],
        )
        act_srv_ids.update(r[0] for r in cr.fetchall())
    if act_srv_ids:
        act_srv_list = sorted(act_srv_ids)
        action_refs = [f"ir.actions.server,{aid}" for aid in act_srv_list]
        cr.execute("UPDATE ir_ui_menu SET action = NULL WHERE action = ANY(%s)", [action_refs])
        for rel_tbl, col in (
            ("ir_act_server_group_rel", "act_id"),
            ("ir_act_server_webhook_field_rel", "server_id"),
            ("ir_act_server_mail_message_subtype_rel", "server_id"),
            ("ir_act_server_res_partner_rel", "server_id"),
            ("ir_actions_server_history", "action_id"),
            ("ir_cron", "ir_actions_server_id"),
            ("ir_actions_todo", "action_id"),
        ):
            if _table_exists(cr, rel_tbl) and _column_exists(cr, rel_tbl, col):
                cr.execute(f"DELETE FROM {_q(rel_tbl)} WHERE {_q(col)} = ANY(%s)", [act_srv_list])
        cr.execute("DELETE FROM ir_act_server WHERE id = ANY(%s)", [act_srv_list])

    # 3b. Menus (children before parents)
    cr.execute("SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.ui.menu'", [KD_MODULE])
    menu_ids = sorted({r[0] for r in cr.fetchall()})
    if menu_ids:
        cr.execute("SELECT id FROM ir_ui_menu WHERE id = ANY(%s)", [menu_ids])
        live_menu_ids = sorted({r[0] for r in cr.fetchall()})
        if live_menu_ids:
            cr.execute(
                "SELECT id, name FROM ir_ui_menu WHERE parent_id = ANY(%s) AND NOT (id = ANY(%s))",
                [live_menu_ids, live_menu_ids],
            )
            ext_menus = cr.fetchall()
            if ext_menus:
                raise RuntimeError(f"{TAG}: external menus still parented under tp_kd_workspace: {ext_menus}")
            if _table_exists(cr, "ir_ui_menu_group_rel"):
                cr.execute("DELETE FROM ir_ui_menu_group_rel WHERE menu_id = ANY(%s)", [live_menu_ids])
            if _table_exists(cr, "wizard_ir_model_menu_create"):
                cr.execute("DELETE FROM wizard_ir_model_menu_create WHERE menu_id = ANY(%s)", [live_menu_ids])
            _delete_tree_leaves_first(cr, "ir_ui_menu", "parent_id", live_menu_ids)

    # 3c. Views (inheriting children before parents)
    cr.execute("SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.ui.view'", [KD_MODULE])
    view_ids = {r[0] for r in cr.fetchall()}
    cr.execute("SELECT id FROM ir_ui_view WHERE model = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])
    view_ids.update(r[0] for r in cr.fetchall())
    if view_ids:
        cr.execute("SELECT id FROM ir_ui_view WHERE id = ANY(%s)", [sorted(view_ids)])
        live_view_ids = sorted({r[0] for r in cr.fetchall()})
        if live_view_ids:
            cr.execute(
                "SELECT id, name, key FROM ir_ui_view WHERE inherit_id = ANY(%s) AND NOT (id = ANY(%s))",
                [live_view_ids, live_view_ids],
            )
            ext_views = cr.fetchall()
            if ext_views:
                raise RuntimeError(f"{TAG}: external views still inherit tp_kd_workspace views: {ext_views}")
            cr.execute("UPDATE ir_act_window SET view_id = NULL WHERE view_id = ANY(%s)", [live_view_ids])
            cr.execute("UPDATE ir_act_window SET search_view_id = NULL WHERE search_view_id = ANY(%s)", [live_view_ids])
            if _table_exists(cr, "ir_act_window_view"):
                cr.execute("DELETE FROM ir_act_window_view WHERE view_id = ANY(%s)", [live_view_ids])
            if _table_exists(cr, "ir_ui_view_custom"):
                cr.execute("DELETE FROM ir_ui_view_custom WHERE ref_id = ANY(%s)", [live_view_ids])
            if _table_exists(cr, "ir_ui_view_group_rel"):
                cr.execute("DELETE FROM ir_ui_view_group_rel WHERE view_id = ANY(%s)", [live_view_ids])
            if _table_exists(cr, "reset_view_arch_wizard"):
                cr.execute(
                    "DELETE FROM reset_view_arch_wizard WHERE view_id = ANY(%s) OR compare_view_id = ANY(%s)",
                    [live_view_ids, live_view_ids],
                )
            _delete_tree_leaves_first(cr, "ir_ui_view", "inherit_id", live_view_ids)

    # 3d. Filters, Exports, Mail metadata on removed models
    if _table_exists(cr, "ir_filters"):
        if _table_exists(cr, "ir_filters_res_users_rel"):
            cr.execute(
                "DELETE FROM ir_filters_res_users_rel WHERE ir_filters_id IN "
                "(SELECT id FROM ir_filters WHERE model_id = ANY(%s))",
                [list(KD_MODELS_TO_REMOVE)],
            )
        cr.execute("DELETE FROM ir_filters WHERE model_id = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])
    if _table_exists(cr, "ir_exports"):
        if _table_exists(cr, "ir_exports_line"):
            cr.execute(
                "DELETE FROM ir_exports_line WHERE export_id IN (SELECT id FROM ir_exports WHERE resource = ANY(%s))",
                [list(KD_MODELS_TO_REMOVE)],
            )
        cr.execute("DELETE FROM ir_exports WHERE resource = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])
    if _table_exists(cr, "mail_followers"):
        cr.execute("DELETE FROM mail_followers WHERE res_model = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])
    if removed_mids and _table_exists(cr, "mail_activity"):
        cr.execute("DELETE FROM mail_activity WHERE res_model_id = ANY(%s)", [removed_mids])
    if _table_exists(cr, "mail_message"):
        cr.execute("DELETE FROM mail_message WHERE model = ANY(%s)", [list(KD_MODELS_TO_REMOVE)])

    # 3e. Access Rules & Groups
    if _table_exists(cr, "ir_access"):
        cr.execute(
            "DELETE FROM ir_access WHERE id IN "
            "(SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.access')",
            [KD_MODULE],
        )
        if removed_mids:
            cr.execute("DELETE FROM ir_access WHERE model_id = ANY(%s)", [removed_mids])
        if kd_gids:
            cr.execute("DELETE FROM ir_access WHERE group_id = ANY(%s)", [kd_gids])
    for legacy_acl_tbl in ("ir_model_access", "ir_rule"):
        if _table_exists(cr, legacy_acl_tbl):
            if removed_mids:
                cr.execute(f"DELETE FROM {_q(legacy_acl_tbl)} WHERE model_id = ANY(%s)", [removed_mids])

    if kd_gids:
        for rel_tbl, col in (
            ("res_groups_users_rel", "gid"),
            ("res_groups_implied_rel", "gid"),
            ("res_groups_implied_rel", "hid"),
            ("ir_ui_menu_group_rel", "gid"),
            ("ir_ui_view_group_rel", "group_id"),
            ("ir_model_fields_group_rel", "group_id"),
            ("ir_act_window_group_rel", "gid"),
            ("ir_act_server_group_rel", "gid"),
            ("ir_embedded_actions_res_groups_rel", "res_groups_id"),
            ("res_groups_report_rel", "gid"),
            ("res_groups_spreadsheet_dashboard_rel", "res_groups_id"),
            ("discuss_channel_res_groups_rel", "res_groups_id"),
            ("mail_canned_response_res_groups_rel", "res_groups_id"),
        ):
            if _table_exists(cr, rel_tbl) and _column_exists(cr, rel_tbl, col):
                cr.execute(f"DELETE FROM {_q(rel_tbl)} WHERE {_q(col)} = ANY(%s)", [kd_gids])
        for upd_tbl, col in (("discuss_channel", "group_public_id"), ("digest_tip", "group_id")):
            if _table_exists(cr, upd_tbl) and _column_exists(cr, upd_tbl, col):
                cr.execute(f"UPDATE {_q(upd_tbl)} SET {_q(col)} = NULL WHERE {_q(col)} = ANY(%s)", [kd_gids])
        cr.execute("DELETE FROM res_groups WHERE id = ANY(%s)", [kd_gids])

    # ------------------------------------------------------------------
    # 4. Drop 20 exclusive kd_* columns & 41+ KH-KD tables (NO CASCADE)
    # ------------------------------------------------------------------
    if existing_kd_tables:
        cr.execute(
            "SELECT conrelid::regclass::text, conname, confrelid::regclass::text "
            "FROM pg_constraint WHERE contype = 'f' "
            "AND confrelid = ANY(%s::regclass[]) AND NOT (conrelid = ANY(%s::regclass[]))",
            [existing_kd_tables, existing_kd_tables],
        )
        unexpected_ext_fks = [
            row for row in cr.fetchall()
            if not (row[0] == "crm_lead" and "kd_package_id" in row[1])
        ]
        if unexpected_ext_fks:
            raise RuntimeError(f"{TAG}: unexpected external FKs into KH-KD tables: {unexpected_ext_fks}")

    dropped_cols = []
    for tbl, col in KD_COLUMNS_TO_DROP:
        if _table_exists(cr, tbl) and _column_exists(cr, tbl, col):
            cr.execute(f"ALTER TABLE {_q(tbl)} DROP COLUMN {_q(col)}")
            dropped_cols.append(f"{tbl}.{col}")

    if existing_kd_tables:
        cr.execute(
            "SELECT conrelid::regclass::text, conname, confrelid::regclass::text "
            "FROM pg_constraint WHERE contype = 'f' "
            "AND confrelid = ANY(%s::regclass[]) AND NOT (conrelid = ANY(%s::regclass[]))",
            [existing_kd_tables, existing_kd_tables],
        )
        post_col_ext_fks = cr.fetchall()
        if post_col_ext_fks:
            raise RuntimeError(f"{TAG}: external FKs remain after column cleanup: {post_col_ext_fks}")

    remaining_tables = list(existing_kd_tables)
    dropped_tables = []
    while remaining_tables:
        droppable = []
        for tbl in remaining_tables:
            cr.execute(
                "SELECT count(*) FROM pg_constraint WHERE contype = 'f' "
                "AND confrelid = %s::regclass AND conrelid <> %s::regclass",
                [tbl, tbl],
            )
            if cr.fetchone()[0] == 0:
                droppable.append(tbl)
        if not droppable:
            # Break intra-KD FK cycle explicitly without CASCADE
            cr.execute(
                "SELECT conrelid::regclass::text, conname FROM pg_constraint "
                "WHERE contype = 'f' AND conrelid = ANY(%s::regclass[]) "
                "AND confrelid = ANY(%s::regclass[]) AND conrelid <> confrelid",
                [remaining_tables, remaining_tables],
            )
            intra_fks = cr.fetchall()
            if not intra_fks:
                raise RuntimeError(f"{TAG}: cannot resolve FK drop order for {remaining_tables}")
            for src_tbl, conname in intra_fks:
                cr.execute(f"ALTER TABLE {_q(src_tbl)} DROP CONSTRAINT {_q(conname)}")
            continue
        for tbl in droppable:
            cr.execute(f"DROP TABLE {_q(tbl)}")
            dropped_tables.append(tbl)
            remaining_tables.remove(tbl)

    # ------------------------------------------------------------------
    # 5. Clean ORM Model / Field / Constraint / Relation / Module Metadata
    # ------------------------------------------------------------------
    cr.execute("SELECT id FROM ir_module_module WHERE name = %s", [KD_MODULE])
    kd_mod_ids = sorted({r[0] for r in cr.fetchall()})

    if kd_mod_ids:
        cr.execute("DELETE FROM ir_model_constraint WHERE module = ANY(%s)", [kd_mod_ids])
        cr.execute("DELETE FROM ir_model_relation WHERE module = ANY(%s)", [kd_mod_ids])
    if removed_mids:
        cr.execute("DELETE FROM ir_model_constraint WHERE model = ANY(%s)", [removed_mids])
        cr.execute("DELETE FROM ir_model_relation WHERE model = ANY(%s)", [removed_mids])
        cr.execute(
            "DELETE FROM ir_model_inherit WHERE model_id = ANY(%s) OR parent_id = ANY(%s)",
            [removed_mids, removed_mids],
        )
    cr.execute(
        "DELETE FROM ir_model_constraint WHERE id IN "
        "(SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.model.constraint')",
        [KD_MODULE],
    )
    cr.execute("DELETE FROM ir_model_relation WHERE name = ANY(%s)", [list(KD_TABLES_TO_DROP)])
    cr.execute(
        "DELETE FROM ir_model_inherit WHERE id IN "
        "(SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.model.inherit')",
        [KD_MODULE],
    )

    cr.execute(
        """
        SELECT f.id
        FROM ir_model_fields f
        WHERE f.model_id = ANY(%s)
           OR (
               f.id IN (SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.model.fields')
               AND f.id NOT IN (SELECT res_id FROM ir_model_data WHERE module <> %s AND model = 'ir.model.fields')
           )
           OR (f.model = 'res.partner' AND f.name IN ('tp_participation_ids', 'tp_allocation_ids', 'tp_subcontract_count'))
        """,
        [removed_mids, KD_MODULE, KD_MODULE],
    )
    removed_fids = sorted({r[0] for r in cr.fetchall()})
    if removed_fids:
        cr.execute(
            "SELECT id, model, name FROM ir_model_fields "
            "WHERE (related_field_id = ANY(%s) OR relation_field_id = ANY(%s)) AND NOT (id = ANY(%s))",
            [removed_fids, removed_fids, removed_fids],
        )
        ext_field_refs = cr.fetchall()
        if ext_field_refs:
            raise RuntimeError(f"{TAG}: surviving fields still reference removed KH-KD fields: {ext_field_refs}")
        cr.execute(
            "UPDATE ir_model_fields SET related_field_id = NULL, relation_field_id = NULL "
            "WHERE id = ANY(%s) AND (related_field_id IS NOT NULL OR relation_field_id IS NOT NULL)",
            [removed_fids],
        )
        for fld_tbl, col in (
            ("ir_default", "field_id"),
            ("ir_model_fields_group_rel", "field_id"),
            ("crm_lead_scoring_frequency_field", "field_id"),
            ("ir_act_server_webhook_field_rel", "field_id"),
            ("properties_base_definition", "properties_field_id"),
            ("ir_model_inherit", "parent_field_id"),
        ):
            if _table_exists(cr, fld_tbl) and _column_exists(cr, fld_tbl, col):
                cr.execute(f"DELETE FROM {_q(fld_tbl)} WHERE {_q(col)} = ANY(%s)", [removed_fids])
        for upd_tbl, col in (("ir_act_server", "update_field_id"), ("ir_act_server", "link_field_id")):
            if _table_exists(cr, upd_tbl) and _column_exists(cr, upd_tbl, col):
                cr.execute(f"UPDATE {_q(upd_tbl)} SET {_q(col)} = NULL WHERE {_q(col)} = ANY(%s)", [removed_fids])

        cr.execute("SELECT id FROM ir_model_fields_selection WHERE field_id = ANY(%s)", [removed_fids])
        removed_sids = sorted({r[0] for r in cr.fetchall()})
        if removed_sids:
            cr.execute(
                "DELETE FROM ir_model_data WHERE model = 'ir.model.fields.selection' AND res_id = ANY(%s)",
                [removed_sids],
            )
            cr.execute("DELETE FROM ir_model_fields_selection WHERE id = ANY(%s)", [removed_sids])
        cr.execute("DELETE FROM ir_model_data WHERE model = 'ir.model.fields' AND res_id = ANY(%s)", [removed_fids])
        cr.execute("DELETE FROM ir_model_fields WHERE id = ANY(%s)", [removed_fids])

    cr.execute(
        "SELECT res_id FROM ir_model_data WHERE module = %s AND model = 'ir.model.fields.selection'",
        [KD_MODULE],
    )
    extra_sids = sorted({r[0] for r in cr.fetchall()})
    if extra_sids:
        cr.execute("DELETE FROM ir_model_fields_selection WHERE id = ANY(%s)", [extra_sids])

    if removed_mids:
        if _table_exists(cr, "ir_model_spreadsheet_dashboard_rel"):
            cr.execute(
                "DELETE FROM ir_model_spreadsheet_dashboard_rel WHERE ir_model_id = ANY(%s)",
                [removed_mids],
            )
        cr.execute("DELETE FROM ir_model_data WHERE model = 'ir.model' AND res_id = ANY(%s)", [removed_mids])
        cr.execute("DELETE FROM ir_model WHERE id = ANY(%s)", [removed_mids])

    cr.execute("DELETE FROM ir_model_data WHERE module = %s", [KD_MODULE])

    if _table_exists(cr, "ir_module_module_dependency"):
        cr.execute("DELETE FROM ir_module_module_dependency WHERE name = %s", [KD_MODULE])
        if kd_mod_ids:
            cr.execute("DELETE FROM ir_module_module_dependency WHERE module_id = ANY(%s)", [kd_mod_ids])
    if _table_exists(cr, "ir_module_module_exclusion"):
        cr.execute("DELETE FROM ir_module_module_exclusion WHERE name = %s", [KD_MODULE])
        if kd_mod_ids:
            cr.execute("DELETE FROM ir_module_module_exclusion WHERE module_id = ANY(%s)", [kd_mod_ids])

    if kd_mod_ids:
        for mod_tbl, col in (
            ("module_country", "module_id"),
            ("ir_demo_failure", "module_id"),
            ("base_module_uninstall_ir_module_module_rel", "ir_module_module_id"),
            ("base_module_install_request", "module_id"),
            ("base_module_install_review", "module_id"),
            ("rel_modules_langexport", "module_id"),
        ):
            if _table_exists(cr, mod_tbl) and _column_exists(cr, mod_tbl, col):
                cr.execute(f"DELETE FROM {_q(mod_tbl)} WHERE {_q(col)} = ANY(%s)", [kd_mod_ids])
        cr.execute(
            "DELETE FROM ir_model_data WHERE module = 'base' AND model = 'ir.module.module' "
            "AND (res_id = ANY(%s) OR name = %s)",
            [kd_mod_ids, f"module_{KD_MODULE}"],
        )
        cr.execute("DELETE FROM ir_module_module WHERE id = ANY(%s)", [kd_mod_ids])

    _logger.info(
        "%s: completed cleanly (dropped_tables=%d, dropped_cols=%d, removed_models=%d, removed_fields=%d, removed_module_ids=%s)",
        TAG, len(dropped_tables), len(dropped_cols), len(removed_mids), len(removed_fids), kd_mod_ids,
    )
