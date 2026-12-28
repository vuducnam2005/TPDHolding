"""Identity follows verified employee/user relations, never a display-name match."""
import base64
import binascii
import hashlib
import json
import logging

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.tp_web_login.models.avatar_utils import (
    is_odoo_generated_svg,
    validate_and_normalize_avatar,
)

_logger = logging.getLogger(__name__)
_IDENTITY = object()
_ENTI_IMAGE_SYNC = object()


def _raw_avatar_bytes(val):
    """Decode base64/bytes binary field value into raw image bytes for stable hashing."""
    if not val:
        return b''
    if isinstance(val, (bytes, bytearray)):
        raw = bytes(val)
        try:
            return base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return raw
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped:
            return b''
        try:
            return base64.b64decode(stripped, validate=True)
        except (binascii.Error, ValueError):
            return stripped.encode('utf-8', errors='replace')
    try:
        raw = bytes(val)
        try:
            return base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return raw
    except (TypeError, ValueError):
        return b''


def _avatar_digest(val):
    raw = _raw_avatar_bytes(val)
    return hashlib.sha256(raw).hexdigest() if raw else ''


def _compute_avatar_token(seq, val_or_hash):
    """Build deterministic cache key '<seq>-<sha12>' or '<seq>-0' when empty."""
    if isinstance(val_or_hash, str) and len(val_or_hash) == 64 and all(c in '0123456789abcdef' for c in val_or_hash):
        digest = val_or_hash[:12]
    elif val_or_hash:
        digest = _avatar_digest(val_or_hash)[:12] or '0'
    else:
        digest = '0'
    return f'{int(seq or 0)}-{digest}'


def _write_avatar_metadata(env, *, employee_rows=None, partner_rows=None):
    """Persist server-managed avatar metadata without re-entering HR/Partner profile write guards."""
    emp_rows = list(employee_rows or ())
    prt_rows = list(partner_rows or ())
    if emp_rows:
        emp_ids = []
        for emp_id, seq, token, mark_manual in emp_rows:
            emp_ids.append(emp_id)
            if mark_manual is None:
                env.cr.execute(
                    'UPDATE hr_employee SET tp_avatar_seq = %s, tp_avatar_version = %s WHERE id = %s',
                    [int(seq), token, int(emp_id)],
                )
            else:
                env.cr.execute(
                    'UPDATE hr_employee SET tp_avatar_seq = %s, tp_avatar_version = %s, tp_avatar_manual = %s WHERE id = %s',
                    [int(seq), token, bool(mark_manual), int(emp_id)],
                )
        env['hr.employee'].sudo().with_context(active_test=False).browse(emp_ids).invalidate_recordset(
            ['tp_avatar_seq', 'tp_avatar_version', 'tp_avatar_manual'],
        )
    if prt_rows:
        prt_ids = []
        for prt_id, seq, token in prt_rows:
            prt_ids.append(prt_id)
            env.cr.execute(
                'UPDATE res_partner SET tp_avatar_seq = %s, tp_avatar_version = %s WHERE id = %s',
                [int(seq), token, int(prt_id)],
            )
        env['res.partner'].sudo().with_context(active_test=False).browse(prt_ids).invalidate_recordset(
            ['tp_avatar_seq', 'tp_avatar_version'],
        )


def image_kind(record):
    image = record.with_context(bin_size=False).image_1920
    if not image:
        return 'empty'
    raw = _raw_avatar_bytes(image)
    if not raw:
        return 'empty'
    if is_odoo_generated_svg(raw) or bytes(image) == bytes(record._avatar_generate_svg()):
        return 'generated'
    return 'photo'


def _real_photo_ids(env, model_name, res_ids):
    """Single batch query on ir.attachment distinguishing real raster photos from Odoo default SVGs."""
    ids = [int(rid) for rid in (res_ids or ()) if rid]
    if not ids:
        return set()
    env[model_name].flush_model(['image_1920'])
    return set(
        env['ir.attachment'].sudo().search([
            ('res_model', '=', model_name),
            ('res_field', '=', 'image_1920'),
            ('res_id', 'in', ids),
            ('mimetype', 'not in', ('image/svg+xml', False, '')),
            ('file_size', '>', 0),
        ]).mapped('res_id'),
    )


