import { Component, onMounted, onPatched, onWillStart, onWillUnmount, proxy, toRaw, useProps, useScope } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { Dialog } from "@web/core/dialog/dialog";
import { Domain } from "@web/core/domain";
import { download } from "@web/core/network/download";
import { rpcBus } from "@web/core/network/rpc";
import { formatDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { useSortable } from "@web/core/utils/sortable_owl";
import { RelationalModel } from "@web/model/relational_model/relational_model";
import { render } from "@web/owl2/utils";
import { session } from "@web/session";
import { user } from "@web/core/user";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { ListController } from "@web/views/list/list_controller";
import { ListRenderer } from "@web/views/list/list_renderer";
import { listView } from "@web/views/list/list_view";
import { TpTableFilterBar } from "@tp_web_home/search/table_filter_bar";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { HrEmployeeFilterBar } from "./live_name_filter";
import { TpHrUnitScopeBar } from "./unit_scope_bar";
import { PAGE_SIZE_OPTIONS, readPageSize, tablePageKey, writePageSize } from "../prefs";
import {
    REORDER_LOCK_GUIDANCE,
    REORDER_SUCCESS_TOAST,
    analyzeEmployeeReorderState,
    isDepartmentCompleteDomain,
} from "./employee_reorder_rules";
import {
    DEPT_REORDER_CONFLICT_MESSAGE,
    DEPT_REORDER_LOCK_GUIDANCE,
    DEPT_REORDER_SUCCESS_TOAST,
    analyzeDepartmentReorderState,
    computeStepAnchors,
    isDepartmentReorderDomainAllowed,
} from "./department_reorder_rules";
import { DepartmentDragController } from "./department_reorder_drag";
import "./filter_profiles";

// Shared motion so neighbours making room and the dropped row settling feel like one gesture.
const ROW_MOTION_EASING = "cubic-bezier(0.2, 0, 0, 1)";
const ROW_SHIFT_MS = 180;
const ROW_SETTLE_MS = 220;
const DEPT_SHIFT_MS = 190;
const DROP_SETTLE_MAX_WAIT_MS = 1000;

export class HrEmployeeExportDialog extends Component {
    static template = "tp_hr_workspace.EmployeeExportDialog";
    static components = { Dialog };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.state = proxy({ scope: "filtered", counts: {}, loading: true, busy: false, error: "" });
        onWillStart(() => this.loadCounts());
    }

    async loadCounts() {
        this.state.loading = true;
        this.state.error = "";
        try {
            const results = await Promise.all(["filtered", "all", "selected"].map((scope) =>
                this.orm.call("tp.hr.workspace", "get_employee_export_summary", [{ ...this.props.options, scope }])
            ));
            this.state.counts = Object.fromEntries(results.map((result) => [result.scope, result.count]));
        } catch (error) {
            this.state.error = error.data?.message || "Không đếm được nhân viên. Hãy thử lại.";
        } finally {
            this.state.loading = false;
        }
    }

    async exportFile() {
        if (this.state.busy || this.state.loading || !this.state.counts[this.state.scope]) {
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        try {
            await download({ url: "/tp_hr/export", data: {
                options: JSON.stringify({ ...this.props.options, scope: this.state.scope }),
            } });
            this.props.close();
        } catch (error) {
            this.state.error = error.data?.message || "Không xuất được Excel. Hãy thử lại.";
        } finally {
            this.state.busy = false;
        }
    }

    changeScope(ev) {
        this.state.scope = ev.target.value;
    }
}

function isEmployeeListModel(resModel) {
    return resModel === "hr.employee" || resModel === "hr.employee.public";
}

function _readPrefixTree(tokens, startIndex) {
    if (startIndex >= tokens.length) {
        return { tree: null, next: startIndex };
    }
    const token = tokens[startIndex];
    if (token === "&" || token === "|") {
        const left = _readPrefixTree(tokens, startIndex + 1);
        const right = _readPrefixTree(tokens, left.next);
        return {
            tree: { type: "bin", op: token, left: left.tree, right: right.tree },
            next: right.next,
        };
    }
    if (token === "!") {
        const child = _readPrefixTree(tokens, startIndex + 1);
        return { tree: { type: "not", child: child.tree }, next: child.next };
    }
    return { tree: { type: "leaf", value: token }, next: startIndex + 1 };
}

function _serializePrefixTree(node, out) {
    if (!node) {
        return;
    }
    if (node.type === "bin") {
        out.push(node.op);
        _serializePrefixTree(node.left, out);
        _serializePrefixTree(node.right, out);
    } else if (node.type === "not") {
        out.push("!");
        _serializePrefixTree(node.child, out);
    } else {
        out.push(node.value);
    }
}

function stripSubsidiaryFromDomain(rawDomain) {
    if (!Array.isArray(rawDomain) || !rawDomain.length) {
        return [];
    }
    const trees = [];
    let idx = 0;
    while (idx < rawDomain.length) {
        const parsed = _readPrefixTree(rawDomain, idx);
        if (parsed.tree) {
            trees.push(parsed.tree);
        }
        if (parsed.next <= idx) {
            break;
        }
        idx = parsed.next;
    }
    const kept = [];
    const collect = (node) => {
        if (!node) {
            return;
        }
        if (node.type === "bin" && node.op === "&") {
            collect(node.left);
            collect(node.right);
            return;
        }
        if (node.type === "leaf" && Array.isArray(node.value) && node.value[0] === "tp_subsidiary_id") {
            return;
        }
        const tokens = [];
        _serializePrefixTree(node, tokens);
        if (tokens.length) {
            kept.push(tokens);
        }
    };
    for (const tree of trees) {
        collect(tree);
    }
    if (!kept.length) {
        return [];
    }
    return Domain.and(kept).toList();
}

function parseUnitScopeFromDomain(rawDomain) {
    if (!Array.isArray(rawDomain)) {
        return null;
    }
    for (const token of rawDomain) {
        if (Array.isArray(token) && token.length === 3 && token[0] === "tp_subsidiary_id" && token[1] === "=") {
            if (token[2] === false || token[2] === null) {
                return "mother";
            }
            const subId = Number(token[2]);
            if (Number.isInteger(subId) && subId > 0) {
                return subId;
            }
        }
    }
    return null;
}

function domainHasExplicitActiveFalse(rawDomain) {
    if (!Array.isArray(rawDomain)) {
        return false;
    }
    return rawDomain.some(
        (token) => Array.isArray(token) && token.length === 3 && token[0] === "active" && token[1] === "=" && token[2] === false
    );
}

export class HrListModel extends RelationalModel {
    _getNextConfig(currentConfig, params) {
        const nextConfig = super._getNextConfig(currentConfig, params);
        if (
            isEmployeeListModel(nextConfig.resModel) &&
            !nextConfig.isMonoRecord &&
            !nextConfig.context?.tp_hr_relation &&
            nextConfig.fields?.department_id
        ) {
            // Department sections belong to the list layout, independent of search facets.
            const groupBy = nextConfig.groupBy || [];
            nextConfig.groupBy = ["department_id", ...groupBy.filter((name) => name !== "department_id")];
            nextConfig.context = {
                ...nextConfig.context,
                max_number_opened_groups: Math.max(Number(nextConfig.context?.max_number_opened_groups) || 0, 100),
            };
        }
        return nextConfig;
    }
}

export class HrTableTools extends Component {
    static template = "tp_hr_workspace.TableTools";
    props = useProps();
    pageSizes = PAGE_SIZE_OPTIONS;
    state = proxy({ busy: false, error: "" });
    async changeSize(ev) {
        const controller = this.props.controller;
        const limit = Number(ev.target.value);
        if (this.state.busy || controller.editedRecord || !PAGE_SIZE_OPTIONS.includes(limit)) {
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        try {
            await controller.model.root.load({ limit, offset: 0 });
            writePageSize(controller.hrPageKey, limit);
            render(controller);
        } catch {
            this.state.error = "Không tải được trang. Hãy chọn lại số dòng để thử lại.";
            ev.target.value = String(controller.model.root.limit);
        } finally {
            this.state.busy = false;
        }
    }
}

const TP_HR_ORDER_CACHE_TABLES = ["web_read_group", "web_search_read", "formatted_read_group"];

export class HrListRenderer extends ListRenderer {
    static template = "tp_hr_workspace.ListRenderer";
    static recordRowTemplate = "tp_hr_workspace.RecordRow";
    static groupRowTemplate = "tp_hr_workspace.GroupRow";
    static components = { ...ListRenderer.components, InlineErrors };

    setup() {
        super.setup();
        this.tpReorderBusy = false;
        this.tpDeptReorderBusy = false;
        // FORM-VALIDATION-002: a rejected reorder is explained above the list it happened in.
        this.tpReorderError = null;
        this.tpReorderAttempt = 0;
        this._tpSuppressClickUntil = 0;
        this._tpCleanupDragPointer = null;
        this._tpRowAnimations = new Map();
        this._tpDeptAnimations = new Map();
        this._tpDropSettle = null;
        this._tpDeptDropSettle = null;
        this._tpDeptRefocusId = 0;
        this._tpPendingScrollRestore = null;
        this._tpLastFailedDeptMove = null;
        this._tpDeptOrderVersion = null;
        this._tpDeptMetaCompanyId = null;
        this._tpDeptVirtualIds = new Set();
        this._tpDeptCompanyById = new Map();
        this._tpDeptSubNameById = new Map();
        this._tpDeptMetaSig = "";
        this._tpDeptMetaInFlight = false;
        this.tpDeptLiveAnnouncement = "";
        this._tpUnmounted = false;
        // The optimistic reorder is only in the DOM once Owl has patched; animating earlier
        // measures the old row order and makes neighbours jump a full row on release.
        onPatched(() => {
            this.settleDroppedRow();
            this.settleDroppedDepartmentGroup();
            this.syncDepartmentOrderMeta();
            if (this._tpPendingScrollRestore && !this._tpUnmounted) {
                const pendingScroll = this._tpPendingScrollRestore;
                this._tpPendingScrollRestore = null;
                pendingScroll.el.scrollTop = pendingScroll.top;
                pendingScroll.el.scrollLeft = pendingScroll.left;
            }
            if (this._tpDeptRefocusId && !this._tpUnmounted) {
                const targetDeptId = this._tpDeptRefocusId;
                this._tpDeptRefocusId = 0;
                const handle = this.tableRef()?.querySelector(
                    `tbody.o_tp_hr_dept_tbody[data-dept-id="${targetDeptId}"] .o_tp_hr_dept_drag_handle`
                );
                handle?.focus?.({ preventScroll: true });
            }
        });
        onWillUnmount(() => {
            this._tpUnmounted = true;
            this._tpDropSettle = null;
            this._tpDeptDropSettle = null;
            this._tpPendingScrollRestore = null;
            this.tpDeptDrag?.destroy?.();
            for (const animation of this._tpRowAnimations.values()) {
                animation.cancel();
            }
            this._tpRowAnimations.clear();
            for (const animation of this._tpDeptAnimations.values()) {
                animation.cancel();
            }
            this._tpDeptAnimations.clear();
        });

        this.tpDeptDrag = typeof DepartmentDragController === "function"
            ? new DepartmentDragController({
                  getRootEl: () => this.rootRef?.(),
                  getTableEl: () => this.tableRef?.(),
                  canStart: () =>
                      this.canDragDepartmentsNow &&
                      !this.tpDeptReorderBusy &&
                      !this.tpReorderBusy &&
                      !this.tpDragState?.dragging &&
                      !this.props.list.editedRecord,
                  onDragStateChange: () => {
                      this._tpSuppressClickUntil = Date.now() + 500;
                  },
                  onDrop: ({ deptId, beforeDeptId, afterDeptId, beforePositions }) =>
                      this.onDepartmentGroupDrop({
                          deptId,
                          beforeDeptId,
                          afterDeptId,
                          beforePositions,
                      }),
                  onCancel: (reason) => {
                      this._tpSuppressClickUntil = Date.now() + 350;
                      if (reason === "escape" && !this._tpUnmounted) {
                          this.tpDeptLiveAnnouncement = "Đã hủy sắp xếp phòng ban.";
                          render(this);
                      }
                  },
              })
            : null;

        let activeSourceGroup = null;
        let lastPointer = null;
        let neighborPositions = new Map();
        const isInsideSource = () => {
            if (!activeSourceGroup || !lastPointer) {
                return false;
            }
            const rect = activeSourceGroup.getBoundingClientRect();
            return lastPointer.clientX >= rect.left && lastPointer.clientX <= rect.right &&
                lastPointer.clientY >= rect.top && lastPointer.clientY <= rect.bottom;
        };

        const clearDragZoneMarkers = () => {
            const table = this.tableRef();
            if (table) {
                table.classList.remove("o_tp_hr_dragging", "o_tp_hr_drop_invalid");
                for (const tb of table.querySelectorAll("tbody.is-drop-forbidden, tbody.is-drag-source")) {
                    tb.classList.remove("is-drop-forbidden", "is-drag-source");
                }
            }
            browser.document?.body?.classList.remove("o_tp_hr_drop_forbidden_cursor");
        };

        const cleanupPointerTracking = () => {
            if (this._tpCleanupDragPointer) {
                this._tpCleanupDragPointer();
                this._tpCleanupDragPointer = null;
            }
            clearDragZoneMarkers();
            activeSourceGroup = null;
            lastPointer = null;
        };

        onWillUnmount(cleanupPointerTracking);

        this.tpDragState = useSortable({
            enable: () => this.canDragEmployeesNow && !this.tpReorderBusy && !this.tpDeptReorderBusy,
            ref: this.rootRef,
            elements: ".o_tp_hr_draggable_row",
            groups: "tbody.o_tp_hr_dept_tbody",
            connectGroups: false,
            ignore: ".o_list_record_selector, button, a, input, select, textarea, label, [role=button], [contenteditable=true]",
            preventDrag: () =>
                Boolean(
                    this.props.list.editedRecord ||
                    this.tpDeptDrag?.state?.dragging ||
                    this.tpDeptReorderBusy
                ),
            cursor: "grabbing",
            placeholderClasses: ["d-table-row", "o_tp_hr_drop_placeholder"],
            followingElementClasses: ["o_tp_hr_drag_preview"],
            onDragStart: (params) => {
                this._tpSuppressClickUntil = Date.now() + 600;
                this._tpDropSettle = null;
                this.sortStart(params);
                activeSourceGroup = params.group || params.element?.closest("tbody.o_tp_hr_dept_tbody");
                lastPointer = null;

                const table = this.tableRef();
                if (table) {
                    table.classList.add("o_tp_hr_dragging");
                }
                if (activeSourceGroup) {
                    activeSourceGroup.classList.add("is-drag-source");
                }
                neighborPositions = this.employeeRowPositions();

                const onPointerMove = (ev) => {
                    if (!activeSourceGroup) {
                        return;
                    }
                    lastPointer = { clientX: ev.clientX, clientY: ev.clientY };
                    const valid = isInsideSource();
                    table?.classList.toggle("o_tp_hr_drop_invalid", !valid);
                    browser.document?.body?.classList.toggle("o_tp_hr_drop_forbidden_cursor", !valid);
                };

                browser.addEventListener("pointermove", onPointerMove, { capture: true });
                browser.addEventListener("pointerup", onPointerMove, { capture: true });
                this._tpCleanupDragPointer = () => {
                    browser.removeEventListener("pointermove", onPointerMove, { capture: true });
                    browser.removeEventListener("pointerup", onPointerMove, { capture: true });
                };
            },
            onElementEnter: () => {
                this.animateEmployeeRows(neighborPositions);
                neighborPositions = this.employeeRowPositions();
            },
            onDragEnd: (params) => {
                this._tpSuppressClickUntil = Date.now() + 350;
                this.sortStop(params);
                // Delay cleanup by one microtask until the sortable drop callback has read the final pointer position.
                Promise.resolve().then(cleanupPointerTracking);
            },
            onDrop: async ({ element, group, previous, next, parent }) => {
                this._tpSuppressClickUntil = Date.now() + 450;
                const validZone = isInsideSource();
                if (!validZone || !group || (parent && parent !== group)) {
                    return;
                }
                // Read where the row floats under the pointer before sortable cleanup snaps it back.
                const releaseRect = element?.getBoundingClientRect?.();
                await this.onEmployeeDropInDepartment({ element, group, previous, next, releaseRect });
            },
        });
        if (typeof queueMicrotask === "function") {
            queueMicrotask(() => {
                if (!this._tpUnmounted) {
                    this.syncDepartmentOrderMeta();
                }
            });
        }
    }

    get getEmptyRowIds() {
        return [];
    }

    get employeeReorderState() {
        const list = this.props.list;
        return analyzeEmployeeReorderState({
            resModel: list.resModel,
            isGrouped: list.isGrouped,
            groupBy: list.groupBy,
            orderBy: list.orderBy,
            domain: list.domain,
            context: list.context,
            displayName: this.env.config?.displayName,
            canReorderSession: Boolean(session.tp_hr_can_reorder),
            readonly: Boolean(this.props.readonly),
            canEditView: this.props.activeActions?.edit,
        });
    }

    get canDragEmployeesNow() {
        return this.employeeReorderState.canDrag;
    }

    get draggableDepartmentIds() {
        const groups = this.props.list?.groups;
        if (!Array.isArray(groups)) {
            return [];
        }
        return groups.map((group) => this.hrGroupDeptId(group)).filter((id) => id > 0);
    }

    get departmentReorderState() {
        const list = this.props.list;
        if (typeof analyzeDepartmentReorderState !== "function") {
            return {
                authorized: false,
                canDrag: false,
                showHandles: false,
                showLockBanner: false,
                isCustomOrder: true,
                singleDeptGroup: false,
                domainAllowed: true,
                hasEnoughGroups: false,
            };
        }
        return analyzeDepartmentReorderState({
            resModel: list.resModel,
            isGrouped: list.isGrouped,
            groupBy: list.groupBy,
            orderBy: list.orderBy,
            domain: list.domain,
            context: list.context,
            displayName: this.env.config?.displayName,
            canReorderDepartmentsSession: Boolean(session.tp_hr_can_reorder_departments),
            readonly: Boolean(this.props.readonly),
            canEditView: this.props.activeActions?.edit,
            draggableGroupCount: this.draggableDepartmentIds.length,
        });
    }

    get canDragDepartmentsNow() {
        return this.departmentReorderState.canDrag;
    }

    get isDeptGroupedEmployeeList() {
        const list = this.props.list;
        return (
            isEmployeeListModel(list.resModel) &&
            list.isGrouped &&
            list.groupBy?.length === 1 &&
            list.groupBy[0] === "department_id"
        );
    }

    hrGroupDeptId(group) {
        const raw =
            group?.record?.resId ||
            (Array.isArray(group?.value) ? group.value[0] : group?.value);
        return typeof raw === "number" && raw > 0 ? raw : 0;
    }

    hrGroupKey(group) {
        const deptId = this.hrGroupDeptId(group);
        return deptId ? `dept_${deptId}` : `dept_none_${group.id}`;
    }

    hrGroupCompanyId(group) {
        return this._tpDeptCompanyById?.get(this.hrGroupDeptId(group)) || 0;
    }

    isDepartmentGroupDraggable(group) {
        return (
            this.isDeptGroupedEmployeeList &&
            this.canDragDepartmentsNow &&
            this.hrGroupDeptId(group) > 0
        );
    }

    deptDragHandleLabel(group) {
        return `Sắp xếp phòng ${this.hrGroupLabel(group)}`;
    }

    canMoveDepartmentGroup(group, delta) {
        if (
            !this.isDepartmentGroupDraggable(group) ||
            this.tpDeptReorderBusy ||
            this.tpReorderBusy ||
            typeof computeStepAnchors !== "function"
        ) {
            return false;
        }
        return Boolean(
            computeStepAnchors(this.draggableDepartmentIds, this.hrGroupDeptId(group), delta)
        );
    }

    getGroupConfigMenuProps(group) {
        const base = super.getGroupConfigMenuProps(group);
        if (!this.isDepartmentGroupDraggable(group)) {
            return base;
        }
        const canUp = this.canMoveDepartmentGroup(group, -1);
        const canDown = this.canMoveDepartmentGroup(group, 1);
        const extraItems = [
            [
                "tp_move_dept_up",
                {
                    label: "Di chuyển lên",
                    isVisible: () => canUp,
                    class: "o_tp_hr_dept_move_up",
                    icon: "arrow_upward",
                    iconClass: "oi-fw",
                    method: () => this.moveDepartmentByStep(group, -1),
                },
            ],
            [
                "tp_move_dept_down",
                {
                    label: "Di chuyển xuống",
                    isVisible: () => canDown,
                    class: "o_tp_hr_dept_move_down",
                    icon: "arrow_downward",
                    iconClass: "oi-fw",
                    method: () => this.moveDepartmentByStep(group, 1),
                },
            ],
        ];
        return {
            ...base,
            configItems: [...extraItems, ...(base.configItems || [])],
        };
    }

    get hasSelectors() {
        if (this.props.list.resModel === "hr.employee.public" && session.tp_hr_readonly) {
            return false;
        }
        return super.hasSelectors;
    }

    get activeUnitScope() {
        const modelScope = toRaw(this.props.list?.model)?.__tpUnitScope;
        if (modelScope !== undefined && modelScope !== null && modelScope !== "") {
            return modelScope;
        }
        const ctxScope = this.props.list?.context?.tp_unit_scope;
        if (ctxScope !== undefined && ctxScope !== null && ctxScope !== "") {
            return ctxScope;
        }
        return isEmployeeListModel(this.props.list?.resModel) ? "all" : "mother";
    }

    deptSubName(deptId) {
        if (!deptId) {
            return "";
        }
        const fromModel = toRaw(this.props.list?.model)?.__tpDeptSubNames?.[String(deptId)];
        if (fromModel) {
            return fromModel;
        }
        return this._tpDeptSubNameById?.get(deptId) || "";
    }

    getActiveColumns() {
        const columns = super.getActiveColumns();
        let filtered =
            isEmployeeListModel(this.props.list.resModel) &&
            this.props.list.groupBy?.includes("department_id")
                ? columns.filter((column) => column.name !== "department_id")
                : columns;
        if (
            ["hr.employee", "hr.employee.public", "hr.department"].includes(this.props.list.resModel) &&
            this.activeUnitScope !== "all"
        ) {
            filtered = filtered.filter((column) => column.name !== "tp_unit_display_name");
        }
        return filtered;
    }

    getRowClass(record) {
        const base = super.getRowClass(record);
        if (this.canDragEmployeesNow) {
            return `${base} o_tp_hr_draggable_row`.trim();
        }
        return base;
    }

    _shouldSuppressAfterDrag(ev) {
        if (
            this.tpDragState?.dragging ||
            this.tpDeptDrag?.state?.dragging ||
            Date.now() < this._tpSuppressClickUntil
        ) {
            ev?.stopPropagation?.();
            ev?.preventDefault?.();
            return true;
        }
        return false;
    }

    onClickCapture(record, ev) {
        if (this._shouldSuppressAfterDrag(ev)) {
            return;
        }
        return super.onClickCapture(record, ev);
    }

    async onCellClicked(record, column, ev, newWindow) {
        if (this._shouldSuppressAfterDrag(ev)) {
            return;
        }
        return super.onCellClicked(record, column, ev, newWindow);
    }

    toggleRecordSelection(record, ev) {
        if (
            this.tpDragState?.dragging ||
            this.tpDeptDrag?.state?.dragging ||
            Date.now() < this._tpSuppressClickUntil
        ) {
            return;
        }
        return super.toggleRecordSelection(record, ev);
    }

    async onGroupHeaderClicked(ev, group) {
        if (
            this.tpDeptDrag?.state?.dragging ||
            Date.now() < this._tpSuppressClickUntil ||
            ev?.target?.closest?.(".o_tp_hr_dept_drag_handle, .o_group_config")
        ) {
            return;
        }
        return super.onGroupHeaderClicked(ev, group);
    }

    onDeptHandleClick() {}

    onDeptHeaderPointerDown(ev, group) {
        if (!ev || ev.pointerType === "touch") {
            return;
        }
        if (
            ev.target?.closest?.(
                ".o_tp_hr_dept_drag_handle, .o_group_config, .o_group_buttons, .o_pager, a, input, select, textarea, button"
            )
        ) {
            return;
        }
        this.onDeptHandlePointerDown(ev, group);
    }

    onDeptHandlePointerDown(ev, group) {
        const deptId = this.hrGroupDeptId(group);
        if (!deptId || !this.isDepartmentGroupDraggable(group)) {
            return;
        }
        this.tpDeptDrag?.startFromHandle(ev, {
            deptId,
            label: this.hrGroupLabel(group),
            countText: this.getGroupText(group),
            isVirtual: Boolean(this._tpDeptVirtualIds?.has(deptId)),
            companyId: this.hrGroupCompanyId(group),
        });
    }

    onDeptHandleKeydown(ev, group) {
        if (ev.key === "Tab") {
            // Bypass ListRenderer.onCellKeydownReadOnlyMode group-button tab trap.
            ev.stopPropagation();
            return;
        }
        if (ev.key === "Escape") {
            if (this.tpDeptDrag?.state?.dragging) {
                ev.preventDefault();
                ev.stopPropagation();
                this.tpDeptDrag.cancel("escape");
            }
            return;
        }
        if (ev.key === "ArrowUp" || ev.key === "ArrowDown") {
            ev.preventDefault();
            ev.stopPropagation();
            this.moveDepartmentByStep(group, ev.key === "ArrowUp" ? -1 : 1, {
                fromKeyboard: true,
            });
            return;
        }
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            ev.stopPropagation();
        }
    }

    async moveDepartmentByStep(group, delta, { fromKeyboard = false } = {}) {
        const deptId = this.hrGroupDeptId(group);
        if (!this.canMoveDepartmentGroup(group, delta)) {
            return;
        }
        const anchors = computeStepAnchors(this.draggableDepartmentIds, deptId, delta);
        if (!anchors) {
            return;
        }
        const beforePositions = this.departmentTbodyPositions();
        await this.onDepartmentGroupDrop({
            deptId,
            beforeDeptId: anchors.beforeId,
            afterDeptId: anchors.afterId,
            beforePositions,
            refocusHandle: fromKeyboard,
        });
    }

    _activeCompanyId() {
        const ctxCompany = this.props.list?.context?.allowed_company_ids?.[0];
        if (typeof ctxCompany === "number" && ctxCompany > 0) {
            return ctxCompany;
        }
        const activeId = typeof user !== "undefined" ? user?.activeCompany?.id : null;
        return typeof activeId === "number" && activeId > 0 ? activeId : null;
    }

    _computeDeptMetaSig() {
        const cid = this._activeCompanyId() || 0;
        return `${cid}:${this.draggableDepartmentIds.join(",")}`;
    }

    async syncDepartmentOrderMeta(force = false) {
        if (
            this._tpUnmounted ||
            this.tpDeptReorderBusy ||
            this._tpDeptMetaInFlight ||
            !this.isDeptGroupedEmployeeList ||
            !this.departmentReorderState?.authorized ||
            typeof this.orm?.call !== "function"
        ) {
            return;
        }
        const sig = this._computeDeptMetaSig();
        if (!force && sig === this._tpDeptMetaSig) {
            return;
        }
        this._tpDeptMetaInFlight = true;
        try {
            const meta = await this.orm.call(
                "hr.department",
                "tp_get_department_order_meta",
                [this._activeCompanyId() || null]
            );
            if (this._tpUnmounted) {
                return;
            }
            if (meta && meta.can_reorder) {
                this._tpDeptOrderVersion = meta.order_version || null;
                this._tpDeptMetaCompanyId = meta.company_id || null;
                this._tpDeptVirtualIds = new Set(meta.virtual_ids || []);
                const companyMap = new Map();
                for (const [k, v] of Object.entries(meta.company_by_id || {})) {
                    companyMap.set(Number(k), Number(v || 0));
                }
                this._tpDeptCompanyById = companyMap;
                const subMap = new Map();
                for (const [k, v] of Object.entries(meta.subsidiary_name_by_id || {})) {
                    if (v) {
                        subMap.set(Number(k), String(v));
                    }
                }
                this._tpDeptSubNameById = subMap;
                this._tpDeptMetaSig = this._computeDeptMetaSig();
                render(this);
            }
        } catch {
            // Ignore passive metadata errors; backend validates every drop authoritatively.
        } finally {
            this._tpDeptMetaInFlight = false;
        }
    }

    departmentTbodyPositions() {
        const map = new Map();
        const table = this.tableRef?.();
        if (!table) {
            return map;
        }
        for (const tb of table.querySelectorAll("tbody.o_tp_hr_dept_tbody")) {
            const deptId = Number(tb.dataset.deptId || 0);
            if (deptId > 0) {
                map.set(deptId, tb.getBoundingClientRect().top);
            }
        }
        return map;
    }

    settleDroppedDepartmentGroup() {
        const settle = this._tpDeptDropSettle;
        if (!settle) {
            return;
        }
        if (this._tpUnmounted || Date.now() - settle.at > DROP_SETTLE_MAX_WAIT_MS) {
            this._tpDeptDropSettle = null;
            return;
        }
        this._tpDeptDropSettle = null;
        if (this.prefersReducedMotion) {
            return;
        }
        const table = this.tableRef?.();
        if (!table) {
            return;
        }
        for (const tb of table.querySelectorAll("tbody.o_tp_hr_dept_tbody")) {
            const deptId = Number(tb.dataset.deptId || 0);
            if (!deptId) {
                continue;
            }
            const prevTop = settle.beforePositions.get(deptId);
            if (prevTop === undefined) {
                continue;
            }
            const delta = prevTop - tb.getBoundingClientRect().top;
            if (Math.abs(delta) >= 1) {
                this._tpDeptAnimations.get(tb)?.cancel();
                const anim = tb.animate?.(
                    [{ transform: `translateY(${delta}px)` }, { transform: "translateY(0)" }],
                    { duration: DEPT_SHIFT_MS, easing: ROW_MOTION_EASING }
                );
                if (anim) {
                    this._tpDeptAnimations.set(tb, anim);
                    const clear = () => {
                        if (this._tpDeptAnimations.get(tb) === anim) {
                            this._tpDeptAnimations.delete(tb);
                        }
                    };
                    anim.finished.then(clear, clear);
                }
            }
            if (deptId === settle.movedDeptId) {
                tb.classList.add("o_tp_hr_dept_just_moved");
                browser.setTimeout?.(
                    () => tb.classList?.remove("o_tp_hr_dept_just_moved"),
                    450
                );
            }
        }
    }

    dismissDeptReorderError() {
        this.tpReorderError = null;
        this._tpLastFailedDeptMove = null;
        render(this);
    }

    retryLastDepartmentReorder() {
        const failed = this._tpLastFailedDeptMove;
        if (!failed || this.tpDeptReorderBusy || this.tpReorderBusy) {
            return;
        }
        const beforePositions = this.departmentTbodyPositions();
        return this.onDepartmentGroupDrop({
            ...failed,
            beforePositions,
        });
    }

    async _reloadListPreservingState(
        rootList,
        { savedScrollTop, savedScrollLeft, savedSelectedResIds, savedFoldByDept }
    ) {
        if (!rootList?.model?.root?.load) {
            return;
        }
        await rootList.model.root.load();
        if (this._tpUnmounted || this.props.list !== rootList) {
            return;
        }
        const groups = rootList.groups || [];
        for (const group of groups) {
            const did = this.hrGroupDeptId(group);
            if (savedFoldByDept?.has(did)) {
                const wantFolded = savedFoldByDept.get(did);
                if (Boolean(group.isFolded) !== wantFolded) {
                    await group.toggle?.();
                }
            }
            if (savedSelectedResIds?.size && Array.isArray(group.list?.records)) {
                for (const rec of group.list.records) {
                    if (savedSelectedResIds.has(rec.resId) && !rec.selected) {
                        rec.toggleSelection?.(true);
                    }
                }
            }
        }
        const scrollEl =
            this.tpDeptDrag?._resolveScrollContainer(this.rootRef?.(), this.tableRef?.()) ||
            this.rootRef?.();
        if (scrollEl) {
            scrollEl.scrollTop = savedScrollTop;
            scrollEl.scrollLeft = savedScrollLeft;
        }
        await this.syncDepartmentOrderMeta(true);
        render(this);
    }

    async onDepartmentGroupDrop({
        deptId,
        beforeDeptId = null,
        afterDeptId = null,
        beforePositions = null,
        refocusHandle = false,
    }) {
        if (
            this.tpDeptReorderBusy ||
            this.tpReorderBusy ||
            !this.canDragDepartmentsNow ||
            !deptId ||
            (!beforeDeptId && !afterDeptId)
        ) {
            return;
        }
        const rootList = this.props.list;
        const groups = rootList?.groups;
        if (!Array.isArray(groups)) {
            return;
        }
        const movedIndex = groups.findIndex((item) => this.hrGroupDeptId(item) === deptId);
        if (movedIndex < 0) {
            return;
        }
        const originalGroups = [...groups];
        const scrollContainer =
            this.tpDeptDrag?._resolveScrollContainer(this.rootRef?.(), this.tableRef?.()) ||
            this.rootRef?.();
        const savedScrollTop = scrollContainer ? scrollContainer.scrollTop : 0;
        const savedScrollLeft = scrollContainer ? scrollContainer.scrollLeft : 0;
        const savedSelectedResIds = new Set(
            (rootList.selection || []).map((rec) => rec.resId).filter(Boolean)
        );
        const savedFoldByDept = new Map(
            originalGroups.map((group) => [this.hrGroupDeptId(group), Boolean(group.isFolded)])
        );

        const [moved] = groups.splice(movedIndex, 1);
        let insertIndex = -1;
        if (beforeDeptId) {
            const idx = groups.findIndex((item) => this.hrGroupDeptId(item) === beforeDeptId);
            if (idx >= 0) {
                insertIndex = idx;
            }
        } else if (afterDeptId) {
            const idx = groups.findIndex((item) => this.hrGroupDeptId(item) === afterDeptId);
            if (idx >= 0) {
                insertIndex = idx + 1;
            }
        }
        if (insertIndex < 0) {
            groups.splice(0, groups.length, ...originalGroups);
            return;
        }
        groups.splice(insertIndex, 0, moved);

        this._tpDeptDropSettle = beforePositions
            ? {
                  movedDeptId: deptId,
                  beforePositions,
                  at: Date.now(),
              }
            : null;
        this.tpDeptReorderBusy = true;
        this.tpReorderError = null;
        this._tpLastFailedDeptMove = null;
        if (scrollContainer) {
            this._tpPendingScrollRestore = {
                el: scrollContainer,
                top: savedScrollTop,
                left: savedScrollLeft,
            };
        }
        render(this);
        if (scrollContainer) {
            scrollContainer.scrollTop = savedScrollTop;
            scrollContainer.scrollLeft = savedScrollLeft;
        }

        const isCurrentRoot = () =>
            !this._tpUnmounted && this.props.list === rootList && rootList.groups === groups;

        try {
            const companyArg = this._tpDeptMetaCompanyId || this._activeCompanyId() || null;
            const result = await this.orm.call("hr.department", "tp_reorder_department", [
                deptId,
                beforeDeptId || null,
                afterDeptId || null,
                companyArg,
                this._tpDeptOrderVersion || null,
            ]);
            if (!isCurrentRoot()) {
                return;
            }
            if (result && result.ok === false && result.conflict) {
                groups.splice(0, groups.length, ...originalGroups);
                this._tpDeptDropSettle = null;
                if (result.order_version) {
                    this._tpDeptOrderVersion = result.order_version;
                }
                (typeof rpcBus !== "undefined" ? rpcBus : null)?.trigger?.("CLEAR-CACHES", TP_HR_ORDER_CACHE_TABLES);
                render(this);
                try {
                    await this._reloadListPreservingState(rootList, {
                        savedScrollTop,
                        savedScrollLeft,
                        savedSelectedResIds,
                        savedFoldByDept,
                    });
                } catch {
                    // ignore secondary reload failure
                }
                if (!this._tpUnmounted && this.props.list === rootList) {
                    this.tpReorderError = {
                        kind: "business",
                        title: "Thứ tự phòng ban đã thay đổi",
                        message: result.message || DEPT_REORDER_CONFLICT_MESSAGE,
                        note: "Danh sách đã được cập nhật theo thứ tự mới nhất từ máy chủ.",
                    };
                    this.tpDeptLiveAnnouncement = DEPT_REORDER_CONFLICT_MESSAGE;
                    render(this);
                }
                return;
            }

            if (result?.order_version) {
                this._tpDeptOrderVersion = result.order_version;
            }
            (typeof rpcBus !== "undefined" ? rpcBus : null)?.trigger?.("CLEAR-CACHES", TP_HR_ORDER_CACHE_TABLES);
            if (Array.isArray(result?.ordered_ids)) {
                const rank = new Map(result.ordered_ids.map((id, idx) => [id, idx]));
                const realGroups = groups.filter((g) => this.hrGroupDeptId(g) > 0);
                const unassignedGroups = groups.filter((g) => this.hrGroupDeptId(g) === 0);
                if (realGroups.every((g) => rank.has(this.hrGroupDeptId(g)))) {
                    realGroups.sort(
                        (a, b) => rank.get(this.hrGroupDeptId(a)) - rank.get(this.hrGroupDeptId(b))
                    );
                    groups.splice(0, groups.length, ...realGroups, ...unassignedGroups);
                }
            }
            this._tpDeptMetaSig = this._computeDeptMetaSig();
            const draggableIds = this.draggableDepartmentIds;
            const posIndex = draggableIds.indexOf(deptId);
            if (posIndex >= 0) {
                this.tpDeptLiveAnnouncement = `Đã chuyển phòng ${this.hrGroupLabel(moved)} đến vị trí ${posIndex + 1} trên ${draggableIds.length}.`;
            }
            if (refocusHandle) {
                this._tpDeptRefocusId = deptId;
            }
            if (scrollContainer) {
                this._tpPendingScrollRestore = {
                    el: scrollContainer,
                    top: savedScrollTop,
                    left: savedScrollLeft,
                };
            }
            render(this);
            if (scrollContainer) {
                scrollContainer.scrollTop = savedScrollTop;
                scrollContainer.scrollLeft = savedScrollLeft;
            }
            if (result?.changed !== false) {
                this.notificationService.add(DEPT_REORDER_SUCCESS_TOAST, { type: "success" });
            }
        } catch (err) {
            if (!isCurrentRoot()) {
                return;
            }
            groups.splice(0, groups.length, ...originalGroups);
            this._tpDeptDropSettle = null;
            this._tpLastFailedDeptMove = { deptId, beforeDeptId, afterDeptId };
            this.tpReorderError = saveError(err, {
                verb: "sắp xếp phòng ban",
                note: "Đã khôi phục vị trí cũ trong danh sách.",
            });
            this.tpDeptLiveAnnouncement = "Không lưu được thứ tự phòng ban. Đã khôi phục vị trí cũ.";
            if (scrollContainer) {
                this._tpPendingScrollRestore = {
                    el: scrollContainer,
                    top: savedScrollTop,
                    left: savedScrollLeft,
                };
            }
            render(this);
            if (scrollContainer) {
                scrollContainer.scrollTop = savedScrollTop;
                scrollContainer.scrollLeft = savedScrollLeft;
            }
        } finally {
            this.tpDeptReorderBusy = false;
            if (!this._tpUnmounted) {
                if (scrollContainer) {
                    this._tpPendingScrollRestore = {
                        el: scrollContainer,
                        top: savedScrollTop,
                        left: savedScrollLeft,
                    };
                }
                render(this);
            }
        }
    }

    employeeRowPositions() {
        return new Map(
            [...(this.tableRef()?.querySelectorAll(".o_data_row:not(.o_dragged):not(.o_tp_hr_drop_placeholder)") || [])]
                .map((row) => [row.dataset.resId, row.offsetTop])
        );
    }

    get prefersReducedMotion() {
        return Boolean(browser.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
    }

    /**
     * Animates the cells, not the row: the row's native pointer hitbox stays where the
     * layout put it, so sortable keeps receiving the right pointerenter targets.
     * Returns the started animations.
     */
    animateRowCells(row, keyframesFor, duration) {
        const animations = [];
        for (const cell of row.children) {
            const keyframes = keyframesFor(cell);
            this._tpRowAnimations.get(cell)?.cancel();
            const animation = cell.animate?.(keyframes, { duration, easing: ROW_MOTION_EASING });
            if (!animation) {
                continue;
            }
            animations.push(animation);
            this._tpRowAnimations.set(cell, animation);
            const clear = () => {
                if (this._tpRowAnimations.get(cell) === animation) {
                    this._tpRowAnimations.delete(cell);
                }
            };
            animation.finished.then(clear, clear);
        }
        return animations;
    }

    animateEmployeeRows(positions) {
        if (this._tpUnmounted || this.prefersReducedMotion) {
            return;
        }
        for (const row of this.tableRef()?.querySelectorAll(".o_data_row:not(.o_dragged):not(.o_tp_hr_drop_placeholder)") || []) {
            const previousTop = positions.get(row.dataset.resId);
            const delta = previousTop === undefined ? 0 : previousTop - row.offsetTop;
            if (delta) {
                this.animateRowCells(row, (cell) => {
                    // Continue from where an interrupted shift currently shows the cell.
                    const transform = browser.getComputedStyle(cell).transform;
                    const visualDelta = transform === "none" ? 0 : new browser.DOMMatrixReadOnly(transform).m42;
                    return [{ transform: `translateY(${delta + visualDelta}px)` }, { transform: "translateY(0)" }];
                }, ROW_SHIFT_MS);
            }
        }
    }

    /**
     * Called after each patch: once the optimistic order is in the DOM, glide the dropped
     * row from where the pointer released it into its slot instead of snapping there.
     */
    settleDroppedRow() {
        const settle = this._tpDropSettle;
        if (!settle) {
            return;
        }
        if (this._tpUnmounted || Date.now() - settle.at > DROP_SETTLE_MAX_WAIT_MS) {
            this._tpDropSettle = null;
            return;
        }
        const row = this.tableRef()?.querySelector(`.o_data_row[data-res-id="${settle.employeeId}"]`);
        const sibling = (direction) => {
            let el = row?.[direction];
            while (el && !el.classList?.contains("o_data_row")) {
                el = el[direction];
            }
            return Number(el?.dataset?.resId || 0) || null;
        };
        const inDroppedSlot = settle.beforeId
            ? sibling("nextElementSibling") === settle.beforeId
            : sibling("previousElementSibling") === settle.afterId;
        if (!row || !inDroppedSlot) {
            // An unrelated patch ran first; wait for the one carrying the reorder.
            return;
        }
        this._tpDropSettle = null;
        if (this.prefersReducedMotion) {
            return;
        }
        const rect = row.getBoundingClientRect();
        const dx = settle.releaseRect.left - rect.left;
        const dy = settle.releaseRect.top - rect.top;
        if (Math.abs(dx) < 1 && Math.abs(dy) < 1) {
            return;
        }
        row.classList.add("o_tp_hr_row_settling");
        const animations = this.animateRowCells(row, () => [
            { transform: `translate(${dx}px, ${dy}px)`, opacity: 0.85 },
            { transform: "translate(0, 0)", opacity: 1 },
        ], ROW_SETTLE_MS);
        const done = () => row.classList.remove("o_tp_hr_row_settling");
        Promise.all(animations.map((animation) => animation.finished)).then(done, done);
    }

    async onEmployeeDropInDepartment({ element, group, previous, next, releaseRect }) {
        if (this.tpReorderBusy || this.tpDeptReorderBusy || !this.canDragEmployeesNow) {
            return;
        }
        const employeeId = Number(element?.dataset?.resId || 0);
        const deptId = Number(group?.dataset?.deptId || 0);
        if (!employeeId) {
            return;
        }

        let prevRow = previous;
        while (prevRow && (!prevRow.classList?.contains("o_data_row") || prevRow === element)) {
            prevRow = prevRow.previousElementSibling;
        }
        let nextRow = next;
        while (nextRow && (!nextRow.classList?.contains("o_data_row") || nextRow === element)) {
            nextRow = nextRow.nextElementSibling;
        }

        const afterId = prevRow ? Number(prevRow.dataset.resId || 0) || null : null;
        const beforeId = nextRow ? Number(nextRow.dataset.resId || 0) || null : null;
        if (!afterId && !beforeId) {
            return;
        }

        const departmentList = this.props.list.groups
            ?.find((item) => this.hrGroupDeptId(item) === deptId)?.list;
        const records = departmentList?.records;
        const movedIndex = records?.findIndex((record) => record.resId === employeeId) ?? -1;
        if (movedIndex < 0) {
            return;
        }
        const originalRecords = [...records];
        const rootList = this.props.list;
        const isCurrentDepartment = () => !this._tpUnmounted && this.props.list.groups
            ?.some((item) => item.list === departmentList);
        const isCurrentList = () => isCurrentDepartment() && departmentList.records === records;
        const [moved] = records.splice(movedIndex, 1);
        const anchorIndex = records.findIndex((record) => record.resId === (beforeId || afterId));
        if (anchorIndex < 0) {
            records.splice(0, records.length, ...originalRecords);
            return;
        }
        records.splice(anchorIndex + (beforeId ? 0 : 1), 0, moved);

        // Neighbours already sit where the placeholder left them; only the dropped row
        // still has to travel, which onPatched does right after Owl applies this render.
        this._tpDropSettle = releaseRect
            ? { employeeId, beforeId, afterId, releaseRect, at: Date.now() }
            : null;
        this.tpReorderBusy = true;
        this.tpReorderError = null;
        render(this);
        let saved = false;
        try {
            const result = await this.orm.call("hr.employee", "tp_reorder_in_department", [
                employeeId,
                deptId || false,
                beforeId,
                afterId,
            ]);
            saved = true;
            (typeof rpcBus !== "undefined" ? rpcBus : null)?.trigger?.("CLEAR-CACHES", TP_HR_ORDER_CACHE_TABLES);
            if (!isCurrentList()) {
                return;
            }
            if (Array.isArray(result?.ordered_ids)) {
                const rank = new Map(result.ordered_ids.map((id, index) => [id, index]));
                const pageIds = result.ordered_ids.slice(departmentList.offset || 0,
                    (departmentList.offset || 0) + originalRecords.length);
                if (pageIds.length === records.length && pageIds.every((id) => records.some((record) => record.resId === id))) {
                    records.sort((left, right) => rank.get(left.resId) - rank.get(right.resId));
                    for (const record of records) {
                        record._applyValues({ sequence: (rank.get(record.resId) + 1) * 10 });
                    }
                } else {
                    // Concurrent changes can move another employee onto this page.
                    await departmentList.load();
                }
            }
            if (!isCurrentDepartment()) {
                return;
            }
            render(this);
            this.notificationService.add(REORDER_SUCCESS_TOAST, { type: "success" });
        } catch (err) {
            if (saved) {
                if (isCurrentDepartment()) {
                    this.notificationService.add("Đã lưu thứ tự nhưng chưa tải lại được danh sách. Hãy tải lại trang.", { type: "warning" });
                }
                return;
            }
            if (!isCurrentList()) {
                return;
            }
            records.splice(0, records.length, ...originalRecords);
            render(this);
            try {
                await rootList.model.root.load();
                if (!this._tpUnmounted && this.props.list === rootList) {
                    render(this);
                }
            } catch {
                // ignore secondary reload error
            }
            if (this._tpUnmounted || this.props.list !== rootList) {
                return;
            }
            this.tpReorderError = saveError(err, { verb: "sắp xếp", note: "Đã khôi phục vị trí cũ trong danh sách." });
            this.tpReorderAttempt++;
            render(this);
        } finally {
            this.tpReorderBusy = false;
        }
    }

    getGroupText(group) {
        return `${group.count} ${isEmployeeListModel(this.props.list.resModel) ? "thành viên" : "bản ghi"}`;
    }

    hrGroupLabel(group) {
        if (
            isEmployeeListModel(this.props.list.resModel) &&
            group?.groupByField?.name === "department_id" &&
            !group.value
        ) {
            return "Chưa khai báo phòng ban";
        }
        const baseLabel =
            group?.displayName || (Array.isArray(group?.value) ? group.value[1] : "") || "";
        if (
            this.activeUnitScope === "all" &&
            isEmployeeListModel(this.props.list.resModel) &&
            group?.groupByField?.name === "department_id"
        ) {
            const subName = this.deptSubName(this.hrGroupDeptId(group));
            if (
                subName &&
                baseLabel &&
                baseLabel.trim().toLowerCase() !== subName.trim().toLowerCase() &&
                !baseLabel.startsWith(`${subName} · `)
            ) {
                return `${subName} · ${baseLabel}`;
            }
        }
        return baseLabel;
    }
}

const TABLE_CONTENT = {
    "tp.hr.employee.audit": [
        "Nhật ký hồ sơ",
        "Lịch sử cập nhật hồ sơ, tài khoản, phân quyền và xóa nhân sự.",
        "",
        "Chưa có nhật ký hồ sơ",
    ],
    "hr.employee": [
        "Danh sách nhân viên",
        "Thông tin công việc, liên hệ và tài khoản trong phạm vi được xem.",
        "Thêm nhân viên",
        "Chưa có nhân viên",
    ],
    "hr.department": [
        "Phòng ban và đơn vị",
        "Cơ cấu tổ chức, người quản lý và nhân viên đang sử dụng hồ sơ.",
        "Thêm phòng ban",
        "Chưa có phòng ban",
    ],
    "hr.job": [
        "Chức vụ",
        "Vị trí nhân sự và phòng ban áp dụng. Chức vụ không tự cấp quyền hệ thống.",
        "Thêm chức vụ",
        "Chưa có chức vụ",
    ],
    "hr.work.location": [
        "Nơi làm việc",
        "Quản lý địa điểm để phân công nơi làm việc cho nhân viên.",
        "Thêm nơi làm việc",
        "Chưa có nơi làm việc",
    ],
    "hr.employee.category": [
        "Nhãn nhân viên",
        "Phân loại hồ sơ bằng nhãn; nhãn không thay đổi phòng ban hoặc quyền.",
        "Thêm nhãn nhân viên",
        "Chưa có nhãn nhân viên",
    ],
    "tp.hr.import.batch": [
        "Nhập và đối chiếu",
        "Chọn tệp, xem trước và đối chiếu trước khi áp dụng vào hồ sơ.",
        "Tạo lô nhập",
        "Chưa có lô nhập",
    ],
    "hr.employee.public": [
        "Danh sách nhân viên",
        "Thông tin công việc của đồng nghiệp trong phạm vi được xem.",
        "",
        "Chưa có nhân viên",
    ],
    "tp.hr.import.line": [
        "Đối chiếu từng dòng",
        "Rà soát ánh xạ và xử lý xung đột trước khi áp dụng lô nhập.",
        "",
        "Không có dòng đối chiếu",
    ],
    "tp.hr.attendance.day": [
        "Bảng ngày công",
        "Tổng hợp giờ vào/ra và trạng thái ngày công trong phạm vi được xem.",
        "",
        "Chưa có dữ liệu ngày công",
    ],
    "tp.hr.attendance.correction": [
        "Đề nghị điều chỉnh công",
        "Danh sách phiếu giải trình và phê duyệt điều chỉnh giờ chấm công.",
        "Tạo đề nghị",
        "Chưa có đề nghị điều chỉnh",
    ],
    "tp.hr.attendance.rule": [
        "Quy tắc công",
        "Thiết lập khung giờ hành chính và quy tắc xác nhận công theo phòng ban.",
        "Thêm quy tắc",
        "Chưa có quy tắc công",
    ],
    "tp.hr.attendance.enti.employee.image": [
        "Ảnh hồ sơ",
        "Ảnh đại diện lấy từ máy chấm công và trạng thái cập nhật sang hồ sơ nhân sự.",
        "",
        "Chưa có nhật ký đồng bộ ảnh",
    ],
    "tp.bank": [
        "Danh mục ngân hàng",
        "Danh sách ngân hàng chuẩn NAPAS/VietQR phục vụ khai báo tài khoản nhận lương.",
        "Thêm ngân hàng",
        "Chưa có ngân hàng trong danh mục",
    ],
    "tp.hr.contract.document": [
        "Hồ sơ hợp đồng nhân sự",
        "Quản lý hồ sơ giấy tờ hợp đồng lao động, thuê khoán và tệp bằng chứng đính kèm.",
        "Thêm hồ sơ hợp đồng",
        "Chưa có hồ sơ hợp đồng nhân sự",
    ],
    "hr.skill.type": [
        "Loại kỹ năng và cấp độ",
        "Danh mục nhóm kỹ năng và chứng chỉ hành nghề dùng trong hồ sơ năng lực.",
        "Thêm loại kỹ năng",
        "Chưa có loại kỹ năng",
    ],
    "hr.resume.line.type": [
        "Loại hồ sơ năng lực",
        "Phân loại quá trình công tác, đào tạo và bằng cấp của nhân sự.",
        "Thêm loại năng lực",
        "Chưa có loại hồ sơ năng lực",
    ],
    "hr.version": [
        "Phiên bản hồ sơ nhân sự",
        "Lịch sử các mốc hiệu lực công tác và thời hạn hợp đồng trên hồ sơ nhân viên.",
        "",
        "Chưa có phiên bản hồ sơ",
    ],
};

export class HrListController extends ListController {
    static template = "tp_hr_workspace.ListView";
    static components = {
        ...ListController.components,
        HrTableTools,
        TpTableFilterBar,
        HrEmployeeFilterBar,
        TpHrUnitScopeBar,
    };

    setup() {
        super.setup();
        this.tpScope = useScope();
        this.orm = useService("orm");
        const rawDomain = this.env.searchModel?.globalDomain || this.props.domain || [];
        this._tpBaseGlobalDomain = stripSubsidiaryFromDomain(rawDomain);
        const ctxScope = this.props.context?.tp_unit_scope;
        const domScope = parseUnitScopeFromDomain(rawDomain);
        const defaultScope = isEmployeeListModel(this.props.resModel) ? "all" : "mother";
        const initialScope =
            ctxScope !== undefined && ctxScope !== null && ctxScope !== ""
                ? ctxScope
                : domScope !== null
                ? domScope
                : defaultScope;
        this.unitScopeState = proxy({
            tabs: [],
            activeScope: initialScope,
            loading: false,
        });
        this._unitTabSeq = 0;
        if (this.showUnitScopeBar) {
            const rawModel = toRaw(this.model);
            if (rawModel) {
                rawModel.__tpUnitScope = initialScope;
            }
            onWillStart(() => this.loadUnitScopeTabs());
        }
        if (this.env.searchModel) {
            useBus(this.env.searchModel, "update", () => render(this));
        }
        this._unsubWorkBus = null;
        onMounted(() => {
            const busService = this.env.services?.bus_service;
            if (
                busService &&
                ["hr.employee", "hr.employee.public", "hr.department", "hr.work.location"].includes(
                    this.props.resModel
                )
            ) {
                this._unsubWorkBus = busService.subscribe("tp_organization/work_info_updated", async () => {
                    if (this.tpScope.isDestroyed()) {
                        return;
                    }
                    if (this.showUnitScopeBar) {
                        await this.loadUnitScopeTabs();
                    }
                    if (this.model?.root && !this.model.root.editedRecord) {
                        await this.model.load();
                    }
                });
                busService.start?.();
            }
        });
        onWillUnmount(() => {
            this._unitTabSeq++;
            if (typeof this._unsubWorkBus === "function") {
                this._unsubWorkBus();
            }
        });
    }

    get showUnitScopeBar() {
        return (
            ["hr.employee", "hr.employee.public", "hr.department"].includes(this.props.resModel) &&
            !this.env.inDialog &&
            !this.props.context?.tp_hr_relation
        );
    }

    get unitScopeMode() {
        if (this.props.resModel === "hr.department" || this.props.resModel === "hr.employee.public") {
            return "active";
        }
        if (this.props.context?.tp_hr_missing) {
            return "missing";
        }
        if (this.props.context?.tp_hr_pending) {
            return "pending";
        }
        if (
            this.props.context?.active_test === false &&
            domainHasExplicitActiveFalse(this._tpBaseGlobalDomain)
        ) {
            return "archived";
        }
        return "active";
    }

    get activeUnitScope() {
        const defaultScope = isEmployeeListModel(this.props.resModel) ? "all" : "mother";
        return this.unitScopeState?.activeScope ?? defaultScope;
    }

    get activeSubsidiaryId() {
        const val = Number(this.activeUnitScope);
        return Number.isInteger(val) && val > 0 ? val : 0;
    }

    async loadUnitScopeTabs() {
        if (!this.showUnitScopeBar || this.tpScope.isDestroyed()) {
            return;
        }
        const seq = ++this._unitTabSeq;
        try {
            const payload = await this.orm.call("tp.subsidiary", "tp_get_unit_scope_tabs", [
                this.props.resModel,
                this.unitScopeMode,
            ]);
            if (this.tpScope.isDestroyed() || seq !== this._unitTabSeq) {
                return;
            }
            this.unitScopeState.tabs = payload?.tabs || [];
            const rawModel = toRaw(this.model);
            if (rawModel) {
                rawModel.__tpDeptSubNames = payload?.dept_subsidiary_names || {};
            }
            render(this);
        } catch {
            // Keep list usable even if tab metadata fetch fails transiently.
        }
    }

    async selectUnitScope(tabKey) {
        if (!this.showUnitScopeBar || this.unitScopeState.loading) {
            return;
        }
        let nextScope = "mother";
        if (tabKey === "all") {
            nextScope = "all";
        } else if (tabKey !== "mother") {
            const parsed = Number(tabKey);
            if (Number.isInteger(parsed) && parsed > 0) {
                nextScope = parsed;
            }
        }
        if (String(nextScope) === String(this.unitScopeState.activeScope)) {
            return;
        }
        this.unitScopeState.activeScope = nextScope;
        this.unitScopeState.loading = true;
        const rawModel = toRaw(this.model);
        if (rawModel) {
            rawModel.__tpUnitScope = nextScope;
        }
        const sm = this.env.searchModel;
        const subClause =
            nextScope === "all"
                ? []
                : [["tp_subsidiary_id", "=", nextScope === "mother" ? false : nextScope]];
        const parts = [];
        if (this._tpBaseGlobalDomain.length) {
            parts.push(this._tpBaseGlobalDomain);
        }
        if (subClause.length) {
            parts.push(subClause);
        }
        const nextDomain = parts.length ? Domain.and(parts).toList() : [];
        const prevBlock = sm?.blockNotification;
        try {
            if (sm) {
                sm.blockNotification = true;
                sm.globalDomain = nextDomain;
                sm.globalContext = {
                    ...(sm.globalContext || {}),
                    tp_unit_scope: nextScope,
                    default_tp_subsidiary_id: typeof nextScope === "number" ? nextScope : false,
                };
                // Clear stale department/parent/subsidiary filter facets from the previous unit.
                const staleGroups = new Set();
                for (const q of sm.query || []) {
                    const item = sm.searchItems?.[q.searchItemId];
                    if (
                        item &&
                        (["department_id", "parent_id", "tp_subsidiary_id"].includes(item.fieldName) ||
                            ["department", "parent", "subsidiary"].includes(item.tpFilterKey))
                    ) {
                        staleGroups.add(item.groupId);
                    }
                }
                for (const gid of staleGroups) {
                    sm.deactivateGroup(gid);
                }
                sm.blockNotification = Boolean(prevBlock);
                await sm._notify();
            }
        } finally {
            if (sm) {
                sm.blockNotification = Boolean(prevBlock);
            }
            if (!this.tpScope.isDestroyed()) {
                this.unitScopeState.loading = false;
                render(this);
            }
        }
    }

    async onClickCreate() {
        if (this.showUnitScopeBar && !this.editable && !this.env.inDialog && this.activeSubsidiaryId > 0) {
            const formPair = (this.env.config?.views || []).find(([, type]) => type === "form");
            const formViewId = formPair ? formPair[0] : false;
            return this.actionService.doAction({
                type: "ir.actions.act_window",
                name: this.hrContent[2] || "Thêm mới",
                res_model: this.props.resModel,
                views: [[formViewId, "form"]],
                target: "current",
                context: {
                    ...(this.env.searchModel?.context || this.props.context || {}),
                    default_tp_subsidiary_id: this.activeSubsidiaryId,
                    tp_unit_scope: this.activeSubsidiaryId,
                },
            });
        }
        return super.onClickCreate();
    }

    get showEmployeeExport() {
        return this.props.resModel === "hr.employee" && !this.env.inDialog && !this.props.context?.tp_hr_relation;
    }

    get showEmployeeLiveSearch() {
        return this.showEmployeeExport && !this.props.context?.tp_filter_profile;
    }

    openEmployeeExport() {
        const root = this.model.root;
        const facets = this.env.searchModel?.facets || [];
        const activeTab = (this.unitScopeState?.tabs || []).find(
            (t) => String(t.key) === String(this.activeUnitScope)
        );
        const facetText = facets
            .map((facet) =>
                [facet.title, ...(facet.values || []).map((value) => value.label)].filter(Boolean).join(": ")
            )
            .join("; ");
        const unitLabel = activeTab ? `Đơn vị: ${activeTab.name}` : "";
        const filterLabel = [unitLabel, facetText].filter(Boolean).join(" · ") || "Phạm vi danh sách hiện hành";
        this.dialogService.add(HrEmployeeExportDialog, {
            options: {
                domain: JSON.parse(JSON.stringify(this.env.searchModel?.domain || root.domain)),
                active_test: (this.env.searchModel?.context || root.context)?.active_test !== false,
                selected_ids: root.selection.map((record) => record.resId),
                selection_all: Boolean(root.isDomainSelected),
                filter_label: filterLabel,
            },
        });
    }

    get isEmployeeList() {
        return isEmployeeListModel(this.props.resModel);
    }

    get isReadonlyDirectory() {
        return this.props.resModel === "hr.employee.public" && !this.activeActions?.edit;
    }

    async openRecord(record, mode) {
        // DEC-065: Clicking one's own row in the public employee list opens self-editable My Profile directly.
        if (this.props.resModel === "hr.employee.public" && record?.data?.is_user && !this.env.inDialog) {
            await this.actionService.doAction("tp_hr_workspace.action_my_profile");
            return;
        }
        return super.openRecord(record, mode);
    }

    get className() {
        const extra = this.isEmployeeList
            ? " o_tp_hr_employee_list"
            : this.props.resModel === "tp.hr.employee.audit"
            ? " o_tp_hr_audit_list"
            : "";
        return `${super.className || ""} o_tp_hr_table${extra}`;
    }

    get hrContent() {
        const mapped = TABLE_CONTENT[this.props.resModel];
        if (mapped) {
            return mapped;
        }
        const title =
            this.env.config?.displayName ||
            this.props.archInfo?.xmlDoc?.getAttribute?.("string") ||
            "Danh sách dữ liệu";
        return [
            title,
            "Quản lý và tra cứu dữ liệu trong phạm vi được xem.",
            "Thêm mới",
            "Chưa có dữ liệu",
        ];
    }

    get hrHasFilters() {
        return Boolean(this.env.searchModel?.facets.length);
    }

    get hrMissing() {
        return Boolean(this.props.context?.tp_hr_missing);
    }

    get hrReorderGuidanceText() {
        return this.showEmployeeReorderLockBanner
            ? REORDER_LOCK_GUIDANCE
            : DEPT_REORDER_LOCK_GUIDANCE;
    }

    get showEmployeeReorderLockBanner() {
        if (!this.model?.isReady?.()) {
            return false;
        }
        const root = this.model.root;
        return analyzeEmployeeReorderState({
            resModel: this.props.resModel,
            isGrouped: root.isGrouped,
            groupBy: root.groupBy,
            orderBy: root.orderBy,
            domain: root.domain,
            context: root.context || this.props.context,
            displayName: this.env.config?.displayName,
            canReorderSession: Boolean(session.tp_hr_can_reorder),
            readonly: false,
            canEditView: this.activeActions?.edit,
        }).showLockBanner;
    }

    get showDepartmentReorderLockBanner() {
        if (!this.model?.isReady?.() || typeof analyzeDepartmentReorderState !== "function") {
            return false;
        }
        const root = this.model.root;
        const draggableCount = Array.isArray(root.groups)
            ? root.groups.filter((g) => {
                  const raw = g?.record?.resId || (Array.isArray(g?.value) ? g.value[0] : g?.value);
                  return typeof raw === "number" && raw > 0;
              }).length
            : 0;
        return analyzeDepartmentReorderState({
            resModel: this.props.resModel,
            isGrouped: root.isGrouped,
            groupBy: root.groupBy,
            orderBy: root.orderBy,
            domain: root.domain,
            context: root.context || this.props.context,
            displayName: this.env.config?.displayName,
            canReorderDepartmentsSession: Boolean(session.tp_hr_can_reorder_departments),
            readonly: false,
            canEditView: this.activeActions?.edit,
            draggableGroupCount: draggableCount,
        }).showLockBanner;
    }

    get showAnyReorderLockBanner() {
        return this.showEmployeeReorderLockBanner || this.showDepartmentReorderLockBanner;
    }

    async resetToEmployeeCustomOrder() {
        const sm = this.env.searchModel;
        const keepDeptKind = !this.showEmployeeReorderLockBanner && this.showDepartmentReorderLockBanner;
        if (sm) {
            for (const facet of [...(sm.facets || [])]) {
                // Keep department-only filter facets; remove any employee-hiding or sub-group facets.
                let keepFacet = false;
                if (facet.type === "field") {
                    const searchItems = sm.getSearchItems(
                        (item) =>
                            item.groupId === facet.groupId &&
                            (item.fieldName === "department_id" ||
                                (keepDeptKind && item.fieldName === "tp_department_kind"))
                    );
                    keepFacet = searchItems.length > 0;
                }
                if (!keepFacet) {
                    sm.deactivateGroup(facet.groupId);
                }
            }
        }
        const root = this.model.root;
        const domainReady = keepDeptKind
            ? isDepartmentReorderDomainAllowed(root.domain)
            : isDepartmentCompleteDomain(root.domain);
        if (!domainReady) {
            await this.env.services.action.doAction("tp_hr_workspace.action_employees");
            return;
        }
        await root.load({
            orderBy: [
                { name: "sequence", asc: true },
                { name: "id", asc: true },
            ],
        });
        render(this);
    }

    clearHrFilters() {
        this.env.searchModel.clearQuery();
    }

    get hrPageKey() {
        return tablePageKey(this.props.resModel, this.env.config.actionId, this.env.config.viewId);
    }

    get modelParams() {
        const params = super.modelParams;
        if (params.config) {
            params.config.openGroupsByDefault = true;
        }
        const limit = readPageSize(this.hrPageKey);
        return this.props.state?.modelState ? params : { ...params, limit, groupsLimit: limit };
    }
}

registry.category("views").add("tp_hr_table", {
    ...listView,
    Model: HrListModel,
    Controller: HrListController,
    Renderer: HrListRenderer,
    buttonTemplate: "tp_hr_workspace.ListButtons",
});

export class HrIdentityCell extends Component {
    static template = "tp_hr_workspace.IdentityCell";
    props = useProps(standardFieldProps);
    setup() {
        this.tpIdentity = this.env.services?.tp_identity || null;
        this.tpAvatarPreview = this.env.services?.tp_avatar_preview || null;
    }
    get isEmployee() {
        return isEmployeeListModel(this.props.record.resModel);
    }
    get avatarUrl() {
        const resModel = this.props.record.resModel;
        const resId = this.props.record.resId;
        const serverVer = this.props.record.data?.tp_avatar_version || "";
        if (this.tpIdentity) {
            return this.tpIdentity.versionedUrl(resModel, resId, "avatar_128", serverVer);
        }
        return `/web/image/${resModel}/${resId}/avatar_128`;
    }
    openAvatarPreview(ev) {
        if (!this.isEmployee || !this.tpAvatarPreview) {
            return;
        }
        ev?.preventDefault?.();
        const resModel = this.props.record.resModel;
        const resId = this.props.record.resId;
        const serverVer = this.props.record.data?.tp_avatar_version || "";
        const fullUrl = this.tpIdentity
            ? this.tpIdentity.versionedUrl(resModel, resId, "avatar_1920", serverVer)
            : `/web/image/${resModel}/${resId}/avatar_1920`;
        const data = this.props.record.data || {};
        const title = String(data[this.props.name] || data.name || "").trim();
        const code = String(data.tp_employee_code || "").trim();
        const dept = String(data.department_id?.display_name || "").trim();
        const job = String(data.job_id?.display_name || data.job_title || "").trim();
        this.tpAvatarPreview.open({
            url: fullUrl,
            fallbackUrl: this.avatarUrl,
            title,
            subtitle: [code, dept, job].filter(Boolean).join(" · "),
        });
    }
    onAvatarKeydown(ev) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            ev.stopPropagation();
            this.openAvatarPreview(ev);
        }
    }
}
registry.category("fields").add("tp_hr_identity", {
    component: HrIdentityCell,
    supportedTypes: ["char"],
});

