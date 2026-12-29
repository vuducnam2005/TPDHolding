import { Component, onMounted, onWillDestroy, onWillStart, proxy, useProps, useScope } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

const SUBSIDIARY_PALETTES = [
    { color: 4, label: "Xanh dương TPD", accent: "#1d4ed8", soft: "#eff6ff", border: "#bfdbfe" },
    { color: 2, label: "Xanh ngọc Công nghệ", accent: "#0f766e", soft: "#f0fdfa", border: "#99f6e4" },
    { color: 9, label: "Cam Hổ phách", accent: "#b45309", soft: "#fffbeb", border: "#fde68a" },
    { color: 5, label: "Tím Quản trị", accent: "#6d28d9", soft: "#f5f3ff", border: "#ddd6fe" },
    { color: 10, label: "Xanh lá Sản xuất", accent: "#15803d", soft: "#f0fdf4", border: "#bbf7d0" },
    { color: 1, label: "Đỏ Đô", accent: "#be123c", soft: "#fff1f2", border: "#fecdd3" },
];

export function subsidiaryPalette(colorIndex) {
    return SUBSIDIARY_PALETTES.find((p) => p.color === Number(colorIndex)) || SUBSIDIARY_PALETTES[0];
}

function suggestCodeFromName(name) {
    return String(name || "")
        .normalize("NFKD")
        .replace(/[\u0300-\u036f]/g, "")
        .replace(/đ/g, "d")
        .replace(/Đ/g, "D")
        .toUpperCase()
        .replace(/[^A-Z0-9._-]+/g, "_")
        .replace(/^_+|_+$/g, "");
}

export class SubsidiaryQuickCreateDialog extends Component {
    static template = "tp_hr_workspace.SubsidiaryQuickCreateDialog";
    static components = { Dialog, InlineErrors };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.palettes = SUBSIDIARY_PALETTES;
        this.state = proxy({
            name: "",
            code: "",
            codeTouched: false,
            legal_name: "",
            tax_code: "",
            address: "",
            phone: "",
            email: "",
            director_employee_id: "",
            color: 4,
            notes: "",
            directors: [],
            loadingDirectors: true,
            saving: false,
            errors: [],
            serverError: null,
            attempt: 0,
        });
        onWillStart(() => this.loadDirectors());
    }

    async loadDirectors() {
        try {
            const rows = await this.orm.call("tp.subsidiary", "tp_search_director_candidates", ["", 60]);
            if (!this.tpScope.isDestroyed()) {
                this.state.directors = rows || [];
            }
        } catch {
            // Non-blocking: director is optional at creation time.
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.loadingDirectors = false;
            }
        }
    }

    onNameInput(ev) {
        this.state.name = ev.target.value;
        if (!this.state.codeTouched) {
            this.state.code = suggestCodeFromName(this.state.name);
        }
        this._clearFieldError("sub_name");
    }

    onCodeInput(ev) {
        this.state.codeTouched = true;
        this.state.code = ev.target.value.toUpperCase();
        this._clearFieldError("sub_code");
    }

    _clearFieldError(id) {
        if (this.state.errors.length) {
            this.state.errors = this.state.errors.filter((e) => e.id !== id);
        }
    }

    validate() {
        const errors = [];
        if (!this.state.name.trim()) {
            errors.push({
                id: "sub_name",
                label: "Tên công ty thành viên",
                location: "Thông tin định danh",
                message: "Vui lòng nhập Tên công ty thành viên.",
            });
        }
        if (!this.state.code.trim()) {
            errors.push({
                id: "sub_code",
                label: "Mã đơn vị",
                location: "Thông tin định danh",
                message: "Vui lòng nhập Mã đơn vị (VD: XN22.12, TACICO).",
            });
        }
        return errors;
    }

    async save() {
        if (this.state.saving) {
            return;
        }
        const errors = this.validate();
        this.state.errors = errors;
        this.state.serverError = null;
        if (errors.length) {
            this.state.attempt++;
            return;
        }
        this.state.saving = true;
        try {
            const created = await this.orm.call("tp.subsidiary", "tp_quick_create_subsidiary", [
                {
                    name: this.state.name.trim(),
                    code: this.state.code.trim(),
                    legal_name: this.state.legal_name.trim(),
                    tax_code: this.state.tax_code.trim(),
                    address: this.state.address.trim(),
                    phone: this.state.phone.trim(),
                    email: this.state.email.trim(),
                    director_employee_id: Number(this.state.director_employee_id) || false,
                    color: Number(this.state.color) || 4,
                    notes: this.state.notes.trim(),
                },
            ]);
            if (this.tpScope.isDestroyed()) {
                return;
            }
            this.notification.add(`Đã thêm công ty thành viên "${created.name}".`, { type: "success" });
            await this.props.onCreated?.(created);
            this.props.close();
        } catch (err) {
            if (!this.tpScope.isDestroyed()) {
                this.state.serverError = saveError(err, { verb: "thêm công ty thành viên" });
                this.state.attempt++;
            }
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.saving = false;
            }
        }
    }
}

export class TpSubsidiariesHub extends Component {
    static template = "tp_hr_workspace.SubsidiariesHub";
    static components = { InlineErrors };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.tpIdentity = this.env.services?.tp_identity || null;

        this.state = proxy({
            loading: true,
            data: null,
            search: "",
            includeArchived: false,
            viewMode: "cards",
            serverError: null,
            attempt: 0,
            busySubId: 0,
        });

        this._requestSeq = 0;
        this._searchTimer = null;
        this._unsubBus = [];