def _queue_avatar_bus_notification(env, partner_ids=(), employee_ids=(), changed_name_partner_ids=()):
    """Queue post-commit realtime invalidation for identity/avatar changes."""
    p_set = {int(pid) for pid in (partner_ids or ()) if pid}
    e_set = {int(eid) for eid in (employee_ids or ()) if eid}
    n_set = {int(pid) for pid in (changed_name_partner_ids or ()) if pid}
    if not p_set and not e_set and not n_set:
        return
    slot = env.cr.postcommit.data.setdefault(
        'tp_identity_bus_queue',
        {'partners': set(), 'employees': set(), 'named_partners': set(), 'scheduled': False},
    )
    slot['partners'].update(p_set)
    slot['employees'].update(e_set)
    slot['named_partners'].update(n_set)
    if slot['scheduled']:
        return
    slot['scheduled'] = True
    registry = env.registry
    dbname = env.cr.dbname

    def _flush():
        try:
            with registry.cursor() as cr:
                benv = api.Environment(cr, SUPERUSER_ID, {})
                Partner = benv['res.partner'].with_context(active_test=False)
                Emp = benv['hr.employee'].with_context(active_test=False)
                partners = Partner.browse(sorted(slot['partners'])).exists()
                emps = Emp.browse(sorted(slot['employees'])).exists()

                emp_by_partner = {}
                for e in emps:
                    if e.user_id and e.user_id.partner_id:
                        emp_by_partner[e.user_id.partner_id.id] = e
                for p in partners:
                    if p.id not in emp_by_partner:
                        linked = Emp.search([('user_id.partner_id', '=', p.id)], limit=2)
                        if len(linked) == 1:
                            emp_by_partner[p.id] = linked

                real_partner_ids = _real_photo_ids(benv, 'res.partner', partners.ids)
                real_emp_ids = _real_photo_ids(benv, 'hr.employee', set(emps.ids) | {e.id for e in emp_by_partner.values()})

                items = []
                seen_keys = set()
                for p in partners:
                    if not p.user_ids and p.id not in emp_by_partner:
                        continue
                    linked_emp = emp_by_partner.get(p.id)
                    ver = p.tp_avatar_version or (linked_emp.tp_avatar_version if linked_emp else '') or (str(int(p.write_date.timestamp())) if p.write_date else '0')
                    has_image = (not str(ver).endswith('-0')) and (
                        p.id in real_partner_ids or bool(linked_emp and linked_emp.id in real_emp_ids)
                    )
                    key = (p.id, linked_emp.id if linked_emp else 0)
                    seen_keys.add(key)
                    items.append({
                        'partner_id': p.id,
                        'user_ids': p.user_ids.ids,
                        'employee_id': linked_emp.id if linked_emp else 0,
                        'version': ver,
                        'has_image': has_image,
                    })
                    p._bus_send(
                        'tp.identity/changed',
                        {
                            'partner_id': p.id,
                            'employee_id': linked_emp.id if linked_emp else 0,
                            'name': p.name,
                            'version': ver,
                            'has_image': has_image,
                            'write_date': str(p.write_date),
                        },
                    )
                for e in emps:
                    pid = e.user_id.partner_id.id if (e.user_id and e.user_id.partner_id) else 0
                    key = (pid, e.id)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    ver = e.tp_avatar_version or (str(int(e.write_date.timestamp())) if e.write_date else '0')
                    has_image = (not str(ver).endswith('-0')) and (
                        e.id in real_emp_ids or bool(pid and pid in real_partner_ids)
                    )
                    items.append({
                        'partner_id': pid,
                        'user_ids': e.user_id.ids if e.user_id else [],
                        'employee_id': e.id,
                        'version': ver,
                        'has_image': has_image,
                    })
                    if pid and e.user_id and e.user_id.partner_id:
                        e.user_id.partner_id._bus_send(
                            'tp.identity/changed',
                            {
                                'partner_id': pid,
                                'employee_id': e.id,
                                'name': e.user_id.partner_id.name,
                                'version': ver,
                                'has_image': has_image,
                                'write_date': str(e.write_date),
                            },
                        )

                for np_id in sorted(slot['named_partners']):
                    np = Partner.browse(np_id).exists()
                    if np and np.user_ids:
                        np._bus_send(
                            'tp.identity/changed',
                            {
                                'partner_id': np.id,
                                'name': np.name,
                                'version': np.tp_avatar_version or '',
                                'write_date': str(np.write_date),
                            },
                        )

                if items:
                    group = benv.ref('base.group_user', raise_if_not_found=False)
                    if group:
                        benv['bus.bus']._sendone(
                            group,
                            'tp.identity/avatar_changed',
                            {'items': items, 'at': fields.Datetime.now().isoformat()},
                        )
        except Exception:
            _logger.warning('Identity avatar bus notification failed for %s', dbname, exc_info=True)

    env.cr.postcommit.add(_flush)


