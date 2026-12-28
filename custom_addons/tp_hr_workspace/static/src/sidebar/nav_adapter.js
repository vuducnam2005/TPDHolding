import { registry } from "@web/core/registry";
import { HR_APP_XMLID } from "../prefs";
import { HR_MODEL_TO_LEAF_XMLIDS } from "./sidebar";

/**
 * NAV-GROUPS-001 — teaches the grouped sidebar which "Nhân sự" leaf an inner HR screen belongs
 * to (record forms, catalogs, imports), with the same model map the HR sidebar always used.
 */
registry.category("tp_nav_adapters").add("tp_hr_workspace", {
    appXmlid: HR_APP_XMLID,
    leafXmlids(action, controllerModel) {
        if (
            action?.xml_id === "tp_hr_workspace.action_org_chart" ||
            action?.tag === "tp_hr_workspace.org_chart" ||
            action?.xml_id === "tp_hr_workspace.action_hierarchy"
        ) {
            return ["tp_hr_workspace.menu_hierarchy"];
        }
        if (
            action?.xml_id === "tp_hr_workspace.action_subsidiaries_hub" ||
            action?.tag === "tp_hr_workspace.subsidiaries_hub" ||
            action?.xml_id === "tp_hr_workspace.action_subsidiary_records"
        ) {
            return ["tp_hr_workspace.menu_subsidiaries"];
        }
        const model = controllerModel || action?.res_model || "";
        return HR_MODEL_TO_LEAF_XMLIDS[model] || [];
    },
});