export class HrActiveCell extends Component {
    static template = "tp_hr_workspace.ActiveCell";
    props = useProps(standardFieldProps);
}
registry.category("fields").add("tp_hr_active", {
    component: HrActiveCell,
    supportedTypes: ["boolean"],
});

export class HrEmploymentCell extends Component {
    static template = "tp_hr_workspace.EmploymentCell";
    props = useProps(standardFieldProps);
    get value() {
        return this.props.record.data[this.props.name] || "";
    }
    get label() {
        return (
            { short_term: "Ngắn hạn", long_term: "Dài hạn", outsourced: "Thuê khoán" }[this.value] ||
            "Chưa khai báo"
        );
    }
    change(ev) {
        return this.props.record.update({ [this.props.name]: ev.target.value || false });
    }
}
registry.category("fields").add("tp_hr_employment", {
    component: HrEmploymentCell,
    supportedTypes: ["selection"],
});

export class HrCountCell extends Component {
    static template = "tp_hr_workspace.CountCell";
    props = useProps(standardFieldProps);
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
    }
    async open() {
        const action = await this.orm.call(this.props.record.resModel, "action_tp_employees", [
            [this.props.record.resId],
        ]);
        return this.action.doAction(action);
    }
}
registry.category("fields").add("tp_hr_count", {
    component: HrCountCell,
    supportedTypes: ["integer"],
});

