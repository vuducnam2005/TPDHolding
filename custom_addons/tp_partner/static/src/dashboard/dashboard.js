import { Component, onWillDestroy, onWillStart, proxy } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { ptPrefs } from "../prefs";
import { TpPartnerPrefs } from "../sidebar/sidebar";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

/** Display order and look of the eight CRM KPI cards (numbers and rights come from the server). */
export const CARD_META = {
    total: { label: "Tổng hồ sơ", icon: "groups", tone: "blue" },
    customer: { label: "Khách hàng", icon: "business", tone: "teal" },
    partner: { label: "Đối tác", icon: "handshake", tone: "purple" },
    subcontractor: { label: "Nhà thầu phụ", icon: "factory", tone: "amber" },
    investor: { label: "Chủ đầu tư", icon: "account_balance", tone: "indigo" },
    attention: { label: "Cần bổ sung", icon: "fact_check", tone: "slate" },
    documents: { label: "Hồ sơ năng lực sắp hết hạn", icon: "description", tone: "orange" },
    activities: { label: "Việc đến hạn / quá hạn", icon: "event_busy", tone: "red" },
};
const PERIOD_LABELS = { month: "tháng này", quarter: "quý này", year: "năm nay", custom: "kỳ đã chọn" };
export const PERIOD_OPTIONS = [
    { key: "month", label: "Tháng này" },
    { key: "quarter", label: "Quý này" },
    { key: "year", label: "Năm nay" },
    { key: "custom", label: "Tùy chọn" },
];
/** Odoo tag colour indexes (same colours as the role / specialty chips in lists and forms). */
const TAG_COLORS = [
    "#8a9bb0", "#f06050", "#f4a460", "#f7cd1f", "#6cc1ed", "#814968",
    "#eb7e7f", "#2c8397", "#475577", "#d6145f", "#30c381", "#9365b8",
];
export function tagColor(index) {
    return TAG_COLORS[(Number(index) || 0) % TAG_COLORS.length];
}
const FEED_ICONS = { create: "person_add", state: "swap_horiz", evaluation: "star", document: "description" };
const NUMBER = new Intl.NumberFormat("vi-VN");
const SCORE = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 1, maximumFractionDigits: 2 });

function filterKey() {
    return `tp_partner_dash:v1:${session.db || ""}:${user.userId || 0}`;
}
/** Saved filters (per database and user): only option values, never record data. */
export function loadFilters() {
    try {
        const raw = JSON.parse(browser.localStorage.getItem(filterKey()) || "null") || {};
        return {
            period: ["month", "quarter", "year", "custom"].includes(raw.period) ? raw.period : "month",
            date_from: typeof raw.date_from === "string" ? raw.date_from : "",
            date_to: typeof raw.date_to === "string" ? raw.date_to : "",
            role_id: Number.isInteger(raw.role_id) ? raw.role_id : false,
            specialty_id: Number.isInteger(raw.specialty_id) ? raw.specialty_id : false,
            state_id: Number.isInteger(raw.state_id) ? raw.state_id : false,
            owner: raw.owner === "me" ? "me" : "all",
        };
    } catch {
        return { period: "month", date_from: "", date_to: "", role_id: false, specialty_id: false, state_id: false, owner: "all" };
    }
}
function saveFilters(filters) {
    try {
        browser.localStorage.setItem(filterKey(), JSON.stringify(filters));
    } catch {
        // Private mode: filters stay for this screen only.
    }
}

/** orm.call returns the raw action; derive `views` from `view_mode` as /web/action/load would. */
function withViews(action) {
    if (action?.type !== "ir.actions.act_window" || action.views) {
        return action;
    }
    const modes = (action.view_mode || "list,form").split(",").map((m) => m.trim());
    return { ...action, views: modes.map((m) => [false, m === "tree" ? "list" : m]) };
}

/**
 * CRM-002 "Tổng quan Khách hàng & Đối tác" (/app/doi-tac). Every number comes from
 * res.partner.get_tp_partner_dashboard (read with the user's rights); every click calls the
 * whitelisted res.partner.action_tp_partner_open_kpi, so a card opens exactly what it counts.
 * A response is applied only if it answers the latest request (`seq`), and never after teardown.
 */
