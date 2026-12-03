export const ASRS_DEFAULTS = {
    bayCount: 4,
    levelCount: 6,
    bayWidthMm: 1300,
    depthMm: 1100,
    levelPitchMm: 900,
};

export const CUSTOM_DEFAULTS = {
    lengthMm: 2400,
    widthMm: 600,
    heightMm: 2000,
    bayCount: 3,
    levelCount: 4,
};

export const CANTILEVER_DEFAULTS = {
    lengthMm: 3600,
    armMm: 800,
    stickOutMm: 700,
    heightMm: 2500,
    levelCount: 4,
};

function clampNumber(value, min, max, fallback) {
    const number = Number(value);
    if (!Number.isFinite(number)) return fallback;
    return Math.min(max, Math.max(min, number));
}

function clampInt(value, min, max, fallback) {
    return Math.round(clampNumber(value, min, max, fallback));
}

export function asrsSize(input = {}) {
    const bayCount = clampInt(input.bayCount, 1, 40, ASRS_DEFAULTS.bayCount);
    const levelCount = clampInt(input.levelCount, 1, 30, ASRS_DEFAULTS.levelCount);
    const bayWidthMm = clampNumber(input.bayWidthMm, 400, 3000, ASRS_DEFAULTS.bayWidthMm);
    const depthMm = clampNumber(input.depthMm, 300, 3000, ASRS_DEFAULTS.depthMm);
    const levelPitchMm = clampNumber(input.levelPitchMm, 300, 2500, ASRS_DEFAULTS.levelPitchMm);
    return {
        rack_type: 'asrs',
        bay_count: bayCount,
        level_count: levelCount,
        bay_width_mm: bayWidthMm,
        width_mm: depthMm,
        level_pitch_mm: levelPitchMm,
        length_mm: bayCount * bayWidthMm,
        height_mm: levelCount * levelPitchMm + 250,
        bay_widths_mm: Array.from({ length: bayCount }, () => bayWidthMm),
    };
}

export function customSize(input = {}) {
    const lengthMm = clampNumber(input.lengthMm, 400, 40000, CUSTOM_DEFAULTS.lengthMm);
    const widthMm = clampNumber(input.widthMm, 300, 4000, CUSTOM_DEFAULTS.widthMm);
    const heightMm = clampNumber(input.heightMm, 600, 20000, CUSTOM_DEFAULTS.heightMm);
    const bayCount = clampInt(input.bayCount, 1, 40, CUSTOM_DEFAULTS.bayCount);
    const levelCount = clampInt(input.levelCount, 1, 20, CUSTOM_DEFAULTS.levelCount);
    return {
        rack_type: 'custom',
        length_mm: lengthMm,
        width_mm: widthMm,
        height_mm: heightMm,
        bay_count: bayCount,
        level_count: levelCount,
        bay_width_mm: lengthMm / bayCount,
        level_pitch_mm: levelCount <= 1
            ? Math.min(heightMm * 0.18, 180)
            : (heightMm - Math.min(heightMm * 0.18, 180)) / (levelCount - 1),
        bay_widths_mm: Array.from({ length: bayCount }, () => lengthMm / bayCount),
    };
}

/** Arm rack. Long pieces rest on the arms and stick out past the steel on both sides. */
export function cantileverSize(input = {}) {
    const lengthMm = clampNumber(input.lengthMm, 800, 40000, CANTILEVER_DEFAULTS.lengthMm);
    const armMm = clampNumber(input.armMm, 200, 3000, CANTILEVER_DEFAULTS.armMm);
    const stickOutMm = clampNumber(input.stickOutMm, 0, 4000, CANTILEVER_DEFAULTS.stickOutMm);
    const heightMm = clampNumber(input.heightMm, 600, 20000, CANTILEVER_DEFAULTS.heightMm);
    const levelCount = clampInt(input.levelCount, 1, 12, CANTILEVER_DEFAULTS.levelCount);
    const uprights = Math.max(2, Math.round(lengthMm / 1200));
    return {
        rack_type: 'cantilever',
        length_mm: lengthMm,
        width_mm: 2 * (armMm + stickOutMm),
        height_mm: heightMm,
        bay_count: uprights,
        level_count: levelCount,
        bay_width_mm: armMm,
        level_pitch_mm: levelCount <= 1 ? 400 : (heightMm * 0.8) / (levelCount - 1),
        bay_widths_mm: [],
    };
}