export class HrDateTimeCell extends Component {
    static template = "tp_hr_workspace.DateTimeCell";
    props = useProps(standardFieldProps);
    get value() {
        const value = this.props.record.data[this.props.name];
        return value ? formatDateTime(value, { format: "dd/MM/yyyy HH:mm:ss" }) : "";
    }
}
registry.category("fields").add("tp_hr_datetime", {
    component: HrDateTimeCell,
    supportedTypes: ["datetime"],
});

export class HrAuditPersonCell extends Component {
    static template = "tp_hr_workspace.AuditPersonCell";
    props = useProps(standardFieldProps);

    setup() {
        this.tpAvatarPreview = this.env.services?.tp_avatar_preview || null;
        this.state = proxy({ imgError: false });
    }

    get person() {
        return this.props.record.data?.audit_ui_payload?.person || {};
    }

    get showPhoto() {
        return Boolean(this.person.avatar_url && !this.state.imgError);
    }

    get avatarUrl() {
        return this.person.avatar_url || "";
    }

    get initials() {
        return this.person.initials || "NV";
    }

    get paletteClass() {
        const idx = typeof this.person.palette === "number" ? this.person.palette % 6 : 0;
        return `o_tp_ant_av_p${idx}`;
    }

    get name() {
        return this.person.name || this.props.record.data[this.props.name] || "—";
    }

