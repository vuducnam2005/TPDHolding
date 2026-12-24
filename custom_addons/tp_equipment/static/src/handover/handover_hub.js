import { Component, onMounted, onWillDestroy, onWillStart, proxy, useProps } from "@odoo/owl";
import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { TpEquipmentBulkHandoverDialog } from "./bulk_dialog";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

/**
 * Mục 3 — Cấp phát và thu hồi (EQUIP-REDESIGN-001).
 * 3 internal tabs: Bàn giao và điều chuyển | Thu hồi | Nhập thiết bị.
 */
export class TpEquipmentHandoverHub extends Component {
    static template = "tp_equipment.HandoverHub";
    static components = { InlineErrors, MobileFilterToggle };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.alive = true;
        this.loadSeq = 0;
        this.searchTimer = null;

        const initialTab = this.props.action?.context?.tp_eq_initial_tab || "handover";
        this.state = proxy({
            tab: ["handover", "return", "receipt"].includes(initialTab) ? initialTab : "handover",
            loading: true,
            exporting: false,
            busyId: 0,
            error: null,
            attempt: 0,
            data: null,
            filters: {
                state: "",
                move_type: "",
                query: "",
                date_from: "",
                date_to: "",
            },
        });

        const busService = this.env.services?.bus_service;
        let unsub = null;
        onWillStart(() => this.load());
        onMounted(() => {
            if (busService) {
                unsub = busService.subscribe("tp_equipment/updated", () => {
                    if (this.alive && !document.hidden) this.load(true);
                });
                busService.start?.();
            }
        });
        onWillDestroy(() => {
            this.alive = false;
            if (this.searchTimer) clearTimeout(this.searchTimer);
            if (typeof unsub === "function") unsub();
        });
    }

    async load(silent = false) {
        if (!this.alive) return;
        const seq = ++this.loadSeq;
        if (!silent) this.state.loading = true;
        this.state.error = null;
        try {
            const data = await this.orm.call("tp.equipment.dashboard", "get_handover_hub", [{
                tab: this.state.tab,
                ...this.state.filters,
            }]);
            if (!this.alive || seq !== this.loadSeq) return;
            this.state.data = data;
        } catch (err) {
            if (!this.alive || seq !== this.loadSeq) return;
            this.state.attempt += 1;
            this.state.error = saveError(err, { verb: "tải danh sách phiếu cấp phát và thu hồi", write: false });
        } finally {
            if (this.alive && seq === this.loadSeq) {
                this.state.loading = false;
            }
        }
    }

    setTab(tab) {
        if (this.state.tab === tab) return;
        this.state.tab = tab;
        this.state.filters.state = "";
        this.state.filters.move_type = "";
        this.load();
    }

    onSearchInput(ev) {
        this.state.filters.query = ev.target.value;
        if (this.searchTimer) clearTimeout(this.searchTimer);
        this.searchTimer = setTimeout(() => this.load(true), 220);
    }

    onFilterChange(key, ev) {
        this.state.filters[key] = ev.target.value;
        this.load(true);
    }

    get hasFilters() {
        const f = this.state.filters;
        return Boolean(f.state || f.move_type || f.query.trim() || f.date_from || f.date_to);
    }

    clearFilters() {
        Object.assign(this.state.filters, { state: "", move_type: "", query: "", date_from: "", date_to: "" });
        this.load(true);
    }

    openCreateModal(initialMode = "") {
        this.dialog.add(TpEquipmentBulkHandoverDialog, {
            initialMode,
            onDone: () => {
                this.env.bus.trigger("TP_EQUIPMENT:REFRESH_BADGES");
                this.load(true);
            },
        });
    }

    openNewMove() {
        this.action.doAction("tp_equipment.action_moves", {
            viewType: "form",
            additionalContext: { default_move_type: this.state.tab === "return" ? "return" : "assign" },
        });
    }

    openNewReceipt() {
        this.action.doAction("tp_equipment.action_receipts", { viewType: "form" });
    }

    openRow(row) {
        const xmlid = row.res_model === "tp.equipment.receipt" ? "tp_equipment.action_receipts" : "tp_equipment.action_moves";
        this.action.doAction(xmlid, { props: { resId: row.id }, viewType: "form" });
    }

    openPdf(row) {
        if (row.pdf_url) {
            window.open(row.pdf_url, "_blank", "noopener");
        }
    }

    async runNextAction(row) {
        if (row.next_action === "open") {
            this.openRow(row);
            return;
        }
        if (this.state.busyId) return;
        this.state.busyId = row.id;
        this.state.error = null;
        try {
            const res = await this.orm.call("tp.equipment.dashboard", "run_move_transition", [row.id, row.next_action]);
            if (!this.alive) return;
            this.notification.add(res?.message || "Đã cập nhật trạng thái phiếu.", { type: "success" });
            this.env.bus.trigger("TP_EQUIPMENT:REFRESH_BADGES");
            await this.load(true);
        } catch (err) {
            if (!this.alive) return;
            this.state.attempt += 1;
            this.state.error = saveError(err, { verb: "chuyển trạng thái phiếu bàn giao" });
        } finally {
            if (this.alive) this.state.busyId = 0;
        }
    }

    async exportExcel() {
        if (!this.state.data || this.state.exporting) return;
        this.state.exporting = true;
        try {
            await download({
                url: "/tp_equipment/export.xlsx",
                data: {
                    model: this.state.data.export_model,
                    domain: JSON.stringify(this.state.data.export_domain || []),
                },
            });
        } finally {
            if (this.alive) this.state.exporting = false;
        }
    }

    stateTone(state) {
        return { draft: "muted", pending: "info", done: "success", cancel: "danger" }[state] || "muted";
    }
}

registry.category("actions").add("tp_equipment.handover_hub", TpEquipmentHandoverHub, { force: true });