/** Column widths in mm, left to right. Missing or mismatched lists stay equal. */
export function bayWidthsMm(rack) {
    const count = Math.max(1, Math.round(Number(rack?.bay_count) || 1));
    const length = Math.max(count, Number(rack?.length_mm) || count * (Number(rack?.bay_width_mm) || 1000));
    const stored = Array.isArray(rack?.bay_widths_mm) ? rack.bay_widths_mm : [];
    const parsed = stored.map((value) => Number(value));
    if (parsed.length === count && parsed.every((value) => Number.isFinite(value) && value > 0)) {
        return parsed;
    }
    const each = length / count;
    return Array.from({ length: count }, () => each);
}

/** Local positions along the rack, centered, scaled so columns fill the rack length. */
export function baySpans(rack) {
    const widths = bayWidthsMm(rack);
    const sum = widths.reduce((total, width) => total + width, 0) || 1;
    const length = Math.max(1, Number(rack?.length_mm) || sum);
    const scale = length / sum;
    let cursor = -length / 2;
    return widths.map((width) => {
        const sized = width * scale;
        const start = cursor;
        cursor += sized;
        return { width: sized, start, end: cursor, center: start + sized / 2 };
    });
}

/** Keep each column's share when the rack length changes. A new column count starts equal. */
export function widthsForSize(rack, bayCount, lengthMm, { equalize = false } = {}) {
    const count = Math.max(1, Math.round(Number(bayCount) || 1));
    const length = Math.max(count * 200, Number(lengthMm) || 0);
    const stored = bayWidthsMm(rack);
    if (equalize || stored.length !== count) {
        const each = length / count;
        return Array.from({ length: count }, () => each);
    }
    const sum = stored.reduce((total, width) => total + width, 0) || length;
    const scale = length / sum;
    return stored.map((width) => width * scale);
}

export function polygonCentroid(points) {
    if (!Array.isArray(points) || points.length === 0) {
        return { x: 0, y: 0 };
    }
    let area = 0;
    let cx = 0;
    let cy = 0;
    for (let index = 0; index < points.length; index += 1) {
        const current = points[index];
        const next = points[(index + 1) % points.length];
        const cross = current.x * next.y - next.x * current.y;
        area += cross;
        cx += (current.x + next.x) * cross;
        cy += (current.y + next.y) * cross;
    }
    area *= 0.5;
    if (Math.abs(area) < 1e-6) {
        const count = points.length;
        return {
            x: points.reduce((sum, point) => sum + point.x, 0) / count,
            y: points.reduce((sum, point) => sum + point.y, 0) / count,
        };
    }
    return { x: cx / (6 * area), y: cy / (6 * area) };
}

/** Rack box in 3D world units. Plan Y becomes world Z. */
export function rackWorldFrame(rack, scale = 1, offset = { x: 0, z: 0 }) {
    const theta = ((Number(rack?.rotation_deg) || 0) * Math.PI) / 180;
    return {
        cx: (Number(rack?.position_x) || 0) * scale + (offset.x || 0),
        cz: (Number(rack?.position_y) || 0) * scale + (offset.z || 0),
        cos: Math.cos(theta),
        sin: Math.sin(theta),
        halfLength: ((Number(rack?.length_mm) || 0) / 2) * scale,
        halfDepth: ((Number(rack?.width_mm) || 0) / 2) * scale,
        height: Math.max(400, Number(rack?.height_mm) || 2000) * scale,
    };
}

/** Point in the rack's own axes. X runs along the length, Z along the depth. */
export function rackLocalPoint(frame, x, z) {
    const dx = x - frame.cx;
    const dz = z - frame.cz;
    return {
        x: dx * frame.cos - dz * frame.sin,
        z: dx * frame.sin + dz * frame.cos,
    };
}

export function rackWorldPoint(frame, localX, localZ) {
    return {
        x: frame.cx + localX * frame.cos + localZ * frame.sin,
        z: frame.cz - localX * frame.sin + localZ * frame.cos,
    };
}

export function rackCorners(rack) {
    const halfLength = (Number(rack.length_mm) || 0) / 2;
    const halfDepth = (Number(rack.width_mm) || 0) / 2;
    const theta = ((Number(rack.rotation_deg) || 0) * Math.PI) / 180;
    const cos = Math.cos(theta);
    const sin = Math.sin(theta);
    const cx = Number(rack.position_x) || 0;
    const cy = Number(rack.position_y) || 0;
    return [
        [-halfLength, -halfDepth],
        [halfLength, -halfDepth],
        [halfLength, halfDepth],
        [-halfLength, halfDepth],
    ].map(([localX, localZ]) => ({
        x: cx + localX * cos + localZ * sin,
        y: cy - localX * sin + localZ * cos,
    }));
}

