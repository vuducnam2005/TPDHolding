"""Persistent, company-scoped custom ordering for HR Departments (HR-DEPT-ORDER-001)."""
import hashlib

from odoo import SUPERUSER_ID, api, models
from odoo.exceptions import AccessError, ValidationError

ADVISORY_LOCK_NS_DEPT_ORDER = 761102


def parse_positive_id(raw_val, label: str, *, allow_empty: bool = False, translator=None) -> int | None:
    """Strictly parse a positive integer ID without bool/float/leading-zero coercion."""
    translate = translator or (lambda msg, *args: msg % args if args else msg)
    if raw_val in (None, False, '', 0, '0'):
        if allow_empty:
            return None
        raise ValidationError(translate('%s không hợp lệ.', label))
    if isinstance(raw_val, (bool, float)):
        raise ValidationError(translate('%s không hợp lệ.', label))
    try:
        parsed = int(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValidationError(translate('%s không hợp lệ.', label)) from exc
    if parsed <= 0 or str(parsed) != str(raw_val).strip():
        raise ValidationError(translate('%s không hợp lệ.', label))
    return parsed


def compute_department_order_version(rows: list[tuple[int, int]]) -> str:
    """Compute a deterministic short digest of the canonical (department_id, tp_sequence) list."""
    payload = ','.join(f'{int(did)}:{int(seq)}' for did, seq in rows).encode('ascii')
    return hashlib.sha256(payload).hexdigest()[:16]


def compute_reordered_department_list(
    full_dept_ids: list[int],
    department_id: int,
    before_id: int | None = None,
    after_id: int | None = None,
) -> list[int]:
    """Reposition department_id relative to before_id/after_id across the full company list.

    Empty or filtered-out departments between visible anchors are preserved safely:
    when both anchors are given, they only need to appear in valid order (after_id before before_id),
    and the moved department is placed adjacent to the target boundary depending on move direction.
    """
    if department_id not in full_dept_ids:
        msg = 'Moved department is not in the target list.'
        raise ValueError(msg)
    if not before_id and not after_id:
        msg = 'At least one of before_id or after_id is required.'
        raise ValueError(msg)
    if before_id == department_id or after_id == department_id:
        msg = 'Reference department cannot equal moved department.'
        raise ValueError(msg)

    remaining = [did for did in full_dept_ids if did != department_id]
    if before_id is not None and before_id not in remaining:
        msg = 'before_id does not belong to the target scope.'
        raise ValueError(msg)
    if after_id is not None and after_id not in remaining:
        msg = 'after_id does not belong to the target scope.'
        raise ValueError(msg)

    if before_id is not None and after_id is not None:
        idx_after = remaining.index(after_id)
        idx_before = remaining.index(before_id)
        if idx_after >= idx_before:
            msg = 'Inconsistent before_id and after_id anchors.'
            raise ValueError(msg)
        orig_idx = full_dept_ids.index(department_id)
        orig_after = full_dept_ids.index(after_id)
        orig_before = full_dept_ids.index(before_id)
        if orig_after < orig_idx < orig_before:
            return list(full_dept_ids)
        insert_at = idx_before if orig_idx > orig_before else idx_after + 1
    elif before_id is not None:
        insert_at = remaining.index(before_id)
    else:
        insert_at = remaining.index(after_id) + 1

    return [*remaining[:insert_at], department_id, *remaining[insert_at:]]


class HrDepartmentOrder(models.Model):
    _inherit = 'hr.department'

    @api.model
    def _tp_can_reorder_departments(self) -> bool:
        """Reuse existing admin/HR capabilities and live hr.department write access."""
        if self.env.su or self.env.uid == SUPERUSER_ID:
            return True
        user = self.env.user
        if not user or not user.active or user.share:
            return False
        is_tp_admin = (
            (hasattr(user, '_tp_is_system_admin') and user._tp_is_system_admin())
            or (hasattr(user, '_tp_is_granted_admin') and user._tp_is_granted_admin())
        )
        if not (
            is_tp_admin
            or user.has_group('hr.group_hr_user')
            or user.has_group('tp_core.group_manager')
            or user.has_group('base.group_system')
        ):
            return False
        return bool(self.env['hr.department'].has_access('write'))

    @api.model
    def _tp_parse_positive_id(self, raw_val, label: str, *, allow_empty: bool = False) -> int | None:
        return parse_positive_id(raw_val, label, allow_empty=allow_empty, translator=self.env._)

    @api.model
    def _tp_lock_department_order(self, company_ids):
        """Acquire advisory lock (+ key 0 for shared departments) and touch company row for MVCC."""
        keys = sorted({0, *(int(cid) for cid in company_ids if cid)})
        for key in keys:
            self.env.cr.execute(
                'SELECT pg_advisory_xact_lock(%s, %s)',
                (ADVISORY_LOCK_NS_DEPT_ORDER, key),
            )
            if key > 0:
                self.env.cr.execute('UPDATE res_company SET id = id WHERE id = %s', (key,))

    @api.model_create_multi
    def create(self, vals_list):
        if hasattr(self, '_tp_check_department_manage_access'):
            self._tp_check_department_manage_access()
        prepared = [dict(vals) for vals in vals_list]
        needs_auto = [vals for vals in prepared if 'tp_sequence' not in vals or vals.get('tp_sequence') is None]
        if needs_auto:
            companies = [vals.get('company_id') or self.env.company.id for vals in needs_auto]
            self._tp_lock_department_order(companies)
            self.env.flush_all()
            next_by_company = {}
            for vals in prepared:
                if 'tp_sequence' in vals and vals['tp_sequence'] is not None:
                    continue
                cid = vals.get('company_id') if 'company_id' in vals else self.env.company.id
                key = int(cid) if cid else 0
                if key not in next_by_company:
                    if key > 0:
                        self.env.cr.execute(
                            """
                            SELECT COALESCE(MAX(d.tp_sequence), 0) + 10
                              FROM hr_department d
                             WHERE d.active = TRUE
                               AND (d.company_id = %s OR d.company_id IS NULL)
                            """,
                            (key,),
                        )
                    else:
                        self.env.cr.execute(
                            """
                            SELECT COALESCE(MAX(d.tp_sequence), 0) + 10
                              FROM hr_department d
                             WHERE d.active = TRUE
                            """,
                        )
                    row = self.env.cr.fetchone()
                    next_by_company[key] = int(row[0]) if row and row[0] else 10
                vals['tp_sequence'] = next_by_company[key]
                next_by_company[key] += 10
        return super().create(prepared)

    def write(self, vals):
        if set(vals) & {'tp_sequence', 'company_id', 'active'}:
            if hasattr(self, '_tp_check_department_manage_access'):
                self._tp_check_department_manage_access()
            companies = list(self.sudo().company_id.ids)
            if vals.get('company_id'):
                companies.append(vals['company_id'])
            self._tp_lock_department_order(companies)
        return super().write(vals)

    @api.model
    @api.readonly
    def tp_get_department_order_meta(self, company_id=None) -> dict:
        """Return lightweight ordering metadata only for actors allowed to reorder departments."""
        if not self._tp_can_reorder_departments():
            return {'can_reorder': False}
        parsed_company = self._tp_parse_positive_id(company_id, 'Công ty', allow_empty=True)
        if parsed_company is not None and parsed_company not in self.env.companies.ids:
            raise AccessError(self.env._('Công ty nằm ngoài phạm vi được phép.'))
        target_company_id = parsed_company or self.env.company.id
        depts = self.search(
            [('active', '=', True), ('company_id', 'in', [False, target_company_id])],
            order='tp_sequence, id',
        )
        rows = [(d.id, d.tp_sequence if d.tp_sequence is not None else 10) for d in depts]
        return {
            'can_reorder': True,
            'company_id': target_company_id,
            'order_version': compute_department_order_version(rows),
            'ordered_ids': depts.ids,
            'virtual_ids': [
                d.id for d in depts if getattr(d, 'tp_department_kind', 'standard') == 'virtual'
            ],
            'company_by_id': {str(d.id): (d.company_id.id or 0) for d in depts},
            'subsidiary_name_by_id': {
                str(d.id): d.tp_subsidiary_id.name
                for d in depts if getattr(d, 'tp_subsidiary_id', False)
            },
        }

    @api.model
    def tp_reorder_department(
        self,
        department_id,
        before_id=None,
        after_id=None,
        company_id=None,
        expected_version=None,
    ) -> dict:
        """Atomically reposition one active department in tp_sequence without altering org structure."""
        if not self._tp_can_reorder_departments():
            raise AccessError(self.env._('Bạn không có quyền sắp xếp thứ tự phòng ban.'))
        if hasattr(self, '_tp_check_department_manage_access'):
            self._tp_check_department_manage_access()

        dept_id = self._tp_parse_positive_id(department_id, 'Phòng ban')
        before_dept_id = self._tp_parse_positive_id(before_id, 'Phòng ban kế tiếp', allow_empty=True)
        after_dept_id = self._tp_parse_positive_id(after_id, 'Phòng ban đứng trước', allow_empty=True)
        parsed_company_id = self._tp_parse_positive_id(company_id, 'Công ty', allow_empty=True)

        if expected_version in (None, False, ''):
            norm_expected_version = None
        elif isinstance(expected_version, str) and len(expected_version) <= 64:
            norm_expected_version = expected_version.strip() or None
        else:
            raise ValidationError(self.env._('Phiên bản thứ tự phòng ban không hợp lệ.'))

        if before_dept_id is None and after_dept_id is None:
            raise ValidationError(self.env._('Cần cung cấp vị trí thả hợp lệ để sắp xếp phòng ban.'))
        if before_dept_id == dept_id or after_dept_id == dept_id:
            raise ValidationError(self.env._('Phòng ban tham chiếu không được trùng với phòng ban đang kéo.'))
        if parsed_company_id is not None and parsed_company_id not in self.env.companies.ids:
            raise AccessError(self.env._('Công ty nằm ngoài phạm vi được phép.'))

        probe_ids = [did for did in (dept_id, before_dept_id, after_dept_id) if did is not None]
        probed = {}
        for pid in probe_ids:
            rec = self.sudo().with_context(active_test=False).browse(pid).exists()
            if not rec or not rec.active:
                raise ValidationError(self.env._('Phòng ban không tồn tại hoặc đã ngừng sử dụng.'))
            rec_company_id = rec.company_id.id
            if rec_company_id and rec_company_id not in self.env.companies.ids:
                raise AccessError(self.env._('Phòng ban nằm ngoài công ty đang làm việc.'))
            if parsed_company_id is not None and rec_company_id and rec_company_id != parsed_company_id:
                raise AccessError(self.env._('Phòng ban nằm ngoài công ty đang làm việc.'))
            probed[pid] = rec_company_id

        non_null_companies = {cid for cid in probed.values() if cid}
        if len(non_null_companies) > 1:
            raise ValidationError(self.env._('Không thể sắp xếp phòng ban sang công ty khác.'))

        scope_company_id = next(iter(non_null_companies), None) or parsed_company_id or self.env.company.id
        if scope_company_id not in self.env.companies.ids:
            raise AccessError(self.env._('Công ty nằm ngoài phạm vi được phép.'))

        self._tp_lock_department_order([scope_company_id])
        self.env.flush_all()
        self.env.cr.execute(
            """
            SELECT d.id, COALESCE(d.tp_sequence, 10)
              FROM hr_department d
             WHERE d.active = TRUE
               AND (d.company_id = %s OR d.company_id IS NULL)
             ORDER BY COALESCE(d.tp_sequence, 10) ASC, d.id ASC
               FOR UPDATE OF d
            """,
            (scope_company_id,),
        )
        locked_rows = [(int(r[0]), int(r[1])) for r in self.env.cr.fetchall()]
        self.env.invalidate_all()

        if not self._tp_can_reorder_departments():
            raise AccessError(self.env._('Bạn không có quyền sắp xếp thứ tự phòng ban.'))

        moved_rec = self.browse(dept_id).exists()
        if not moved_rec or not moved_rec.active:
            raise ValidationError(self.env._('Phòng ban không còn hoạt động hoặc bạn không có quyền xem.'))
        moved_rec.check_access('read')
        moved_rec.check_access('write')
        if moved_rec.company_id and moved_rec.company_id.id != scope_company_id:
            raise ValidationError(self.env._('Phòng ban vừa đổi công ty. Vui lòng tải lại danh sách.'))

        for anchor_id in (before_dept_id, after_dept_id):
            if anchor_id is None:
                continue
            anchor_rec = self.browse(anchor_id).exists()
            if not anchor_rec or not anchor_rec.active:
                raise ValidationError(self.env._('Phòng ban làm mốc vừa thay đổi hoặc không còn hoạt động.'))
            anchor_rec.check_access('read')
            if anchor_rec.company_id and anchor_rec.company_id.id != scope_company_id:
                raise ValidationError(self.env._('Không thể sắp xếp phòng ban sang công ty khác.'))

        full_dept_ids = [did for did, _seq in locked_rows]
        current_seq_by_id = dict(locked_rows)

        visible = self.search([
            ('active', '=', True),
            ('company_id', 'in', [False, scope_company_id]),
        ])
        if set(visible.ids) != set(full_dept_ids):
            raise AccessError(
                self.env._('Bạn không có quyền xem đầy đủ phòng ban trong công ty này để thay đổi thứ tự chung.'),
            )
        visible.check_access('write')

        current_version = compute_department_order_version(locked_rows)
        if norm_expected_version and norm_expected_version != current_version:
            return {
                'ok': False,
                'conflict': True,
                'changed': False,
                'company_id': scope_company_id,
                'order_version': current_version,
                'ordered_ids': full_dept_ids,
                'message': self.env._(
                    'Thứ tự phòng ban vừa được người khác cập nhật. Hệ thống đã tải lại thứ tự mới nhất.',
                ),
            }

        try:
            new_order = compute_reordered_department_list(
                full_dept_ids,
                dept_id,
                before_id=before_dept_id,
                after_id=after_dept_id,
            )
        except ValueError as exc:
            raise ValidationError(
                self.env._('Vị trí sắp xếp phòng ban không hợp lệ hoặc dữ liệu vừa thay đổi. Vui lòng tải lại danh sách.'),
            ) from exc

        if new_order == full_dept_ids:
            return {
                'ok': True,
                'conflict': False,
                'changed': False,
                'department_id': dept_id,
                'company_id': scope_company_id,
                'ordered_ids': full_dept_ids,
                'order_version': current_version,
            }

        updated_rows = []
        for idx, did in enumerate(new_order, start=1):
            target_seq = idx * 10
            updated_rows.append((did, target_seq))
            if current_seq_by_id.get(did) != target_seq:
                self.browse(did).write({'tp_sequence': target_seq})

        return {
            'ok': True,
            'conflict': False,
            'changed': True,
            'department_id': dept_id,
            'company_id': scope_company_id,
            'ordered_ids': new_order,
            'order_version': compute_department_order_version(updated_rows),
        }


class IrHttpDepartmentOrder(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        result = super().session_info()
        if self.env.user._is_internal():
            result['tp_hr_can_reorder_departments'] = bool(
                self.env['hr.department']._tp_can_reorder_departments(),
            )
        return result
