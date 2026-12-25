import { Component, onMounted, onWillDestroy, onWillStart, proxy, useProps } from "@odoo/owl";
import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

const REQUEST_BUCKETS = [
    { key: "all", label: "Tất cả" },
    { key: "mine", label: "Cần tôi xử lý" },
    { key: "in_progress", label: "Đang xử lý" },
    { key: "done", label: "Đã hoàn thành" },
    { key: "closed_neg", label: "Từ chối / hủy" },
];

const REQUEST_TYPES = [
    { key: "", label: "Tất cả loại yêu cầu" },
    { key: "equipment_assign", label: "Cấp mới" },
    { key: "equipment_swap", label: "Đổi máy" },
    { key: "equipment_repair", label: "Báo hỏng / sửa chữa" },
    { key: "equipment_purchase", label: "Mua sắm thiết bị" },
    { key: "proposal", label: "Đề xuất kho" },
];

const REPAIR_STATES = [
    { key: "", label: "Tất cả", countKey: "all" },
    { key: "open", label: "Đang mở", countKey: "open" },
    { key: "overdue", label: "Quá hạn", countKey: "overdue" },
    { key: "done", label: "Đã hoàn tất", countKey: "done" },
    { key: "cancel", label: "Đã hủy", countKey: "cancel" },
];

const REPAIR_KINDS = [
    { key: "", label: "Tất cả phân loại" },
    { key: "fault", label: "Báo hỏng / sự cố" },
    { key: "maintenance", label: "Bảo trì định kỳ" },
    { key: "warranty", label: "Bảo hành (gửi hãng)" },
    { key: "upgrade", label: "Nâng cấp / thay linh kiện" },
];

/**
 * Mục 4 — Yêu cầu và sửa chữa (EQUIP-REDESIGN-001).
 * 2 internal tabs: Yêu cầu thiết bị (tp.request + tp.equipment.proposal) | Sửa chữa và bảo trì.
 */
export class TpEquipmentRequestsRepairsHub extends Component {
    static template = "tp_equipment.RequestsRepairsHub";
    static components = { InlineErrors };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.alive = true;
        this.loadSeq = 0;
        this.searchTimer = null;

        this.requestBuckets = REQUEST_BUCKETS;
        this.requestTypes = REQUEST_TYPES;
        this.repairStates = REPAIR_STATES;
        this.repairKinds = REPAIR_KINDS;

        const initialTab = this.props.action?.context?.tp_eq_initial_tab || "requests";
        this.state = proxy({
            tab: ["requests", "repairs"].includes(initialTab) ? initialTab : "requests",
            loading: true,
            exporting: false,
            busyRepairId: 0,
            error: null,
            attempt: 0,
            data: null,
            filters: {
                bucket: "all",
                req_type: "",
                repair_state: "",
                repair_kind: "",
                query: "",
            },
        });