export function boundsOfPoints(points) {
    if (!Array.isArray(points) || points.length === 0) return null;
    return points.reduce((box, point) => ({
        minX: Math.min(box.minX, point.x),
        minY: Math.min(box.minY, point.y),
        maxX: Math.max(box.maxX, point.x),
        maxY: Math.max(box.maxY, point.y),
    }), { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity });
}

/** Gaps from the rack's outer edges to the room's outer left, right, top, and bottom. */
export function rackEdgeDistances(rack, roomPoints) {
    const rackBox = boundsOfPoints(rackCorners(rack));
    const roomBox = boundsOfPoints(roomPoints);
    if (!rackBox || !roomBox) return null;
    return {
        left: rackBox.minX - roomBox.minX,
        right: roomBox.maxX - rackBox.maxX,
        top: rackBox.minY - roomBox.minY,
        bottom: roomBox.maxY - rackBox.maxY,
    };
}

export function positionForWallDistance(rack, roomPoints, edge, distanceMm) {
    const distances = rackEdgeDistances(rack, roomPoints);
    const distance = Number(distanceMm);
    if (!distances || !Number.isFinite(distance)) return null;
    const delta = distance - distances[edge];
    const x = Number(rack.position_x) || 0;
    const y = Number(rack.position_y) || 0;
    if (edge === 'left') return { x: x + delta, y };
    if (edge === 'right') return { x: x - delta, y };
    if (edge === 'top') return { x, y: y + delta };
    if (edge === 'bottom') return { x, y: y - delta };
    return null;
}

function overlapAmount(a0, a1, b0, b1) {
    return Math.min(a1, b1) - Math.max(a0, b0);
}

function alongStart(box, alongX) {
    return alongX ? box.minX : box.minY;
}

function alongEnd(box, alongX) {
    return alongX ? box.maxX : box.maxY;
}

function crossOverlap(a, b, alongX) {
    return alongX
        ? overlapAmount(a.minY, a.maxY, b.minY, b.maxY)
        : overlapAmount(a.minX, a.maxX, b.minX, b.maxX);
}

function crossNeed(a, b, alongX) {
    const aSpan = alongX ? a.maxY - a.minY : a.maxX - a.minX;
    const bSpan = alongX ? b.maxY - b.minY : b.maxX - b.minX;
    return Math.min(aSpan, bSpan) * 0.35;
}

function sharesColumn(a, b, alongX) {
    return crossOverlap(a, b, alongX) >= crossNeed(a, b, alongX);
}

/** Gaps between racks that sit in a row or a column, with nothing between them. alongX means the gap runs left to right. */
function immediatePairs(boxes, alongX) {
    const pairs = [];
    boxes.forEach((before) => {
        boxes.forEach((after) => {
            if (before === after) return;
            if (alongEnd(before, alongX) > alongStart(after, alongX)) return;
            if (!sharesColumn(before, after, alongX)) return;
            const gap = alongStart(after, alongX) - alongEnd(before, alongX);
            if (gap < 1) return;
            const blocked = boxes.some((mid) => {
                if (mid === before || mid === after) return false;
                if (!sharesColumn(mid, before, alongX)) return false;
                const midAt = (alongStart(mid, alongX) + alongEnd(mid, alongX)) / 2;
                return midAt > alongEnd(before, alongX) && midAt < alongStart(after, alongX);
            });
            if (blocked) return;
            pairs.push({ before, after, gap });
        });
    });
    return pairs;
}

function nearestNeighbors(moving, boxes, alongX) {
    let before = null;
    let after = null;
    boxes.forEach((box) => {
        if (!sharesColumn(moving, box, alongX)) return;
        const gapBefore = alongStart(moving, alongX) - alongEnd(box, alongX);
        const gapAfter = alongStart(box, alongX) - alongEnd(moving, alongX);
        if (gapBefore >= -1 && (!before || gapBefore < before.gap)) {
            before = { box, gap: Math.max(0, gapBefore) };
        }
        if (gapAfter >= -1 && (!after || gapAfter < after.gap)) {
            after = { box, gap: Math.max(0, gapAfter) };
        }
    });
    return { before, after };
}

