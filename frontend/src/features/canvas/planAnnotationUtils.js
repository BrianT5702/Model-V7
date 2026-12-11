export const PLAN_NOTE_DEFAULT_SCREEN_WIDTH = 220;
export const PLAN_NOTE_DEFAULT_SCREEN_HEIGHT = 120;
export const PLAN_NOTE_MIN_SCREEN_SIZE = 48;
export const PLAN_NOTE_PLACEMENT_DRAG_THRESHOLD_PX = 5;
export const PLAN_XMARK_KIND = 'xmark';
// Stored in the existing note text field so a server that only knows plan notes still keeps the mark.
export const PLAN_XMARK_TEXT = '[[xmark]]';
export const PLAN_XMARK_DEFAULT_SCREEN_SIZE = 64;
export const PLAN_XMARK_FALLBACK_MM = 400;

export function isPlanXMark(annotation) {
    return annotation?.kind === PLAN_XMARK_KIND || annotation?.text === PLAN_XMARK_TEXT;
}

export function getDefaultPlanNoteBoxSizeMm(scaleFactor) {
    const safeScale = Math.max(scaleFactor, 0.001);
    return {
        box_width_mm: PLAN_NOTE_DEFAULT_SCREEN_WIDTH / safeScale,
        box_height_mm: PLAN_NOTE_DEFAULT_SCREEN_HEIGHT / safeScale,
    };
}

export function getDefaultXMarkBoxSizeMm(scaleFactor) {
    const safeScale = Math.max(scaleFactor, 0.001);
    const size = PLAN_XMARK_DEFAULT_SCREEN_SIZE / safeScale;
    return {
        box_width_mm: size,
        box_height_mm: size,
    };
}

export function getPlanXMarkBoxMm(annotation) {
    const width = Number(annotation?.box_width_mm);
    const height = Number(annotation?.box_height_mm);
    return {
        box_width_mm: Number.isFinite(width) && width > 0 ? width : PLAN_XMARK_FALLBACK_MM,
        box_height_mm: Number.isFinite(height) && height > 0 ? height : PLAN_XMARK_FALLBACK_MM,
    };
}

export function getPlanNoteBoxSizeMm(annotation, scaleFactor) {
    if (isPlanXMark(annotation)) {
        return getPlanXMarkBoxMm(annotation);
    }
    const defaults = getDefaultPlanNoteBoxSizeMm(scaleFactor);
    return {
        box_width_mm: annotation?.box_width_mm ?? defaults.box_width_mm,
        box_height_mm: annotation?.box_height_mm ?? defaults.box_height_mm,
    };
}

export function buildPlanXMarkFromPlacement(start, end, scaleFactor) {
    const dragPx = Math.hypot(
        (end.x - start.x) * scaleFactor,
        (end.y - start.y) * scaleFactor,
    );
    const defaults = getDefaultXMarkBoxSizeMm(scaleFactor);
    const safeScale = Math.max(scaleFactor, 0.001);
    const minSizeMm = PLAN_NOTE_MIN_SCREEN_SIZE / safeScale;

    if (dragPx < PLAN_NOTE_PLACEMENT_DRAG_THRESHOLD_PX) {
        const size = defaults.box_width_mm;
        return {
            kind: PLAN_XMARK_KIND,
            position_x: start.x - size / 2,
            position_y: start.y - size / 2,
            box_width_mm: size,
            box_height_mm: size,
        };
    }

    const size = Math.max(minSizeMm, Math.abs(end.x - start.x), Math.abs(end.y - start.y));
    return {
        kind: PLAN_XMARK_KIND,
        position_x: end.x >= start.x ? start.x : start.x - size,
        position_y: end.y >= start.y ? start.y : start.y - size,
        box_width_mm: size,
        box_height_mm: size,
    };
}

export function getPlanNoteBoxSizePx(annotation, scaleFactor) {
    const { box_width_mm, box_height_mm } = getPlanNoteBoxSizeMm(annotation, scaleFactor);
    return {
        width: box_width_mm * scaleFactor,
        height: box_height_mm * scaleFactor,
    };
}

export function buildPlanNoteFromPlacement(start, end, scaleFactor) {
    const dragPx = Math.hypot(
        (end.x - start.x) * scaleFactor,
        (end.y - start.y) * scaleFactor,
    );
    const defaults = getDefaultPlanNoteBoxSizeMm(scaleFactor);
    const safeScale = Math.max(scaleFactor, 0.001);
    const minWidthMm = PLAN_NOTE_MIN_SCREEN_SIZE / safeScale;
    const minHeightMm = PLAN_NOTE_MIN_SCREEN_SIZE / safeScale;

    if (dragPx < PLAN_NOTE_PLACEMENT_DRAG_THRESHOLD_PX) {
        return {
            position_x: start.x,
            position_y: start.y,
            box_width_mm: defaults.box_width_mm,
            box_height_mm: defaults.box_height_mm,
        };
    }

    return {
        position_x: Math.min(start.x, end.x),
        position_y: Math.min(start.y, end.y),
        box_width_mm: Math.max(minWidthMm, Math.abs(end.x - start.x)),
        box_height_mm: Math.max(minHeightMm, Math.abs(end.y - start.y)),
    };
}

export function getPlanNotePlacementRect(placement, scaleFactor, offsetX, offsetY) {
    if (!placement) {
        return null;
    }

    const start = { x: placement.startX, y: placement.startY };
    const end = { x: placement.currentX, y: placement.currentY };
    const box = placement.kind === PLAN_XMARK_KIND
        ? buildPlanXMarkFromPlacement(start, end, scaleFactor)
        : buildPlanNoteFromPlacement(start, end, scaleFactor);

    return {
        left: box.position_x * scaleFactor + offsetX,
        top: box.position_y * scaleFactor + offsetY,
        width: box.box_width_mm * scaleFactor,
        height: box.box_height_mm * scaleFactor,
    };
}
