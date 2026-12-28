import { Component, onMounted, onWillStart, onWillUnmount, proxy, signal, useScope } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { TpHrUnitScopeBar } from "../table/unit_scope_bar";

export class TpHrOrgChart extends Component {
    static template = "tp_hr_workspace.OrgChart";
    static components = { TpHrUnitScopeBar };

    setup() {
        this.tpScope = useScope();
        this.orm = useService("orm");
        this.action = useService("action");
        this.tpIdentity = useService("tp_identity");
        this.ui = useService("ui");
        this.pageRef = signal(null);
        this.viewportRef = signal(null);
        this.canvasRef = signal(null);

        const isMobileInit = typeof window !== "undefined" && window.innerWidth <= 767;
        const initScope =
            this.props?.action?.params?.unit_scope ??
            this.props?.action?.context?.tp_unit_scope ??
            "mother";
        this.state = proxy({
            loading: true,
            error: "",
            data: null,
            unitScope: initScope,
            search: "",
            departmentId: "",
            onlyAnomalies: false,
            viewMode: isMobileInit ? "list" : "tree",
            zoom: 1,
            collapsedUnits: {},
            collapsedNodes: {},
            collapsedSubGroups: {},
            selectedNode: null,
            showAnomalies: false,
            panning: false,
        });

        this._searchTimer = null;
        this._requestSeq = 0;
        this._unsubBus = null;
        this._unsubAvatar = null;
        this._panOrigin = null;

        onWillStart(() => this.loadData());
        // Phones show the inspector as a sheet, so Escape closes it there.
        this._onKeydown = (ev) => {
            if (ev.key === "Escape" && this.ui.isSmall && this.state.selectedNode) {
                this.closeInspector();
            }
        };
        onMounted(() => {
            window.addEventListener("keydown", this._onKeydown);
            const busService = this.env.services?.bus_service;
            if (busService) {
                this._unsubBus = busService.subscribe("tp_organization/work_info_updated", () => {
                    this.loadData();
                });
                busService.start?.();
            }
            this._unsubAvatar = this.tpIdentity.onAvatarChange((items) => {
                if (this.state.data && items?.some((it) => it.employee_id)) {
                    // Node getter reads tpIdentity versionedUrl reactively; reload if node previously had no avatar
                    for (const it of items) {
                        if (it.employee_id && !it.has_image) {
                            continue;
                        }
                        const node = this._findNodeById?.(it.employee_id);
                        if (node && !node.has_avatar && it.has_image) {
                            node.has_avatar = true;
                            node.avatar_url = `/web/image/hr.employee/${it.employee_id}/avatar_128`;
                        }
                    }
                }
            });
        });
        onWillUnmount(() => {
            window.removeEventListener("keydown", this._onKeydown);
            if (this._searchTimer) {
                clearTimeout(this._searchTimer);
            }
            if (typeof this._unsubBus === "function") {
                this._unsubBus();
            }
            if (typeof this._unsubAvatar === "function") {
                this._unsubAvatar();
            }
        });
    }

    nodeHasAvatar(node) {
        if (!node) {
            return false;
        }
        const live = this.tpIdentity?.hasImage("hr.employee", node.id);
        if (live !== null && live !== undefined) {
            return live;
        }
        return Boolean(node.has_avatar);
    }

    nodeAvatarUrl(node) {
        if (!node) {
            return "";
        }
        const base = node.avatar_url || `/web/image/hr.employee/${node.id}/avatar_128`;
        return this.tpIdentity ? this.tpIdentity.versionedUrl(base) : base;
    }

