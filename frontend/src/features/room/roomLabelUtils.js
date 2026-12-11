import { formatRoomHeightLabel } from './roomHeightUtils';
import {
    formatRoomTemperatureLabel,
    shouldShowRoomTemperature,
} from './roomTemperatureUtils';

export const isRoomTemperatureRange = (room) => {
    const min = room?.temperature_min ?? room?.temperature;
    const max = room?.temperature_max ?? room?.temperature;
    return min != null && max != null && Number(min) !== Number(max);
};

/**
 * Build room label lines for canvas / export display.
 * Temperature ranges use three rows: name, temperature, external height.
 * Single temperatures keep the existing compact layout.
 */
export const buildRoomLabelLines = (room) => {
    const name = room?.room_name || 'Unnamed Room';
    const temperature = shouldShowRoomTemperature(room)
        ? formatRoomTemperatureLabel(room)
        : '';
    const height = formatRoomHeightLabel(room);

    if (temperature && isRoomTemperatureRange(room)) {
        return [name, temperature, height];
    }

    const lines = [];
    if (temperature) {
        if (name.length > 15) {
            lines.push(name);
            lines.push(temperature);
        } else {
            lines.push(`${name} ${temperature}`);
        }
    } else {
        lines.push(name);
    }
    lines.push(height);
    return lines;
};

function wallId(entry) {
    if (entry == null) return null;
    if (typeof entry === 'object') return entry.id ?? null;
    return entry;
}

/**
 * Plan callout for a room.
 * Top: ceiling thickness. Middle: wall thickness. Bottom: floor thickness x layers, or NIL.
 */
export function buildRoomSpecMark(room, walls = []) {
    const ceilingValue = Number(room?.ceiling_thickness);
    const ceiling = room?.exclude_from_ceiling || !(ceilingValue > 0)
        ? 'NIL'
        : String(Math.round(ceilingValue));

    const wanted = new Set(
        (Array.isArray(room?.walls) ? room.walls : [])
            .map(wallId)
            .filter((id) => id != null)
            .map((id) => String(id))
    );
    const thicknesses = [];
    const consider = (wall) => {
        if (!wall || !wanted.has(String(wall.id))) return;
        const thickness = Number(wall.thickness);
        if (thickness > 0) thicknesses.push(Math.round(thickness));
    };
    (Array.isArray(walls) ? walls : []).forEach(consider);
    (Array.isArray(room?.walls) ? room.walls : []).forEach((entry) => {
        if (entry && typeof entry === 'object') consider(entry);
    });

    let wall = '—';
    if (thicknesses.length > 0) {
        const counts = new Map();
        thicknesses.forEach((value) => counts.set(value, (counts.get(value) || 0) + 1));
        let best = thicknesses[0];
        let bestCount = 0;
        counts.forEach((count, value) => {
            if (count > bestCount || (count === bestCount && value > best)) {
                best = value;
                bestCount = count;
            }
        });
        wall = String(best);
    }

    const floorType = String(room?.floor_type || '').trim().toLowerCase();
    const floorThickness = Number(room?.floor_thickness);
    const layers = Math.max(1, Math.round(Number(room?.floor_layers) || 1));
    const floor = floorType === 'none' || !(floorThickness > 0)
        ? 'NIL'
        : `${Math.round(floorThickness)}x${layers}`;

    return { ceiling, wall, floor };
}

/** Callout size relative to the room-label font. Width tracks the text; there is no minimum. */
export function roomSpecMarkMetrics(fontSize) {
    const width = Math.max(0, Number(fontSize) || 0) * 2.45;
    const height = width * 1.2;
    return { width, height };
}