class EmployeeIdentity(models.Model):
    _inherit = 'hr.employee'

    tp_avatar_seq = fields.Integer(string='Số thứ tự phiên bản ảnh', default=0, copy=False, readonly=True, prefetch=False)
    tp_avatar_version = fields.Char(string='Phiên bản ảnh đại diện', copy=False, readonly=True, prefetch=False)
    tp_avatar_manual = fields.Boolean(
        string='Ảnh đại diện cập nhật thủ công',
        default=False,
        copy=False,
        readonly=True,
        prefetch=False,
    )

    @api.model
    def _tp_real_avatar_ids(self, employee_ids):
        """Return subset of ``employee_ids`` that have a real uploaded raster photo (ignoring Odoo default SVG)."""
        ids = [int(eid) for eid in (employee_ids or ()) if eid]
        if not ids:
            return set()
        real_emp = _real_photo_ids(self.env, 'hr.employee', ids)
        missing = [eid for eid in ids if eid not in real_emp]
        if missing:
            # Mirror _compute_avatar fallback: linked user partner photo counts if employee image is unset.
            emps = self.sudo().with_context(active_test=False).browse(missing).exists()
            pid_to_eids = {}
            for emp in emps:
                if emp.user_id and emp.user_id.partner_id:
                    pid_to_eids.setdefault(emp.user_id.partner_id.id, []).append(emp.id)
            if pid_to_eids:
                real_partners = _real_photo_ids(self.env, 'res.partner', list(pid_to_eids))
                for pid in real_partners:
                    real_emp.update(pid_to_eids[pid])
        return real_emp

    def tp_update_avatar(self, image_b64):
        """Dedicated avatar-only update RPC on hr.employee (enforces full ACL, company scope & admin guards)."""
        self.ensure_one()
        self.check_access('write')
        cleaned = validate_and_normalize_avatar(self.env, image_b64)
        self.write({'image_1920': cleaned})
        emp_su = self.sudo().with_context(bin_size=False)
        emp_su.invalidate_recordset(['image_1920', 'avatar_128', 'tp_avatar_seq', 'tp_avatar_version'])
        partner = emp_su.user_id.partner_id.sudo() if (emp_su.user_id and emp_su.user_id.partner_id) else self.env['res.partner']
        if partner:
            partner.invalidate_recordset(['image_1920', 'avatar_128', 'tp_avatar_seq', 'tp_avatar_version'])
        ver = emp_su._tp_get_avatar_version()
        has_image = bool(cleaned) and image_kind(emp_su) == 'photo'
        return {
            'employee_id': self.id,
            'partner_id': partner.id if partner else 0,
            'user_id': emp_su.user_id.id if emp_su.user_id else 0,
            'user_ids': emp_su.user_id.ids if emp_su.user_id else [],
            'version': ver,
            'has_image': has_image,
            'avatar_url': self._tp_avatar_url('avatar_128'),
        }

    def _tp_get_avatar_version(self):
        self.ensure_one()
        if self.tp_avatar_version:
            return self.tp_avatar_version
        if self.user_id and self.user_id.partner_id and self.user_id.partner_id.tp_avatar_version:
            return self.user_id.partner_id.tp_avatar_version
        return str(int(self.write_date.timestamp())) if self.write_date else '0'

    def _tp_avatar_url(self, field_name='avatar_128'):
        self.ensure_one()
        can_read_emp = bool(
            self.env.uid == SUPERUSER_ID
            or self.env(su=False)['hr.employee'].has_access('read')
        )
        ver = self._tp_get_avatar_version()
        model_name = 'hr.employee'
        if not can_read_emp:
            if self.active:
                model_name = 'hr.employee.public'
            else:
                emp_su = self.sudo()
                partner = emp_su.user_id.partner_id or emp_su.work_contact_id
                if partner:
                    p_ver = (
                        partner._tp_get_avatar_version()
                        if hasattr(partner, '_tp_get_avatar_version')
                        else ver
                    )
                    return f'/web/image/res.partner/{partner.id}/{field_name}?unique={p_ver}'
        return f'/web/image/{model_name}/{self.id}/{field_name}?unique={ver}'

    def _inverse_work_contact_details(self):
        # Native falls back to private_email; a work identity must never publish it.
        missing = self.env['hr.employee']
        for employee in self:
            if not employee.work_contact_id:
                missing += employee
            elif len(employee.work_contact_id.employee_ids) <= 1:
                partner = employee.work_contact_id
                if not employee.user_id and not partner.user_ids:
                    partner = partner.sudo()
                partner.write({'email': employee.work_email, 'phone': employee.work_phone})
        if missing:
            missing.sudo()._create_work_contacts()

    def _tp_assert_identity_mapping(self):
        for employee in self.filtered('user_id'):
            linked = self.sudo().with_context(active_test=False).search([('user_id', '=', employee.user_id.id)])
            if linked != employee or employee.work_contact_id != employee.user_id.partner_id or employee.user_id.partner_id.user_ids != employee.user_id:
                raise UserError(self.env._('Liên kết danh tính chưa duy nhất hoặc liên hệ công việc khác liên hệ của tài khoản. Quản trị viên cần đối chiếu hồ sơ trước khi đồng bộ.'))

    def _compute_avatar(self, avatar_field, image_field):
        super()._compute_avatar(avatar_field, image_field)
        for employee in self:
            if employee.user_id and not employee[image_field]:
                employee[avatar_field] = employee.user_id.partner_id[avatar_field]

    def _tp_identity_state(self):
        self.ensure_one()
        user = self.user_id.sudo()
        return {'employee': self.id, 'code': self.tp_employee_code, 'resource': self.resource_id.id,
                'user': user.id, 'partner': user.partner_id.id, 'work_contact': self.work_contact_id.id,
                'name': self.name, 'user_name': user.name,
                'employee_image': hashlib.sha256(self.with_context(bin_size=False).image_1920 or b'').hexdigest(),
                'user_image': hashlib.sha256(user.with_context(bin_size=False).image_1920 or b'').hexdigest()}

    def _tp_bump_avatar_metadata(self, *, mark_manual=None):
        """Assign consistent monotonic version token on changed employees and unique linked partners."""
        changed_emp_ids = []
        changed_partner_ids = []
        emp_rows = []
        partner_rows = []
        for employee in self.sudo().with_context(bin_size=False):
            img_hash = _avatar_digest(employee.image_1920)
            partner = employee.user_id.partner_id.sudo() if (employee.user_id and employee.user_id.partner_id) else self.env['res.partner']
            next_seq = max(int(employee.tp_avatar_seq or 0), int(partner.tp_avatar_seq or 0) if partner else 0) + 1
            token = _compute_avatar_token(next_seq, img_hash)
            emp_rows.append((employee.id, next_seq, token, mark_manual))
            changed_emp_ids.append(employee.id)
            if partner:
                # Only sync metadata if this partner uniquely belongs to this employee/user
                linked_emps = self.sudo().with_context(active_test=False).search([('user_id', '=', employee.user_id.id)])
                if linked_emps == employee and len(partner.with_context(active_test=False).user_ids) <= 1:
                    partner_rows.append((partner.id, next_seq, token))
                    changed_partner_ids.append(partner.id)
        _write_avatar_metadata(self.env, employee_rows=emp_rows, partner_rows=partner_rows)
        return changed_partner_ids, changed_emp_ids

    def _tp_sync_identity(self, keys):
        if not keys:
            return
        self._tp_assert_identity_mapping()
        synced_partner_ids = []
        for employee in self.filtered('user_id').with_context(bin_size=False):
            user = employee.user_id.sudo()
            # This is the account's partner, not an arbitrary work/customer contact.
            values = {}
            if 'name' in keys and user.name != employee.name:
                values['name'] = employee.name
            if 'image_1920' in keys and _raw_avatar_bytes(user.image_1920) != _raw_avatar_bytes(employee.image_1920):
                values['image_1920'] = employee.image_1920
            if values:
                user.with_context(_tp_identity=_IDENTITY).write(values)
                if user.partner_id:
                    synced_partner_ids.append(user.partner_id.id)
        if 'name' in keys and synced_partner_ids:
            _queue_avatar_bus_notification(self.env, changed_name_partner_ids=synced_partner_ids)

    @api.model_create_multi
    def create(self, vals_list):
        internal = self.env.context.get('_tp_identity') is _IDENTITY
        enti_sync = self.env.context.get('_tp_enti_image_sync') is _ENTI_IMAGE_SYNC
        meta_keys = {'tp_avatar_seq', 'tp_avatar_version', 'tp_avatar_manual'}
        cleaned_list = []
        for vals in vals_list:
            present_meta = set(vals) & meta_keys
            if present_meta and not internal and not enti_sync and not self.env.su:
                vals = dict(vals)
                for mk in present_meta:
                    if vals.get(mk) in (False, None, 0, ''):
                        vals.pop(mk, None)
                    else:
                        raise AccessError(self.env._('Trạng thái phiên bản ảnh do hệ thống quản lý.'))
            if 'image_1920' in vals and vals['image_1920'] and not internal and not enti_sync:
                vals = dict(
                    vals,
                    image_1920=validate_and_normalize_avatar(
                        self.env, vals['image_1920'], allow_odoo_generated_svg=bool(self.env.su),
                    ),
                )
            cleaned_list.append(vals)
        vals_list = cleaned_list
        employees = super().create(vals_list)
        manual_photos = self.env['hr.employee']
        auto_photos = self.env['hr.employee']
        for emp, vals in zip(employees.sudo().with_context(bin_size=False), vals_list):
            if image_kind(emp) == 'photo' and vals.get('image_1920') and not enti_sync:
                manual_photos |= emp
            elif emp.image_1920:
                # Auto-generated SVG placeholders or ENTI-sourced photos must remain eligible for future ENTI sync.
                auto_photos |= emp
        pids = []
        eids = []
        if manual_photos:
            p1, e1 = manual_photos._tp_bump_avatar_metadata(mark_manual=True)
            pids.extend(p1)
            eids.extend(e1)
        if auto_photos:
            p2, e2 = auto_photos._tp_bump_avatar_metadata(mark_manual=False)
            pids.extend(p2)
            eids.extend(e2)
        if pids or eids:
            _queue_avatar_bus_notification(self.env, partner_ids=pids, employee_ids=eids)
        return employees

    def write(self, vals):
        internal = self.env.context.get('_tp_identity') is _IDENTITY
        enti_sync = self.env.context.get('_tp_enti_image_sync') is _ENTI_IMAGE_SYNC
        present_meta = set(vals) & {'tp_avatar_seq', 'tp_avatar_version', 'tp_avatar_manual'}
        if present_meta and not internal and not enti_sync and not self.env.su:
            vals = dict(vals)
            recs_su = self.sudo()
            for mk in present_meta:
                incoming = vals.get(mk)
                if mk == 'tp_avatar_seq':
                    same = all(int(r.tp_avatar_seq or 0) == int(incoming or 0) for r in recs_su)
                elif mk == 'tp_avatar_manual':
                    same = all(bool(r.tp_avatar_manual) == bool(incoming) for r in recs_su)
                else:
                    same = all((r.tp_avatar_version or False) == (incoming or False) for r in recs_su)
                if same:
                    vals.pop(mk, None)
                else:
                    raise AccessError(self.env._('Trạng thái phiên bản ảnh do hệ thống quản lý.'))
        if 'work_contact_id' in vals and any(e.user_id and vals['work_contact_id'] != e.user_id.partner_id.id for e in self):
            raise AccessError(self.env._('Liên hệ công việc phải khớp liên hệ của tài khoản đã liên kết.'))
        if not internal and set(vals) & {'name', 'image_1920'}:
            self.check_access('write')
        if 'image_1920' in vals and vals['image_1920'] and not internal and not enti_sync:
            vals = dict(
                vals,
                image_1920=validate_and_normalize_avatar(
                    self.env, vals['image_1920'], allow_odoo_generated_svg=bool(self.env.su),
                ),
            )
        old_hashes = {}
        if 'image_1920' in vals and not internal:
            old_hashes = {
                e.id: _avatar_digest(e.image_1920)
                for e in self.sudo().with_context(bin_size=False)
            }
        result = super().write(vals)
        if not internal:
            self._tp_sync_identity(set(vals) & {'name', 'image_1920'})
            if 'image_1920' in vals:
                changed = self.env['hr.employee']
                for e in self.sudo().with_context(bin_size=False):
                    if _avatar_digest(e.image_1920) != old_hashes.get(e.id, '') or not e.tp_avatar_version:
                        changed |= e
                if changed:
                    mark_manual = False if enti_sync else True
                    pids, eids = changed._tp_bump_avatar_metadata(mark_manual=mark_manual)
                    _queue_avatar_bus_notification(self.env, partner_ids=pids, employee_ids=eids)
        return result

    def action_reconcile_identity(self):
        self._tp_account_admin(existing=True)
        wizard = self.env['tp.hr.identity.wizard'].create({'employee_id': self.id})
        return wizard.action_preview()


