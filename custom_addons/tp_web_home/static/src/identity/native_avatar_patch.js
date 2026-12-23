import { useEffect } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { AvatarTag } from "@web/core/tags_list/avatar_tag";
import { ImageField } from "@web/views/fields/image/image_field";
import { Many2OneAvatarField } from "@web/views/fields/many2one_avatar/many2one_avatar_field";
import { toHighResAvatarUrl } from "../avatar_preview/avatar_preview_service";

const PLACEHOLDER = "/web/static/img/placeholder.png";
const AVATAR_MODELS = new Set(["res.partner", "res.users", "hr.employee", "hr.employee.public"]);
const AVATAR_FIELDS = new Set([
    "image_1920",
    "image_1024",
    "image_512",
    "image_256",
    "image_128",
    "avatar_1920",
    "avatar_1024",
    "avatar_512",
    "avatar_256",
    "avatar_128",
]);

function useOptionalIdentity(component) {
    return component?.env?.services?.tp_identity || null;
}

patch(ImageField.prototype, {
    setup() {
        super.setup();
        this.tpIdentity = useOptionalIdentity(this);
        this.tpAvatarCrop = this.env?.services?.tp_avatar_crop || null;
        this.tpAvatarPreview = this.env?.services?.tp_avatar_preview || null;
        this._tpPendingRemove = false;
        useEffect(
            (seq) => {
                void seq;
                const info = this._tpTargetEntity();
                if (info && this.tpIdentity) {
                    const ver = this.tpIdentity.getVersion(info.model, info.id);
                    if (ver && ver !== this._tpLastFailedVer) {
                        this.state.isValid = true;
                    }
                    this._tpPendingRemove = false;
                    this.lastURL = undefined;
                }
            },
            () => [this.tpIdentity?.state?.versionSeq]
        );
    },

    _tpShouldUseAvatarCropper() {
        const record = this.props.record;
        return Boolean(
            this.tpAvatarCrop &&
                record &&
                !this.props.readonly &&
                this.fieldType !== "many2one" &&
                AVATAR_MODELS.has(record.resModel) &&
                this.props.name === "image_1920"
        );
    },

    onFileRemove() {
        this._tpPendingRemove = true;
        this.lastURL = undefined;
        return super.onFileRemove();
    },

    async onFileUploaded(info) {
        if (!this._tpShouldUseAvatarCropper() || !info?.data) {
            this._tpPendingRemove = false;
            return await super.onFileUploaded(info);
        }
        const record = this.props.record;
        const fieldName = this.props.name;
        const fileNameField = this.props.fileNameField;
        const model = record.resModel;
        const resId = record.resId;
        this.tpAvatarCrop.open({
            source: info,
            onSave: async (croppedB64) => {
                this._tpPendingRemove = false;
                if (resId && this.orm) {
                    // Persist ONLY the cropped avatar without saving other dirty form fields.
                    const res = await this.orm.call(model, "tp_update_avatar", [[resId], croppedB64]);
                    this.state.isValid = true;
                    this.lastURL = undefined;
                    if (this.tpIdentity && res?.version) {
                        this.tpIdentity.notifyLocalAvatarUpdate(res);
                    }
                    // Keep form record in sync without marking unrelated fields dirty.
                    if (record.data && "tp_avatar_version" in record.fields && res?.version) {
                        record.data.tp_avatar_version = res.version;
                    }
                    if (!record.dirty && typeof record.load === "function") {
                        await record.load();
                    }
                    return;
                }
                // New unsaved record: stage cropped 512x512 JPEG into the form record.
                this.state.isValid = true;
                this.lastURL = undefined;
                const changes = {
                    [fieldName]: {
                        filename: "avatar.jpg",
                        content: croppedB64,
                    },
                };
                if (fileNameField && fileNameField in record.fields) {
                    changes[fileNameField] = "avatar.jpg";
                }
                await record.update(changes);
            },
        });
    },

    _tpTargetEntity() {
        const record = this.props.record;
        if (!record) {
            return null;
        }
        if (this.fieldType === "many2one") {
            const rel = record.fields?.[this.props.name]?.relation;
            const val = record.data?.[this.props.name];
            if (rel && val?.id && AVATAR_MODELS.has(rel)) {
                return { model: rel, id: val.id };
            }
            return null;
        }
        if (AVATAR_MODELS.has(record.resModel) && record.resId && AVATAR_FIELDS.has(this.props.name)) {
            return { model: record.resModel, id: record.resId };
        }
        return null;
    },

    get imgClass() {
        const base = super.imgClass;
        return this.tpCanPreviewAvatar ? `${base} tp-avatar-zoomable` : base;
    },

    get tpCanPreviewAvatar() {
        if (!this.tpAvatarPreview || !this.state.isValid || this._tpPendingRemove) {
            return false;
        }
        const info = this._tpTargetEntity();
        if (!info) {
            return false;
        }
        const data = this.props.record?.data;
        if (!data) {
            return false;
        }
        const fieldVal = data[this.props.name];
        if (fieldVal?.content) {
            return true;
        }
        const live = this.tpIdentity?.getEntityInfo?.(info.model, info.id);
        if (live?.hasImage === false) {
            return false;
        }
        if (live?.hasImage !== true && fieldVal === false) {
            return false;
        }
        return true;
    },

    get tpPreviewTooltip() {
        return this.tpCanPreviewAvatar ? "Bấm để xem ảnh lớn" : undefined;
    },

    _tpBuildPreviewMeta() {
        const data = this.props.record?.data || {};
        const title = String(data.name || data.display_name || "").trim();
        const code = String(data.tp_employee_code || "").trim();
        const dept = String(data.department_id?.display_name || "").trim();
        const job = String(data.job_id?.display_name || data.job_title || "").trim();
        const subtitle = [code, dept, job].filter(Boolean).join(" · ");
        return { title, subtitle };
    },

    onTpAvatarPreviewClick(ev) {
        if (!this.tpCanPreviewAvatar) {
            return;
        }
        const currentUrl = this.getUrl(this.props.previewImage || this.props.name);
        if (!currentUrl || currentUrl === PLACEHOLDER) {
            return;
        }
        ev?.preventDefault?.();
        const info = this._tpTargetEntity();
        let fullUrl = toHighResAvatarUrl(currentUrl);
        if (info && this.tpIdentity && !currentUrl.startsWith("data:")) {
            const serverVer = this.props.record?.data?.tp_avatar_version || "";
            const liveVer = this.tpIdentity.getVersion(info.model, info.id) || serverVer;
            fullUrl = this.tpIdentity.versionedUrl(info.model, info.id, "avatar_1920", liveVer);
        }
        const { title, subtitle } = this._tpBuildPreviewMeta();
        this.tpAvatarPreview.open({
            url: fullUrl,
            fallbackUrl: currentUrl,
            title,
            subtitle,
        });
    },

    onTpAvatarPreviewKeydown(ev) {
        if (this.tpCanPreviewAvatar && (ev.key === "Enter" || ev.key === " ")) {
            ev.preventDefault();
            ev.stopPropagation();
            this.onTpAvatarPreviewClick(ev);
        }
    },

    onImageError() {
        const info = this._tpTargetEntity();
        this._tpLastFailedVer = info && this.tpIdentity ? this.tpIdentity.getVersion(info.model, info.id) : "";
        super.onImageError?.();
    },

    getUrl(imageFieldName) {
        if (!this.props.reload && this.lastURL) {
            return this.lastURL;
        }
        const info = this._tpTargetEntity();
        const tpIdentity = this.tpIdentity;
        if (info && tpIdentity) {
            void tpIdentity.state.versionSeq;
            const data = this.props.record.data[imageFieldName];
            const content = data?.content || this.props.record.data[this.props.name]?.content;
            if (!content) {
                if (this._tpPendingRemove) {
                    return PLACEHOLDER;
                }
                const serverVer = this.props.record.data?.tp_avatar_version || "";
                const live = tpIdentity.getEntityInfo(info.model, info.id);
                const resolvedVer = live?.version || serverVer;
                if (live?.hasImage === false) {
                    return PLACEHOLDER;
                }
                if (live?.hasImage !== true && this.props.record.data[this.props.name] === false) {
                    return PLACEHOLDER;
                }
                if (!this.state.isValid) {
                    return PLACEHOLDER;
                }
                this.lastURL = tpIdentity.versionedUrl(
                    info.model,
                    info.id,
                    imageFieldName || this.props.name,
                    resolvedVer
                );
                return this.lastURL;
            }
        }
        return super.getUrl(imageFieldName);
    },
});

patch(Many2OneAvatarField.prototype, {
    setup() {
        super.setup();
        this.tpIdentity = useOptionalIdentity(this);
    },

    get uniqueId() {
        const relation = this.props.record?.fields?.[this.props.name]?.relation;
        if (relation && this.value?.id && this.tpIdentity) {
            const v = this.tpIdentity.getVersion(relation, this.value.id);
            if (v) {
                return v;
            }
        }
        return super.uniqueId;
    },

    getAvatarItemUrl(relation, id) {
        if (this.tpIdentity && relation && id) {
            return this.tpIdentity.versionedUrl(relation, id, "avatar_128");
        }
        return `/web/image/${relation}/${id}/avatar_128`;
    },
});

patch(AvatarTag.prototype, {
    setup() {
        super.setup?.();
        this.tpIdentity = useOptionalIdentity(this);
    },

    get resolvedImageUrl() {
        if (this.tpIdentity && this.props.imageUrl) {
            return this.tpIdentity.versionedUrl(this.props.imageUrl);
        }
        return this.props.imageUrl;
    },
});
