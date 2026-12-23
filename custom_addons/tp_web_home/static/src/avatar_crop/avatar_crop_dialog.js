import { Component, onMounted, onWillUnmount, proxy, signal, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

export const MAX_AVATAR_BYTES = 5 * 1024 * 1024;
export const ALLOWED_AVATAR_MIMES = new Set([
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
]);
export const AVATAR_ACCEPT = "image/png,image/jpeg,image/gif,image/webp";
export const OUTPUT_SIZE = 512;
const MAX_SOURCE_EDGE = 2048;
const STAGE_LOGICAL_SIZE = 280;
const MIN_ZOOM = 1;
const MAX_ZOOM = 3;

function clamp(val, min, max) {
    return Math.min(max, Math.max(min, val));
}

function base64ToBlob(b64, mimeType) {
    const clean = String(b64 || "").replace(/\s+/g, "");
    const bin = atob(clean);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) {
        bytes[i] = bin.charCodeAt(i);
    }
    return new Blob([bytes], { type: mimeType || "application/octet-stream" });
}

function looksLikeForbiddenHeader(bytes) {
    if (!bytes || !bytes.length) {
        return true;
    }
    let start = 0;
    while (start < bytes.length && start < 64 && (bytes[start] <= 32)) {
        start++;
    }
    let text = "";
    const end = Math.min(bytes.length, start + 128);
    for (let i = start; i < end; i++) {
        text += String.fromCharCode(bytes[i]);
    }
    const lower = text.toLowerCase();
    if (
        lower.startsWith("<svg") ||
        lower.startsWith("<?xml") ||
        lower.startsWith("<!doctype") ||
        lower.startsWith("<html") ||
        lower.startsWith("<script") ||
        lower.includes("<svg") ||
        lower.includes("<script")
    ) {
        return true;
    }
    // Check magic bytes for PNG, JPEG, GIF, WebP
    const isJpeg = bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff;
    const isPng =
        bytes.length >= 8 &&
        bytes[0] === 0x89 &&
        bytes[1] === 0x50 &&
        bytes[2] === 0x4e &&
        bytes[3] === 0x47 &&
        bytes[4] === 0x0d &&
        bytes[5] === 0x0a &&
        bytes[6] === 0x1a &&
        bytes[7] === 0x0a;
    const isGif =
        bytes.length >= 6 &&
        bytes[0] === 0x47 &&
        bytes[1] === 0x49 &&
        bytes[2] === 0x46 &&
        bytes[3] === 0x38 &&
        (bytes[4] === 0x37 || bytes[4] === 0x39) &&
        bytes[5] === 0x61;
    const isWebp =
        bytes.length >= 12 &&
        bytes[0] === 0x52 &&
        bytes[1] === 0x49 &&
        bytes[2] === 0x46 &&
        bytes[3] === 0x46 &&
        bytes[8] === 0x57 &&
        bytes[9] === 0x45 &&
        bytes[10] === 0x42 &&
        bytes[11] === 0x50;
    return !(isJpeg || isPng || isGif || isWebp);
}

/**
 * Decode a File/Blob into an EXIF-oriented offscreen HTMLCanvasElement.
 * Rejects SVG/non-raster/oversized/corrupt files with user-friendly Vietnamese messages.
 */