        const busService = this.env.services?.bus_service;
        let unsubEq = null;
        let unsubReq = null;
        onWillStart(() => this.load());
        onMounted(() => {
            if (busService) {
                const reloadIfVisible = () => {
                    if (this.alive && !document.hidden) this.load(true);
                };
                unsubEq = busService.subscribe("tp_equipment/updated", () => reloadIfVisible());
                unsubReq = busService.subscribe("tp_request/updated", () => reloadIfVisible());
                busService.start?.();
            }
        });
        onWillDestroy(() => {
            this.alive = false;
            if (this.searchTimer) clearTimeout(this.searchTimer);
            if (typeof unsubEq === "function") unsubEq();
            if (typeof unsubReq === "function") unsubReq();
        });
    }

    async load(silent = false) {
        if (!this.alive) return;
        const seq = ++this.loadSeq;
        if (!silent) this.state.loading = true;
        this.state.error = null;
        try {
            const data = await this.orm.call("tp.equipment.dashboard", "get_requests_repairs_hub", [{
                tab: this.state.tab,
                ...this.state.filters,
            }]);
            if (!this.alive || seq !== this.loadSeq) return;
            this.state.data = data;
        } catch (err) {
            if (!this.alive || seq !== this.loadSeq) return;
            this.state.attempt += 1;
            this.state.error = saveError(err, { verb: "tải danh sách yêu cầu và sửa chữa", write: false });
        } finally {
            if (this.alive && seq === this.loadSeq) {
                this.state.loading = false;
            }
        }
    }

    setTab(tab) {
        if (this.state.tab === tab) return;
        this.state.tab = tab;
        this.state.error = null;
        this.load();
    }

    setBucket(bucket) {
        if (this.state.filters.bucket === bucket) return;
        this.state.filters.bucket = bucket;
        this.load(true);
    }

    setRepairState(stateKey) {
        if (this.state.filters.repair_state === stateKey) return;
        this.state.filters.repair_state = stateKey;
        this.load(true);
    }

    onFilterChange(key, ev) {
        this.state.filters[key] = ev.target.value;
        this.load(true);
    }

    onSearchInput(ev) {
        this.state.filters.query = ev.target.value;
        if (this.searchTimer) clearTimeout(this.searchTimer);
        this.searchTimer = setTimeout(() => this.load(true), 220);
    }

    clearSearch() {
        this.state.filters.query = "";
        this.load(true);
    }

    get hasFilters() {
        const f = this.state.filters;
        if (this.state.tab === "requests") {
            return Boolean(f.bucket !== "all" || f.req_type || f.query.trim());
        }
        return Boolean(f.repair_state || f.repair_kind || f.query.trim());
    }

    clearFilters() {
        if (this.state.tab === "requests") {
            Object.assign(this.state.filters, { bucket: "all", req_type: "", query: "" });
        } else {
            Object.assign(this.state.filters, { repair_state: "", repair_kind: "", query: "" });
        }
        this.load(true);
    }

    openNewProposal() {
        this.action.doAction("tp_equipment.action_proposals", { viewType: "form" });
    }

    openNewRepair() {
        this.action.doAction("tp_equipment.action_repairs", { viewType: "form" });
    }

    openRequestCatalog() {
        this.action.doAction("tp_request.action_catalog");
    }

    openRequestRow(row) {
        if (row.res_model === "tp.request") {
            this.action.doAction({
                type: "ir.actions.client",
                tag: "tp_request.detail",
                name: row.code || "Chi tiết yêu cầu",
                params: { request_id: row.res_id },
                context: { tp_request_id: row.res_id },
            });
            return;
        }
        this.action.doAction("tp_equipment.action_proposals", {
            props: { resId: row.res_id },
            viewType: "form",
        });
    }

    openRepairRow(row) {
        this.action.doAction("tp_equipment.action_repairs", {
            props: { resId: row.id },
            viewType: "form",
        });
    }

    openEquipment(equipmentId) {
        if (!equipmentId) return;
        this.action.doAction("tp_equipment.action_equipment_all_records", {
            props: { resId: equipmentId },
            viewType: "form",
        });
    }

    async startRepair(row) {
        if (this.state.busyRepairId) return;
        this.state.busyRepairId = row.id;
        this.state.error = null;
        try {
            const res = await this.orm.call("tp.equipment.dashboard", "run_repair_transition", [row.id, "start"]);
            if (!this.alive) return;
            this.notification.add(res?.message || "Đã chuyển phiếu sang Đang xử lý.", { type: "success" });
            this.env.bus.trigger("TP_EQUIPMENT:REFRESH_BADGES");
            await this.load(true);
        } catch (err) {
            if (!this.alive) return;
            this.state.attempt += 1;
            this.state.error = saveError(err, { verb: "cập nhật trạng thái phiếu sửa chữa" });
        } finally {
            if (this.alive) this.state.busyRepairId = 0;
        }
    }

    async exportRepairs() {
        if (!this.state.data || this.state.exporting) return;
        this.state.exporting = true;
        try {
            await download({
                url: "/tp_equipment/export.xlsx",
                data: {
                    model: "maintenance.request",
                    domain: JSON.stringify(this.state.data.repair_export_domain || []),
                },
            });
        } finally {
            if (this.alive) this.state.exporting = false;
        }
    }

    roleTone(role) {
        return { approver: "warning", executor: "info", follower: "muted" }[role] || "muted";
    }

    repairStateTone(st) {
        return { new: "info", in_progress: "warning", vendor: "warning", done: "success", cancel: "muted" }[st] || "muted";
    }
}

registry.category("actions").add("tp_equipment.requests_repairs_hub", TpEquipmentRequestsRepairsHub, { force: true });
