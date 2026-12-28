from collections import defaultdict
import unicodedata

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.addons.tp_organization.models.subsidiary import mother_company_short_name


_EXEC_DEPT_TOKENS = frozenset({
    'ban giam doc',
    'ban lanh dao',
})


def _fold_vi(text):
    raw = str(text or '').strip()
    if not raw:
        return ''
    normalized = unicodedata.normalize('NFKD', raw)
    stripped = ''.join(ch for ch in normalized if not unicodedata.combining(ch))
    return stripped.replace('đ', 'd').replace('Đ', 'D').casefold()


def _is_exec_dept_name(name):
    return _fold_vi(name) in _EXEC_DEPT_TOKENS


def _is_chairman_title(job_name, job_title):
    for text in (job_title, job_name):
        folded = _fold_vi(text)
        if not folded:
            continue
        if 'chu tich' in folded and 'pho chu tich' not in folded:
            return True
    return False


def _exec_subrank(job_name, job_title):
    combined = f'{_fold_vi(job_title)} {_fold_vi(job_name)}'.strip()
    if 'pho tong giam doc' in combined:
        return 2
    if 'tong giam doc' in combined:
        return 1
    if 'pho giam doc' in combined:
        return 4
    if 'giam doc' in combined:
        return 3
    return 5


def _is_deputy_title(job_name, job_title):
    for text in (job_title, job_name):
        folded = _fold_vi(text)
        if not folded:
            continue
        if 'pho phong' in folded or (
            ('pho giam doc' in folded or 'p. giam doc' in folded or 'p giam doc' in folded)
            and 'pho tong giam doc' not in folded
        ):
            return True
    return False


def _is_unit_lead_title(job_name, job_title):
    for text in (job_title, job_name):
        folded = _fold_vi(text)
        if not folded:
            continue
        if _is_chairman_title(text, '') or 'tong giam doc' in folded or _is_deputy_title(text, ''):
            continue
        if 'truong phong' in folded or 'giam doc' in folded or 'ke toan truong' in folded or 'quan doc' in folded:
            return True
    return False


def _initials_for_name(name):
    parts = [p for p in str(name or '').strip().split() if p]
    if not parts:
        return '?'
    if len(parts) == 1:
        return parts[0][:2].upper()
    return f'{parts[0][0]}{parts[-1][0]}'.upper()


def _find_cycles(edges):
    """Return set of node IDs participating in or pointing directly into a cycle."""
    cycle_nodes = set()
    state = {}  # 0=unvisited, 1=visiting, 2=done

    for start in edges:
        if state.get(start) == 2:
            continue
        path = []
        path_idx = {}
        cur = start
        while cur is not None and state.get(cur, 0) == 0:
            state[cur] = 1
            path_idx[cur] = len(path)
            path.append(cur)
            nxt = edges.get(cur)
            cur = nxt if nxt in edges else None
        if cur is not None and state.get(cur) == 1 and cur in path_idx:
            cycle_nodes.update(path[path_idx[cur]:])
        for node in path:
            state[node] = 2
    return cycle_nodes