export async function decodeAvatarSource(source) {
    let blob = null;
    let fileName = "";
    let mimeType = "";

    if (source instanceof Blob) {
        blob = source;
        fileName = source.name || "";
        mimeType = String(source.type || "").toLowerCase();
    } else if (source && typeof source === "object" && source.data) {
        fileName = String(source.name || "");
        mimeType = String(source.type || "").toLowerCase();
        try {
            blob = base64ToBlob(source.data, mimeType);
        } catch {
            throw new Error(_t("Không đọc được tệp ảnh này. Vui lòng chọn ảnh PNG, JPG, GIF hoặc WebP."));
        }
    } else {
        throw new Error(_t("Chưa có tệp ảnh hợp lệ để căn chỉnh."));
    }

    if (
        mimeType === "image/svg+xml" ||
        fileName.toLowerCase().endsWith(".svg") ||
        (mimeType && !ALLOWED_AVATAR_MIMES.has(mimeType))
    ) {
        throw new Error(_t("Không hỗ trợ định dạng tệp này. Vui lòng chọn ảnh PNG, JPG, GIF hoặc WebP."));
    }
    if (!blob.size) {
        throw new Error(_t("Tệp ảnh trống. Vui lòng chọn một tệp ảnh khác."));
    }
    if (blob.size > MAX_AVATAR_BYTES) {
        throw new Error(_t("Dung lượng ảnh tối đa là 5 MB. Vui lòng chọn ảnh nhẹ hơn."));
    }

    const headBuf = await blob.slice(0, 256).arrayBuffer();
    if (looksLikeForbiddenHeader(new Uint8Array(headBuf))) {
        throw new Error(_t("Không hỗ trợ tệp SVG hoặc tệp không phải ảnh hợp lệ. Vui lòng chọn ảnh PNG, JPG, GIF hoặc WebP."));
    }

    // Prefer createImageBitmap with EXIF orientation support; fall back to HTMLImageElement.
    let drawSrc = null;
    let srcW = 0;
    let srcH = 0;
    let cleanup = () => {};

    if (typeof createImageBitmap === "function") {
        try {
            const bitmap = await createImageBitmap(blob, { imageOrientation: "from-image" });
            drawSrc = bitmap;
            srcW = bitmap.width;
            srcH = bitmap.height;
            cleanup = () => {
                try {
                    bitmap.close();
                } catch {
                    // ignore
                }
            };
        } catch {
            // Fall through to HTMLImageElement decoding
        }
    }

    if (!drawSrc) {
        const objUrl = URL.createObjectURL(blob);
        try {
            const img = await new Promise((resolve, reject) => {
                const el = new Image();
                el.onload = () => resolve(el);
                el.onerror = () => reject(new Error("decode_failed"));
                el.src = objUrl;
            });
            drawSrc = img;
            srcW = img.naturalWidth || img.width;
            srcH = img.naturalHeight || img.height;
            cleanup = () => URL.revokeObjectURL(objUrl);
        } catch {
            URL.revokeObjectURL(objUrl);
            throw new Error(_t("Không thể giải mã tệp ảnh này. Tệp có thể bị hỏng."));
        }
    }

    try {
        if (!srcW || !srcH) {
            throw new Error(_t("Kích thước ảnh không hợp lệ. Vui lòng chọn ảnh khác."));
        }
        const scaleDown = Math.min(1, MAX_SOURCE_EDGE / Math.max(srcW, srcH));
        const targetW = Math.max(1, Math.round(srcW * scaleDown));
        const targetH = Math.max(1, Math.round(srcH * scaleDown));
        const canvas = document.createElement("canvas");
        canvas.width = targetW;
        canvas.height = targetH;
        const ctx = canvas.getContext("2d");
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(drawSrc, 0, 0, targetW, targetH);
        return { canvas, width: targetW, height: targetH, fileName };
    } finally {
        cleanup();
    }
}

export class AvatarCropDialog extends Component {
    static template = "tp_web_home.AvatarCropDialog";
    static components = { Dialog, InlineErrors };

    stageCanvasRef = signal.ref();
    previewLgRef = signal.ref();
    previewSmRef = signal.ref();
    fileInputRef = signal.ref();

