/** @odoo-module */
import { Component, proxy, signal, useProps, useScope } from "@odoo/owl";

// UI-TABLES-AUTO-FIT-AND-MEETING-DOCS-001 — Shared meeting document cards, upload dropzone,
// document count chips and smart collapsible attendee chips.

export const MAX_MEETING_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_MEETING_BATCH_FILES = 20;

export const BLOCKED_FILE_EXTS = new Set([
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".vbs", ".vbe",
    ".js", ".jse", ".mjs", ".cjs", ".msi", ".msp", ".scr",
    ".hta", ".com", ".pif", ".jar", ".sh", ".bash",
    ".svg", ".svgz", ".html", ".htm", ".xhtml",
]);

export function fileExtension(filename) {
    const name = String(filename || "").trim();
    const idx = name.lastIndexOf(".");
    return idx > 0 ? name.slice(idx).toLowerCase() : "";
}

export function classifyFile(filename, mimetype = "") {
    const ext = fileExtension(filename);
    const mime = String(mimetype || "").toLowerCase().split(";")[0].trim();
    if (ext === ".pdf" || mime === "application/pdf") {
        return { kind: "pdf", badge: "PDF" };
    }
    if ([".doc", ".docx", ".odt", ".rtf"].includes(ext) || mime.includes("wordprocessingml") || mime === "application/msword") {
        return { kind: "doc", badge: ext.slice(1).toUpperCase() || "DOC" };
    }
    if ([".xls", ".xlsx", ".ods", ".csv"].includes(ext) || mime.includes("spreadsheetml") || mime === "application/vnd.ms-excel") {
        return { kind: "xls", badge: ext.slice(1).toUpperCase() || "XLS" };
    }
    if ([".ppt", ".pptx", ".odp"].includes(ext) || mime.includes("presentationml") || mime === "application/vnd.ms-powerpoint") {
        return { kind: "ppt", badge: ext.slice(1).toUpperCase() || "PPT" };
    }
    if ([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"].includes(ext) || mime.startsWith("image/")) {
        return { kind: "img", badge: "IMG" };
    }
    if ([".zip", ".rar", ".7z", ".tar", ".gz"].includes(ext)) {
        return { kind: "zip", badge: ext.slice(1).toUpperCase() || "ZIP" };
    }
    if ([".dwg", ".dxf", ".rvt", ".ifc"].includes(ext)) {
        return { kind: "cad", badge: ext.slice(1).toUpperCase() || "CAD" };
    }
    return { kind: "file", badge: ext ? ext.slice(1, 6).toUpperCase() : "FILE" };
}

export function formatFileSize(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) {
        return `${n} B`;
    }
    if (n < 1024 * 1024) {
        return `${(n / 1024).toFixed(1)} KB`;
    }
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export function readFileBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
            const raw = String(reader.result || "");
            const comma = raw.indexOf(",");
            resolve(comma >= 0 ? raw.slice(comma + 1) : raw);
        };
        reader.onerror = () => reject(new Error(`Không đọc được tệp “${file.name}”.`));
        reader.readAsDataURL(file);
    });
}

/** Validate client files before reading/uploading; returns { files, errors }. */
export function validateClientFiles(fileList) {
    const raw = Array.from(fileList || []);
    const files = [];
    const errors = [];
    if (raw.length > MAX_MEETING_BATCH_FILES) {
        errors.push(`Mỗi lần chỉ chọn tối đa ${MAX_MEETING_BATCH_FILES} tệp.`);
        raw.length = MAX_MEETING_BATCH_FILES;
    }
    for (const file of raw) {
        const ext = fileExtension(file.name);
        if (BLOCKED_FILE_EXTS.has(ext)) {
            errors.push(`Tệp “${file.name}” có định dạng ${ext} không được phép tải lên vì lý do bảo mật.`);
            continue;
        }
        if (!file.size) {
            errors.push(`Tệp “${file.name}” đang rỗng (0 B).`);
            continue;
        }
        if (file.size > MAX_MEETING_FILE_BYTES) {
            errors.push(`Tệp “${file.name}” (${formatFileSize(file.size)}) vượt quá giới hạn 25 MB.`);
            continue;
        }
        files.push(file);
    }
    return { files, errors };
}

/** Sleek horizontal File Card list shared by Form, Detail, and Todo Drawer. */
export class ScheduleAttachmentList extends Component {
    static template = "tp_personal_tools.ScheduleAttachmentList";
    props = useProps();

    fmtSize(size) {
        return formatFileSize(size);
    }

    metaLine(item) {
        if (item.queued) {
            return `${this.fmtSize(item.file_size)} · Chờ tải lên khi lưu`;
        }
        return [this.fmtSize(item.file_size), item.uploaded_by, item.uploaded_at].filter(Boolean).join(" · ");
    }