class UserIdentity(models.Model):
    _inherit = 'res.users'

    @api.model
    def action_get(self):
        return self.env.ref('tp_web_login.action_account_security').sudo().read()[0]

    def _get_employee_fields_to_sync(self):
        # Native only copies photos to empty employees and lets preferences rename HR.
        return [f for f in super()._get_employee_fields_to_sync() if f not in {'name', 'image_1920'}]

    def _tp_avatar_version(self):
        self.ensure_one()
        emp = self.sudo().employee_ids[:1]
        if emp and emp.tp_avatar_version:
            return emp.tp_avatar_version
        if self.partner_id:
            return self.partner_id._tp_get_avatar_version()
        return str(int(self.write_date.timestamp())) if self.write_date else '0'

    def _tp_has_real_avatar(self):
        self.ensure_one()
        emp = self.sudo().employee_ids[:1]
        if emp and emp.id in self.env['hr.employee']._tp_real_avatar_ids([emp.id]):
            return True
        if self.partner_id and self.partner_id.id in _real_photo_ids(self.env, 'res.partner', [self.partner_id.id]):
            return True
        return False

    def _tp_avatar_url(self, field_name='avatar_128', prefer_employee=False):
        self.ensure_one()
        ver = self._tp_avatar_version()
        emp = self.sudo().employee_ids[:1]
        if prefer_employee and emp:
            return emp._tp_avatar_url(field_name=field_name)
        return f'/web/image/res.users/{self.id}/{field_name}?unique={ver}'

    @api.model
    def tp_get_avatar_versions(self, targets=None):
        """Return current server avatar version map for internal directory/user/partner records."""
        self._tp_require_internal_caller()
        if not isinstance(targets, dict):
            return {'res.partner': {}, 'res.users': {}, 'hr.employee': {}}

        def _clean_ids(val):
            out = []
            seen = set()
            for item in (val or ()):
                if isinstance(item, bool):
                    continue
                try:
                    rid = int(item)
                except (TypeError, ValueError):
                    continue
                if rid > 0 and rid not in seen:
                    seen.add(rid)
                    out.append(rid)
                    if len(out) >= 200:
                        break
            return out

        res_partner = {}
        partner_ids = _clean_ids(targets.get('res.partner'))
        if partner_ids:
            partners = self.env['res.partner'].sudo().with_context(active_test=False).browse(partner_ids).exists()
            emp_by_p = {}
            if partners:
                emps = self.env['hr.employee'].sudo().with_context(active_test=False).search([
                    ('user_id.partner_id', 'in', partners.ids),
                ])
                for e in emps:
                    emp_by_p.setdefault(e.user_id.partner_id.id, e)
            real_p = _real_photo_ids(self.env, 'res.partner', partners.ids)
            real_e_linked = _real_photo_ids(self.env, 'hr.employee', [e.id for e in emp_by_p.values()])
            for p in partners:
                if not p.user_ids and p.id not in emp_by_p:
                    continue
                ver = p._tp_get_avatar_version()
                linked = emp_by_p.get(p.id)
                has_img = (not str(ver).endswith('-0')) and (
                    p.id in real_p or bool(linked and linked.id in real_e_linked)
                )
                res_partner[str(p.id)] = {
                    'version': ver,
                    'has_image': has_img,
                    'partner_id': p.id,
                    'employee_id': linked.id if linked else 0,
                }

        res_users = {}
        user_ids = _clean_ids(targets.get('res.users'))
        if user_ids:
            users = self.sudo().with_context(active_test=False).browse(user_ids).exists()
            u_pids = [u.partner_id.id for u in users if u.partner_id]
            u_eids = [u.employee_ids[:1].id for u in users if u.employee_ids[:1]]
            real_up = _real_photo_ids(self.env, 'res.partner', u_pids)
            real_ue = _real_photo_ids(self.env, 'hr.employee', u_eids)
            for u in users:
                if u.share and u.id != self.env.uid:
                    continue
                ver = u._tp_avatar_version()
                emp = u.employee_ids[:1]
                has_img = (not str(ver).endswith('-0')) and (
                    bool(u.partner_id and u.partner_id.id in real_up) or bool(emp and emp.id in real_ue)
                )
                res_users[str(u.id)] = {
                    'version': ver,
                    'has_image': has_img,
                    'partner_id': u.partner_id.id if u.partner_id else 0,
                    'employee_id': emp.id if emp else 0,
                }

        res_employee = {}
        emp_ids = _clean_ids(targets.get('hr.employee'))
        if emp_ids:
            emps = self.env['hr.employee'].sudo().with_context(active_test=False).browse(emp_ids).exists()
            allowed_emps = emps.filtered(lambda e: not e.company_id or e.company_id.id in self.env.companies.ids)
            real_emps = self.env['hr.employee']._tp_real_avatar_ids(allowed_emps.ids)
            for e in allowed_emps:
                ver = e._tp_get_avatar_version()
                has_img = (not str(ver).endswith('-0')) and (e.id in real_emps)
                res_employee[str(e.id)] = {
                    'version': ver,
                    'has_image': has_img,
                    'partner_id': e.user_id.partner_id.id if (e.user_id and e.user_id.partner_id) else 0,
                    'employee_id': e.id,
                }

        return {
            'res.partner': res_partner,
            'res.users': res_users,
            'hr.employee': res_employee,
        }

    def tp_update_avatar(self, image_b64):
        """Dedicated avatar-only update RPC on res.users (enforces full ACL, guards & employee sync)."""
        self.ensure_one()
        self.check_access('write')
        cleaned = validate_and_normalize_avatar(self.env, image_b64)
        self.write({'image_1920': cleaned})
        u_su = self.sudo().with_context(bin_size=False)
        partner = u_su.partner_id.sudo() if u_su.partner_id else self.env['res.partner']
        emp = u_su.employee_ids[:1].sudo()
        if emp:
            emp.invalidate_recordset(['image_1920', 'avatar_128', 'tp_avatar_seq', 'tp_avatar_version'])
        if partner:
            partner.invalidate_recordset(['image_1920', 'avatar_128', 'tp_avatar_seq', 'tp_avatar_version'])
        ver = u_su._tp_avatar_version()
        has_image = bool(cleaned) and u_su._tp_has_real_avatar()
        return {
            'user_id': self.id,
            'user_ids': [self.id],
            'partner_id': partner.id if partner else 0,
            'employee_id': emp.id if emp else 0,
            'version': ver,
            'has_image': has_image,
            'avatar_url': self._tp_avatar_url('avatar_128'),
        }

    def write(self, vals):
        if 'partner_id' in vals:
            employees = self.env['hr.employee'].sudo().with_context(active_test=False).search([('user_id', 'in', self.ids)])
            if any(e.user_id.partner_id.id != vals['partner_id'] for e in employees):
                raise AccessError(self.env._('Không được thay liên hệ định danh của tài khoản nhân viên đã liên kết.'))
        return super().write(vals)