        onWillStart(() => this.load());
        onMounted(() => {
            const busService = this.env.services?.bus_service;
            if (busService && typeof busService.subscribe === "function") {
                try {
                    const u1 = busService.subscribe("tp_organization/work_info_updated", () => this.load({ silent: true }));
                    this._unsubBus = [u1].filter((fn) => typeof fn === "function");
                    busService.start?.();
                } catch {
                    this._unsubBus = [];
                }
            }
        });
        onWillDestroy(() => {
            this._requestSeq++;
            if (this._searchTimer) {
                clearTimeout(this._searchTimer);
            }
            for (const fn of this._unsubBus) {
                fn();
            }
            this._unsubBus = [];
        });
    }

    paletteOf(sub) {
        return subsidiaryPalette(sub?.color);
    }

    directorAvatarUrl(director) {
        if (!director?.has_avatar) {
            return "";
        }
        const base = director.avatar_url || `/web/image/hr.employee.public/${director.id}/avatar_128`;
        return this.tpIdentity ? this.tpIdentity.versionedUrl(base) : base;
    }

    async load({ silent = false } = {}) {
        if (this.tpScope.isDestroyed()) {
            return;
        }
        const seq = ++this._requestSeq;
        if (!silent) {
            this.state.loading = true;
        }
        this.state.serverError = null;
        try {
            const data = await this.orm.call("tp.subsidiary", "tp_get_subsidiaries_hub_data", [
                Boolean(this.state.includeArchived),
                this.state.search || "",
            ]);
            if (this.tpScope.isDestroyed() || seq !== this._requestSeq) {
                return;
            }
            this.state.data = data;
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._requestSeq) {
                return;
            }
            this.state.serverError = saveError(err, {
                verb: "tải danh mục công ty thành viên",
                write: false,
                note: "Vui lòng kiểm tra kết nối rồi thử lại.",
            });
            this.state.attempt++;
        } finally {
            if (!this.tpScope.isDestroyed() && seq === this._requestSeq) {
                this.state.loading = false;
            }
        }
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
        if (this._searchTimer) {
            clearTimeout(this._searchTimer);
        }
        this._searchTimer = setTimeout(() => this.load({ silent: true }), 180);
    }

    clearSearch() {
        this.state.search = "";
        this.load({ silent: true });
    }

    toggleArchived() {
        this.state.includeArchived = !this.state.includeArchived;
        this.load();
    }

    setViewMode(mode) {
        this.state.viewMode = mode;
    }

    openCreateDialog() {
        if (!this.state.data?.permissions?.can_manage) {
            return;
        }
        this.dialog.add(SubsidiaryQuickCreateDialog, {
            onCreated: () => this.load(),
        });
    }

    async openUnitEmployees(unitScope) {
        this.state.serverError = null;
        try {
            const act = await this.orm.call("tp.subsidiary", "tp_action_open_unit_employees", [unitScope]);
            if (act && !this.tpScope.isDestroyed()) {
                await this.action.doAction(act);
            }
        } catch (err) {
            if (!this.tpScope.isDestroyed()) {
                this.state.serverError = saveError(err, { verb: "mở danh sách nhân sự", write: false });
                this.state.attempt++;
            }
        }
    }

    async openUnitDepartments(unitScope) {
        this.state.serverError = null;
        try {
            const act = await this.orm.call("tp.subsidiary", "tp_action_open_unit_departments", [unitScope]);
            if (act && !this.tpScope.isDestroyed()) {
                await this.action.doAction(act);
            }
        } catch (err) {
            if (!this.tpScope.isDestroyed()) {
                this.state.serverError = saveError(err, { verb: "mở danh sách phòng ban", write: false });
                this.state.attempt++;
            }
        }
    }

    async openUnitOrgChart(unitScope) {
        this.state.serverError = null;
        try {
            const act = await this.orm.call("tp.subsidiary", "tp_action_open_unit_org_chart", [unitScope]);
            if (act && !this.tpScope.isDestroyed()) {
                await this.action.doAction(act);
            }
        } catch (err) {
            if (!this.tpScope.isDestroyed()) {
                this.state.serverError = saveError(err, { verb: "mở sơ đồ tổ chức", write: false });
                this.state.attempt++;
            }
        }
    }

    async openSubsidiaryForm(subId) {
        this.state.serverError = null;
        try {
            const act = await this.orm.call("tp.subsidiary", "tp_action_open_subsidiary_form", [subId]);
            if (act && !this.tpScope.isDestroyed()) {
                await this.action.doAction(act);
            }
        } catch (err) {
            if (!this.tpScope.isDestroyed()) {
                this.state.serverError = saveError(err, { verb: "mở chi tiết công ty thành viên", write: false });
                this.state.attempt++;
            }
        }
    }

    async toggleSubsidiaryActive(sub) {
        if (!this.state.data?.permissions?.can_manage || this.state.busySubId) {
            return;
        }
        this.state.busySubId = sub.id;
        this.state.serverError = null;
        try {
            const nextActive = !sub.active;
            await this.orm.call("tp.subsidiary", "tp_toggle_subsidiary_active", [sub.id, nextActive]);
            if (!this.tpScope.isDestroyed()) {
                this.notification.add(
                    nextActive
                        ? `Đã khôi phục hoạt động cho "${sub.name}".`
                        : `Đã chuyển "${sub.name}" sang trạng thái Ngưng hoạt động.`,
                    { type: "success" }
                );
                await this.load({ silent: true });
            }
        } catch (err) {
            if (!this.tpScope.isDestroyed()) {
                this.state.serverError = saveError(err, { verb: "cập nhật trạng thái công ty thành viên" });
                this.state.attempt++;
            }
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.busySubId = 0;
            }
        }
    }
}

registry.category("actions").add("tp_hr_workspace.subsidiaries_hub", TpSubsidiariesHub);
