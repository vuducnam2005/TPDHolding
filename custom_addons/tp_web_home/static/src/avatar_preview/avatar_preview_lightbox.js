import { Component, onMounted, onWillUnmount, proxy, signal, t, useProps } from "@odoo/owl";

const ZOOM_SCALE = 1.85;

export class AvatarPreviewLightbox extends Component {
    static template = "tp_web_home.AvatarPreviewLightbox";
    props = useProps({
        url: t.string(),
        fallbackUrl: t.string().optional(""),
        title: t.string().optional(""),
        subtitle: t.string().optional(""),
        close: t.function(),
    });

    setup() {
        this.closeBtnRef = signal.ref();
        this.imgRef = signal.ref();
        this._previousFocus = typeof document !== "undefined" ? document.activeElement : null;
        this._usedFallback = false;
        this._dragStart = null;
        this._destroyed = false;

        this.state = proxy({
            currentUrl: this.props.url || this.props.fallbackUrl || "",
            loading: true,
            error: false,
            zoomed: false,
            offsetX: 0,
            offsetY: 0,
            dragging: false,
            baseW: 0,
            baseH: 0,
        });

        this._onKeydown = (ev) => {
            if (this._destroyed) {
                return;
            }
            if (ev.key === "Escape") {
                ev.preventDefault();
                ev.stopPropagation();
                this.close();
            } else if (ev.key === "+" || ev.key === "=") {
                ev.preventDefault();
                if (!this.state.zoomed && !this.state.error) {
                    this.toggleZoom();
                }
            } else if (ev.key === "-" || ev.key === "0") {
                ev.preventDefault();
                if (this.state.zoomed) {
                    this.resetZoom();
                }
            }
        };

        this._onPointerMove = (ev) => {
            if (!this._dragStart || !this.state.zoomed) {
                return;
            }
            const dx = ev.clientX - this._dragStart.x;
            const dy = ev.clientY - this._dragStart.y;
            const maxX = Math.max(120, Math.round((window.innerWidth || 800) * 0.35));
            const maxY = Math.max(120, Math.round((window.innerHeight || 600) * 0.35));
            this.state.offsetX = Math.max(-maxX, Math.min(maxX, this._dragStart.ox + dx));
            this.state.offsetY = Math.max(-maxY, Math.min(maxY, this._dragStart.oy + dy));
        };

        this._onPointerUp = () => {
            this._dragStart = null;
            if (this.state.dragging) {
                this.state.dragging = false;
            }
        };

        onMounted(() => {
            window.addEventListener("keydown", this._onKeydown, true);
            window.addEventListener("pointermove", this._onPointerMove);
            window.addEventListener("pointerup", this._onPointerUp);
            window.addEventListener("pointercancel", this._onPointerUp);
            this.closeBtnRef()?.focus?.({ preventScroll: true });
            const img = this.imgRef();
            if (img && img.complete && img.naturalWidth > 0) {
                this._applyLoadedSizing(img);
                this.state.loading = false;
            }
        });

        onWillUnmount(() => {
            this._destroyed = true;
            window.removeEventListener("keydown", this._onKeydown, true);
            window.removeEventListener("pointermove", this._onPointerMove);
            window.removeEventListener("pointerup", this._onPointerUp);
            window.removeEventListener("pointercancel", this._onPointerUp);
            try {
                if (this._previousFocus && typeof this._previousFocus.focus === "function") {
                    this._previousFocus.focus({ preventScroll: true });
                }
            } catch {
                // Ignore if previous focus target was detached
            }
        });
    }

    _applyLoadedSizing(img) {
        const nw = img?.naturalWidth || 0;
        const nh = img?.naturalHeight || 0;
        const maxSide = Math.max(nw, nh);
        if (nw > 0 && nh > 0 && maxSide < 420) {
            const scale = Math.min(420 / maxSide, 2.4);
            this.state.baseW = Math.round(nw * scale);
            this.state.baseH = Math.round(nh * scale);
        } else {
            this.state.baseW = 0;
            this.state.baseH = 0;
        }
    }

    get imgStyle() {
        const parts = [];
        if (this.state.baseW > 0 && this.state.baseH > 0) {
            parts.push(`width: ${this.state.baseW}px`, `height: ${this.state.baseH}px`);
        }
        if (this.state.zoomed) {
            parts.push(
                `transform: translate3d(${Math.round(this.state.offsetX)}px, ${Math.round(this.state.offsetY)}px, 0) scale(${ZOOM_SCALE})`
            );
        }
        return parts.length ? `${parts.join("; ")};` : "";
    }

    close() {
        this.props.close();
    }

    onBackdropClick(ev) {
        if (ev.target === ev.currentTarget) {
            this.close();
        }
    }

    onImgLoad(ev) {
        if (!this._destroyed) {
            this._applyLoadedSizing(ev?.target || this.imgRef());
            this.state.loading = false;
            this.state.error = false;
        }
    }

    onImgError() {
        if (this._destroyed) {
            return;
        }
        if (!this._usedFallback && this.props.fallbackUrl && this.props.fallbackUrl !== this.state.currentUrl) {
            this._usedFallback = true;
            this.state.currentUrl = this.props.fallbackUrl;
            this.state.loading = true;
            return;
        }
        this.state.loading = false;
        this.state.error = true;
    }

    toggleZoom() {
        if (this.state.error || this.state.loading) {
            return;
        }
        if (this.state.zoomed) {
            this.resetZoom();
        } else {
            this.state.zoomed = true;
            this.state.offsetX = 0;
            this.state.offsetY = 0;
        }
    }

    resetZoom() {
        this.state.zoomed = false;
        this.state.offsetX = 0;
        this.state.offsetY = 0;
        this.state.dragging = false;
        this._dragStart = null;
    }

    onImgPointerDown(ev) {
        if (!this.state.zoomed || ev.button !== 0) {
            return;
        }
        ev.preventDefault();
        this._dragStart = {
            x: ev.clientX,
            y: ev.clientY,
            ox: this.state.offsetX,
            oy: this.state.offsetY,
        };
        this.state.dragging = true;
    }
}
