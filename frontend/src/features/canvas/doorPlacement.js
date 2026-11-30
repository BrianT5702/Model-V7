// Door anchor geometry: exterior installs on outer face (line1), interior on inner face (line2).

function getWallLines(wall) {
    const line1 = wall._line1 || [
        { x: wall.start_x, y: wall.start_y },
        { x: wall.end_x, y: wall.end_y },
    ];
    const line2 = wall._line2 || line1;
    return { line1, line2 };
}

export function resolveDoorPlacement(wall, door) {
    const { line1, line2 } = getWallLines(wall);

    const wallDx = (wall.end_x || 0) - (wall.start_x || 0);
    const wallDy = (wall.end_y || 0) - (wall.start_y || 0);
    const wallLength = Math.hypot(wallDx, wallDy) || 1;
    const doorWidth = Number(door.width) || 0;
    const slashLength =
        door.door_type === 'swing' || door.door_type === 'dock' || door.door_type === 'sectional'
            ? doorWidth
            : doorWidth * 0.85;

    // Keep the full door opening on the wall (half opening width + small end gap)
    const halfWidthRatio = doorWidth > 0 ? doorWidth / 2 / wallLength : 0;
    const gapRatio = Math.min(200 / wallLength, Math.max(0, 0.5 - halfWidthRatio));
    const rawPos = Number(door.position_x);
    const position = Number.isFinite(rawPos) ? rawPos : 0.5;
    const clampedPosition = Math.min(
        Math.max(position, halfWidthRatio + gapRatio),
        1 - halfWidthRatio - gapRatio
    );

    // Position along the geometric wall centerline (not shortened/extended face lines)
    const centerX = (wall.start_x || 0) + wallDx * clampedPosition;
    const centerY = (wall.start_y || 0) + wallDy * clampedPosition;

    const isInterior = door.side === 'interior';
    const attachLine = isInterior ? line2 : line1;

    // Offset from centerline onto the attach face (interior/exterior)
    const wallMidX = ((wall.start_x || 0) + (wall.end_x || 0)) / 2;
    const wallMidY = ((wall.start_y || 0) + (wall.end_y || 0)) / 2;
    const attachMidX = (attachLine[0].x + attachLine[1].x) / 2;
    const attachMidY = (attachLine[0].y + attachLine[1].y) / 2;
    const doorCenterX = centerX + (attachMidX - wallMidX);
    const doorCenterY = centerY + (attachMidY - wallMidY);

    const angle = Math.atan2(wallDy, wallDx);

    const m1x = (line1[0].x + line1[1].x) / 2;
    const m1y = (line1[0].y + line1[1].y) / 2;
    const m2x = (line2[0].x + line2[1].x) / 2;
    const m2y = (line2[0].y + line2[1].y) / 2;
    let interiorDirX = m2x - m1x;
    let interiorDirY = m2y - m1y;
    const interiorLen = Math.hypot(interiorDirX, interiorDirY);
    if (interiorLen > 1e-6) {
        interiorDirX /= interiorLen;
        interiorDirY /= interiorLen;
    } else {
        interiorDirX = 0;
        interiorDirY = 1;
    }

    const localYWorldX = -Math.sin(angle);
    const localYWorldY = Math.cos(angle);
    const dot = localYWorldX * interiorDirX + localYWorldY * interiorDirY;
    const ySign = dot >= 0 ? 1 : -1;

    return {
        doorCenterX,
        doorCenterY,
        angle,
        ySign,
        clampedPosition,
        slashLength,
        slashHalf: door.door_type !== 'dock' ? slashLength / 2 : 0,
        isInterior,
    };
}

/**
 * Sectional door plan symbol, in door-local millimetres.
 * The leaf is the full opening wide and hangs off the install face.
 * Cyan header brackets sit on the wall-side corners; green rollers sit on the free corners.
 */