    get subline() {
        const parts = [];
        if (this.person.login) {
            parts.push(`@${this.person.login}`);
        }
        if (this.person.dept) {
            parts.push(this.person.dept);
        } else if (this.person.job) {
            parts.push(this.person.job);
        }
        return parts.join(" · ");
    }

    onImgError() {
        this.state.imgError = true;
    }

    openPreview(ev) {
        if (!this.showPhoto || !this.tpAvatarPreview) {
            return;
        }
        ev?.preventDefault?.();
        ev?.stopPropagation?.();
        this.tpAvatarPreview.open({
            url: this.person.avatar_full_url || this.avatarUrl,
            fallbackUrl: this.avatarUrl,
            title: this.name,
            subtitle: [this.person.code, this.person.dept, this.person.job].filter(Boolean).join(" · "),
        });
    }
}
registry.category("fields").add("tp_hr_audit_person", {
    component: HrAuditPersonCell,
    supportedTypes: ["char"],
});

export class HrAuditActorCell extends Component {
    static template = "tp_hr_workspace.AuditActorCell";
    props = useProps(standardFieldProps);

    setup() {
        this.state = proxy({ imgError: false });
    }

    get actor() {
        return this.props.record.data?.audit_ui_payload?.actor || {};
    }

    get showPhoto() {
        return Boolean(this.actor.avatar_url && !this.state.imgError);
    }

