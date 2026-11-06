/** Visible aluminium joint: centered on the seam, sitting on each face. */
export const WALL_LAYER_JOINT_FACE_MM = 18;
export const WALL_LAYER_JOINT_PROUD_MM = 2;

/**
 * Layer heights in mm from the bottom. The last height is the wall height
 * minus the layers below it. One layer (or an unfinished split) returns [total].
 * Returns null when the entered layers use up the whole height.
 */
export function resolveWallLayerHeights(totalHeight, heightLayers) {
    const total = Number(totalHeight);
    if (!Number.isFinite(total) || total <= 0) return null;
    const raw = Array.isArray(heightLayers) ? heightLayers : [];
    if (raw.length < 2) return [total];

    const entered = raw.slice(0, -1).map((value) => Number(value));
    if (entered.some((value) => !Number.isFinite(value) || value <= 0)) return null;

    const used = entered.reduce((sum, value) => sum + value, 0);
    const last = total - used;
    if (!(last > 0.5)) return null;

    return [
        ...entered.map((value) => Math.round(value * 1000) / 1000),
        Math.round(last * 1000) / 1000,
    ];
}

/** Heights from the floor to each joint between layers. */
export function wallLayerJointHeightsMm(totalHeight, heightLayers) {
    const heights = resolveWallLayerHeights(totalHeight, heightLayers);
    if (!heights || heights.length < 2) return [];
    const joints = [];
    let y = 0;
    for (let i = 0; i < heights.length - 1; i += 1) {
        y += heights[i];
        joints.push(y);
    }
    return joints;
}

/** Panel lengths for one wall. Gap-fill walls stay a single band. */
export function wallPanelBandHeights(wall, heightForCalc) {
    if (wall?.fill_gap_mode) return [heightForCalc];
    const resolved = resolveWallLayerHeights(heightForCalc, wall?.height_layers);
    if (!resolved || resolved.length < 2) return [heightForCalc];
    return resolved;
}

export function resizeHeightLayers(heightLayers, count) {
    const n = Math.max(1, Math.min(8, Math.round(Number(count) || 1)));
    if (n < 2) return [];
    const current = Array.isArray(heightLayers) ? heightLayers : [];
    const next = [];
    for (let i = 0; i < n - 1; i += 1) {
        const value = Number(current[i]);
        next.push(Number.isFinite(value) && value > 0 ? value : null);
    }
    next.push(null);
    return next;
}

export function heightLayersOverflowMessage(totalHeight, heightLayers) {
    const raw = Array.isArray(heightLayers) ? heightLayers : [];
    if (raw.length < 2) return null;
    const entered = raw.slice(0, -1).map((value) => Number(value));
    if (entered.some((value) => !(value > 0))) return null;
    const used = entered.reduce((sum, value) => sum + value, 0);
    const total = Number(totalHeight) || 0;
    if (total > used) return null;
    return `Lower layers add up to ${Math.round(used)} mm. Leave some of the ${Math.round(total)} mm wall height for the top layer.`;
}

export function heightLayersSaveError(editedWall, walls) {
    const layers = editedWall?.height_layers;
    if (!Array.isArray(layers) || layers.length < 2) return null;
    const entered = layers.slice(0, -1);
    if (entered.some((value) => !(Number(value) > 0))) {
        return 'Enter a height for every layer except the top one. Layer 1 is the bottom.';
    }
    const targets = walls && walls.length ? walls : [editedWall];
    for (const wall of targets) {
        const height = Number(wall?.height);
        if (!resolveWallLayerHeights(height, layers)) {
            const used = entered.reduce((sum, value) => sum + Number(value), 0);
            return `Lower layers add up to ${Math.round(used)} mm. That has to stay under the wall height (${Math.round(height)} mm) so the top layer can be calculated.`;
        }
    }
    return null;
}

/** Full list to store, including the calculated top layer. Empty means one layer. */
export function heightLayersForSave(editedWall, wallHeight) {
    const layers = editedWall?.height_layers;
    if (!Array.isArray(layers) || layers.length < 2) return [];
    return resolveWallLayerHeights(wallHeight, layers) || [];
}