export function getSectionalPlanSymbol(door, isInterior) {
    const width = Math.max(0, Number(door?.width) || 0);
    const depth = Math.max(200, Math.min(width * 0.32, 480));
    const bracket = Math.max(64, Math.min(depth * 0.34, 120));
    const rollerR = bracket * 0.48;
    const yFree = isInterior ? depth : -depth;
    const intoWall = isInterior ? -1 : 1;
    const freeShift = isInterior ? 1 : -1;
    const left = -width / 2;
    const right = width / 2;
    const brackets = [-1, 1].map((outward) => {
        const cx = (outward < 0 ? left : right) + outward * bracket * 0.12;
        const cy = intoWall * bracket * 0.12;
        return { cx, cy, size: bracket };
    });
    const rollers = [-1, 1].map((outward) => {
        const cx = (outward < 0 ? left : right) + outward * rollerR * 0.2;
        const cy = yFree + freeShift * rollerR * 0.2;
        return { cx, cy, r: rollerR };
    });
    const pad = Math.max(bracket, rollerR) * 0.65;
    return {
        width,
        depth,
        bracket,
        rollerR,
        left,
        right,
        yWall: 0,
        yFree,
        brackets,
        rollers,
        hit: {
            halfX: width / 2 + pad,
            minY: Math.min(0, yFree) - pad,
            maxY: Math.max(0, yFree) + pad,
        },
    };
}

/** Slide panel sits on the room side when interior, exterior side when exterior. */
export function getSlidePanelYOffset(placement, wallThickness) {
    return placement.isInterior ? wallThickness : -wallThickness;
}

/**
 * Slide leaves in door-local millimetres.
 * A double door is two equal rectangles that meet at the center.
 * Together they match the opening hatch (85% of the door width).
 */
export function getSlidePlanLeaves(door) {
    const doorWidth = Math.max(0, Number(door?.width) || 0);
    const symbolLength = doorWidth * 0.85;
    const isDouble = String(door?.configuration || '').toLowerCase().includes('double');
    if (!isDouble) {
        return [{
            centerX: 0,
            length: symbolLength,
            direction: door?.slide_direction || 'right',
        }];
    }
    const length = symbolLength / 2;
    return [
        { centerX: -length / 2, length, direction: 'left' },
        { centerX: length / 2, length, direction: 'right' },
    ];
}

/**
 * Slide-direction arrow in panel-local millimetres (origin at the leaf center).
 * Shaft plus a filled triangular head. The head stays inside the leaf length.
 */
export function getSlideArrowShape(panelLength, thickness, panelYOffset, isDouble, direction) {
    const dir = direction === 'right' ? 1 : -1;
    const length = Math.max(0, Number(panelLength) || 0);
    const depth = Math.max(1, Number(thickness) || 1);
    const shaft = length * 0.68;
    const head = Math.min(shaft * 0.22, depth * 0.9);
    const wing = head * 0.5;
    const y = isDouble ? depth * 1.15 : (Number(panelYOffset) || 0) * 2;
    const tipX = dir * (shaft / 2);
    const tailX = -dir * (shaft / 2);
    const baseX = tipX - dir * head;
    return {
        tail: { x: tailX, y },
        base: { x: baseX, y },
        tip: { x: tipX, y },
        wing1: { x: baseX, y: y - wing },
        wing2: { x: baseX, y: y + wing },
    };
}

export function worldToDoorLocal(worldX, worldY, placement) {
    const { doorCenterX, doorCenterY, angle, ySign } = placement;
    const dx = worldX - doorCenterX;
    const dy = worldY - doorCenterY;
    const cosA = Math.cos(-angle);
    const sinA = Math.sin(-angle);
    const rx = cosA * dx - sinA * dy;
    const ry = sinA * dx + cosA * dy;
    return { x: rx, y: ry / ySign };
}

/** Door mark radius in plan millimetres. Screen size is this times the canvas scale. */
export const DOOR_TAG_RADIUS_MM = 280;