    setup() {
        this.props = useProps();
        this.accept = AVATAR_ACCEPT;
        this.minZoom = MIN_ZOOM;
        this.maxZoom = MAX_ZOOM;
        this.state = proxy({
            loading: true,
            ready: false,
            saving: false,
            dragging: false,
            zoom: 1,
            rotation: 0,
            offsetX: 0,
            offsetY: 0,
            fileName: "",
            localError: "",
            serverError: null,
            attempt: 0,
        });

        this._sourceCanvas = null;
        this._srcW = 0;
        this._srcH = 0;
        this._destroyed = false;
        this._rafId = 0;
        this._loadSeq = 0;
        this._pointers = new Map();
        this._dragStart = null;
        this._pinchStart = null;

        onMounted(() => {
            if (this.props.source) {
                this._loadSource(this.props.source);
            } else {
                this.state.loading = false;
            }
        });

        onWillUnmount(() => {
            this._destroyed = true;
            this._loadSeq++;
            if (this._rafId) {
                cancelAnimationFrame(this._rafId);
                this._rafId = 0;
            }
            this._pointers.clear();
            this._releaseSource();
        });
    }

    get zoomPercent() {
        return Math.round(this.state.zoom * 100);
    }

    get fieldErrors() {
        if (!this.state.localError) {
            return [];
        }
        return [
            {
                id: "tp-avatar-crop-stage",
                label: _t("Ảnh đại diện"),
                location: _t("Căn chỉnh ảnh"),
                message: this.state.localError,
            },
        ];
    }

    get canSave() {
        return this.state.ready && !this.state.loading && !this.state.saving;
    }

    _releaseSource() {
        if (this._sourceCanvas) {
            this._sourceCanvas.width = 0;
            this._sourceCanvas.height = 0;
            this._sourceCanvas = null;
        }
        this._srcW = 0;
        this._srcH = 0;
    }

    _effectiveDims() {
        const rot = ((this.state.rotation % 360) + 360) % 360;
        if (rot === 90 || rot === 270) {
            return { effW: this._srcH, effH: this._srcW };
        }
        return { effW: this._srcW, effH: this._srcH };
    }

    _baseScale(stageSize = STAGE_LOGICAL_SIZE) {
        const { effW, effH } = this._effectiveDims();
        if (!effW || !effH) {
            return 1;
        }
        return Math.max(stageSize / effW, stageSize / effH);
    }

    _clampOffsets(ox, oy, zoom = this.state.zoom) {
        const { effW, effH } = this._effectiveDims();
        if (!effW || !effH) {
            return { x: 0, y: 0 };
        }
        const totalScale = this._baseScale(STAGE_LOGICAL_SIZE) * zoom;
        const maxX = Math.max(0, (effW * totalScale - STAGE_LOGICAL_SIZE) / 2);
        const maxY = Math.max(0, (effH * totalScale - STAGE_LOGICAL_SIZE) / 2);
        return {
            x: clamp(ox, -maxX, maxX),
            y: clamp(oy, -maxY, maxY),
        };
    }

    async _loadSource(source) {
        const seq = ++this._loadSeq;
        this.state.loading = true;
        this.state.localError = "";
        this.state.serverError = null;
        try {
            const decoded = await decodeAvatarSource(source);
            if (this._destroyed || seq !== this._loadSeq) {
                decoded.canvas.width = 0;
                decoded.canvas.height = 0;
                return;
            }
            this._releaseSource();
            this._sourceCanvas = decoded.canvas;
            this._srcW = decoded.width;
            this._srcH = decoded.height;
            this.state.fileName = decoded.fileName || "";
            this.state.zoom = 1;
            this.state.rotation = 0;
            this.state.offsetX = 0;
            this.state.offsetY = 0;
            this.state.ready = true;
            this.state.loading = false;
            this._scheduleRender();
        } catch (err) {
            if (this._destroyed || seq !== this._loadSeq) {
                return;
            }
            this.state.loading = false;
            this.state.localError =
                err?.message || _t("Không đọc được tệp ảnh này. Vui lòng chọn ảnh khác.");
            this.state.attempt++;
        }
    }

    _scheduleRender() {
        if (this._destroyed || this._rafId) {
            return;
        }
        this._rafId = requestAnimationFrame(() => {
            this._rafId = 0;
            if (!this._destroyed) {
                this._renderAll();
            }
        });
    }