export class TpPartnerDashboard extends Component {
    static template = "tp_partner.Dashboard";
    static components = { TpPartnerPrefs, MobileFilterToggle };

    cardMeta = CARD_META;
    prefs = ptPrefs;
    periodOptions = PERIOD_OPTIONS;
    tagColor = tagColor;

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.seq = 0;
        this.alive = true;
        this.state = proxy({ loading: true, error: "", data: null, filters: loadFilters(), opening: "" });
        onWillStart(() => this.reload());
        onWillDestroy(() => {
            this.alive = false;
        });
    }

    get skeleton() {
        return Object.keys(CARD_META);
    }
    get periodLabel() {
        return PERIOD_LABELS[this.state.data?.period?.key] || PERIOD_LABELS.month;
    }

    async reload() {
        const seq = ++this.seq;
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.orm.call("res.partner", "get_tp_partner_dashboard", [this.serverFilters()]);
            if (!this.alive || seq !== this.seq) {
                return;
            }
            this.state.data = data;
        } catch (error) {
            if (!this.alive || seq !== this.seq) {
                return;
            }
            this.state.error = error?.data?.message || "Không tải được, thử làm mới.";
        } finally {
            if (this.alive && seq === this.seq) {
                this.state.loading = false;
            }
        }
    }

    serverFilters() {
        const f = this.state.filters;
        return {
            period: f.period,
            date_from: f.period === "custom" ? f.date_from || false : false,
            date_to: f.period === "custom" ? f.date_to || false : false,
            role_id: f.role_id || false,
            specialty_id: f.specialty_id || false,
            state_id: f.state_id || false,
            owner: f.owner,
        };
    }

    setFilter(name, value) {
        this.state.filters[name] = value;
        saveFilters({ ...this.state.filters });
        if (name === "period" && value === "custom" && !(this.state.filters.date_from && this.state.filters.date_to)) {
            return; // wait for both dates
        }
        this.reload();
    }

    onSelect(name, ev) {
        const raw = ev.target.value;
        this.setFilter(name, raw ? Number(raw) : false);
    }

    onDate(name, ev) {
        this.state.filters[name] = ev.target.value || "";
        saveFilters({ ...this.state.filters });
        if (this.state.filters.date_from && this.state.filters.date_to) {
            this.reload();
        }
    }

    get activeFilterCount() {
        const f = this.state.filters;
        return [f.role_id, f.specialty_id, f.state_id, f.period !== "month"].filter(Boolean).length;
    }

    clearFilters() {
        Object.assign(this.state.filters, { period: "month", date_from: "", date_to: "", role_id: false, specialty_id: false, state_id: false });
        saveFilters({ ...this.state.filters });
        this.reload();
    }

    // ------------------------------------------------------------------ charts
    fmt(value) {
        return NUMBER.format(value || 0);
    }
    score(value) {
        return value === null || value === undefined ? "—" : SCORE.format(value);
    }
    percent(value, total) {
        if (!total || !value) {
            return "0%";
        }
        const pct = Math.round((value * 100) / total);
        return pct === 0 ? "<1%" : `${pct}%`;
    }

    /** Horizontal role bars: percentages are relative to unique directory total (roles can overlap). */
    roleBarWidth(value, total) {
        if (!total || !value) {
            return "0%";
        }
        return `${Math.min(100, Math.max((value * 100) / total, 2))}%`;
    }

    /** Stacked monthly columns: one segment per role, heights on a shared scale. */
    monthlyColumns() {
        const m = this.state.data?.charts?.monthly;
        if (!m) {
            return { columns: [], max: 0, empty: true };
        }
        const stackTotals = m.months.map((_, i) => m.series.reduce((sum, s) => sum + s.values[i], 0));
        const max = Math.max(0, ...stackTotals);
        const columns = m.months.map((month, i) => ({
            key: month.key,
            label: month.label,
            total: m.totals[i],
            segments: m.series
                .filter((s) => s.values[i])
                .map((s) => ({ id: s.id, label: s.label, color: tagColor(s.color), value: s.values[i],
                               height: max ? (s.values[i] * 100) / max : 0 })),
        }));
        return { columns, max, empty: !m.totals.some(Boolean) };
    }

    barWidth(value, rows) {
        const max = Math.max(0, ...rows.map((r) => r.value));
        return max ? `${Math.max((value * 100) / max, 2)}%` : "0%";
    }

    async openSegment(kind, value) {
        await this.runAction(() => this.orm.call("res.partner", "action_tp_partner_open_segment", [kind, value || false, this.serverFilters()]));
    }

    async openRecord(partnerId) {
        await this.runAction(() => this.orm.call("res.partner", "action_tp_partner_open_record", [partnerId]));
    }

    async openUnresolved(lineId = false) {
        await this.runAction(() => this.orm.call("res.partner", "action_tp_partner_open_unresolved", [lineId || false]));
    }

    async openKpiKey(key) {
        const card = this.cards().find((c) => c.key === key);
        if (card) {
            await this.openCard(card);
        }
    }

    feedIcon(kind) {
        return FEED_ICONS[kind] || "history";
    }

    openDirectory() {
        return this.action.doAction("tp_partner.action_partners");
    }

    async runAction(fetch) {
        if (this.state.opening) {
            return;
        }
        this.state.opening = "segment";
        try {
            const action = await fetch();
            if (this.alive) {
                await this.action.doAction(withViews(action));
            }
        } catch (error) {
            if (this.alive) {
                this.state.error = error?.data?.message || "Không mở được danh sách, thử làm mới.";
            }
        } finally {
            if (this.alive) {
                this.state.opening = "";
            }
        }
    }

    cards() {
        return (this.state.data?.cards || []).map((card) => ({ ...card, meta: CARD_META[card.key] }));
    }

    cardTone(card) {
        if (card.key === "documents" && card.access) {
            return card.expired ? "red" : card.value ? "orange" : "muted";
        }
        if (card.key === "activities" && card.access) {
            return card.value ? "red" : "muted";
        }
        if (card.key === "attention" && card.access) {
            return card.value || card.unresolved_pending ? "orange" : "muted";
        }
        return card.meta.tone;
    }

    cardNote(card) {
        if (!card.access) {
            return "Không có quyền";
        }
        switch (card.key) {
            case "total":
                return `${this.fmt(card.active_count)} đang hợp tác · +${this.fmt(card.new_in_period)} mới (${this.periodLabel})`;
            case "customer":
                return "Bên đặt dịch vụ của TPD";
            case "partner":
                return "Tổng thầu, liên danh, NCC, tư vấn";
            case "subcontractor":
                if (this.state.data?.rights?.editor) {
                    return card.avg_score ? `Điểm đánh giá TB ${this.score(card.avg_score)}/5` : "Chưa đánh giá";
                }
                return "Tổ chức & cá nhân thầu phụ";
            case "investor":
                return "Có thể đồng thời là Khách hàng";
            case "attention":
                if (card.unresolved_pending) {
                    return `Thiếu thông tin · ${card.unresolved_pending} dòng chờ đối chiếu`;
                }
                return "Thiếu liên hệ hoặc lĩnh vực";
            case "documents":
                return card.expired ? `${card.expired} hồ sơ đã quá hạn` : "Trong 30 ngày tới";
            case "activities":
                return card.overdue ? `${card.overdue} việc đã quá hạn` : "Đến hạn hôm nay / quá hạn";
            default:
                return "";
        }
    }

    async openCard(card) {
        if (!card.access || this.state.opening) {
            return;
        }
        this.state.opening = card.key;
        try {
            const action = await this.orm.call("res.partner", "action_tp_partner_open_kpi", [card.key, this.serverFilters()]);
            if (this.alive) {
                await this.action.doAction(withViews(action));
            }
        } catch (error) {
            if (this.alive) {
                this.state.error = error?.data?.message || "Không mở được danh sách, thử làm mới.";
            }
        } finally {
            if (this.alive) {
                this.state.opening = "";
            }
        }
    }

    createPartner() {
        return this.action.doAction("tp_partner.action_partners", { viewType: "form" });
    }
}

registry.category("actions").add("tp_partner.dashboard", TpPartnerDashboard);
