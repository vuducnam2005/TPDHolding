/** @odoo-module */
import { Component, proxy, useProps } from "@odoo/owl";
import { num, ScheduleCount } from "./schedule_shared";

// Native SVG/CSS charts of the dashboard: no external library, one axis each, legend + tooltip,
// every value also reachable by keyboard and screen reader through the mark's label.

const SERIES = [
    { key: "internal", label: "Trong công ty" },
    { key: "external", label: "Ngoài công ty" },
];
const RADIUS = 48;
const LENGTH = 2 * Math.PI * RADIUS;
const ROOMS = 6;

/** Clean integer ticks: counts never show halves. */
function ticks(max) {
    const step = [1, 2, 5, 10, 20, 50, 100, 200, 500].find((s) => max / s <= 4) || 1000;
    const top = Math.max(step, Math.ceil(max / step) * step);
    return Array.from({ length: top / step + 1 }, (_, i) => i * step);
}

export class ScheduleColumns extends Component {
    static template = "tp_personal_tools.ScheduleColumns";
    props = useProps();

    setup() {
        this.SERIES = SERIES;
        this.state = proxy({ hover: "" });
    }

    series() {
        return SERIES.filter((s) => !this.props.scope || s.key === this.props.scope);
    }

    total(bucket) {
        return this.series().reduce((sum, s) => sum + bucket[s.key], 0);
    }

    ticks() {
        return ticks(Math.max(1, ...this.props.buckets.map((b) => this.total(b))));
    }

    pct(value) {
        const all = this.ticks();
        return (100 * value) / all[all.length - 1];
    }

    /** The plot stands on the label strip. */
    tickPos(value) {
        return `calc(var(--strip) + (100% - var(--strip)) * ${this.pct(value) / 100})`;
    }

    isEmpty() {
        return !this.props.buckets.some((b) => this.total(b));
    }

    /** Month view: a label every few days, so narrow screens never overlap. */
    showLabel(index) {
        return this.props.buckets.length <= 14 || index === 0 || (index + 1) % 5 === 0;
    }

    side(index) {
        const at = index / this.props.buckets.length;
        return at < 0.34 ? "is-left" : at > 0.66 ? "is-right" : "";
    }

    label(b) {
        return `${b.title}: ${this.series().map((s) => `${s.label} ${b[s.key]}`).join(", ")}`;
    }
}

/** One ring: `rows` = [{ key, label, count, fixed }]; an arc and its legend line are one filter. */
export class ScheduleDonut extends Component {
    static template = "tp_personal_tools.ScheduleDonut";
    static components = { ScheduleCount };
    props = useProps();

    setup() {
        this.RADIUS = RADIUS;
        this.state = proxy({ hover: "" });
    }

    total() {
        return this.props.rows.reduce((sum, r) => sum + r.count, 0);
    }

    rows() {
        const total = this.total();
        const gap = this.props.rows.filter((r) => r.count).length > 1 ? 3 : 0;
        const focus = this.state.hover || this.props.selected;
        let offset = 0;
        return this.props.rows.map((r) => {
            const size = total ? (LENGTH * r.count) / total : 0;
            const row = {
                ...r,
                pct: total ? Math.round((100 * r.count) / total) : 0,
                dash: `${Math.max(1, size - gap)} ${LENGTH}`,
                offset: -offset,
                on: this.props.selected === r.key,
                focus: focus === r.key,
                dim: Boolean(focus) && focus !== r.key,
            };
            offset += size;
            return row;
        });
    }

    center() {
        const row = this.rows().find((r) => r.focus);
        return row ? { value: row.count, label: `${row.pct}%` } : { value: this.total(), label: "lịch" };
    }

    pick(row) {
        if (row.count && !row.fixed) {
            this.props.onPick(row.key);
        }
    }
}

/** Every room as a gauge: hours booked in the period, and what the room does right now. */
export class ScheduleRooms extends Component {
    static template = "tp_personal_tools.ScheduleRooms";
    static components = { ScheduleCount };
    props = useProps();

    setup() {
        this.RADIUS = RADIUS;
        this.num = num;
        this.state = proxy({ all: false });
    }

    rows() {
        return this.state.all ? this.props.rooms : this.props.rooms.slice(0, ROOMS);
    }

    hidden() {
        return this.props.rooms.length - ROOMS;
    }

    dash(room) {
        return `${Math.max(2, (LENGTH * Math.min(100, room.usage)) / 100)} ${LENGTH}`;
    }

    now(room) {
        if (room.busy) {
            return `Đang họp đến ${room.until}`;
        }
        return room.next ? `Trống đến ${room.next}` : "Đang trống";
    }

    label(room) {
        return `${room.name}: ${this.now(room)}. ${room.count} cuộc họp, ${num(room.hours)} giờ, sử dụng ${num(room.usage)}%. ${room.busy ? "Xem cuộc họp" : "Đặt phòng này"}`;
    }
}

export class ScheduleBars extends Component {
    static template = "tp_personal_tools.ScheduleBars";
    props = useProps();

    setup() {
        this.state = proxy({ all: false });
    }

    departments() {
        const scope = this.props.scope;
        const rows = this.props.departments
            .map((d) => ({
                ...d,
                internal: scope === "external" ? 0 : d.internal,
                external: scope === "internal" ? 0 : d.external,
            }))
            .map((d) => ({ ...d, total: d.internal + d.external }))
            .filter((d) => d.total)
            .sort((a, b) => b.total - a.total);
        const max = Math.max(1, ...rows.map((d) => d.total));
        return rows.map((d) => ({ ...d, w1: (100 * d.internal) / max, w2: (100 * d.external) / max }));
    }

    rows() {
        const rows = this.departments();
        return this.state.all ? rows : rows.slice(0, 6);
    }

    hidden() {
        return this.departments().length - 6;
    }
}
