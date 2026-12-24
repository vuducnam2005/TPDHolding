/** @odoo-module **/
import { Component, onMounted, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { extractErrorMessage, openRequestDetail } from "../prefs";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

export class TpRequestActivityHistory extends Component {
    static template = "tp_request.ActivityHistory";
    static components = { MobileFilterToggle };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this._searchTimer = null;

        this.state = proxy({
            loading: true,
            error: "",
            total: 0,
            page: 1,
            pageSize: 30,
            rows: [],
            filterOptions: { categories: [], types: [], actions: [], sources: [], actors: [] },
            viewMode: "table", // 'table' | 'timeline'
            search: "",
            category: "",
            typeId: "",
            actionFilter: "",
            sourceFilter: "",
            actorId: "",
            dateFrom: "",
            dateTo: "",
            hasFieldChanges: false,
            includeArchived: false,
            inspectRow: null,
        });

        this._onKeyDown = (ev) => {
            if (ev.key === "Escape" && this.state.inspectRow) {
                ev.preventDefault();
                this.state.inspectRow = null;
            }
        };
        onMounted(() => window.addEventListener("keydown", this._onKeyDown));
        onWillUnmount(() => {
            window.removeEventListener("keydown", this._onKeyDown);
            if (this._searchTimer) clearTimeout(this._searchTimer);
        });
        onWillStart(() => this.load());
    }

    _buildParams() {
        return {
            search: this.state.search,
            category: this.state.category,
            type_id: this.state.typeId ? Number(this.state.typeId) : 0,
            action: this.state.actionFilter,
            source: this.state.sourceFilter,
            actor_id: this.state.actorId ? Number(this.state.actorId) : 0,
            date_from: this.state.dateFrom,
            date_to: this.state.dateTo,
            has_field_changes: Boolean(this.state.hasFieldChanges),
            include_archived: Boolean(this.state.includeArchived),
            page: this.state.page,
            page_size: this.state.pageSize,
        };
    }

    async load() {
        this.state.loading = true;
        this.state.error = "";
        try {
            const res = await this.orm.call("tp.request", "tp_global_history_data", [this._buildParams()]);
            this.state.rows = res?.rows || [];
            this.state.total = res?.total || 0;
            this.state.page = res?.page || 1;
            if (res?.filter_options) {
                this.state.filterOptions = res.filter_options;
            }
        } catch (err) {
            this.state.error = extractErrorMessage(err, "Không thể tải nhật ký hoạt động.");
        } finally {
            this.state.loading = false;
        }
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
        this.state.page = 1;
        if (this._searchTimer) clearTimeout(this._searchTimer);
        this._searchTimer = setTimeout(() => this.load(), 260);
    }

    onFilterChange(key, ev) {
        this.state[key] = ev.target.type === "checkbox" ? Boolean(ev.target.checked) : ev.target.value;
        this.state.page = 1;
        this.load();
    }

    resetFilters() {
        this.state.search = "";
        this.state.category = "";
        this.state.typeId = "";
        this.state.actionFilter = "";
        this.state.sourceFilter = "";
        this.state.actorId = "";
        this.state.dateFrom = "";
        this.state.dateTo = "";
        this.state.hasFieldChanges = false;
        this.state.includeArchived = false;
        this.state.page = 1;
        this.load();
    }

    get totalPages() {
        return Math.max(1, Math.ceil((this.state.total || 0) / (this.state.pageSize || 30)));
    }

    goPage(nextPage) {
        if (nextPage < 1 || nextPage > this.totalPages || nextPage === this.state.page) return;
        this.state.page = nextPage;
        this.load();
    }

    get exportUrl() {
        const q = encodeURIComponent(JSON.stringify(this._buildParams()));
        return `/tp_request/history/export_xlsx?params=${q}`;
    }

    openRequest(requestId) {
        if (!requestId) return;
        openRequestDetail(this.action, requestId, "history");
    }

    openInspect(row) {
        this.state.inspectRow = row;
    }

    closeInspect() {
        this.state.inspectRow = null;
    }
}

registry.category("actions").add("tp_request.history", TpRequestActivityHistory);
