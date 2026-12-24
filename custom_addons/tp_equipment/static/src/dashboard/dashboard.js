import { Component, onMounted, onWillDestroy, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { TpEquipmentBulkHandoverDialog } from "../handover/bulk_dialog";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

/**
 * Mục 1 — Tổng quan kho (EQUIP-REDESIGN-001).
 * Shows real backend KPIs (max 4), explicit stock availability breakdown, actionable "Cần xử lý" queue,
 * 2 decision-oriented charts (Category/Department distribution & 6-month handover/return trend),
 * and permission-checked recent activity feed.
 */
export class TpEquipmentDashboard extends Component {
    static template = "tp_equipment.Dashboard";
    static components = { InlineErrors, MobileFilterToggle };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.alive = true;
        this.loadSeq = 0;
        this.busTimer = null;

        this.state = proxy({
            loading: true,
            refreshing: false,
            error: null,
            attempt: 0,
            data: null,
            chartTab: "category", // "category" | "department"
            filters: {
                company_id: 0,
                department_id: 0,
                category_id: 0,
                location_id: 0,
            },
        });

        const busService = this.env.services?.bus_service;
        let unsubEq = null;
        let unsubReq = null;
        const onVisibility = () => {
            if (!document.hidden && this.alive) {
                this.scheduleRefresh(200);
            }
        };

        onWillStart(() => this.load(false));
        onMounted(() => {
            document.addEventListener("visibilitychange", onVisibility);
            if (busService) {
                unsubEq = busService.subscribe("tp_equipment/updated", () => {
                    if (this.alive && !document.hidden) this.scheduleRefresh(250);
                });
                unsubReq = busService.subscribe("tp_request/updated", () => {
                    if (this.alive && !document.hidden) this.scheduleRefresh(350);
                });
                busService.start?.();
            }
        });
        onWillDestroy(() => {
            this.alive = false;
            if (this.busTimer) {
                clearTimeout(this.busTimer);
                this.busTimer = null;
            }
            document.removeEventListener("visibilitychange", onVisibility);
            if (typeof unsubEq === "function") unsubEq();
            if (typeof unsubReq === "function") unsubReq();
        });
    }

    scheduleRefresh(ms = 250) {
        if (!this.alive) return;
        if (this.busTimer) clearTimeout(this.busTimer);
        this.busTimer = setTimeout(() => {
            this.busTimer = null;
            this.load(true);
        }, ms);
    }

    async load(silent = false) {
        if (!this.alive) return;
        const seq = ++this.loadSeq;
        if (silent) {
            this.state.refreshing = true;
        } else {
            this.state.loading = true;
        }
        this.state.error = null;
        try {
            const data = await this.orm.call("tp.equipment.dashboard", "get_overview_v2", [
                { ...this.state.filters },
            ]);
            if (!this.alive || seq !== this.loadSeq) return;
            this.state.data = data;
        } catch (err) {
            if (!this.alive || seq !== this.loadSeq) return;
            this.state.attempt += 1;
            this.state.error = saveError(err, { verb: "tải tổng quan kho thiết bị", write: false });
        } finally {
            if (this.alive && seq === this.loadSeq) {
                this.state.loading = false;
                this.state.refreshing = false;
            }
        }
    }

    onFilterChange(key, ev) {
        this.state.filters[key] = Number(ev.target.value || 0);
        this.load(true);
    }

    get hasActiveFilters() {
        const f = this.state.filters;
        return Boolean(f.company_id || f.department_id || f.category_id || f.location_id);
    }

    clearFilters() {
        Object.assign(this.state.filters, { company_id: 0, department_id: 0, category_id: 0, location_id: 0 });
        this.load(true);
    }

    get monthlyMax() {
        const rows = this.state.data?.charts?.monthly_moves || [];
        return Math.max(1, ...rows.map((r) => Math.max(r.handover || 0, r.return_in || 0)));
    }

    barHeightPx(val) {
        if (!val) return 3;
        return Math.max(6, Math.round((val / this.monthlyMax) * 124));
    }

    openQuickHandover() {
        this.dialog.add(TpEquipmentBulkHandoverDialog, {
            initialMode: "assign",
            onDone: () => {
                this.env.bus.trigger("TP_EQUIPMENT:REFRESH_BADGES");
                this.load(true);
            },
        });
    }

    openScan() {
        this.action.doAction("tp_equipment.action_scan");
    }

    async drillDown(kind, key = null) {
        const map = {
            managed: "tp_equipment.action_equipment",
            in_use: "tp_equipment.action_equipment_in_use",
            available: "tp_equipment.action_equipment_available",
            in_stock: "tp_equipment.action_equipment_stock",
            attention: "tp_equipment.action_equipment_attention",
            moves_pending: "tp_equipment.action_moves_pending",
            open_repairs: "tp_equipment.action_repairs",
        };
        if (kind === "category" || kind === "department" || kind === "unverified" || kind === "faulty") {
            try {
                const act = await this.orm.call("tp.equipment.dashboard", "open_ui_detail", [
                    kind,
                    key,
                    {
                        department_id: this.state.filters.department_id || undefined,
                        location_id: this.state.filters.location_id || undefined,
                    },
                ]);
                if (this.alive && act) {
                    await this.action.doAction(act);
                }
            } catch (err) {
                if (this.alive) {
                    this.state.attempt += 1;
                    this.state.error = saveError(err, { verb: "mở danh sách chi tiết", write: false });
                }
            }
            return;
        }
        if (map[kind]) {
            this.action.doAction(map[kind]);
        }
    }

    openActionItem(item) {
        if (item.open_kind === "tp_request") {
            this.action.doAction({
                type: "ir.actions.client",
                tag: "tp_request.detail",
                name: item.subject || "Yêu cầu thiết bị",
                params: { request_id: item.res_id },
                context: { tp_request_id: item.res_id },
            });
            return;
        }
        if (item.open_kind === "hub_tab" && item.hub_action) {
            this.action.doAction(item.hub_action, {
                additionalContext: { tp_eq_initial_tab: item.hub_tab || "" },
            });
            return;
        }
        if (item.res_model && item.res_id) {
            this.openRecord(item.res_model, item.res_id);
        }
    }

    openRecord(resModel, resId) {
        const viewMap = {
            "maintenance.equipment": "tp_equipment.action_equipment_all_records",
            "tp.equipment.move": "tp_equipment.action_moves",
            "tp.equipment.receipt": "tp_equipment.action_receipts",
            "tp.equipment.proposal": "tp_equipment.action_proposals",
            "maintenance.request": "tp_equipment.action_repairs",
            "tp.equipment.inventory": "tp_equipment.action_inventories",
        };
        const xmlid = viewMap[resModel];
        if (xmlid) {
            this.action.doAction(xmlid, { props: { resId }, viewType: "form" });
        } else {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: resModel,
                res_id: resId,
                views: [[false, "form"]],
                target: "current",
            });
        }
    }
}

registry.category("actions").add("tp_equipment.dashboard", TpEquipmentDashboard, { force: true });