    _drawCropped(ctx, size) {
        ctx.save();
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, size, size);
        if (!this._sourceCanvas || !this._srcW || !this._srcH) {
            ctx.restore();
            return;
        }
        const ratio = size / STAGE_LOGICAL_SIZE;
        const totalScale = this._baseScale(STAGE_LOGICAL_SIZE) * this.state.zoom * ratio;
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.translate(size / 2 + this.state.offsetX * ratio, size / 2 + this.state.offsetY * ratio);
        ctx.rotate((this.state.rotation * Math.PI) / 180);
        ctx.scale(totalScale, totalScale);
        ctx.drawImage(this._sourceCanvas, -this._srcW / 2, -this._srcH / 2);
        ctx.restore();
    }

    _renderAll() {
        const dpr = Math.min(window.devicePixelRatio || 1, 2);

        // 1. Main interactive square stage with circular preview mask
        const stage = this.stageCanvasRef();
        if (stage) {
            const px = Math.round(STAGE_LOGICAL_SIZE * dpr);
            if (stage.width !== px || stage.height !== px) {
                stage.width = px;
                stage.height = px;
            }
            const ctx = stage.getContext("2d");
            this._drawCropped(ctx, px);

            // Soft vignette outside the circular avatar silhouette
            ctx.save();
            ctx.fillStyle = "rgba(15, 23, 42, 0.44)";
            ctx.beginPath();
            ctx.rect(0, 0, px, px);
            ctx.arc(px / 2, px / 2, px / 2 - 1 * dpr, 0, Math.PI * 2, true);
            ctx.fill("evenodd");

            // Subtle alignment thirds grid while dragging
            if (this.state.dragging) {
                ctx.save();
                ctx.beginPath();
                ctx.arc(px / 2, px / 2, px / 2 - 1 * dpr, 0, Math.PI * 2);
                ctx.clip();
                ctx.strokeStyle = "rgba(255, 255, 255, 0.35)";
                ctx.lineWidth = 1 * dpr;
                for (const frac of [1 / 3, 2 / 3]) {
                    const pos = Math.round(px * frac) + 0.5;
                    ctx.beginPath();
                    ctx.moveTo(pos, 0);
                    ctx.lineTo(pos, px);
                    ctx.stroke();
                    ctx.beginPath();
                    ctx.moveTo(0, pos);
                    ctx.lineTo(px, pos);
                    ctx.stroke();
                }
                ctx.restore();
            }

            // Crisp circular ring guide
            ctx.strokeStyle = "rgba(255, 255, 255, 0.92)";
            ctx.lineWidth = 2 * dpr;
            ctx.beginPath();
            ctx.arc(px / 2, px / 2, px / 2 - 1.5 * dpr, 0, Math.PI * 2);
            ctx.stroke();
            ctx.restore();
        }

        // 2. Live circular previews (64px profile & 36px table)
        for (const [refFn, cssSize] of [
            [this.previewLgRef, 64],
            [this.previewSmRef, 36],
        ]) {
            const el = refFn();
            if (!el) {
                continue;
            }
            const px = Math.round(cssSize * dpr);
            if (el.width !== px || el.height !== px) {
                el.width = px;
                el.height = px;
            }
            const pctx = el.getContext("2d");
            this._drawCropped(pctx, px);
        }
    }

    _setZoom(nextZoom, anchorX = 0, anchorY = 0) {
        if (!this.state.ready || this.state.saving) {
            return;
        }
        const prevZoom = this.state.zoom;
        const clampedZoom = clamp(Math.round(nextZoom * 100) / 100, MIN_ZOOM, MAX_ZOOM);
        if (clampedZoom === prevZoom) {
            return;
        }
        const ratio = clampedZoom / prevZoom;
        const nextOx = anchorX + (this.state.offsetX - anchorX) * ratio;
        const nextOy = anchorY + (this.state.offsetY - anchorY) * ratio;
        const clamped = this._clampOffsets(nextOx, nextOy, clampedZoom);
        this.state.zoom = clampedZoom;
        this.state.offsetX = clamped.x;
        this.state.offsetY = clamped.y;
        this._scheduleRender();
    }

    onZoomInput(ev) {
        const val = parseFloat(ev.target.value);
        if (Number.isFinite(val)) {
            this._setZoom(val);
        }
    }

    stepZoom(delta) {
        this._setZoom(this.state.zoom + delta);
    }

    rotate90() {
        if (!this.state.ready || this.state.saving) {
            return;
        }
        this.state.rotation = (this.state.rotation + 90) % 360;
        const clamped = this._clampOffsets(this.state.offsetX, this.state.offsetY, this.state.zoom);
        this.state.offsetX = clamped.x;
        this.state.offsetY = clamped.y;
        this._scheduleRender();
    }

    resetView() {
        if (!this.state.ready || this.state.saving) {
            return;
        }
        this.state.zoom = 1;
        this.state.rotation = 0;
        this.state.offsetX = 0;
        this.state.offsetY = 0;
        this._scheduleRender();
    }

    triggerChooseOther() {
        if (this.state.saving) {
            return;
        }
        const input = this.fileInputRef();
        if (input) {
            input.value = "";
            input.click();
        }
    }

    onOtherFileChange(ev) {
        const file = ev.target.files?.[0];
        ev.target.value = "";
        if (!file || this.state.saving) {
            return;
        }
        this._loadSource(file);
    }

    onStagePointerDown(ev) {
        if (!this.state.ready || this.state.saving) {
            return;
        }
        ev.preventDefault();
        const el = ev.currentTarget;
        try {
            el.setPointerCapture(ev.pointerId);
        } catch {
            // ignore
        }
        el.focus?.({ preventScroll: true });
        this._pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
        if (this._pointers.size === 1) {
            this._dragStart = {
                x: ev.clientX,
                y: ev.clientY,
                ox: this.state.offsetX,
                oy: this.state.offsetY,
            };
            this._pinchStart = null;
            this.state.dragging = true;
            this._scheduleRender();
        } else if (this._pointers.size === 2) {
            const [p1, p2] = [...this._pointers.values()];
            this._pinchStart = {
                dist: Math.hypot(p2.x - p1.x, p2.y - p1.y) || 1,
                zoom: this.state.zoom,
            };
            this._dragStart = null;
        }
    }

    onStagePointerMove(ev) {
        if (!this._pointers.has(ev.pointerId) || !this.state.ready || this.state.saving) {
            return;
        }
        ev.preventDefault();
        this._pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
        const rect = ev.currentTarget.getBoundingClientRect();
        const scaleCss = rect.width ? STAGE_LOGICAL_SIZE / rect.width : 1;

        if (this._pointers.size === 2 && this._pinchStart) {
            const [p1, p2] = [...this._pointers.values()];
            const dist = Math.hypot(p2.x - p1.x, p2.y - p1.y) || 1;
            this._setZoom(this._pinchStart.zoom * (dist / this._pinchStart.dist));
        } else if (this._pointers.size === 1 && this._dragStart) {
            const dx = (ev.clientX - this._dragStart.x) * scaleCss;
            const dy = (ev.clientY - this._dragStart.y) * scaleCss;
            const clamped = this._clampOffsets(this._dragStart.ox + dx, this._dragStart.oy + dy);
            this.state.offsetX = clamped.x;
            this.state.offsetY = clamped.y;
            this._scheduleRender();
        }
    }

    onStagePointerUp(ev) {
        this._pointers.delete(ev.pointerId);
        try {
            ev.currentTarget.releasePointerCapture(ev.pointerId);
        } catch {
            // ignore
        }
        if (this._pointers.size === 1) {
            const [p] = [...this._pointers.values()];
            this._dragStart = { x: p.x, y: p.y, ox: this.state.offsetX, oy: this.state.offsetY };
            this._pinchStart = null;
        } else {
            this._dragStart = null;
            this._pinchStart = null;
            this.state.dragging = false;
            this._scheduleRender();
        }
    }

    onStageWheel(ev) {
        if (!this.state.ready || this.state.saving) {
            return;
        }
        ev.preventDefault();
        const rect = ev.currentTarget.getBoundingClientRect();
        const anchorX = rect.width ? ((ev.clientX - rect.left) / rect.width - 0.5) * STAGE_LOGICAL_SIZE : 0;
        const anchorY = rect.height ? ((ev.clientY - rect.top) / rect.height - 0.5) * STAGE_LOGICAL_SIZE : 0;
        const delta = ev.deltaY < 0 ? 0.12 : -0.12;
        this._setZoom(this.state.zoom + delta, anchorX, anchorY);
    }

    onStageKeyDown(ev) {
        if (!this.state.ready || this.state.saving) {
            return;
        }
        const step = ev.shiftKey ? 18 : 6;
        let handled = true;
        if (ev.key === "ArrowLeft") {
            const c = this._clampOffsets(this.state.offsetX - step, this.state.offsetY);
            this.state.offsetX = c.x;
            this.state.offsetY = c.y;
            this._scheduleRender();
        } else if (ev.key === "ArrowRight") {
            const c = this._clampOffsets(this.state.offsetX + step, this.state.offsetY);
            this.state.offsetX = c.x;
            this.state.offsetY = c.y;
            this._scheduleRender();
        } else if (ev.key === "ArrowUp") {
            const c = this._clampOffsets(this.state.offsetX, this.state.offsetY - step);
            this.state.offsetX = c.x;
            this.state.offsetY = c.y;
            this._scheduleRender();
        } else if (ev.key === "ArrowDown") {
            const c = this._clampOffsets(this.state.offsetX, this.state.offsetY + step);
            this.state.offsetX = c.x;
            this.state.offsetY = c.y;
            this._scheduleRender();
        } else if (ev.key === "+" || ev.key === "=") {
            this.stepZoom(0.15);
        } else if (ev.key === "-" || ev.key === "_") {
            this.stepZoom(-0.15);
        } else if (ev.key === "r" || ev.key === "R") {
            this.rotate90();
        } else if (ev.key === "0") {
            this.resetView();
        } else {
            handled = false;
        }
        if (handled) {
            ev.preventDefault();
        }
    }

    exportCroppedBase64() {
        const outCanvas = document.createElement("canvas");
        outCanvas.width = OUTPUT_SIZE;
        outCanvas.height = OUTPUT_SIZE;
        const ctx = outCanvas.getContext("2d");
        this._drawCropped(ctx, OUTPUT_SIZE);
        const dataUrl = outCanvas.toDataURL("image/jpeg", 0.88);
        outCanvas.width = 0;
        outCanvas.height = 0;
        const comma = dataUrl.indexOf(",");
        if (comma === -1) {
            throw new Error(_t("Không thể tạo ảnh đã cắt. Vui lòng thử lại."));
        }
        return dataUrl.slice(comma + 1);
    }

    onCancel() {
        if (this.state.saving) {
            return;
        }
        this.props.onCancel?.();
        this.props.close();
    }

    async onSave() {
        if (!this.canSave) {
            return;
        }
        this.state.saving = true;
        this.state.localError = "";
        this.state.serverError = null;
        let croppedB64 = "";
        try {
            croppedB64 = this.exportCroppedBase64();
        } catch (err) {
            if (!this._destroyed) {
                this.state.saving = false;
                this.state.localError = err?.message || _t("Không thể xử lý ảnh đã cắt.");
                this.state.attempt++;
            }
            return;
        }
        try {
            if (typeof this.props.onSave === "function") {
                await this.props.onSave(croppedB64, {
                    width: OUTPUT_SIZE,
                    height: OUTPUT_SIZE,
                    mimeType: "image/jpeg",
                    fileName: "avatar.jpg",
                });
            }
            if (!this._destroyed) {
                this.props.close();
            }
        } catch (err) {
            if (!this._destroyed) {
                this.state.saving = false;
                this.state.serverError = saveError(err, { verb: _t("lưu ảnh đại diện") });
                this.state.attempt++;
            }
        }
    }
}