function storedLabelOffset(door) {
    const stored = door?.label_offset;
    const x = Number(stored?.x);
    const y = Number(stored?.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return { x, y };
}

/** Offset from the door center in door-local millimetres. Dragging stores this on the door. */
export function getDoorTagLocalOffset(door, wall, placement) {
    const stored = storedLabelOffset(door);
    if (stored) return stored;

    const wallThickness = Number(wall?.thickness) || 100;
    const half = placement?.slashHalf || (Number(door?.width) || 900) / 2;
    const side = placement?.isInterior ? -1 : 1;
    return {
        x: half + 80,
        y: side * (wallThickness * 0.5 + DOOR_TAG_RADIUS_MM * 0.65),
    };
}

export function getDoorTagModelPoint(door, wall, placement) {
    const local = getDoorTagLocalOffset(door, wall, placement);
    return doorLocalToWorld(local.x, local.y, placement);
}

export function doorLocalToWorld(localX, localY, placement, options = {}) {
    let ly = localY;
    if (options.swingInteriorFlip && placement.isInterior) {
        ly = -ly;
    }
    const { doorCenterX, doorCenterY, angle, ySign } = placement;
    const scaledY = ly * ySign;
    const cosA = Math.cos(angle);
    const sinA = Math.sin(angle);
    return {
        x: doorCenterX + cosA * localX - sinA * scaledY,
        y: doorCenterY + sinA * localX + cosA * scaledY,
    };
}

function wallWithOffsetLines(wall, wallLinesMap) {
    if (wall._line1 && wall._line2) return wall;
    const wallData = wallLinesMap?.get(wall.id);
    if (!wallData?.line1 || !wallData?.line2) return wall;
    return { ...wall, _line1: wallData.line1, _line2: wallData.line2 };
}

function modelPointToScreen(x, y, scaleFactor, offsetX, offsetY) {
    return { x: x * scaleFactor + offsetX, y: y * scaleFactor + offsetY };
}

function boundsFromModelPoints(points, scaleFactor, offsetX, offsetY, paddingPx = 10) {
    if (!points.length) return null;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const p of points) {
        const screen = modelPointToScreen(p.x, p.y, scaleFactor, offsetX, offsetY);
        minX = Math.min(minX, screen.x);
        minY = Math.min(minY, screen.y);
        maxX = Math.max(maxX, screen.x);
        maxY = Math.max(maxY, screen.y);
    }
    return {
        x: minX - paddingPx,
        y: minY - paddingPx,
        width: maxX - minX + paddingPx * 2,
        height: maxY - minY + paddingPx * 2,
        type: 'door_obstacle',
    };
}

function wallIdMatchesDoor(wallId, doorRef) {
    if (wallId == null || doorRef == null) return false;
    if (typeof doorRef === 'object') {
        return wallIdMatchesDoor(wallId, doorRef.id ?? doorRef.pk);
    }
    return String(wallId) === String(doorRef);
}

export function findWallForDoor(walls, door) {
    if (!Array.isArray(walls) || !door) return null;
    return (
        walls.find(
            (w) =>
                wallIdMatchesDoor(w.id, door.linked_wall) ||
                wallIdMatchesDoor(w.id, door.wall_id) ||
                wallIdMatchesDoor(w.id, door.wall)
        ) || null
    );
}