class PartnerIdentity(models.Model):
    _inherit = 'res.partner'

    tp_avatar_seq = fields.Integer(string='Số thứ tự phiên bản ảnh', default=0, copy=False, readonly=True)
    tp_avatar_version = fields.Char(string='Phiên bản ảnh đại diện', copy=False, readonly=True)

    def tp_update_avatar(self, image_b64):
        """Dedicated avatar-only update RPC on res.partner (enforces full ACL, guards & employee sync)."""
        self.ensure_one()
        self.check_access('write')
        cleaned = validate_and_normalize_avatar(self.env, image_b64)
        self.write({'image_1920': cleaned})
        p_su = self.sudo().with_context(bin_size=False)
        p_su.invalidate_recordset(['image_1920', 'avatar_128', 'tp_avatar_seq', 'tp_avatar_version'])
        emp = self.env['hr.employee'].sudo().with_context(active_test=False).search(
            [('user_id.partner_id', '=', self.id)], limit=1,
        )
        if emp:
            emp.invalidate_recordset(['image_1920', 'avatar_128', 'tp_avatar_seq', 'tp_avatar_version'])
        ver = p_su._tp_get_avatar_version()
        has_image = bool(cleaned) and image_kind(p_su) == 'photo'
        return {
            'partner_id': self.id,
            'user_id': p_su.user_ids[:1].id if p_su.user_ids else 0,
            'user_ids': p_su.user_ids.ids,
            'employee_id': emp.id if emp else 0,
            'version': ver,
            'has_image': has_image,
            'avatar_url': self._tp_avatar_url('avatar_128'),
        }

    def _tp_get_avatar_version(self):
        self.ensure_one()
        if self.tp_avatar_version:
            return self.tp_avatar_version
        return str(int(self.write_date.timestamp())) if self.write_date else '0'

    def _tp_avatar_url(self, field_name='avatar_128'):
        self.ensure_one()
        return f'/web/image/res.partner/{self.id}/{field_name}?unique={self._tp_get_avatar_version()}'

    @api.model_create_multi
    def create(self, vals_list):
        internal = self.env.context.get('_tp_identity') is _IDENTITY
        meta_keys = {'tp_avatar_seq', 'tp_avatar_version'}
        cleaned_list = []
        for vals in vals_list:
            present_meta = set(vals) & meta_keys
            if present_meta and not internal and not self.env.su:
                vals = dict(vals)
                for mk in present_meta:
                    if vals.get(mk) in (False, None, 0, ''):
                        vals.pop(mk, None)
                    else:
                        raise AccessError(self.env._('Trạng thái phiên bản ảnh do hệ thống quản lý.'))
            cleaned_list.append(vals)
        vals_list = cleaned_list
        partners = super().create(vals_list)
        prt_rows = []
        changed_partners = []
        for partner in partners.sudo().with_context(bin_size=False):
            if partner.user_ids or partner.image_1920:
                img_hash = _avatar_digest(partner.image_1920)
                if img_hash or partner.user_ids:
                    next_seq = max(int(partner.tp_avatar_seq or 0), 0) + 1
                    token = _compute_avatar_token(next_seq, img_hash)
                    prt_rows.append((partner.id, next_seq, token))
                    changed_partners.append(partner.id)
        if prt_rows:
            _write_avatar_metadata(self.env, partner_rows=prt_rows)
            _queue_avatar_bus_notification(self.env, partner_ids=changed_partners)
        return partners

    def write(self, vals):
        internal = self.env.context.get('_tp_identity') is _IDENTITY
        enti_sync = self.env.context.get('_tp_enti_image_sync') is _ENTI_IMAGE_SYNC
        present_meta = set(vals) & {'tp_avatar_seq', 'tp_avatar_version'}
        if present_meta and not internal and not self.env.su:
            vals = dict(vals)
            recs_su = self.sudo()
            for mk in present_meta:
                incoming = vals.get(mk)
                if mk == 'tp_avatar_seq':
                    same = all(int(r.tp_avatar_seq or 0) == int(incoming or 0) for r in recs_su)
                else:
                    same = all((r.tp_avatar_version or False) == (incoming or False) for r in recs_su)
                if same:
                    vals.pop(mk, None)
                else:
                    raise AccessError(self.env._('Trạng thái phiên bản ảnh do hệ thống quản lý.'))
        employees = self.env['hr.employee'].sudo().with_context(active_test=False, bin_size=False).search([
            ('user_id.partner_id', 'in', self.ids),
        ]) if not internal and set(vals) & {'name', 'image_1920'} else self.env['hr.employee']
        if 'name' in vals and any(e.name != vals['name'] for e in employees):
            raise AccessError(self.env._('Họ tên chính thức được quản lý tại hồ sơ nhân viên. Vui lòng liên hệ bộ phận Nhân sự.'))
        # Native access is checked before the narrow employee synchronization.
        if employees:
            employees._tp_assert_identity_mapping()
        if 'image_1920' in vals and vals['image_1920'] and not internal and not enti_sync:
            # Enforce strict raster validation for user/employee identity partners (blocks SVG/script RPC bypass).
            if employees or any(p.user_ids for p in self.sudo()):
                vals = dict(
                    vals,
                    image_1920=validate_and_normalize_avatar(
                        self.env, vals['image_1920'], allow_odoo_generated_svg=bool(self.env.su),
                    ),
                )
        old_hashes = {}
        old_names = {}
        if 'image_1920' in vals and not internal:
            old_hashes = {
                p.id: _avatar_digest(p.image_1920)
                for p in self.sudo().with_context(bin_size=False)
            }
        if 'name' in vals and not internal:
            old_names = {p.id: p.name for p in self.sudo()}
        result = super().write(vals)
        if not internal and 'image_1920' in vals:
            changed_partners = []
            changed_emps = []
            emp_rows = []
            partner_rows = []
            emp_by_partner = {e.user_id.partner_id.id: e for e in employees if e.user_id and e.user_id.partner_id}
            for partner in self.sudo().with_context(bin_size=False):
                if not partner.user_ids and partner.id not in emp_by_partner:
                    continue
                new_hash = _avatar_digest(partner.image_1920)
                if new_hash == old_hashes.get(partner.id, '') and partner.tp_avatar_version:
                    continue
                emp = emp_by_partner.get(partner.id)
                if emp and _raw_avatar_bytes(emp.image_1920) != _raw_avatar_bytes(partner.image_1920):
                    emp.with_context(_tp_identity=_IDENTITY).write({'image_1920': partner.image_1920})
                next_seq = max(int(partner.tp_avatar_seq or 0), int(emp.tp_avatar_seq or 0) if emp else 0) + 1
                token = _compute_avatar_token(next_seq, new_hash)
                partner_rows.append((partner.id, next_seq, token))
                changed_partners.append(partner.id)
                if emp:
                    emp_rows.append((emp.id, next_seq, token, not enti_sync))
                    changed_emps.append(emp.id)
            if emp_rows or partner_rows:
                _write_avatar_metadata(self.env, employee_rows=emp_rows, partner_rows=partner_rows)
            if changed_partners or changed_emps:
                _queue_avatar_bus_notification(self.env, partner_ids=changed_partners, employee_ids=changed_emps)
        if not internal and 'name' in vals:
            named_pids = [
                p.id for p in self.sudo()
                if p.user_ids and p.name != old_names.get(p.id)
            ]
            if named_pids:
                _queue_avatar_bus_notification(self.env, changed_name_partner_ids=named_pids)
        return result


