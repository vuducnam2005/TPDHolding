/** @odoo-module */
/**
 * AI-FLOATING-001 — pure geometry helpers for the floating Trợ lý AI launcher.
 * No Odoo/OWL import so the rules (drag threshold, viewport clamp, stored position
 * validation) are unit-testable with plain Node.
 */

export const DRAG_THRESHOLD_PX = 7;
export const EDGE_MARGIN_PX = 8;
export const MOBILE_BREAKPOINT_PX = 768;

export function fabSize(viewportWidth) {
    return viewportWidth < MOBILE_BREAKPOINT_PX ? 48 : 58;
}

export function dockGap(viewportWidth) {
    return viewportWidth < MOBILE_BREAKPOINT_PX ? 12 : 24;
}

/** True once the pointer travelled far enough to be a drag instead of a click. */
export function exceedsDragThreshold(dx, dy, threshold = DRAG_THRESHOLD_PX) {
    return Math.hypot(Number(dx) || 0, Number(dy) || 0) >= threshold;
}

/**
 * Keep the icon fully inside the visible viewport.
 * `viewport` = { left, top, width, height } (visualViewport-aware), `size` = icon edge.
 */
export function clampPosition(x, y, viewport, size, margin = EDGE_MARGIN_PX) {
    const left = Number(viewport?.left) || 0;
    const top = Number(viewport?.top) || 0;
    const width = Math.max(Number(viewport?.width) || 0, size + 2 * margin);
    const height = Math.max(Number(viewport?.height) || 0, size + 2 * margin);
    const minX = left + margin;
    const minY = top + margin;
    const maxX = left + width - size - margin;
    const maxY = top + height - size - margin;
    const nx = Number.isFinite(Number(x)) ? Number(x) : maxX;
    const ny = Number.isFinite(Number(y)) ? Number(y) : maxY;
    return {
        x: Math.round(Math.min(Math.max(nx, minX), maxX)),
        y: Math.round(Math.min(Math.max(ny, minY), maxY)),
    };
}

/**
 * Parse a stored launcher position. Anything that is not an object with finite numbers
 * (or an explicit docked flag) falls back to the default dock.
 */
export function parseStoredPosition(raw) {
    let data = raw;
    if (typeof raw === "string") {
        try {
            data = JSON.parse(raw);
        } catch {
            return { docked: true, x: null, y: null };
        }
    }
    if (!data || typeof data !== "object" || data.docked !== false) {
        return { docked: true, x: null, y: null };
    }
    const x = Number(data.x);
    const y = Number(data.y);
    if (!Number.isFinite(x) || !Number.isFinite(y) || Math.abs(x) > 100000 || Math.abs(y) > 100000) {
        return { docked: true, x: null, y: null };
    }
    return { docked: false, x: Math.round(x), y: Math.round(y) };
}

/** Which side the hover tip should open to so it stays on screen. */
export function tipSide(x, viewportWidth) {
    return Number(x) < Math.min(240, (Number(viewportWidth) || 0) / 2) ? "right" : "left";
}
