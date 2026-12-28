/** @odoo-module **/
import { Component, useProps } from "@odoo/owl";

export class TpHrUnitScopeBar extends Component {
    static template = "tp_hr_workspace.UnitScopeBar";
    props = useProps();

    get tabs() {
        return Array.isArray(this.props.tabs) ? this.props.tabs : [];
    }

    get activeKey() {
        const raw = this.props.activeScope;
        if (raw === "all") {
            return "all";
        }
        if (raw === "mother" || raw === false) {
            return "mother";
        }
        if (raw === null || raw === undefined || raw === "") {
            return this.tabs[0]?.key ? String(this.tabs[0].key) : "mother";
        }
        return String(raw);
    }

    isTabActive(tab) {
        return String(tab.key) === this.activeKey;
    }

    tabClass(tab) {
        const parts = ["o_tp_unit_scope_tab", `is-${tab.kind || "subsidiary"}`];
        if (this.isTabActive(tab)) {
            parts.push("is-active");
        }
        return parts.join(" ");
    }

    onClickTab(tab) {
        if (this.props.loading || this.isTabActive(tab)) {
            return;
        }
        this.props.onSelect?.(tab.key, tab);
    }
}
