import { domainHasExplicitActiveTrue, isCustomEmployeeOrder } from "./employee_reorder_rules";

export const DEPT_REORDER_LOCK_GUIDANCE =
    "Về thứ tự tùy chỉnh để sắp xếp phòng ban";
export const DEPT_REORDER_SUCCESS_TOAST = "Đã cập nhật thứ tự phòng ban";
export const DEPT_REORDER_CONFLICT_MESSAGE =
    "Thứ tự phòng ban vừa được người khác cập nhật. Đã tải lại thứ tự mới nhất.";

/**
 * Return true if the domain only scopes company, active=true, department_id, or tp_department_kind
 * (no employee-level filtering that makes department ordering ambiguous).
 */
export function isDepartmentReorderDomainAllowed(domain) {
    if (!Array.isArray(domain) || domain.length === 0) {
        return true;
    }
    for (const token of domain) {
        if (typeof token === "string") {
            if (token === "&" || token === "|") {
                continue;
            }
            return false;
        }
        if (!Array.isArray(token) || token.length !== 3) {
            return false;
        }
        const [field, op, val] = token;
        if (field === 1 && op === "=" && val === 1) {
            continue;
        }
        if (field === "company_id" && (op === "=" || op === "in")) {
            continue;
        }
        if (field === "tp_subsidiary_id" && (op === "=" || op === "in")) {
            continue;
        }
        if (field === "active" && op === "=" && val === true) {
            continue;
        }
        if (
            field === "department_id" &&
            (op === "=" || op === "in" || op === "child_of")
        ) {
            continue;
        }
        if (field === "tp_department_kind" && (op === "=" || op === "in")) {
            continue;
        }
        return false;
    }
    return true;
}

export function isCustomDepartmentOrder(orderBy) {
    return isCustomEmployeeOrder(orderBy);
}

/**
 * Compute eligibility, lock banner, and handle visibility for department drag-and-drop.
 */
export function analyzeDepartmentReorderState({
    resModel,
    isGrouped,
    groupBy,
    orderBy,
    domain,
    context,
    displayName,
    canReorderDepartmentsSession,
    readonly,
    canEditView,
    draggableGroupCount,
}) {
    const authorized = Boolean(
        canReorderDepartmentsSession && !readonly && canEditView !== false
    );
    const isArchivedAction =
        context?.active_test === false && !domainHasExplicitActiveTrue(domain);
    const isPendingAction =
        Boolean(context?.tp_hr_pending) || displayName === "Chưa có tài khoản";
    const isEmployeeMainSurface =
        resModel === "hr.employee" &&
        !context?.tp_hr_relation &&
        !context?.tp_hr_missing &&
        !isArchivedAction &&
        !isPendingAction;

    if (!authorized || !isEmployeeMainSurface) {
        return {
            authorized: false,
            canDrag: false,
            showHandles: false,
            showLockBanner: false,
            isCustomOrder: true,
            singleDeptGroup: false,
            domainAllowed: true,
            hasEnoughGroups: false,
        };
    }

    const singleDeptGroup =
        Boolean(isGrouped) &&
        Array.isArray(groupBy) &&
        groupBy.length === 1 &&
        groupBy[0] === "department_id";
    const customOrder = isCustomDepartmentOrder(orderBy);
    const domainAllowed = isDepartmentReorderDomainAllowed(domain);
    const modeReady = singleDeptGroup && customOrder && domainAllowed;
    const hasEnoughGroups =
        typeof draggableGroupCount === "number" ? draggableGroupCount >= 2 : true;

    return {
        authorized: true,
        canDrag: modeReady && hasEnoughGroups,
        showHandles: modeReady && hasEnoughGroups,
        showLockBanner: !modeReady,
        isCustomOrder: customOrder,
        singleDeptGroup,
        domainAllowed,
        hasEnoughGroups,
    };
}

/**
 * Given visual rects [{ deptId, top, bottom }] of draggable department groups and pointerY,
 * compute the exact target insertion slot, anchor IDs, indicator Y position, and no-op status.
 */
