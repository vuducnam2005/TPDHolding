import { registry } from "@web/core/registry";
import { AvatarPreviewLightbox } from "./avatar_preview_lightbox";

/**
 * Upgrade thumbnail avatar URLs (avatar_128 / image_128 / 256 / 512 / 1024)
 * to crisp full-resolution avatar_1920 while preserving cache-version query parameters.
 */
export function toHighResAvatarUrl(rawUrl) {
    const text = String(rawUrl || "").trim();
    if (!text || text.startsWith("data:") || text.startsWith("blob:")) {
        return text;
    }
    const upgraded = text.replace(
        /(\/web\/image\/[a-zA-Z0-9_.]+\/\d+\/)(avatar|image)_(128|256|512|1024)(\b|\?|#|$)/,
        "$1$2_1920$4"
    );
    if (upgraded !== text) {
        return upgraded;
    }
    try {
        const u = new URL(text, window.location.origin);
        const field = u.searchParams.get("field") || "";
        if (/^(avatar|image)_(128|256|512|1024)$/.test(field)) {
            u.searchParams.set("field", field.replace(/_(128|256|512|1024)$/, "_1920"));
            return text.startsWith("http") ? u.toString() : `${u.pathname}${u.search}${u.hash}`;
        }
    } catch {
        // Keep raw URL when parsing fails
    }
    return text;
}

export const tpAvatarPreviewService = {
    dependencies: ["overlay"],
    start(env, { overlay }) {
        let activeRemove = null;

        const close = () => {
            if (activeRemove) {
                const fn = activeRemove;
                activeRemove = null;
                fn();
            }
        };

        return {
            open({ url, fallbackUrl = "", title = "", subtitle = "" } = {}) {
                const cleanUrl = String(url || "").trim();
                const cleanFallback = String(fallbackUrl || "").trim();
                const targetUrl = toHighResAvatarUrl(cleanUrl || cleanFallback);
                if (!targetUrl) {
                    return null;
                }
                close();
                let removed = false;
                const handleClose = () => {
                    if (removed) {
                        return;
                    }
                    removed = true;
                    close();
                };
                activeRemove = overlay.add(
                    AvatarPreviewLightbox,
                    {
                        url: targetUrl,
                        fallbackUrl: cleanFallback || cleanUrl,
                        title: String(title || "").trim(),
                        subtitle: String(subtitle || "").trim(),
                        close: handleClose,
                    },
                    {
                        sequence: 85,
                        onRemove: () => {
                            removed = true;
                            activeRemove = null;
                        },
                    }
                );
                return handleClose;
            },
            close,
        };
    },
};

registry.category("services").add("tp_avatar_preview", tpAvatarPreviewService);