    async loadData() {
        if (this.tpScope.isDestroyed()) {
            return;
        }
        const seq = ++this._requestSeq;
        this.state.loading = true;
        this.state.error = "";
        try {
            const payload = await this.orm.call("tp.hr.org.chart", "get_org_chart_data", [
                {
                    unit_scope: this.state.unitScope,
                    department_id: Number(this.state.departmentId) || false,
                    search: this.state.search || "",
                    only_anomalies: Boolean(this.state.onlyAnomalies),
                },
            ]);
            if (this.tpScope.isDestroyed() || seq !== this._requestSeq) {
                return;
            }
            this.state.data = payload;
            if (this.state.selectedNode) {
                const updated = this._findNodeById(this.state.selectedNode.id);
                this.state.selectedNode = updated || null;
            }
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._requestSeq) {
                return;
            }
            this.state.error = err?.data?.message || "Không thể tải dữ liệu sơ đồ tổ chức.";
        } finally {
            if (!this.tpScope.isDestroyed() && seq === this._requestSeq) {
                this.state.loading = false;
            }
        }
    }

    selectUnitScope(tabKey) {
        let nextScope = "mother";
        if (tabKey === "all") {
            nextScope = "all";
        } else if (tabKey !== "mother") {
            const parsed = Number(tabKey);
            if (Number.isInteger(parsed) && parsed > 0) {
                nextScope = parsed;
            }
        }
        if (String(nextScope) === String(this.state.unitScope)) {
            return;
        }
        this.state.unitScope = nextScope;
        this.state.departmentId = "";
        this.state.selectedNode = null;
        this.state.collapsedUnits = {};
        this.state.collapsedNodes = {};
        this.state.collapsedSubGroups = {};
        this.loadData();
    }

    isSubGroupCollapsed(subId) {
        return Boolean(this.state.collapsedSubGroups[subId]);
    }

    toggleSubGroup(subId) {
        this.state.collapsedSubGroups = {
            ...this.state.collapsedSubGroups,
            [subId]: !this.state.collapsedSubGroups[subId],
        };
    }

    openSubsidiaryChart(subId) {
        if (subId) {
            this.selectUnitScope(String(subId));
        }
    }

    get activeUnitKind() {
        return this.state.data?.active_unit?.kind || "mother";
    }

    _findNodeById(empId) {
        const d = this.state.data;
        if (!d) {
            return null;
        }
        for (const n of [...(d.chairman_nodes || []), ...(d.executive_nodes || [])]) {
            if (n.id === empId) {
                return n;
            }
        }
        const searchTree = (list) => {
            for (const item of list || []) {
                if (item.node?.id === empId) {
                    return item.node;
                }
                const found = searchTree(item.children);
                if (found) {
                    return found;
                }
            }
            return null;
        };
        for (const unit of d.units || []) {
            if (unit.head_node && unit.head_node.id === empId) {
                return unit.head_node;
            }
            for (const dep of unit.deputy_nodes || []) {
                if (dep.id === empId) {
                    return dep;
                }
            }
            const found = searchTree(unit.trees);
            if (found) {
                return found;
            }
        }
        for (const sg of d.subsidiary_groups || []) {
            if (sg.director_node && sg.director_node.id === empId) {
                return sg.director_node;
            }
        }
        return searchTree(d.unassigned_trees);
    }

    findDirectReports(managerId) {
        const d = this.state.data;
        if (!d || !managerId) {
            return [];
        }
        const results = [];
        const seen = new Set();
        const collectAll = (list) => {
            for (const item of list || []) {
                if (item.node && item.node.parent_id === managerId && !seen.has(item.node.id)) {
                    seen.add(item.node.id);
                    results.push(item.node);
                }
                collectAll(item.children);
            }
        };
        for (const n of [...(d.chairman_nodes || []), ...(d.executive_nodes || [])]) {
            if (n.parent_id === managerId && !seen.has(n.id)) {
                seen.add(n.id);
                results.push(n);
            }
        }
        for (const unit of d.units || []) {
            collectAll(unit.trees);
        }
        collectAll(d.unassigned_trees);
        return results;
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
        if (this._searchTimer) {
            clearTimeout(this._searchTimer);
        }
        this._searchTimer = setTimeout(() => {
            this.loadData();
        }, 200);
    }

    onDepartmentChange(ev) {
        this.state.departmentId = ev.target.value;
        this.loadData();
    }

    toggleOnlyAnomalies() {
        this.state.onlyAnomalies = !this.state.onlyAnomalies;
        this.loadData();
    }

    toggleAnomaliesPanel() {
        this.state.showAnomalies = !this.state.showAnomalies;
    }

    resetFilters() {
        this.state.search = "";
        this.state.departmentId = "";
        this.state.onlyAnomalies = false;
        this.loadData();
    }

    setViewMode(mode) {
        this.state.viewMode = mode;
    }

    isUnitCollapsed(unitId) {
        return Boolean(this.state.collapsedUnits[unitId]);
    }

    toggleUnit(unitId) {
        this.state.collapsedUnits = {
            ...this.state.collapsedUnits,
            [unitId]: !this.state.collapsedUnits[unitId],
        };
    }

    isNodeCollapsed(nodeId) {
        return Boolean(this.state.collapsedNodes[nodeId]);
    }

    toggleNodeBranch(nodeId, ev) {
        if (ev) {
            ev.stopPropagation();
        }
        this.state.collapsedNodes = {
            ...this.state.collapsedNodes,
            [nodeId]: !this.state.collapsedNodes[nodeId],
        };
    }

    collapseAll() {
        const units = {};
        for (const u of this.state.data?.units || []) {
            units[u.id] = true;
        }
        this.state.collapsedUnits = units;
        const subs = {};
        for (const sg of this.state.data?.subsidiary_groups || []) {
            subs[sg.id] = true;
        }
        this.state.collapsedSubGroups = subs;
    }

    expandAll() {
        this.state.collapsedUnits = {};
        this.state.collapsedNodes = {};
        this.state.collapsedSubGroups = {};
    }

    zoomIn() {
        this.state.zoom = Math.min(1.4, Number((this.state.zoom + 0.1).toFixed(2)));
    }

    zoomOut() {
        this.state.zoom = Math.max(0.5, Number((this.state.zoom - 0.1).toFixed(2)));
    }

    fitToFrame() {
        const vp = this.viewportRef();
        const canvas = this.canvasRef();
        if (!vp || !canvas) {
            this.state.zoom = 1;
            return;
        }
        const naturalWidth = canvas.scrollWidth / (this.state.zoom || 1);
        const availWidth = Math.max(280, vp.clientWidth - 24);
        const ratio = availWidth / Math.max(availWidth, naturalWidth);
        this.state.zoom = Math.max(0.5, Math.min(1, Number(ratio.toFixed(2))));
        vp.scrollTo({ left: 0, top: 0 });
        this.pageRef()?.scrollTo({ top: 0 });
    }

    resetView() {
        this.state.zoom = 1;
        this.viewportRef()?.scrollTo({ left: 0, top: 0 });
        this.pageRef()?.scrollTo({ top: 0 });
    }

    onViewportPointerDown(ev) {
        if (this.state.viewMode !== "tree" || ev.button !== 0 || ev.pointerType === "touch") {
            return;
        }
        if (ev.target.closest("button, a, input, select, .tp-org-node-card")) {
            return;
        }
        const vp = this.viewportRef();
        if (!vp) {
            return;
        }
        const pageEl = this.pageRef();
        this.state.panning = true;
        this._panOrigin = {
            x: ev.clientX,
            y: ev.clientY,
            scrollLeft: vp.scrollLeft,
            scrollTop: vp.scrollTop,
            pageScrollTop: pageEl ? pageEl.scrollTop : 0,
            pointerId: ev.pointerId,
        };
        try {
            ev.currentTarget?.setPointerCapture?.(ev.pointerId);
        } catch {
            // Ignore synthetic events without active pointer capture support.
        }
    }

    onViewportPointerMove(ev) {
        if (!this.state.panning || !this._panOrigin) {
            return;
        }
        const vp = this.viewportRef();
        if (!vp) {
            return;
        }
        vp.scrollLeft = this._panOrigin.scrollLeft - (ev.clientX - this._panOrigin.x);
        const dy = ev.clientY - this._panOrigin.y;
        if (vp.scrollHeight > vp.clientHeight + 2) {
            vp.scrollTop = this._panOrigin.scrollTop - dy;
        } else {
            const pageEl = this.pageRef();
            if (pageEl) {
                pageEl.scrollTop = this._panOrigin.pageScrollTop - dy;
            }
        }
    }

    onViewportPointerUp(ev) {
        if (ev?.currentTarget && this._panOrigin?.pointerId !== undefined) {
            try {
                ev.currentTarget.releasePointerCapture?.(this._panOrigin.pointerId);
            } catch {
                // Ignore if pointer capture already released.
            }
        }
        this.state.panning = false;
        this._panOrigin = null;
    }

    selectNode(node, ev) {
        if (ev) {
            ev.stopPropagation();
        }
        this._inspectorOpener = this.ui.isSmall ? document.activeElement : null;
        this.state.selectedNode = node;
    }

    closeInspector() {
        this.state.selectedNode = null;
        this._inspectorOpener?.focus?.();
        this._inspectorOpener = null;
    }

    onCardKeydown(node, ev) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            this.selectNode(node);
        }
    }

    async openEmployeeProfile(empId) {
        if (!empId) {
            return;
        }
        const action = await this.orm.call("tp.hr.org.chart", "action_open_node_profile", [empId]);
        if (action) {
            await this.action.doAction(action);
        }
    }

    async openRecordForm(model, resId) {
        if (!this.state.data?.permissions?.can_manage_org || !model) {
            return;
        }
        const actionSpec = {
            "hr.employee": "tp_hr_workspace.action_employees",
            "hr.department": "tp_hr_workspace.action_departments",
            "hr.job": "tp_hr_workspace.action_jobs",
        }[model];
        if (!actionSpec) {
            return;
        }
        if (resId) {
            await this.action.doAction({
                type: "ir.actions.act_window",
                res_model: model,
                res_id: resId,
                views: [[false, "form"]],
                target: "current",
            });
        } else {
            await this.action.doAction(actionSpec);
        }
    }

    get zoomPercent() {
        return Math.round((this.state.zoom || 1) * 100);
    }
}

registry.category("actions").add("tp_hr_workspace.org_chart", TpHrOrgChart);