export function computeDepartmentDropSlot({ pointerY, targets, sourceDeptId }) {
    if (!Array.isArray(targets) || targets.length < 2 || !Number.isFinite(pointerY)) {
        return null;
    }
    const sourceIndex = targets.findIndex((item) => item.deptId === sourceDeptId);
    if (sourceIndex < 0) {
        return null;
    }
    const remaining = targets.filter((item) => item.deptId !== sourceDeptId);
    let slotIndex = remaining.length;
    for (let i = 0; i < remaining.length; i++) {
        const midpoint = (remaining[i].top + remaining[i].bottom) / 2;
        if (pointerY < midpoint) {
            slotIndex = i;
            break;
        }
    }

    const afterTarget = slotIndex > 0 ? remaining[slotIndex - 1] : null;
    const beforeTarget = slotIndex < remaining.length ? remaining[slotIndex] : null;
    const isNoOp = slotIndex === sourceIndex;

    let lineY = null;
    let targetEdge = null;
    if (!isNoOp) {
        if (slotIndex === 0 && beforeTarget) {
            lineY = beforeTarget.top;
            targetEdge = { deptId: beforeTarget.deptId, edge: "before" };
        } else if (slotIndex === remaining.length && afterTarget) {
            lineY = afterTarget.bottom;
            targetEdge = { deptId: afterTarget.deptId, edge: "after" };
        } else if (afterTarget && beforeTarget) {
            lineY = Math.round((afterTarget.bottom + beforeTarget.top) / 2);
            targetEdge =
                slotIndex < sourceIndex
                    ? { deptId: beforeTarget.deptId, edge: "before" }
                    : { deptId: afterTarget.deptId, edge: "after" };
        }
    }

    return {
        slotIndex,
        sourceIndex,
        afterDeptId: afterTarget ? afterTarget.deptId : null,
        beforeDeptId: beforeTarget ? beforeTarget.deptId : null,
        isNoOp,
        lineY,
        targetEdge,
    };
}

/**
 * Compute before/after anchors for moving a department one step up (-1) or down (+1).
 */
export function computeStepAnchors(draggableDeptIds, deptId, delta) {
    if (
        !Array.isArray(draggableDeptIds) ||
        draggableDeptIds.length < 2 ||
        (delta !== -1 && delta !== 1)
    ) {
        return null;
    }
    const idx = draggableDeptIds.indexOf(deptId);
    if (idx < 0) {
        return null;
    }
    const targetIndex = idx + delta;
    if (targetIndex < 0 || targetIndex >= draggableDeptIds.length) {
        return null;
    }
    const remaining = draggableDeptIds.filter((id) => id !== deptId);
    const beforeId = targetIndex < remaining.length ? remaining[targetIndex] : null;
    const afterId = targetIndex > 0 ? remaining[targetIndex - 1] : null;
    return {
        beforeId,
        afterId,
        targetIndex,
        total: draggableDeptIds.length,
    };
}

export function isDepartmentDropPointerValid({
    pointerX,
    pointerY,
    containerRect,
    marginX = 48,
    marginY = 48,
}) {
    if (!containerRect || !Number.isFinite(pointerX) || !Number.isFinite(pointerY)) {
        return false;
    }
    return (
        pointerX >= containerRect.left - marginX &&
        pointerX <= containerRect.right + marginX &&
        pointerY >= containerRect.top - marginY &&
        pointerY <= containerRect.bottom + marginY
    );
}

/**
 * Compute smooth proximity-ramped vertical auto-scroll delta inside the table scroll box.
 */
export function computeEdgeScrollDelta({
    pointerY,
    topEdge,
    bottomEdge,
    threshold = 64,
    maxSpeed = 16,
    deltaMs = 16,
}) {
    if (
        !Number.isFinite(pointerY) ||
        !Number.isFinite(topEdge) ||
        !Number.isFinite(bottomEdge) ||
        bottomEdge <= topEdge ||
        threshold <= 0
    ) {
        return 0;
    }
    const clampedDt = Math.min(Math.max(Number(deltaMs) || 16, 0), 48);
    const frameScale = clampedDt / 16;

    if (pointerY < topEdge + threshold && pointerY >= topEdge - threshold) {
        const ratio = Math.min(1, Math.max(0.15, (topEdge + threshold - pointerY) / threshold));
        return -ratio * maxSpeed * frameScale;
    }
    if (pointerY > bottomEdge - threshold && pointerY <= bottomEdge + threshold) {
        const ratio = Math.min(1, Math.max(0.15, (pointerY - (bottomEdge - threshold)) / threshold));
        return ratio * maxSpeed * frameScale;
    }
    return 0;
}
