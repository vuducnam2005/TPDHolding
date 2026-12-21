/** @odoo-module **/
import { Component, onWillStart, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { View } from "@web/views/view";
import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { buildRelationSearchArch } from "@tp_web_home/search/relation_search_helper";

export const RELATION_PAGE_SIZE_OPTIONS = [10, 20, 50, 100];

export function relationTablePageKey(model, action, view) {
    return `tp_rel_page:v2:${session.db || ""}:${user.userId || 0}:${model}:${action || ""}:${view || ""}`;
}

export function readRelationPageSize(key) {
    try {
        const value = Number(browser.localStorage.getItem(key));
        return RELATION_PAGE_SIZE_OPTIONS.includes(value) ? value : 100;
    } catch {
        return 100;
    }
}

export function writeRelationPageSize(key, value) {
    if (!RELATION_PAGE_SIZE_OPTIONS.includes(value)) {
        return;
    }
    try {
        browser.localStorage.setItem(key, String(value));
    } catch {
        /* tab remains usable in private/restricted storage mode */
    }
}

class TpRelationDialog extends Component {
    static template = "tp_web_home.RelationDialog";
    static components = { Dialog, View };
    props = useProps();
}

export class TpRelationField extends X2ManyField {
    static template = "tp_web_home.RelationField";
    pageSizes = RELATION_PAGE_SIZE_OPTIONS;

    setup() {
        super.setup();
        this.dialog = useService("dialog");
        onWillStart(async () => {
            if (this.enabled && !this.blocked) {
                await this.list.load({ limit: readRelationPageSize(this.pageKey), offset: 0 });
            }
        });
    }

    get isHrContext() {
        const appXmlid = this.env.services.menu?.getCurrentApp()?.xmlid;
        return (
            appXmlid === "tp_hr_workspace.menu_hr" ||
            Boolean(this.props.context?.tp_hr_relation) ||
            Boolean(this.props.record?.resModel?.startsWith("hr.")) ||
            Boolean(this.props.record?.resModel?.startsWith("tp.hr."))
        );
    }

    get enabled() {
        return this.props.viewMode === "list";
    }

    get pageKey() {
        return relationTablePageKey(
            this.props.record.resModel,
            this.env.config.actionId,
            `${this.env.config.viewId || ""}:${this.props.name}`
        );
    }

    get blocked() {
        return (
            !this.props.record.resId ||
            this.props.record.dirty ||
            Boolean(this.list.editedRecord)
        );
    }

    async changeSize(ev) {
        const limit = Number(ev.target.value);
        if (
            this.blocked ||
            !RELATION_PAGE_SIZE_OPTIONS.includes(limit) ||
            (await this.props.record.isDirty())
        ) {
            return;
        }
        await this.pagerProps.onUpdate({ limit, offset: 0 });
        writeRelationPageSize(this.pageKey, limit);
    }

    async filterAll() {
        if (this.blocked || (await this.props.record.isDirty())) {
            return;
        }
        const useHrTable =
            this.isHrContext && registry.category("views").contains("tp_hr_table");
        const jsClass = useHrTable ? "tp_hr_table" : undefined;
        const arch = this.archInfo.xmlDoc.cloneNode(true);
        if (jsClass) {
            arch.setAttribute("js_class", jsClass);
        } else {
            arch.removeAttribute("js_class");
        }
        arch.setAttribute("create", "false");
        arch.setAttribute("edit", "false");
        arch.setAttribute("delete", "false");
        arch.removeAttribute("editable");
        arch.querySelectorAll("button,control").forEach((el) => el.remove());
        const searchArch = buildRelationSearchArch(arch, this.props.relatedFields);
        const context = Object.fromEntries(
            Object.entries(this.props.context).filter(
                ([key]) =>
                    !key.endsWith("_view_ref") &&
                    !key.startsWith("default_") &&
                    !key.startsWith("search_default_") &&
                    !["active_id", "active_ids", "active_model"].includes(key)
            )
        );
        const viewProps = {
            resModel: this.list.resModel,
            type: "list",
            arch: new XMLSerializer().serializeToString(arch),
            fields: this.props.relatedFields,
            relatedModels: { [this.list.resModel]: { fields: this.props.relatedFields } },
            domain: [["id", "in", this.list.currentIds.filter((id) => typeof id === "number")]],
            context: {
                ...context,
                ...(this.isHrContext
                    ? { tp_hr_relation: `${this.props.record.resModel}:${this.props.name}` }
                    : { tp_kd_relation: `${this.props.record.resModel}:${this.props.name}` }),
            },
            searchViewArch: searchArch,
            searchViewFields: this.props.relatedFields,
            searchMenuTypes: ["filter", "groupBy"],
            display: { controlPanel: {} },
            readonly: true,
            allowOpenAction: false,
        };
        if (jsClass) {
            viewProps.jsClass = jsClass;
        }
        this.dialog.add(TpRelationDialog, {
            title: this.props.string || this.field.string,
            viewProps,
        });
    }
}

const tpRelationFieldDef = { ...x2ManyField, component: TpRelationField };
registry.category("fields").add("tp_hr_relation", tpRelationFieldDef);
registry.category("fields").add("tp_kd_relation", tpRelationFieldDef);