function spacingCandidates(moving, boxes, alongX, tolerance) {
    const pairs = immediatePairs(boxes, alongX);
    const { before, after } = nearestNeighbors(moving, boxes, alongX);
    const span = alongEnd(moving, alongX) - alongStart(moving, alongX);
    const found = [];
    const push = (shift, gap) => {
        if (!Number.isFinite(shift) || !Number.isFinite(gap) || gap < 1) return;
        if (Math.abs(shift) > tolerance) return;
        found.push({ shift, gap });
    };
    if (before) {
        pairs.forEach((pair) => {
            const desired = alongEnd(before.box, alongX) + pair.gap;
            push(desired - alongStart(moving, alongX), pair.gap);
        });
    }
    if (after) {
        pairs.forEach((pair) => {
            const desired = alongStart(after.box, alongX) - pair.gap;
            push(desired - alongEnd(moving, alongX), pair.gap);
        });
    }
    if (before && after) {
        const free = alongStart(after.box, alongX) - alongEnd(before.box, alongX) - span;
        if (free >= 1) {
            const desired = alongEnd(before.box, alongX) + free / 2;
            push(desired - alongStart(moving, alongX), free / 2);
        }
    }
    if (found.length === 0) return null;
    found.sort((a, b) => Math.abs(a.shift) - Math.abs(b.shift));
    return found[0];
}

function spacingGuides(moving, boxes, alongX, gap) {
    const guides = [];
    const seen = new Set();
    const add = (before, after) => {
        const actual = alongStart(after, alongX) - alongEnd(before, alongX);
        if (actual < 1 || Math.abs(actual - gap) > 2) return;
        const cross0 = alongX
            ? Math.max(before.minY, after.minY)
            : Math.max(before.minX, after.minX);
        const cross1 = alongX
            ? Math.min(before.maxY, after.maxY)
            : Math.min(before.maxX, after.maxX);
        const at = (cross0 + cross1) / 2;
        const from = alongEnd(before, alongX);
        const to = alongStart(after, alongX);
        const key = `${alongX ? 'x' : 'y'}:${Math.round(at)}:${Math.round(from)}:${Math.round(to)}`;
        if (seen.has(key)) return;
        seen.add(key);
        guides.push(alongX
            ? { kind: 'space', axis: 'y', at, from, to }
            : { kind: 'space', axis: 'x', at, from, to });
    };
    immediatePairs(boxes, alongX).forEach((pair) => add(pair.before, pair.after));
    const { before, after } = nearestNeighbors(moving, boxes, alongX);
    if (before) add(before.box, moving);
    if (after) add(moving, after.box);
    return guides.slice(0, 8);
}

function closestShift(edges, marks, tolerance) {
    let best = null;
    edges.forEach((edge) => {
        marks.forEach((mark) => {
            const gap = Math.abs(mark.at - edge);
            if (gap <= tolerance && (!best || gap < best.gap)) {
                best = { gap, shift: mark.at - edge, at: mark.at, span: mark.span };
            }
        });
    });
    return best;
}

/** Snap a dragged rack when its edge or center lines up with another rack or the room. */
export function alignRackDrag(rack, x, y, others, roomPoints, tolerance) {
    const moving = { ...rack, position_x: x, position_y: y };
    const box = boundsOfPoints(rackCorners(moving));
    if (!box) return { x, y, guides: [] };
    const xMarks = [];
    const yMarks = [];
    const addBox = (other) => {
        const midX = (other.minX + other.maxX) / 2;
        const midY = (other.minY + other.maxY) / 2;
        [other.minX, midX, other.maxX].forEach((at) => xMarks.push({ at, span: other }));
        [other.minY, midY, other.maxY].forEach((at) => yMarks.push({ at, span: other }));
    };
    (others || []).forEach((other) => {
        if (String(other.id) === String(rack.id)) return;
        const otherBox = boundsOfPoints(rackCorners(other));
        if (otherBox) addBox(otherBox);
    });
    const roomBox = boundsOfPoints(roomPoints);
    if (roomBox) addBox(roomBox);

    const otherBoxes = [];
    (others || []).forEach((other) => {
        if (String(other.id) === String(rack.id)) return;
        const otherBox = boundsOfPoints(rackCorners(other));
        if (otherBox) otherBoxes.push(otherBox);
    });
    const xSpace = spacingCandidates(box, otherBoxes, true, tolerance);
    const ySpace = spacingCandidates(box, otherBoxes, false, tolerance);
    const xBest = closestShift([box.minX, (box.minX + box.maxX) / 2, box.maxX], xMarks, tolerance);
    const yBest = closestShift([box.minY, (box.minY + box.maxY) / 2, box.maxY], yMarks, tolerance);
    const useXSpace = xSpace && Math.abs(xSpace.shift) <= (xBest ? Math.abs(xBest.shift) : Infinity);
    const useYSpace = ySpace && Math.abs(ySpace.shift) <= (yBest ? Math.abs(yBest.shift) : Infinity);
    const xShift = useXSpace ? xSpace.shift : (xBest ? xBest.shift : 0);
    const yShift = useYSpace ? ySpace.shift : (yBest ? yBest.shift : 0);
    const snappedX = x + xShift;
    const snappedY = y + yShift;
    const placed = boundsOfPoints(rackCorners({ ...rack, position_x: snappedX, position_y: snappedY })) || box;
    const guides = [];
    if (xBest && Math.abs(xBest.shift - xShift) <= 1.5) {
        guides.push({
            axis: 'x',
            at: xBest.at,
            from: Math.min(placed.minY, xBest.span.minY) - 200,
            to: Math.max(placed.maxY, xBest.span.maxY) + 200,
        });
    }
    if (yBest && Math.abs(yBest.shift - yShift) <= 1.5) {
        guides.push({
            axis: 'y',
            at: yBest.at,
            from: Math.min(placed.minX, yBest.span.minX) - 200,
            to: Math.max(placed.maxX, yBest.span.maxX) + 200,
        });
    }
    if (xSpace && Math.abs(xSpace.shift - xShift) <= 1.5) {
        guides.push(...spacingGuides(placed, otherBoxes, true, xSpace.gap));
    }
    if (ySpace && Math.abs(ySpace.shift - yShift) <= 1.5) {
        guides.push(...spacingGuides(placed, otherBoxes, false, ySpace.gap));
    }
    return { x: snappedX, y: snappedY, guides };
}

