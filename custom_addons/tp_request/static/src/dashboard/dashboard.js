/** @odoo-module **/
import { Component, onMounted, onWillStart, onWillUnmount, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { buildChartOptions, createRankedBarsPlugin, useRequestChart } from "../charts";
import { TpRequestCreateModal } from "../create/create_modal";
import {
    APPROVAL_BADGE,
    EXEC_BADGE,
    MODE_TO_ACTION,
    PRIORITY_BADGE,
    buildProcessorView,
    openRequestDetail,
    splitDateTime,
    writeListState,
} from "../prefs";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

const PERIOD_OPTIONS = [
    { key: "7d", label: "7 ngày" },
    { key: "30d", label: "30 ngày" },
    { key: "month", label: "Tháng này" },
    { key: "custom", label: "Tùy chọn" },
];

const GROUPING_LABELS = {
    type: "loại yêu cầu",
    category: "nhóm yêu cầu",
    department: "phòng ban",
};

const DASH_LIST_RESET = {
    tab: "all",
    search: "",
    role: "",
    category: "",
    type_id: "",
    department_id: "",
    requester_user_id: "",
    approver_user_id: "",
    route_stage: "",
    priority: "",
    approval_state: "",
    exclude_type_ids: null,
    exclude_categories: null,
    exclude_department_ids: null,
    unassigned_department: false,
    include_unassigned_department: false,
    submitted_from: "",
    submitted_to: "",
    due_from: "",
    due_to: "",
    completed_from: "",
    completed_to: "",
    overdue_only: false,
    page: 1,
};

function fmtNumber(val) {
    return Number(val || 0).toLocaleString("vi-VN");
}

function fmtPercent(val) {
    const n = Number(val || 0);
    return `${n.toLocaleString("vi-VN", { maximumFractionDigits: 1 })}%`;
}

export class TpRequestDashboard extends Component {
    static template = "tp_request.Dashboard";
    static components = { TpRequestCreateModal, InlineErrors, MobileFilterToggle };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.PERIOD_OPTIONS = PERIOD_OPTIONS;
        this.APPROVAL_BADGE = APPROVAL_BADGE;
        this.EXEC_BADGE = EXEC_BADGE;
        this.PRIORITY_BADGE = PRIORITY_BADGE;

        this._mql = typeof window !== "undefined" && window.matchMedia
            ? window.matchMedia("(max-width: 680px)")
            : null;
        this.reqSeq = 0;

        this.state = proxy({
            loading: true,
            updating: false,
            updateKind: "initial",
            loadError: null,
            filterError: "",
            chartsFailed: false,
            isMobile: Boolean(this._mql?.matches),
            data: null,
            period: "30d",
            dateFrom: "",
            dateTo: "",
            category: "",
            typeId: "",
            granularity: "auto",
            timelineMode: "submitted",
            breakdown: "type",
            showTimelineTable: false,
            showBreakdownTable: false,
            showCreate: false,
        });

        this.timelineChart = useRequestChart(
            () => this.buildTimelineChartSpec(),
            (st) => {
                this.state.chartsFailed = Boolean(st?.failed);
            }
        );
        this.breakdownChart = useRequestChart(
            () => this.buildBreakdownChartSpec(),
            (st) => {
                if (st?.failed) this.state.chartsFailed = true;
            }
        );

        useBus(this.env.bus, "TP_REQUEST:LIVE_UPDATED", () => this.load("silent"));
        onWillStart(() => this.load("initial"));

        this._onMediaChange = (ev) => {
            this.state.isMobile = Boolean(ev.matches);
        };
        onMounted(() => {
            if (this._mql?.addEventListener) {
                this._mql.addEventListener("change", this._onMediaChange);
            } else if (this._mql?.addListener) {
                this._mql.addListener(this._onMediaChange);
            }
        });
        onWillUnmount(() => {
            if (this._mql?.removeEventListener) {
                this._mql.removeEventListener("change", this._onMediaChange);
            } else if (this._mql?.removeListener) {
                this._mql.removeListener(this._onMediaChange);
            }
        });
    }

    async load(kind = "filter") {
        const seq = ++this.reqSeq;
        if (!this.state.data) {
            this.state.loading = true;
        } else if (kind !== "silent") {
            this.state.updating = true;
        }
        this.state.updateKind = kind;
        if (kind !== "silent") {
            this.state.loadError = null;
            this.state.filterError = "";
        }

        const params = {
            period: this.state.period || "30d",
            category: this.state.category || "",
            type_id: this.state.typeId ? Number(this.state.typeId) : false,
            granularity: this.state.granularity === "auto" ? "" : this.state.granularity,
            timeline_mode: this.state.timelineMode,
        };
        if (this.state.period === "custom") {
            params.date_from = this.state.dateFrom || "";
            params.date_to = this.state.dateTo || "";
        }

        try {
            const rpc = kind === "silent" ? this.orm.silent : this.orm;
            const res = await rpc.call("tp.request", "tp_dashboard_data", [params]);
            if (seq !== this.reqSeq) return;
            this.state.data = res;
            if (this.state.period === "custom" && res?.period) {
                if (!this.state.dateFrom) this.state.dateFrom = res.period.date_from || "";
                if (!this.state.dateTo) this.state.dateTo = res.period.date_to || "";
            }
            if (this.state.breakdown === "department" && !(res?.dept_chart || []).length) {
                this.state.breakdown = "type";
            }
            this.state.loadError = null;
            this.state.filterError = "";
        } catch (err) {
            if (seq === this.reqSeq && kind !== "silent") {
                const parsed = saveError(err, { verb: "tải tổng quan yêu cầu", write: false });
                if (this.state.data) {
                    this.state.filterError = parsed?.summary || "Không thể áp dụng bộ lọc này.";
                } else {
                    this.state.loadError = parsed;
                }
            }
        } finally {
            if (seq === this.reqSeq) {
                this.state.loading = false;
                this.state.updating = false;
            }
        }
    }

    get hasActiveFilter() {
        return Boolean(
            (this.state.period && this.state.period !== "30d") ||
                this.state.category ||
                this.state.typeId
        );
    }

    get kpiCards() {
        const c = this.state.data?.counts || {};
        return [
            {
                key: "to_approve",
                label: "Cần tôi duyệt",
                value: c.to_approve ?? 0,
                hint: "Đang đến lượt bạn phê duyệt",
                icon: "fact_check",
                tone: "indigo",
                action: () => this.openKpiList("to_approve"),
            },
            {
                key: "mine_pending",
                label: "Yêu cầu đang chờ",
                value: c.mine_pending ?? 0,
                hint: "Bạn đã gửi, chờ duyệt",
                icon: "schedule",
                tone: "violet",
                action: () => this.openKpiList("mine", { tab: "pending" }),
            },
            {
                key: "mine_returned",
                label: "Cần bổ sung",
                value: c.mine_returned ?? 0,
                hint: "Bị trả lại, cần cập nhật",
                icon: "edit_note",
                tone: "amber",
                action: () => this.openKpiList("mine", { tab: "returned" }),
            },
            {
                key: "to_execute",
                label: "Cần thực hiện",
                value: c.to_execute ?? 0,
                hint: "Đã duyệt, chờ triển khai",
                icon: "task_alt",
                tone: "teal",
                action: () => this.openKpiList("to_execute"),
            },
            {
                key: "overdue",
                label: "Quá hạn",
                value: c.overdue ?? 0,
                hint: "Vượt hạn duyệt hoặc thực hiện",
                icon: "warning",
                tone: Number(c.overdue || 0) > 0 ? "danger" : "neutral",
                action: () => this.openKpiList("my_overdue"),
            },
        ];
    }

    get filteredTypeOptions() {
        const all = this.state.data?.type_options || [];
        if (!this.state.category) return all;
        return all.filter((t) => t.category === this.state.category);
    }

    get effectiveGranularity() {
        return this.state.data?.timeline_chart?.granularity || "day";
    }

    get timelineBuckets() {
        return this.state.data?.timeline_chart?.buckets || [];
    }

    get timelineTotal() {
        return Number(this.state.data?.timeline_chart?.total || 0);
    }

    get breakdownItems() {
        const d = this.state.data;
        if (!d) return [];
        if (this.state.breakdown === "category") return d.category_chart || [];
        if (this.state.breakdown === "department") return d.dept_chart || [];
        return d.type_chart || [];
    }

    get breakdownSubtitle() {
        const total = Number(this.state.data?.total_accessible || 0);
        const unit = GROUPING_LABELS[this.state.breakdown] || "loại yêu cầu";
        return `Xếp hạng theo ${unit} · ${fmtNumber(total)} hồ sơ (số lượng & tỷ trọng)`;
    }

    get breakdownCanvasHeight() {
        const count = this.breakdownItems.length || 1;
        return Math.min(340, Math.max(96, count * 40 + 24));
    }

    fmtNum(v) {
        return fmtNumber(v);
    }

    fmtPct(v) {
        return fmtPercent(v);
    }

    splitDt(dtStr) {
        return splitDateTime(dtStr);
    }

    processorView(row) {
        return buildProcessorView(row, this.state.isMobile);
    }

    isLongUnbroken(text) {
        return /\S{24,}/.test(String(text || ""));
    }

    // ---- Navigation & Exact Drilldown Scope Parity ----

    openKpiList(mode, extra = {}) {
        const statePatch = { ...DASH_LIST_RESET, ...extra };
        writeListState(mode, statePatch);
        const targetAction = MODE_TO_ACTION[mode] || "tp_request.action_mine";
        const isOverride = ["submitted_scope", "my_overdue", "my_work"].includes(mode);
        this.action.doAction(
            targetAction,
            isOverride ? { additionalContext: { tp_mode: mode } } : undefined
        );
    }

    openSubmittedDrilldown(extra = {}) {
        const p = this.state.data?.period || {};
        const dateKeyFrom = this.state.timelineMode === "processed" ? "completed_from" : "submitted_from";
        const dateKeyTo = this.state.timelineMode === "processed" ? "completed_to" : "submitted_to";
        const base = {
            ...DASH_LIST_RESET,
            category: this.state.category || "",
            type_id: this.state.typeId || "",
        };
        if (p.date_from) base[dateKeyFrom] = p.date_from;
        if (p.date_to) base[dateKeyTo] = p.date_to;
        const payload = { ...base, ...extra };
        writeListState("submitted_scope", payload);
        this.action.doAction("tp_request.action_watching", {
            additionalContext: { tp_mode: "submitted_scope" },
        });
    }

    openBreakdownItem(item) {
        if (!item) return;
        const p = this.state.data?.period || {};
        const payload = {
            submitted_from: p.date_from || "",
            submitted_to: p.date_to || "",
            category: this.state.category || "",
            type_id: this.state.typeId || "",
        };
        if (this.state.breakdown === "type") {
            if (item.is_other) {
                payload.type_id = "";
                payload.exclude_type_ids = item.exclude_ids || [];
            } else {
                payload.type_id = item.type_id;
            }
        } else if (this.state.breakdown === "category") {
            if (item.is_other) {
                payload.category = "";
                payload.exclude_categories = item.exclude_ids || [];
            } else {
                payload.category = item.key;
            }
        } else if (this.state.breakdown === "department") {
            if (item.is_other) {
                payload.exclude_department_ids = item.exclude_ids || [];
                payload.include_unassigned_department = Boolean(item.include_unassigned);
            } else if (item.unassigned || item.department_id === "none") {
                payload.unassigned_department = true;
            } else {
                payload.department_id = item.department_id;
            }
        }
        this.openSubmittedDrilldown(payload);
    }

    openTimelineBucket(bucket, stateKey = "") {
        if (!bucket) return;
        const isProc = this.state.timelineMode === "processed";
        const extra = {
            [isProc ? "completed_from" : "submitted_from"]: bucket.date_from,
            [isProc ? "completed_to" : "submitted_to"]: bucket.date_to,
        };
        if (stateKey) {
            extra.approval_state = stateKey;
        } else if (isProc) {
            // Processed view tracks only terminal approval outcomes
            extra.submitted_from = "";
            extra.submitted_to = "";
        }
        this.openSubmittedDrilldown(extra);
    }

    openQueueList() {
        this.openKpiList("my_work");
    }

    openRow(row) {
        openRequestDetail(this.action, row.id, "overview");
    }

    // ---- Filter & View Switch Handlers ----

    selectPeriod(periodKey) {
        if (periodKey === this.state.period && periodKey !== "custom") return;
        this.state.period = periodKey;
        if (periodKey === "custom") {
            if (!this.state.dateFrom && this.state.data?.period?.date_from) {
                this.state.dateFrom = this.state.data.period.date_from;
            }
            if (!this.state.dateTo && this.state.data?.period?.date_to) {
                this.state.dateTo = this.state.data.period.date_to;
            }
            return;
        }
        this.state.filterError = "";
        this.load("filter");
    }

    onCustomDateChange(field, ev) {
        this.state[field] = ev.target.value || "";
        this.state.filterError = "";
        if (this.state.dateFrom && this.state.dateTo) {
            if (this.state.dateFrom > this.state.dateTo) {
                this.state.filterError = "Ngày bắt đầu không được lớn hơn ngày kết thúc.";
                return;
            }
            this.load("filter");
        }
    }

    applyCustomDates() {
        if (this.state.dateFrom && this.state.dateTo && this.state.dateFrom > this.state.dateTo) {
            this.state.filterError = "Ngày bắt đầu không được lớn hơn ngày kết thúc.";
            return;
        }
        this.state.filterError = "";
        this.load("filter");
    }

    onCategoryChange(ev) {
        this.state.category = ev.target.value || "";
        if (this.state.typeId) {
            const valid = this.filteredTypeOptions.some((t) => String(t.id) === String(this.state.typeId));
            if (!valid) this.state.typeId = "";
        }
        this.load("filter");
    }

    onTypeChange(ev) {
        this.state.typeId = ev.target.value || "";
        this.load("filter");
    }

    clearFilters() {
        this.state.period = "30d";
        this.state.dateFrom = "";
        this.state.dateTo = "";
        this.state.category = "";
        this.state.typeId = "";
        this.state.filterError = "";
        this.load("filter");
    }

    setGranularity(g) {
        if (this.state.granularity === g) return;
        this.state.granularity = g;
        this.load("filter");
    }

    setTimelineMode(mode) {
        if (this.state.timelineMode === mode) return;
        this.state.timelineMode = mode;
        this.load("filter");
    }

    setBreakdown(mode) {
        this.state.breakdown = mode;
    }

    toggleTimelineTable() {
        this.state.showTimelineTable = !this.state.showTimelineTable;
    }

    toggleBreakdownTable() {
        this.state.showBreakdownTable = !this.state.showBreakdownTable;
    }

    async retryCharts() {
        await Promise.all([this.timelineChart.retryLoad(), this.breakdownChart.retryLoad()]);
    }

    openCreate() {
        this.state.showCreate = true;
    }

    closeCreate() {
        this.state.showCreate = false;
    }

    onCreated(res) {
        this.state.showCreate = false;
        if (res?.id) {
            openRequestDetail(this.action, res.id, "overview");
        } else {
            this.load("filter");
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        }
    }

    // ---- Chart.js Specifications (Scoped, Responsive, High-Contrast) ----

    buildTimelineChartSpec() {
        if (this.state.showTimelineTable || this.state.chartsFailed || !this.state.data) {
            return null;
        }
        const buckets = this.timelineBuckets;
        const isProc = this.state.timelineMode === "processed";
        const seriesDefs = isProc
            ? [
                  { key: "approved", label: "Đã duyệt", color: "#059669" },
                  { key: "rejected", label: "Từ chối", color: "#DC2626" },
              ]
            : [
                  { key: "approved", label: "Đã duyệt", color: "#059669" },
                  { key: "pending", label: "Chờ duyệt", color: "#2563EB" },
                  { key: "returned", label: "Cần bổ sung", color: "#D97706" },
                  { key: "rejected", label: "Từ chối", color: "#DC2626" },
                  ...(buckets.some((b) => (b.withdrawn || 0) > 0)
                      ? [{ key: "withdrawn", label: "Đã thu hồi", color: "#94A3B8" }]
                      : []),
              ];

        const barCount = buckets.length || 1;
        const barFrac = barCount <= 10 ? 0.56 : 0.72;
        const datasets = seriesDefs.map((s) => ({
            label: s.label,
            tpStateKey: s.key,
            data: buckets.map((b) => Number(b[s.key] || 0)),
            backgroundColor: s.color,
            hoverBackgroundColor: s.color,
            borderWidth: 0,
            borderRadius: { topLeft: 3, topRight: 3, bottomLeft: 0, bottomRight: 0 },
            borderSkipped: "bottom",
            barPercentage: barFrac,
            categoryPercentage: 0.84,
            maxBarThickness: 32,
        }));

        const maxStack = Math.max(1, ...buckets.map((b) => Number(b.total || 0)));

        return {
            type: "bar",
            updateMode: this.state.updateKind === "silent" ? "none" : "active",
            signature: JSON.stringify({
                mode: this.state.timelineMode,
                gran: this.effectiveGranularity,
                keys: buckets.map((b) => [b.key, b.approved, b.pending, b.returned, b.rejected, b.withdrawn]),
                mobile: this.state.isMobile,
            }),
            data: {
                labels: buckets.map((b) => b.label),
                datasets,
            },
            options: buildChartOptions({
                layout: { padding: { top: 8, right: 6, left: 2, bottom: 2 } },
                onHover: (evt, _els, chart) => {
                    if (!chart?.canvas) return;
                    const hit = chart.getElementsAtEventForMode(evt, "index", { intersect: false }, true);
                    chart.canvas.style.cursor = hit.length ? "pointer" : "default";
                },
                onClick: (evt, _els, chart) => {
                    const seg = chart.getElementsAtEventForMode(evt, "nearest", { intersect: true }, true);
                    if (seg.length) {
                        const bucket = buckets[seg[0].index];
                        const stKey = datasets[seg[0].datasetIndex]?.tpStateKey || "";
                        if (bucket) this.openTimelineBucket(bucket, stKey);
                        return;
                    }
                    const col = chart.getElementsAtEventForMode(evt, "index", { intersect: false }, true);
                    if (col.length && buckets[col[0].index]) {
                        this.openTimelineBucket(buckets[col[0].index], "");
                    }
                },
                scales: {
                    x: {
                        stacked: true,
                        grid: { display: false },
                        border: { color: "#E2E8F0" },
                        ticks: {
                            color: "#475569",
                            font: { size: 11.5, weight: "500" },
                            autoSkip: true,
                            maxRotation: 0,
                            maxTicksLimit: this.state.isMobile ? 6 : 10,
                        },
                    },
                    y: {
                        stacked: true,
                        beginAtZero: true,
                        suggestedMax: maxStack < 4 ? 4 : undefined,
                        grid: { color: "#F1F5F9" },
                        border: { display: false, dash: [4, 4] },
                        ticks: {
                            precision: 0,
                            color: "#64748B",
                            font: { size: 11.5 },
                            maxTicksLimit: 6,
                        },
                    },
                },
                plugins: {
                    legend: {
                        display: true,
                        position: "bottom",
                    },
                    tooltip: {
                        callbacks: {
                            title: (items) => {
                                const b = buckets[items?.[0]?.dataIndex];
                                return b ? b.full_label || b.label : "";
                            },
                            label: (ctx) => {
                                const v = Number(ctx.parsed?.y || 0);
                                if (v === 0) return null;
                                return ` ${ctx.dataset.label}: ${fmtNumber(v)} hồ sơ`;
                            },
                            footer: (items) => {
                                const b = buckets[items?.[0]?.dataIndex];
                                if (!b) return "";
                                return `Tổng: ${fmtNumber(b.total)} hồ sơ (nhấn để xem)`;
                            },
                        },
                    },
                },
            }),
        };
    }

    buildBreakdownChartSpec() {
        const items = this.breakdownItems;
        if (this.state.showBreakdownTable || this.state.chartsFailed || !this.state.data || !items.length) {
            return null;
        }
        const total = Math.max(
            Number(this.state.data?.total_accessible || 0),
            items.reduce((acc, x) => acc + Number(x.count || 0), 0),
            1
        );
        const maxVal = Math.max(...items.map((x) => Number(x.count || 0)), 1);
        const metaRows = items.map((x) => ({
            label: x.label,
            valueLabel: `${fmtNumber(x.count)} (${fmtPercent(x.percent ?? (x.count * 100) / total)})`,
        }));

        return {
            type: "bar",
            updateMode: this.state.updateKind === "silent" ? "none" : "active",
            plugins: [createRankedBarsPlugin()],
            signature: JSON.stringify({
                mode: this.state.breakdown,
                rows: items.map((x) => [x.label, x.count, x.color]),
                mobile: this.state.isMobile,
            }),
            data: {
                labels: items.map((x) => x.label),
                datasets: [
                    {
                        label: "Số lượng hồ sơ",
                        data: items.map((x) => Number(x.count || 0)),
                        backgroundColor: items.map((x) => x.color || "#2563EB"),
                        hoverBackgroundColor: items.map((x) => x.color || "#1D4ED8"),
                        borderWidth: 0,
                        borderRadius: 6,
                        borderSkipped: false,
                        barThickness: 9,
                    },
                ],
            },
            options: buildChartOptions({
                indexAxis: "y",
                tpMetaRows: metaRows,
                layout: { padding: { top: 20, right: 4, left: 2, bottom: 2 } },
                interaction: {
                    mode: "index",
                    axis: "y",
                    intersect: false,
                    events: ["mousemove", "mouseout", "click", "touchstart", "touchmove"],
                },
                onHover: (evt, _els, chart) => {
                    if (!chart?.canvas) return;
                    const hit = chart.getElementsAtEventForMode(evt, "index", { axis: "y", intersect: false }, true);
                    chart.canvas.style.cursor = hit.length ? "pointer" : "default";
                },
                onClick: (evt, _els, chart) => {
                    const hit = chart.getElementsAtEventForMode(evt, "index", { axis: "y", intersect: false }, true);
                    if (hit.length && items[hit[0].index]) {
                        this.openBreakdownItem(items[hit[0].index]);
                    }
                },
                scales: {
                    x: {
                        min: 0,
                        suggestedMax: maxVal * 1.04,
                        grid: { display: false },
                        border: { display: false },
                        ticks: { display: false },
                        afterFit(scale) {
                            scale.height = 0;
                        },
                    },
                    y: {
                        grid: { display: false },
                        border: { display: false },
                        ticks: { display: false },
                        afterFit(scale) {
                            scale.width = 0;
                        },
                    },
                },
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        callbacks: {
                            title: (ctxItems) => {
                                const it = items[ctxItems?.[0]?.dataIndex];
                                return it ? it.label : "";
                            },
                            label: (ctx) => {
                                const it = items[ctx.dataIndex];
                                if (!it) return "";
                                return ` ${fmtNumber(it.count)} hồ sơ (${fmtPercent(it.percent)}) · Nhấn để mở danh sách`;
                            },
                        },
                    },
                },
            }),
        };
    }
}

registry.category("actions").add("tp_request.dashboard", TpRequestDashboard);