class TpHrOrgChart(models.AbstractModel):
    _name = 'tp.hr.org.chart'
    _description = 'Sơ đồ tổ chức và quản lý doanh nghiệp'

    @api.model
    def get_org_chart_data(self, filters=None):
        filters = filters or {}
        company = self.env.company
        user = self.env.user
        if not user or not user.active or user.share:
            raise AccessError(self.env._('Bạn không có quyền xem sơ đồ tổ chức.'))

        is_hr = user.has_group('hr.group_hr_user')
        can_manage_org = (
            user.has_group('hr.group_hr_manager')
            or user.has_group('base.group_system')
            or (hasattr(user, '_tp_is_system_admin') and user._tp_is_system_admin())
        )
        source_model = 'hr.employee' if is_hr else 'hr.employee.public'

        dept_id_filter = int(filters.get('department_id') or 0) or False
        search_term = str(filters.get('search') or '').strip()
        folded_search = _fold_vi(search_term)
        only_anomalies = bool(filters.get('only_anomalies'))

        raw_unit_scope = filters.get('unit_scope')
        active_sub = self.env['tp.subsidiary']
        if raw_unit_scope == 'all':
            unit_scope = 'all'
        elif raw_unit_scope in (None, False, '', 'mother'):
            unit_scope = 'mother'
        else:
            try:
                sub_id = int(raw_unit_scope)
            except (TypeError, ValueError):
                sub_id = 0
            if sub_id > 0:
                active_sub = self.env['tp.subsidiary'].sudo(False).with_context(active_test=False).browse(sub_id).exists()
                if active_sub and active_sub.company_id == company:
                    unit_scope = active_sub.id
                else:
                    active_sub = self.env['tp.subsidiary']
                    unit_scope = 'mother'
            else:
                unit_scope = 'mother'

        # Public-safe read domain strictly scoped to active company + selected unit scope.
        emp_domain = [('company_id', '=', company.id), ('active', '=', True)]
        dept_domain = [('company_id', 'in', [False, company.id])]
        if unit_scope == 'mother':
            emp_domain.append(('tp_subsidiary_id', '=', False))
            dept_domain.append(('tp_subsidiary_id', '=', False))
        elif active_sub:
            emp_domain.append(('tp_subsidiary_id', '=', active_sub.id))
            dept_domain.append(('tp_subsidiary_id', '=', active_sub.id))

        employees = self.env[source_model].sudo(False).with_context(active_test=True).search(
            emp_domain,
            order='sequence, name, id',
        )
        departments = self.env['hr.department'].sudo(False).with_context(active_test=True).search(
            dept_domain,
            order='tp_sequence, id',
        )

        emp_ids = set(employees.ids)
        dept_ids = set(departments.ids)
        dept_map = {d.id: d for d in departments}

        # Check exec departments respecting parent chain without risking loop.
        exec_dept_ids = set()
        for dept in departments:
            cur = dept
            seen = set()
            while cur and cur.id not in seen:
                seen.add(cur.id)
                if _is_exec_dept_name(cur.name):
                    exec_dept_ids.add(dept.id)
                    break
                cur = cur.parent_id if cur.parent_id and cur.parent_id.id in dept_map else self.env['hr.department']

        # Read structural metadata safely via sudo strictly for anomaly booleans & active public mapping;
        # NEVER return private/archived/cross-company fields or names to non-HR users!
        emp_raw = {}
        self_emp = self.env['hr.employee'].sudo().search([
            ('user_id', '=', user.id),
            ('company_id', '=', company.id),
            ('active', '=', True),
        ], limit=1)
        self_emp_id = self_emp.id if self_emp else False

        hr_emp_records = self.env['hr.employee'].sudo().with_context(active_test=False).browse(employees.ids)
        for hr_rec in hr_emp_records:
            parent = hr_rec.parent_id
            emp_raw[hr_rec.id] = {
                'parent_id': parent.id if parent else False,
                'parent_active': bool(parent.active) if parent else True,
                'parent_company_id': parent.company_id.id if parent and parent.company_id else company.id,
                'parent_name': parent.name if parent else '',
                'avatar_version': hr_rec._tp_get_avatar_version(),
            }

        dept_raw = {}
        kd_heads_by_dept = defaultdict(set)
        if 'tp.kd.department.role' in self.env and dept_ids:
            Role = self.env['tp.kd.department.role'].sudo()
            today = fields.Date.context_today(Role)
            kd_roles = Role.search([
                ('company_id', '=', company.id),
                ('department_id', 'in', list(dept_ids)),
                ('active', '=', True),
            ]).filtered(lambda r: (not r.date_start or r.date_start <= today) and (not r.date_end or r.date_end >= today))
            user_to_emp = {hr_rec.user_id.id: hr_rec.id for hr_rec in hr_emp_records if hr_rec.user_id}
            for role in kd_roles:
                eid = user_to_emp.get(role.user_id.id)
                if eid:
                    kd_heads_by_dept[role.department_id.id].add(eid)

        for d_sudo in self.env['hr.department'].sudo().browse(departments.ids):
            mgr = d_sudo.manager_id
            dept_raw[d_sudo.id] = {
                'manager_id': mgr.id if mgr else False,
                'manager_active': bool(mgr.active) if mgr else True,
                'manager_company_id': mgr.company_id.id if mgr and mgr.company_id else company.id,
                'manager_name': mgr.name if mgr else '',
                'parent_id': d_sudo.parent_id.id if d_sudo.parent_id else False,
            }

        # Cycle detection on active company employees & departments
        emp_edges = {}
        for eid, info in emp_raw.items():
            pid = info['parent_id']
            if pid and pid in emp_ids:
                emp_edges[eid] = pid
        emp_cycle_ids = _find_cycles(emp_edges)

        dept_edges = {}
        for did, info in dept_raw.items():
            pid = info['parent_id']
            if pid and pid in dept_ids:
                dept_edges[did] = pid
        dept_cycle_ids = _find_cycles(dept_edges)

        # Managed departments map per active manager (handles kiêm nhiệm cleanly without duplicating headcount)
        managed_depts_by_emp = defaultdict(list)
        dept_verified_manager = {}
        dept_lead_conflicts = set()
        for dept in departments:
            info = dept_raw.get(dept.id, {})
            mid = info.get('manager_id')
            verified_mid = False
            if mid and mid in emp_ids and info.get('manager_active') and info.get('manager_company_id') == company.id:
                verified_mid = mid
                managed_depts_by_emp[mid].append({
                    'id': dept.id,
                    'name': dept.name,
                    'kind': dept.tp_department_kind or 'standard',
                })
            dept_verified_manager[dept.id] = verified_mid
            kd_set = kd_heads_by_dept.get(dept.id, set())
            if len(kd_set) > 1:
                dept_lead_conflicts.add(dept.id)
            elif kd_set and (not verified_mid or kd_set != {verified_mid}):
                dept_lead_conflicts.add(dept.id)

        # Direct active report count per manager in company
        direct_reports_map = defaultdict(list)
        for emp in employees:
            pid = emp_raw.get(emp.id, {}).get('parent_id')
            if pid and pid in emp_ids and pid != emp.id:
                direct_reports_map[pid].append(emp.id)

        # Anomaly analysis + per-employee & per-department flags
        anomalies = []
        emp_flags = defaultdict(list)
        dept_flags = defaultdict(list)

        def add_anomaly(code, severity, scope, rec_id, label, detail, target_model=None, target_id=None):
            item = {
                'code': code,
                'severity': severity,
                'scope': scope,
                'record_id': rec_id,
                'label': label,
                'detail': detail,
                'target_model': target_model if (can_manage_org and target_model) else False,
                'target_id': target_id if (can_manage_org and target_id) else False,
            }
            anomalies.append(item)
            target_flag = {'code': code, 'severity': severity, 'label': label}
            if scope == 'employee':
                emp_flags[rec_id].append(target_flag)
            elif scope == 'department':
                dept_flags[rec_id].append(target_flag)

        # Build basic employee lookup & identify chairman/execs from real job titles ONLY (never admin tier!)
        chairman_ids = []
        exec_ids = []
        dept_members = defaultdict(list)
        unassigned_emp_ids = []
        emp_nodes = {}

        for emp in employees:
            did = emp.department_id.id if emp.department_id and emp.department_id.id in dept_map else False
            job_name = emp.job_id.name if emp.job_id else ''
            job_title = (emp.job_title or '').strip() or job_name or ''
            is_chair = (not active_sub) and _is_chairman_title(job_name, job_title)
            if active_sub:
                folded_j = f'{_fold_vi(job_title)} {_fold_vi(job_name)}'.strip()
                is_sub_dir = (
                    (active_sub.sudo().director_employee_id.id == emp.id)
                    or ('giam doc' in folded_j)
                )
                is_exec = is_sub_dir
            else:
                # In mother or ecosystem view, only mother-company executives sit in Mother Executive Board.
                is_mother_emp = not emp.tp_subsidiary_id
                is_exec = (not is_chair) and is_mother_emp and (
                    (did in exec_dept_ids)
                    or ('tong giam doc' in _fold_vi(job_title))
                    or ('tong giam doc' in _fold_vi(job_name))
                )
            if is_chair:
                chairman_ids.append(emp.id)
            elif is_exec:
                exec_ids.append(emp.id)

            if did:
                dept_members[did].append(emp.id)
            elif not is_chair and not is_exec:
                unassigned_emp_ids.append(emp.id)

        # Role detection per employee
        dept_manager_set = set(v for v in dept_verified_manager.values() if v)
        for emp in employees:
            eid = emp.id
            did = emp.department_id.id if emp.department_id and emp.department_id.id in dept_map else False
            dept = dept_map.get(did)
            job_name = emp.job_id.name if emp.job_id else ''
            job_title = (emp.job_title or '').strip() or job_name or 'Chưa khai báo chức danh'
            raw_info = emp_raw.get(eid, {})
            pid = raw_info.get('parent_id')

            if eid in chairman_ids:
                unit_role = 'chairman'
                unit_role_label = 'Chủ tịch'
            elif eid in exec_ids:
                unit_role = 'executive'
                unit_role_label = job_title if job_title != 'Chưa khai báo chức danh' else 'Ban Giám đốc'
            elif eid == dept_verified_manager.get(did) or eid in dept_manager_set:
                unit_role = 'dept_head'
                unit_role_label = 'Giám đốc / Trưởng phòng'
            elif _is_deputy_title(job_name, job_title):
                unit_role = 'deputy'
                unit_role_label = 'Phó phòng'
            else:
                unit_role = 'staff'
                unit_role_label = 'Nhân viên'

            # Validate employee reporting integrity
            valid_parent_id = False
            valid_parent_name = ''
            if pid:
                if pid == eid:
                    add_anomaly(
                        'self_manager', 'danger', 'employee', eid,
                        'Tự quản lý chính mình',
                        f'{emp.name} đang khai báo quản lý trực tiếp là chính mình.',
                        'hr.employee', eid,
                    )
                elif not raw_info.get('parent_active'):
                    detail = (
                        f'{emp.name}: quản lý trực tiếp ({raw_info.get("parent_name")}) đã nghỉ việc hoặc lưu trữ.'
                        if is_hr
                        else f'{emp.name}: quản lý trực tiếp không còn hiệu lực.'
                    )
                    add_anomaly(
                        'inactive_manager', 'warning', 'employee', eid,
                        'Quản lý đã nghỉ việc',
                        detail,
                        'hr.employee', eid,
                    )
                elif raw_info.get('parent_company_id') != company.id:
                    add_anomaly(
                        'cross_company_relation', 'danger', 'employee', eid,
                        'Quản lý khác công ty',
                        f'{emp.name}: quản lý trực tiếp đang thuộc công ty khác.',
                        'hr.employee', eid,
                    )
                elif eid in emp_cycle_ids:
                    add_anomaly(
                        'manager_cycle', 'danger', 'employee', eid,
                        'Vòng lặp quản lý',
                        f'{emp.name}: nằm trong vòng lặp quan hệ quản lý trực tiếp.',
                        'hr.employee', eid,
                    )
                elif pid in emp_ids:
                    valid_parent_id = pid
                    valid_parent_name = raw_info.get('parent_name') or ''
            elif eid not in chairman_ids:
                add_anomaly(
                    'missing_direct_manager', 'info', 'employee', eid,
                    'Chưa khai báo quản lý trực tiếp',
                    f'{emp.name} ({dept.name if dept else "Chưa xếp đơn vị"}) chưa có quản lý trực tiếp.',
                    'hr.employee', eid,
                )

            managed_list = managed_depts_by_emp.get(eid, [])
            is_dual_hat = any(m['id'] != did for m in managed_list)

            # Strictly whitelist fields (ZERO salary, contract, mobile_phone, account, admin role, or private fields!)
            has_avatar = bool(emp.avatar_128)
            avatar_ver = (
                raw_info.get('avatar_version')
                or (emp.tp_avatar_version if hasattr(emp, 'tp_avatar_version') else '')
                or (str(int(emp.write_date.timestamp())) if emp.write_date else '0')
            )
            avatar_url = f'/web/image/{source_model}/{eid}/avatar_128?unique={avatar_ver}' if has_avatar else ''
            emp_nodes[eid] = {
                'id': eid,
                'name': emp.name,
                'initials': _initials_for_name(emp.name),
                'avatar_url': avatar_url,
                'avatar_version': avatar_ver if has_avatar else '',
                'has_avatar': has_avatar,
                'job_title': job_title,
                'job_name': job_name or '',
                'unit_role': unit_role,
                'unit_role_label': unit_role_label,
                'department_id': did or False,
                'department_name': (dept.complete_name or dept.name) if dept else 'Chưa khai báo phòng ban',
                'department_kind': dept.tp_department_kind if dept else 'standard',
                'subsidiary_id': emp.tp_subsidiary_id.id or False,
                'unit_name': emp.tp_subsidiary_id.name if emp.tp_subsidiary_id else mother_company_short_name(company),
                'parent_id': valid_parent_id,
                'parent_name': valid_parent_name,
                'direct_report_count': len(direct_reports_map.get(eid, [])),
                'managed_departments': managed_list,
                'is_dual_hat': is_dual_hat,
                'is_self': bool(self_emp_id and eid == self_emp_id),
                'can_open_profile': True,
                'flags': emp_flags[eid],
            }

        # Validate department structure, cycles, managers, and lead conflicts
        for dept in departments:
            if dept.id in exec_dept_ids:
                continue
            info = dept_raw.get(dept.id, {})
            mid = info.get('manager_id')
            verified_mid = dept_verified_manager.get(dept.id)
            if dept.id in dept_cycle_ids:
                add_anomaly(
                    'department_cycle', 'danger', 'department', dept.id,
                    'Vòng lặp phòng ban',
                    f'Đơn vị "{dept.name}" nằm trong vòng lặp phòng ban cha/con.',
                    'hr.department', dept.id,
                )
            if mid:
                if not info.get('manager_active'):
                    detail = (
                        f'Đơn vị "{dept.name}": người phụ trách ({info.get("manager_name")}) đã lưu trữ/nghỉ việc.'
                        if is_hr
                        else f'Đơn vị "{dept.name}": người phụ trách không còn hiệu lực.'
                    )
                    add_anomaly(
                        'inactive_manager', 'warning', 'department', dept.id,
                        'Người phụ trách không còn hiệu lực',
                        detail,
                        'hr.department', dept.id,
                    )
                elif info.get('manager_company_id') != company.id:
                    add_anomaly(
                        'cross_company_relation', 'danger', 'department', dept.id,
                        'Người phụ trách khác công ty',
                        f'Đơn vị "{dept.name}" đang gắn người phụ trách thuộc công ty khác.',
                        'hr.department', dept.id,
                    )
            elif dept_members.get(dept.id):
                add_anomaly(
                    'missing_department_manager', 'warning', 'department', dept.id,
                    'Chưa khai báo phụ trách',
                    f'Đơn vị "{dept.name}" hiện có {len(dept_members[dept.id])} nhân sự nhưng chưa gắn Người phụ trách.',
                    'hr.department', dept.id,
                )

            # Check conflict between declared hr.department.manager_id, tp.kd.department.role, or unit lead job titles
            if dept.id in dept_lead_conflicts:
                add_anomaly(
                    'role_conflict', 'danger', 'department', dept.id,
                    'Cần kiểm tra / Chưa thống nhất',
                    f'Đơn vị "{dept.name}": người phụ trách HR và vai trò phụ trách KH-KD đang khác nhau.',
                    'hr.department', dept.id,
                )
            else:
                lead_title_holders = [
                    eid for eid in dept_members.get(dept.id, [])
                    if _is_unit_lead_title(emp_nodes[eid]['job_name'], emp_nodes[eid]['job_title'])
                ]
                if lead_title_holders and (not verified_mid or verified_mid not in lead_title_holders and emp_nodes.get(verified_mid, {}).get('department_id') == dept.id):
                    add_anomaly(
                        'role_conflict', 'warning', 'department', dept.id,
                        'Cần kiểm tra / Chưa thống nhất',
                        f'Đơn vị "{dept.name}": chức vụ Trưởng/Giám đốc phòng chưa khớp với trường Người quản lý đơn vị.',
                        'hr.department', dept.id,
                    )

        if not chairman_ids and not active_sub:
            anomalies.insert(0, {
                'code': 'missing_chairman',
                'severity': 'warning',
                'scope': 'company',
                'record_id': company.id,
                'label': 'Chưa khai báo Chủ tịch',
                'detail': 'Chưa có nhân sự đang làm việc giữ chức vụ Chủ tịch. Hệ thống không tự gán tài khoản quản trị phần mềm thay thế.',
                'target_model': 'hr.employee' if can_manage_org else False,
                'target_id': False,
            })

        # Ensure all flags arrays are populated on emp_nodes (after dept anomaly loop too)
        for eid, node in emp_nodes.items():
            node['flags'] = list(emp_flags[eid])

        def _matches_node(node):
            if not folded_search:
                return True
            haystack = ' '.join([
                _fold_vi(node['name']),
                _fold_vi(node['job_title']),
                _fold_vi(node['department_name']),
                _fold_vi(node['unit_role_label']),
            ])
            return folded_search in haystack

        def _build_forest(member_ids, force_include_ids=None):
            member_set = set(member_ids)
            children_map = defaultdict(list)
            roots = []
            for eid in member_ids:
                pid = emp_nodes[eid]['parent_id']
                if pid and pid in member_set and pid != eid and eid not in emp_cycle_ids:
                    children_map[pid].append(eid)
                else:
                    roots.append(eid)

            role_priority = {'chairman': 0, 'executive': 1, 'dept_head': 2, 'deputy': 3, 'staff': 4}

            def _sort_key(eid):
                node = emp_nodes[eid]
                return (
                    role_priority.get(node['unit_role'], 5),
                    _exec_subrank(node['job_name'], node['job_title']),
                    0 if children_map.get(eid) else 1,
                    _fold_vi(node['name']),
                    eid,
                )

            def _build_subtree(eid, visited):
                if eid in visited:
                    return None
                next_visited = visited | {eid}
                sub_children = []
                for cid in sorted(children_map.get(eid, []), key=_sort_key):
                    child_tree = _build_subtree(cid, next_visited)
                    if child_tree:
                        sub_children.append(child_tree)
                node_data = dict(emp_nodes[eid])
                match_self = _matches_node(node_data)
                match_descendant = any(c['_visible'] for c in sub_children)
                has_issue = bool(node_data['flags'])
                if only_anomalies and not has_issue and not match_descendant:
                    visible = False
                else:
                    visible = match_self or match_descendant or (force_include_ids and eid in force_include_ids)
                if folded_search and not match_self and not match_descendant:
                    visible = False
                return {
                    'node': node_data,
                    'children': [c for c in sub_children if c['_visible']],
                    '_visible': visible,
                    'matched': match_self and bool(folded_search),
                }

            result = []
            for rid in sorted(roots, key=_sort_key):
                tree = _build_subtree(rid, frozenset())
                if tree and tree['_visible']:
                    result.append(tree)
            return result

        # Filter helper strip internal _visible keys cleanly before RPC serialization
        def _strip_tree(tree_list):
            cleaned = []
            for item in tree_list:
                cleaned.append({
                    'node': item['node'],
                    'children': _strip_tree(item['children']),
                    'matched': item.get('matched', False),
                })
            return cleaned

        parent_dept_ids = {
            info['parent_id']
            for did, info in dept_raw.items()
            if info.get('parent_id') and did not in dept_cycle_ids
        }

        def _is_in_dept_subtree(did, target_did):
            if not target_did:
                return True
            cur_id = did
            seen = set()
            while cur_id and cur_id not in seen:
                if cur_id == target_did:
                    return True
                seen.add(cur_id)
                cur_id = dept_raw.get(cur_id, {}).get('parent_id')
            return False

        chairman_nodes = [
            emp_nodes[eid]
            for eid in sorted(chairman_ids, key=lambda eid: (_fold_vi(emp_nodes[eid]['name']), eid))
            if _is_in_dept_subtree(emp_nodes[eid]['department_id'], dept_id_filter)
        ]
        if folded_search:
            chairman_nodes = [n for n in chairman_nodes if _matches_node(n)]

        exec_sorted = sorted(
            [
                eid for eid in exec_ids
                if _is_in_dept_subtree(emp_nodes[eid]['department_id'], dept_id_filter)
            ],
            key=lambda eid: (_exec_subrank(emp_nodes[eid]['job_name'], emp_nodes[eid]['job_title']), _fold_vi(emp_nodes[eid]['name']), eid),
        )
        executive_nodes = [
            emp_nodes[eid] for eid in exec_sorted
            if (not folded_search or _matches_node(emp_nodes[eid]))
            and (not only_anomalies or bool(emp_nodes[eid]['flags']))
        ]

        # If viewing a single subsidiary whose director is dual-hat from Mother Company, show them in Subsidiary Leadership
        if active_sub:
            dir_emp = active_sub.sudo().director_employee_id
            if dir_emp and dir_emp.active and dir_emp.company_id == company and dir_emp.id not in emp_nodes:
                has_av = bool(dir_emp.avatar_128)
                av_ver = dir_emp._tp_get_avatar_version() if hasattr(dir_emp, '_tp_get_avatar_version') else ''
                dir_title = (dir_emp.job_title or '').strip() or (dir_emp.job_id.name if dir_emp.job_id else '') or 'Giám đốc'
                dir_node = {
                    'id': dir_emp.id,
                    'name': dir_emp.name,
                    'initials': _initials_for_name(dir_emp.name),
                    'avatar_url': f'/web/image/{source_model}/{dir_emp.id}/avatar_128?unique={av_ver}' if has_av else '',
                    'avatar_version': av_ver if has_av else '',
                    'has_avatar': has_av,
                    'job_title': dir_title,
                    'job_name': dir_emp.job_id.name if dir_emp.job_id else '',
                    'unit_role': 'executive',
                    'unit_role_label': 'Giám đốc / Người phụ trách',
                    'department_id': dir_emp.department_id.id if dir_emp.department_id else False,
                    'department_name': dir_emp.department_id.name if dir_emp.department_id else (company.name or ''),
                    'department_kind': 'standard',
                    'subsidiary_id': dir_emp.tp_subsidiary_id.id or False,
                    'unit_name': dir_emp.tp_subsidiary_id.name if dir_emp.tp_subsidiary_id else (company.name or ''),
                    'parent_id': False,
                    'parent_name': '',
                    'direct_report_count': 0,
                    'managed_departments': [],
                    'is_dual_hat': True,
                    'is_self': bool(self_emp_id and dir_emp.id == self_emp_id),
                    'can_open_profile': True,
                    'flags': [],
                }
                if (not folded_search or _matches_node(dir_node)) and not only_anomalies:
                    executive_nodes.insert(0, dir_node)

        # Build Department Unit Cards & Nested Department Structure
        unit_list = []
        for dept in departments:
            if dept.id in exec_dept_ids:
                continue
            if dept_id_filter and not _is_in_dept_subtree(dept.id, dept_id_filter):
                continue
            members = dept_members.get(dept.id, [])
            # Exclude executives already lifted into Executive tier, unless also primary members of another unit
            non_exec_members = [eid for eid in members if eid not in chairman_ids and eid not in exec_ids]
            unit_flags = list(dept_flags[dept.id])
            if dept.id in parent_dept_ids and not non_exec_members and not unit_flags:
                # Pure parent container whose personnel sit inside its sub-departments
                continue
            verified_mid = dept_verified_manager.get(dept.id)
            head_node = emp_nodes.get(verified_mid) if verified_mid else False
            deputy_nodes = [
                emp_nodes[eid] for eid in non_exec_members
                if emp_nodes[eid]['unit_role'] == 'deputy'
            ]
            forest = _strip_tree(_build_forest(non_exec_members))
            dept_matched = bool(folded_search and _fold_vi(dept.complete_name or dept.name).__contains__(folded_search))
            if dept_matched:
                # Show all direct trees of this department when department name itself matches search
                forest = _strip_tree(_build_forest(non_exec_members, force_include_ids=set(non_exec_members)))

            if only_anomalies and not unit_flags and not forest:
                continue
            if folded_search and not dept_matched and not forest and not (head_node and _matches_node(head_node)):
                continue

            parent_dept = dept_map.get(dept_raw.get(dept.id, {}).get('parent_id'))
            unit_list.append({
                'id': dept.id,
                'name': dept.name,
                'code': dept.tp_code or '',
                'kind': dept.tp_department_kind or 'standard',
                'is_virtual': dept.tp_department_kind == 'virtual',
                'subsidiary_id': dept.tp_subsidiary_id.id or False,
                'subsidiary_name': dept.tp_subsidiary_id.name if dept.tp_subsidiary_id else '',
                'parent_id': parent_dept.id if parent_dept and dept.id not in dept_cycle_ids else False,
                'parent_name': (parent_dept.complete_name or parent_dept.name) if parent_dept else '',
                'head_node': head_node,
                'head_in_trees': bool(head_node and head_node['department_id'] == dept.id and verified_mid in non_exec_members),
                'head_is_dual_hat': bool(head_node and head_node['department_id'] != dept.id),
                'deputy_nodes': deputy_nodes,
                'member_count': len(non_exec_members),
                'trees': forest,
                'flags': unit_flags,
            })

        unassigned_forest = _strip_tree(_build_forest(unassigned_emp_ids)) if not dept_id_filter else []
        if only_anomalies:
            unassigned_forest = [
                item for item in unassigned_forest
                if item['node']['flags'] or item['children']
            ]

        dept_options = [
            {
                'id': d.id,
                'name': d.tp_qualified_name() if unit_scope == 'all' else (d.complete_name or d.name),
                'is_virtual': d.tp_department_kind == 'virtual',
            }
            for d in departments
            if d.id not in exec_dept_ids
        ]

        # Build grouped Mother vs Subsidiary blocks for Toàn hệ sinh thái ('all') view
        mother_units = [u for u in unit_list if not u['subsidiary_id']]
        subsidiary_groups = []
        if unit_scope == 'all':
            active_subs = self.env['tp.subsidiary'].sudo(False).search(
                [('company_id', '=', company.id), ('active', '=', True)],
                order='sequence, id',
            )
            units_by_sub = defaultdict(list)
            for u in unit_list:
                if u['subsidiary_id']:
                    units_by_sub[u['subsidiary_id']].append(u)
            for sub in active_subs:
                sub_units = units_by_sub.get(sub.id, [])
                if (folded_search or dept_id_filter or only_anomalies) and not sub_units:
                    continue
                sub_emp_count = sum(1 for n in emp_nodes.values() if n['subsidiary_id'] == sub.id)
                dir_emp = sub.sudo().director_employee_id
                dir_node = emp_nodes.get(dir_emp.id) if (dir_emp and dir_emp.id in emp_nodes) else False
                subsidiary_groups.append({
                    'id': sub.id,
                    'name': sub.name,
                    'code': sub.code,
                    'color': sub.color or 4,
                    'director_node': dir_node,
                    'employee_count': sub_emp_count,
                    'department_count': len(sub_units),
                    'units': sub_units,
                })

        unit_tabs_info = self.env['tp.subsidiary'].tp_get_unit_scope_tabs(source_model, mode='active', all_first=False)
        mother_short = mother_company_short_name(company)
        active_unit = {
            'scope': unit_scope,
            'kind': 'subsidiary' if active_sub else ('all' if unit_scope == 'all' else 'mother'),
            'id': active_sub.id if active_sub else False,
            'name': active_sub.name if active_sub else ('Toàn hệ sinh thái TPD Holding' if unit_scope == 'all' else mother_short),
            'code': active_sub.code if active_sub else ('ALL' if unit_scope == 'all' else 'MOTHER'),
            'legal_name': active_sub.legal_name or '' if active_sub else (company.name or ''),
        }

        return {
            'company': {
                'id': company.id,
                'name': company.name,
                'shared_work_address': company.tp_shared_work_address or '',
            },
            'unit_scope': unit_scope,
            'unit_tabs': unit_tabs_info['tabs'],
            'active_unit': active_unit,
            'permissions': {
                'is_hr': is_hr,
                'can_manage_org': can_manage_org,
            },
            'summary': {
                'total_employees': len(employees),
                'total_departments': len([d for d in departments if d.id not in exec_dept_ids]),
                'chairman_declared': bool(chairman_ids),
                'declared_direct_manager_count': sum(
                    1 for n in emp_nodes.values() if n['parent_id']
                ),
                'anomaly_count': len(anomalies),
            },
            'chairman_declared': bool(chairman_ids),
            'chairman_nodes': chairman_nodes,
            'executive_nodes': executive_nodes,
            'units': unit_list,
            'mother_units': mother_units,
            'subsidiary_groups': subsidiary_groups,
            'unassigned_trees': unassigned_forest,
            'anomalies': anomalies,
            'departments': dept_options,
        }

    @api.model
    def action_open_node_profile(self, employee_id):
        emp_id = int(employee_id or 0)
        if not emp_id:
            raise AccessError(self.env._('Hồ sơ nhân viên không tồn tại.'))
        user = self.env.user
        company = self.env.company
        if user.has_group('hr.group_hr_user'):
            emp = self.env['hr.employee'].browse(emp_id).exists()
            emp.check_access('read')
            action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_employees')
            action['views'] = [[self.env.ref('tp_hr_workspace.employee_form').id, 'form']]
            action['res_id'] = emp.id
            action['context'] = {'tp_hr_leaf': 'tp_hr_workspace.menu_hierarchy'}
            return action
        own = user._tp_main_employee() if hasattr(user, '_tp_main_employee') else False
        if own and own.id == emp_id:
            return self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_my_profile')
        pub = self.env['hr.employee.public'].search([
            ('id', '=', emp_id),
            ('company_id', '=', company.id),
            ('active', '=', True),
        ], limit=1)
        if not pub:
            raise AccessError(self.env._('Hồ sơ không nằm trong phạm vi được xem.'))
        action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_directory')
        action['views'] = [[self.env.ref('tp_hr_workspace.directory_form').id, 'form']]
        action['res_id'] = pub.id
        action['context'] = {'tp_hr_leaf': 'tp_hr_workspace.menu_hierarchy'}
        return action
