/** @odoo-module **/
import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { buildChartOptions, createRankedBarsPlugin, useRequestChart } from "../charts";
import { MODE_TO_ACTION, extractErrorMessage, openRequestDetail, writeListState } from "../prefs";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

const REPORT_PRESETS = [
    { key: "7d", label: "7 ngày" },
    { key: "30d", label: "30 ngày" },
    { key: "month", label: "Tháng này" },
    { key: "quarter", label: "Quý này" },
    { key: "year", label: "Năm nay" },
    { key: "custom", label: "Tùy chọn" },
];

export class TpRequestReports extends Component {
    static template = "tp_request.Reports";
    static components = { MobileFilterToggle };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.PRESETS = REPORT_PRESETS;
        this.reqSeq = 0;

        this.state = proxy({
            loading: true,
            updating: false,
            error: "",
            data: null,
            preset: "30d",
            dateFrom: "",
            dateTo: "",
            periodBasis: "submitted", // 'submitted' | 'completed'
            category: "",
            typeId: "",
            departmentId: "",
        });

        this.trendChart = useRequestChart(() => this.trendChartSpec);
        this.typeChart = useRequestChart(() => this.typeChartSpec);
        this.deptChart = useRequestChart(() => this.deptChartSpec);

        onWillStart(() => this.load());
    }

    _buildParams() {
        const out = {
            preset: this.state.preset,
            period_basis: this.state.periodBasis,
            category: this.state.category,
            type_id: this.state.typeId ? Number(this.state.typeId) : 0,
            department_id: this.state.departmentId ? Number(this.state.departmentId) : 0,
        };
        if (this.state.preset === "custom") {
            out.date_from = this.state.dateFrom;
            out.date_to = this.state.dateTo;
        }
        return out;
    }

    async load(isUpdate = false) {
        const seq = ++this.reqSeq;
        if (isUpdate && this.state.data) {
            this.state.updating = true;
        } else {
            this.state.loading = true;
        }
        this.state.error = "";
        try {
            const res = await this.orm.call("tp.request", "tp_reports_data", [this._buildParams()]);
            if (seq !== this.reqSeq) return;
            this.state.data = res;
            if (this.state.preset === "custom" && res?.period) {
                if (!this.state.dateFrom) this.state.dateFrom = res.period.date_from || "";
                if (!this.state.dateTo) this.state.dateTo = res.period.date_to || "";
            }
        } catch (err) {
            if (seq === this.reqSeq) {
                this.state.error = extractErrorMessage(err, "Không thể tổng hợp báo cáo phân tích.");
            }
        } finally {
            if (seq === this.reqSeq) {
                this.state.loading = false;
                this.state.updating = false;
            }
        }
    }

    setPreset(key) {
        this.state.preset = key;
        this.load(true);
    }

    onFilterChange(key, ev) {
        this.state[key] = ev.target.value;
        this.load(true);
    }

    get exportUrl() {
        const q = encodeURIComponent(JSON.stringify(this._buildParams()));
        return `/tp_request/reports/export_xlsx?params=${q}`;
    }

    formatMoney(val, symbol = "₫") {
        const n = Number(val || 0);
        return `${n.toLocaleString("vi-VN", { maximumFractionDigits: 0 })} ${symbol || "₫"}`;
    }

    openRequest(requestId) {
        if (!requestId) return;
        openRequestDetail(this.action, requestId, "reports");
    }

    drilldownList(extra = {}) {
        const period = this.state.data?.period || {};
        const resetState = {
            tab: "all",
            search: "",
            role: "",
            category: this.state.category || "",
            type_id: this.state.typeId || "",
            department_id: this.state.departmentId || "",
            requester_user_id: "",
            approver_user_id: "",
            route_stage: "",
            priority: "",
            approval_state: "",
            submitted_from: period.basis === "submitted" ? period.date_from || "" : "",
            submitted_to: period.basis === "submitted" ? period.date_to || "" : "",
            completed_from: period.basis === "completed" ? period.date_from || "" : "",
            completed_to: period.basis === "completed" ? period.date_to || "" : "",
            overdue_only: false,
            page: 1,
            ...extra,
        };
        writeListState("submitted_scope", resetState);
        this.action.doAction(MODE_TO_ACTION.submitted_scope, {
            additionalContext: { tp_mode: "submitted_scope" },
        });
    }

    get trendChartSpec() {
        const series = this.state.data?.trend_series || [];
        if (!series.length) return null;
        return {
            type: "bar",
            signature: JSON.stringify(series),
            data: {
                labels: series.map((s) => s.label),
                datasets: [
                    {
                        label: "Đã duyệt",
                        data: series.map((s) => s.approved || 0),
                        backgroundColor: "#059669",
                        borderRadius: 4,
                        maxBarThickness: 44,
                    },
                    {
                        label: "Từ chối",
                        data: series.map((s) => s.rejected || 0),
                        backgroundColor: "#DC2626",
                        borderRadius: 4,
                        maxBarThickness: 44,
                    },
                    {
                        label: "Tổng phát sinh trong kỳ",
                        data: series.map((s) => Math.max(0, (s.submitted || 0) - (s.approved || 0) - (s.rejected || 0))),
                        backgroundColor: "#3B82F6",
                        borderRadius: 4,
                        maxBarThickness: 44,
                    },
                ],
            },
            options: buildChartOptions({
                scales: {
                    x: { stacked: true, grid: { display: false } },
                    y: { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
                },
            }),
        };
    }

    get topTypes() {
        return (this.state.data?.by_type || []).slice(0, 8);
    }

    get typeChartHeight() {
        return Math.max(170, this.topTypes.length * 42 + 24);
    }

    get typeChartSpec() {
        const rows = this.topTypes;
        if (!rows.length) return null;
        return {
            type: "bar",
            signature: JSON.stringify(rows),
            plugins: [createRankedBarsPlugin()],
            data: {
                labels: rows.map((r) => r.type_name),
                datasets: [{
                    label: "Số hồ sơ",
                    data: rows.map((r) => r.total),
                    backgroundColor: "#2563EB",
                    borderRadius: 5,
                    barThickness: 10,
                }],
            },
            options: buildChartOptions({
                indexAxis: "y",
                onClick: (_evt, elements) => {
                    const hit = elements?.[0];
                    const row = hit ? rows[hit.index] : null;
                    if (row?.type_id) {
                        this.drilldownList({ type_id: String(row.type_id) });
                    }
                },
                tpMetaRows: rows.map((r) => ({ label: r.type_name, valueLabel: `${r.total} (${r.pct}%)` })),
                layout: { padding: { top: 20, right: 8, bottom: 4, left: 4 } },
                plugins: { legend: { display: false } },
                scales: {
                    x: { display: false, beginAtZero: true },
                    y: { display: false },
                },
            }),
        };
    }

    get topDepts() {
        return (this.state.data?.by_department || []).slice(0, 8);
    }

    get deptChartHeight() {
        return Math.max(170, this.topDepts.length * 42 + 24);
    }

    get deptChartSpec() {
        const rows = this.topDepts;
        if (!rows.length) return null;
        return {
            type: "bar",
            signature: JSON.stringify(rows),
            plugins: [createRankedBarsPlugin()],
            data: {
                labels: rows.map((r) => r.department_name),
                datasets: [{
                    label: "Số hồ sơ",
                    data: rows.map((r) => r.total),
                    backgroundColor: "#0D9488",
                    borderRadius: 5,
                    barThickness: 10,
                }],
            },
            options: buildChartOptions({
                indexAxis: "y",
                onClick: (_evt, elements) => {
                    const hit = elements?.[0];
                    const row = hit ? rows[hit.index] : null;
                    if (row?.department_id) {
                        this.drilldownList({ department_id: String(row.department_id) });
                    }
                },
                tpMetaRows: rows.map((r) => ({ label: r.department_name, valueLabel: `${r.total} (${r.pct}%)` })),
                layout: { padding: { top: 20, right: 8, bottom: 4, left: 4 } },
                plugins: { legend: { display: false } },
                scales: {
                    x: { display: false, beginAtZero: true },
                    y: { display: false },
                },
            }),
        };
    }
}

registry.category("actions").add("tp_request.reports", TpRequestReports);