    canDeleteItem(item) {
        if (item.queued) {
            return Boolean(this.props.onDelete);
        }
        return Boolean(this.props.canDelete && item.can_delete && this.props.onDelete);
    }
}

/** Modern drag-and-drop / click file upload dropzone with scope-safe async reading. */
export class ScheduleAttachmentDropzone extends Component {
    static template = "tp_personal_tools.ScheduleAttachmentDropzone";
    props = useProps();

    inputRef = signal.ref();

    setup() {
        this.tpScope = useScope();
        this.state = proxy({ dragOver: false, reading: false });
        this._dragDepth = 0;
    }

    openPicker() {
        if (this.props.disabled || this.props.uploading || this.state.reading) {
            return;
        }
        this.inputRef()?.click();
    }

    onDragEnter(ev) {
        ev.preventDefault();
        if (this.props.disabled || this.props.uploading) {
            return;
        }
        this._dragDepth++;
        this.state.dragOver = true;
    }

    onDragOver(ev) {
        ev.preventDefault();
        if (ev.dataTransfer) {
            ev.dataTransfer.dropEffect = this.props.disabled ? "none" : "copy";
        }
    }

    onDragLeave(ev) {
        ev.preventDefault();
        this._dragDepth = Math.max(0, this._dragDepth - 1);
        if (!this._dragDepth) {
            this.state.dragOver = false;
        }
    }

    onDrop(ev) {
        ev.preventDefault();
        this._dragDepth = 0;
        this.state.dragOver = false;
        if (this.props.disabled || this.props.uploading || this.state.reading) {
            return;
        }
        const files = ev.dataTransfer?.files;
        if (files?.length) {
            this._consume(files);
        }
    }

    onInputChange(ev) {
        const files = ev.target?.files;
        if (files?.length) {
            this._consume(files);
        }
        if (ev.target) {
            ev.target.value = "";
        }
    }

    async _consume(fileList) {
        const { files, errors } = validateClientFiles(fileList);
        if (errors.length && this.props.onError) {
            this.props.onError(errors);
        }
        if (!files.length) {
            return;
        }
        this.state.reading = true;
        try {
            const encoded = [];
            const readErrors = [];
            for (const file of files) {
                try {
                    const base64 = await readFileBase64(file);
                    if (this.tpScope.isDestroyed()) {
                        return;
                    }
                    const cls = classifyFile(file.name, file.type);
                    encoded.push({
                        key: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
                        stage: this.props.stage || "pre_meeting",
                        name: file.name,
                        mimetype: file.type || "application/octet-stream",
                        file_size: file.size,
                        file_kind: cls.kind,
                        file_badge: cls.badge,
                        base64,
                        queued: true,
                    });
                } catch (err) {
                    readErrors.push(err?.message || `Không đọc được tệp “${file.name}”.`);
                }
            }
            if (this.tpScope.isDestroyed()) {
                return;
            }
            if (readErrors.length && this.props.onError) {
                this.props.onError(readErrors);
            }
            if (encoded.length && this.props.onFiles) {
                await this.props.onFiles(encoded);
            }
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.reading = false;
            }
        }
    }
}

/** Compact single-line attachment indicator chips for tables, cards and timeline rows. */
export class ScheduleDocBadges extends Component {
    static template = "tp_personal_tools.ScheduleDocBadges";
    props = useProps();

    total() {
        return Number(this.props.item?.attachment_count || 0);
    }

    preCount() {
        return Number(this.props.item?.pre_attachment_count || 0);
    }

    postCount() {
        return Number(this.props.item?.post_attachment_count || 0);
    }

    tooltip() {
        const pre = this.preCount();
        const post = this.postCount();
        const parts = [];
        if (pre) {
            parts.push(`${pre} tài liệu chuẩn bị`);
        }
        if (post) {
            parts.push(`${post} tài liệu sau cuộc họp`);
        }
        return parts.join(" · ");
    }
}

/** Smart attendee chip list for wide tables: max 3 crisp pills + interactive `+N đơn vị` toggle. */
export class ScheduleAttendanceCell extends Component {
    static template = "tp_personal_tools.ScheduleAttendanceCell";
    props = useProps();

    setup() {
        this.state = proxy({ expanded: false });
    }

    limit() {
        return Number(this.props.limit || 3);
    }

    items() {
        return Array.isArray(this.props.items) ? this.props.items.filter(Boolean) : [];
    }

    visible() {
        const list = this.items();
        return this.state.expanded ? list : list.slice(0, this.limit());
    }

    hiddenCount() {
        return Math.max(0, this.items().length - this.limit());
    }

    fullTitle() {
        return this.items().join(", ");
    }

    toggle(ev) {
        ev.stopPropagation();
        this.state.expanded = !this.state.expanded;
    }
}