export function rackContainsPoint(rack, x, y) {
    const theta = ((Number(rack.rotation_deg) || 0) * Math.PI) / 180;
    const cos = Math.cos(theta);
    const sin = Math.sin(theta);
    const dx = x - (Number(rack.position_x) || 0);
    const dy = y - (Number(rack.position_y) || 0);
    const localX = dx * cos - dy * sin;
    const localZ = dx * sin + dy * cos;
    return Math.abs(localX) <= (Number(rack.length_mm) || 0) / 2
        && Math.abs(localZ) <= (Number(rack.width_mm) || 0) / 2;
}

export function formatMm(mm) {
    const value = Number(mm) || 0;
    if (Math.abs(value) >= 1000) {
        return `${(value / 1000).toFixed(2)} m`;
    }
    return `${Math.round(value)} mm`;
}

export function stockByName(racks) {
    const grouped = new Map();
    (racks || []).forEach((rack) => {
        (rack.items || []).forEach((item) => {
            const name = String(item.name || '').trim();
            if (!name) return;
            const key = name.toLowerCase();
            if (!grouped.has(key)) {
                grouped.set(key, { name, quantity: 0, unit: item.unit || 'pcs', places: [] });
            }
            const row = grouped.get(key);
            row.quantity += Number(item.quantity) || 0;
            row.places.push({ rack, item });
        });
    });
    return [...grouped.values()].sort((a, b) => a.name.localeCompare(b.name));
}

export function pastedNumber(text) {
    const first = String(text || '').replace(/,/g, '').trim().split(/[\r\n\t]/)[0] || '';
    const match = first.match(/-?\d+(\.\d+)?/);
    return match ? match[0] : '';
}

/** Excel rows: name, quantity, unit — or one name per line. */
export function pastedMaterials(text) {
    return String(text || '')
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => {
            const cells = (line.includes('\t') ? line.split('\t') : line.split(','))
                .map((cell) => cell.trim())
                .filter((cell) => cell !== '');
            const name = cells[0] || '';
            let quantity = 0;
            let unit = 'pcs';
            let level = null;
            let bay = null;
            cells.slice(1).forEach((cell) => {
                const numeric = cell.replace(/,/g, '');
                if (/^-?\d+(\.\d+)?$/.test(numeric)) {
                    const value = Number(numeric);
                    if (!quantity) quantity = value;
                    else if (level == null) level = value;
                    else if (bay == null) bay = value;
                } else if (unit === 'pcs') {
                    unit = cell.slice(0, 20);
                }
            });
            return { name, quantity, unit, level, bay };
        })
        .filter((row) => row.name && !/^-?\d+(\.\d+)?$/.test(row.name.replace(/,/g, '')));
}

export function newItemId() {
    if (typeof crypto !== 'undefined' && crypto.randomUUID) {
        return crypto.randomUUID();
    }
    return `item-${Date.now()}-${Math.floor(Math.random() * 1000)}`;
}