function collectDoorSymbolPoints(door, wall, placement) {
    const points = [];
    const { slashHalf, isInterior } = placement;
    const wallThickness = wall.thickness || 100;
    const addLocal = (localX, localY, options = {}) => {
        points.push(doorLocalToWorld(localX, localY, placement, options));
    };

    // Wall opening only (hatch). Keep this tight so the number can sit beside the
    // door instead of being treated as having no slot and disappearing.
    const openingHalf = Math.max(slashHalf, (Number(door.width) || 0) / 2);
    const hatchBleed = wallThickness * 0.35;
    addLocal(-openingHalf, -hatchBleed);
    addLocal(openingHalf, -hatchBleed);
    addLocal(openingHalf, wallThickness);
    addLocal(-openingHalf, wallThickness);

    if (door.door_type === 'dock') {
        const rectWidth = door.width * 0.6;
        const rectHeight = door.width * 0.6 + 300;
        const rectY = isInterior ? 0 : -rectHeight;
        addLocal(-rectWidth / 2, rectY);
        addLocal(rectWidth / 2, rectY);
        addLocal(rectWidth / 2, rectY + rectHeight);
        addLocal(-rectWidth / 2, rectY + rectHeight);
        const dockTag = getDoorTagModelPoint(door, wall, placement);
        points.push(
            { x: dockTag.x - DOOR_TAG_RADIUS_MM, y: dockTag.y - DOOR_TAG_RADIUS_MM },
            { x: dockTag.x + DOOR_TAG_RADIUS_MM, y: dockTag.y + DOOR_TAG_RADIUS_MM }
        );
        return points;
    }

    if (door.door_type === 'sectional') {
        const sym = getSectionalPlanSymbol(door, isInterior);
        addLocal(sym.left, sym.yWall);
        addLocal(sym.right, sym.yWall);
        addLocal(sym.right, sym.yFree);
        addLocal(sym.left, sym.yFree);
        sym.brackets.forEach((item) => {
            const half = item.size / 2;
            addLocal(item.cx - half, item.cy - half);
            addLocal(item.cx + half, item.cy + half);
        });
        sym.rollers.forEach((item) => {
            addLocal(item.cx - item.r, item.cy - item.r);
            addLocal(item.cx + item.r, item.cy + item.r);
        });
        const tag = getDoorTagModelPoint(door, wall, placement);
        points.push(
            { x: tag.x - DOOR_TAG_RADIUS_MM, y: tag.y - DOOR_TAG_RADIUS_MM },
            { x: tag.x + DOOR_TAG_RADIUS_MM, y: tag.y + DOOR_TAG_RADIUS_MM }
        );
        return points;
    }

    const slashLen = wallThickness * 0.6;
    const slashAngle = Math.PI / 4;
    const numSlashes = Math.max(2, 4);
    for (let i = 0; i < numSlashes; i++) {
        const t = numSlashes === 1 ? 0.5 : i / (numSlashes - 1);
        const px = -slashHalf + slashHalf * 2 * t;
        addLocal(px - Math.cos(slashAngle) * slashLen / 2, -Math.sin(slashAngle) * slashLen / 2);
        addLocal(px + Math.cos(slashAngle) * slashLen / 2, Math.sin(slashAngle) * slashLen / 2);
    }

    if (door.door_type === 'slide') {
        const panelYOffset = getSlidePanelYOffset(placement, wallThickness);
        for (const leaf of getSlidePlanLeaves(door)) {
            addLocal(leaf.centerX - leaf.length / 2, panelYOffset - wallThickness / 2);
            addLocal(leaf.centerX + leaf.length / 2, panelYOffset - wallThickness / 2);
            addLocal(leaf.centerX + leaf.length / 2, panelYOffset + wallThickness / 2);
            addLocal(leaf.centerX - leaf.length / 2, panelYOffset + wallThickness / 2);
        }
    } else if (door.door_type === 'swing') {
        const isDoubleSwing = String(door.configuration || '').includes('double');
        const radius = door.width / (isDoubleSwing ? 2 : 1);
        const swingFlip = { swingInteriorFlip: isInterior };
        const panels =
            isDoubleSwing
                ? [
                      { hingeOffset: -slashHalf, direction: 'left' },
                      { hingeOffset: slashHalf, direction: 'right' },
                  ]
                : [
                      {
                          hingeOffset: door.swing_direction === 'right' ? slashHalf : -slashHalf,
                          direction: door.swing_direction,
                      },
                  ];
        for (const { hingeOffset, direction } of panels) {
            const isRight = direction === 'right';
            const arcStart = isRight ? Math.PI : 0;
            const arcEnd = isRight ? Math.PI * 1.5 : -Math.PI * 0.5;
            addLocal(hingeOffset, 0, swingFlip);
            for (let step = 0; step <= 8; step++) {
                const t = step / 8;
                const ang = arcStart + (arcEnd - arcStart) * t;
                addLocal(hingeOffset + Math.cos(ang) * radius, Math.sin(ang) * radius, swingFlip);
            }
        }
    }

    const tag = getDoorTagModelPoint(door, wall, placement);
    points.push(
        { x: tag.x - DOOR_TAG_RADIUS_MM, y: tag.y - DOOR_TAG_RADIUS_MM },
        { x: tag.x + DOOR_TAG_RADIUS_MM, y: tag.y + DOOR_TAG_RADIUS_MM }
    );

    return points;
}

/** Screen-space label obstacles so dimension text avoids door symbols. */
export function buildDoorLabelObstacles(doors, walls, scaleFactor, offsetX, offsetY, wallLinesMap = null) {
    if (!Array.isArray(doors) || doors.length === 0) return [];

    const obstacles = [];
    for (const door of doors) {
        const wall = findWallForDoor(walls, door);
        if (!wall) continue;
        const wallWithLines = wallWithOffsetLines(wall, wallLinesMap);
        const placement = resolveDoorPlacement(wallWithLines, door);
        const points = collectDoorSymbolPoints(door, wallWithLines, placement);
        const bounds = boundsFromModelPoints(points, scaleFactor, offsetX, offsetY, 10);
        if (bounds) obstacles.push(bounds);
    }
    return obstacles;
}