    get avatarUrl() {
        return this.actor.avatar_url || "";
    }

    get initials() {
        return this.actor.initials || "HT";
    }

    get paletteClass() {
        const idx = typeof this.actor.palette === "number" ? this.actor.palette % 6 : 0;
        return `o_tp_ant_av_p${idx}`;
    }

    get name() {
        return this.actor.name || this.props.record.data[this.props.name] || "Hệ thống";
    }

    onImgError() {
        this.state.imgError = true;
    }
}
registry.category("fields").add("tp_hr_audit_actor", {
    component: HrAuditActorCell,
    supportedTypes: ["char"],
});

export class HrAuditChangesCell extends Component {
    static template = "tp_hr_workspace.AuditChangesCell";
    props = useProps(standardFieldProps);

    get payload() {
        return this.props.record.data?.audit_ui_payload || {};
    }

    get rawItems() {
        return Array.isArray(this.payload.items) ? this.payload.items : [];
    }

    get hasItems() {
        return this.rawItems.length > 0;
    }

    get visibleItems() {
        return this.rawItems.slice(0, 3).map((item, idx) => ({
            key: idx,
            field: item.field || "Thông tin",
            isDiff: item.kind === "diff",
            before: item.before || "—",
            after: item.after || "—",
        }));
    }

    get hiddenCount() {
        return this.rawItems.length > 3 ? this.rawItems.length - 3 : 0;
    }

    get note() {
        return this.payload.note || "";
    }

    get fallbackText() {
        return this.payload.headline || this.props.record.data[this.props.name] || "—";
    }
}
registry.category("fields").add("tp_hr_audit_changes", {
    component: HrAuditChangesCell,
    supportedTypes: ["text", "char"],
});

export class HrUnitBadgeCell extends Component {
    static template = "tp_hr_workspace.UnitBadgeCell";
    props = useProps(standardFieldProps);

    get label() {
        return this.props.record.data[this.props.name] || "";
    }

    get isSubsidiary() {
        return Boolean(this.props.record.data?.tp_subsidiary_id);
    }

    get badgeClass() {
        return `o_tp_hr_unit_badge ${this.isSubsidiary ? "is-subsidiary" : "is-mother"}`;
    }
}
registry.category("fields").add("tp_hr_unit_badge", {
    component: HrUnitBadgeCell,
    supportedTypes: ["char"],
});