class ResourceIdentity(models.Model):
    _inherit = 'resource.resource'

    def write(self, vals):
        employees = self.env['hr.employee'].sudo().with_context(active_test=False).search([
            ('resource_id', 'in', self.ids), ('user_id', '!=', False),
        ]) if 'name' in vals else self.env['hr.employee']
        if employees and not self.env.su:
            employees.with_env(self.env).check_access('write')
        result = super().write(vals)
        if employees:
            employees._tp_sync_identity({'name'})
        return result


class IdentityWizard(models.TransientModel):
    _name = 'tp.hr.identity.wizard'
    _table = 'tp_tam_doi_chieu_danh_tinh_nhan_vien'
    _description = 'Đối chiếu danh tính tài khoản nhân viên'

    employee_id = fields.Many2one('hr.employee', required=True, readonly=True, string='Hồ sơ nhân viên')
    employee_code = fields.Char(related='employee_id.tp_employee_code', string='Mã nhân viên')
    account_name = fields.Char(related='employee_id.user_id.name', string='Tên tài khoản')
    employee_image = fields.Image(related='employee_id.image_128', readonly=True)
    account_image = fields.Image(related='employee_id.user_id.image_128', readonly=True)
    choice = fields.Selection([('employee', 'Giữ ảnh hồ sơ nhân viên'), ('account', 'Giữ ảnh tài khoản')], string='Ảnh thống nhất')
    reason = fields.Text(required=True, string='Lý do', default='Đối chiếu tên và ảnh giữa hồ sơ nhân viên và tài khoản')
    preview = fields.Text(readonly=True, string='Kết quả đối chiếu')
    expected_digest = fields.Char(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.pop('preview', None)
            vals.pop('expected_digest', None)
        return super().create(vals_list)

    def write(self, vals):
        if set(vals) & {'preview', 'expected_digest'} and self.env.context.get('_tp_identity') is not _IDENTITY:
            raise AccessError(self.env._('Bản đối chiếu phải do máy chủ tạo.'))
        return super().write(vals)

    def _digest(self, employee):
        return hashlib.sha256(json.dumps([employee._tp_identity_state(), self.choice, self.reason], sort_keys=True).encode()).hexdigest()

    def action_preview(self):
        self.ensure_one()
        employee = self.employee_id._tp_account_admin(existing=True).with_context(bin_size=False)
        employee._tp_assert_identity_mapping()
        partner = employee.user_id.sudo().partner_id
        left, right = image_kind(employee), image_kind(partner)
        if not self.choice:
            if left == 'photo' and right != 'photo':
                self.choice = 'employee'
            elif right == 'photo' and left != 'photo':
                self.choice = 'account'
            elif _raw_avatar_bytes(employee.image_1920) == _raw_avatar_bytes(partner.image_1920) or (left != 'photo' and right != 'photo'):
                self.choice = 'employee'
        kinds = {'empty': 'Chưa có ảnh', 'generated': 'Ảnh chữ cái tự tạo', 'photo': 'Ảnh đã tải lên'}
        text = f'Ảnh hồ sơ: {kinds[left]}.\nẢnh tài khoản: {kinds[right]}.'
        text += ('\nHọ tên hồ sơ và tài khoản đã khớp.' if employee.name == partner.name
                 else f'\nTên tài khoản sẽ được đổi từ “{partner.name}” thành “{employee.name}”.')
        text += '\nTên đăng nhập, mật khẩu và xác thực hai bước được giữ nguyên.'
        if not self.choice:
            text += '\nHai bên có ảnh thật khác nhau: admin cần chọn ảnh, không tự ghi đè.'
        self.with_context(_tp_identity=_IDENTITY).write({'preview': text, 'expected_digest': self._digest(employee)})
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new', 'name': 'Đối chiếu danh tính'}

    def action_apply(self):
        self.ensure_one()
        employee = self.employee_id._tp_account_admin(existing=True).with_context(bin_size=False)
        employee._tp_assert_identity_mapping()
        self.env.cr.execute('SELECT id FROM hr_employee WHERE id=%s FOR UPDATE', [employee.id])
        self.env.cr.execute('SELECT id FROM resource_resource WHERE id=%s FOR UPDATE', [employee.resource_id.id])
        self.env.cr.execute('SELECT id FROM res_partner WHERE id=%s FOR UPDATE', [employee.user_id.partner_id.id])
        self.env.invalidate_all()
        if not self.choice or not (self.reason or '').strip() or self.expected_digest != self._digest(employee):
            raise UserError(self.env._('Chọn ảnh, nhập lý do và xem trước lại trước khi xác nhận.'))
        with self.env.registry.cursor() as current_cr:
            current_cr.execute('SET TRANSACTION READ ONLY')
            current_env = api.Environment(current_cr, self.env.uid, dict(self.env.context))
            current = current_env['hr.employee'].browse(employee.id).exists()
            if current and self._digest(current) != self._digest(employee):
                raise UserError(self.env._('Danh tính vừa đổi từ phiên khác. Hãy xem trước lại.'))
        before = employee._tp_identity_state()
        with self.env.cr.savepoint():
            image = employee.image_1920 if self.choice == 'employee' else employee.user_id.sudo().image_1920
            employee.with_context(_tp_identity=_IDENTITY).write({'image_1920': image})
            employee._tp_sync_identity({'name', 'image_1920'})
            pids, eids = employee._tp_bump_avatar_metadata(mark_manual=True)
            _queue_avatar_bus_notification(self.env, partner_ids=pids, employee_ids=eids)
            self.env['tp.hr.employee.audit']._tp_record([{
                'action': 'identity', 'employee_ref': employee.id, 'employee_name': employee.name,
                'employee_code': employee.tp_employee_code, 'company_id': employee.company_id.id,
                'reason': self.reason, 'snapshot': {'before': before, 'preview': self.preview, 'after': employee._tp_identity_state()},
            }])
            employee.message_post(body=self.env._('Đã đồng bộ tên và ảnh hồ sơ với tài khoản. Lý do: %s', self.reason))
            self.with_context(_tp_identity=_IDENTITY).write({'expected_digest': False})
        return {'type': 'ir.actions.act_window_close'}


class IrHttpAvatarSession(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        result = super().session_info()
        user = self.env.user
        if user and user._is_internal():
            emp = user._tp_main_employee().sudo() if hasattr(user, '_tp_main_employee') else user.sudo().employee_ids[:1]
            result['tp_avatar_version'] = user._tp_avatar_version()
            result['tp_avatar_has_image'] = bool(user._tp_has_real_avatar())
            result['tp_employee_id'] = emp.id if emp else 0
        return result
