import { baySpans } from './rackSpecs';

function addBox(THREE, group, material, width, height, depth, x, y, z, rotationX = 0) {
    if (width <= 0 || height <= 0 || depth <= 0) return null;
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(width, height, depth), material);
    mesh.position.set(x, y, z);
    if (rotationX) mesh.rotation.x = rotationX;
    mesh.castShadow = false;
    mesh.receiveShadow = false;
    group.add(mesh);
    return mesh;
}

function makeLabelSprite(THREE, text) {
    const canvas = document.createElement('canvas');
    canvas.width = 640;
    canvas.height = 180;
    const context = canvas.getContext('2d');
    context.fillStyle = 'rgba(15, 23, 42, 0.92)';
    context.fillRect(8, 8, 624, 164);
    context.fillStyle = '#ffffff';
    context.font = '600 42px sans-serif';
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    const label = String(text || '').slice(0, 42);
    context.fillText(label, 320, 90);
    const texture = new THREE.CanvasTexture(canvas);
    texture.needsUpdate = true;
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
        map: texture,
        transparent: true,
        depthTest: false,
    }));
    sprite.renderOrder = 30;
    return sprite;
}

/** Custom shelves: level 1 sits just above the floor, and the last level is the top shelf. */
function customShelfY(level, levels, height, beam, scale) {
    const lift = Math.min(height * 0.18, Math.max(beam * 3, 180 * scale));
    const top = Math.max(lift + beam, height - beam);
    if (levels <= 1) return lift;
    const step = (top - lift) / (levels - 1);
    return lift + (level - 1) * step;
}

function rackMetrics(rack, scale) {
    const bays = Math.max(1, Number(rack.bay_count) || 1);
    const levels = Math.max(1, Number(rack.level_count) || 1);
    const length = Math.max(200, Number(rack.length_mm) || 1000) * scale;
    const depth = Math.max(200, Number(rack.width_mm) || 600) * scale;
    const height = Math.max(400, Number(rack.height_mm) || 2000) * scale;
    const pitchMm = Number(rack.level_pitch_mm) || (Number(rack.height_mm) || 2000) / (levels + 1);
    const pitch = Math.max(80 * scale, pitchMm * scale);
    return { bays, levels, length, depth, height, pitch };
}

/**
 * ASRS racks get upright frames, load beams, an aisle rail and a crane mast.
 * Custom racks are open shelving at the length and width the user entered.
 */
export function createWarehouseRackGroup(THREE, rack, {
    scale,
    modelOffset,
    floorY,
    highlighted = false,
    highlightBay = null,
    highlightLevel = null,
    highlightLabel = '',
}) {
    const group = new THREE.Group();
    const isAsrs = rack.rack_type === 'asrs';
    const { bays, levels, length, depth, height, pitch } = rackMetrics(rack, scale);
    const spans = baySpans(rack).map((span) => ({
        width: span.width * scale,
        start: span.start * scale,
        end: span.end * scale,
        center: span.center * scale,
    }));
    const post = Math.max(50 * scale, 0.04);
    const beam = Math.max(45 * scale, 0.035);

    const uprightMat = new THREE.MeshStandardMaterial({
        color: isAsrs ? 0x1b3a4b : 0x4b5563,
        metalness: 0.45,
        roughness: 0.42,
    });
    const beamMat = new THREE.MeshStandardMaterial({
        color: isAsrs ? 0xe07a1f : 0x9ca3af,
        metalness: 0.35,
        roughness: 0.48,
    });
    const deckMat = new THREE.MeshStandardMaterial({
        color: highlighted ? 0xf8fafc : (isAsrs ? 0xc5ced6 : 0xd1d5db),
        metalness: 0.15,
        roughness: 0.62,
    });
    const railMat = new THREE.MeshStandardMaterial({
        color: 0xf2c14e,
        metalness: 0.4,
        roughness: 0.4,
    });
    const slotMat = new THREE.MeshStandardMaterial({
        color: 0xfbbf24,
        emissive: 0xf59e0b,
        emissiveIntensity: 0.45,
        transparent: true,
        opacity: 0.85,
        metalness: 0.1,
        roughness: 0.4,
    });

    const uprightXs = spans.length
        ? [spans[0].start, ...spans.map((span) => span.end)]
        : [-length / 2, length / 2];
    const isCantilever = rack.rack_type === 'cantilever';
    if (isCantilever) {
        const arm = Math.min(depth / 2, Math.max(80 * scale, (Number(rack.bay_width_mm) || depth / 4) * scale));
        const yellow = new THREE.MeshStandardMaterial({ color: 0xeab308, metalness: 0.45, roughness: 0.4 });
        const pieceMat = new THREE.MeshStandardMaterial({
            color: 0x94a3b8,
            transparent: true,
            opacity: 0.35,
            metalness: 0.2,
            roughness: 0.6,
        });
        uprightXs.forEach((x) => {
            addBox(THREE, group, yellow, post * 1.4, height, post * 1.4, x, height / 2, 0);
        });
        for (let level = 1; level <= levels; level += 1) {
            const y = customShelfY(level, levels, height, beam, scale);
            const armH = beam * 0.7;
            uprightXs.forEach((x) => {
                addBox(THREE, group, yellow, post * 2.2, armH, arm, x, y, arm / 2);
                addBox(THREE, group, yellow, post * 2.2, armH, arm, x, y, -arm / 2);
            });
            if (depth / 2 > arm + 20 * scale) {
                const stick = depth / 2 - arm;
                const plankH = Math.max(beam * 0.35, 8 * scale);
                const plankY = y + armH / 2 + plankH / 2;
                addBox(THREE, group, pieceMat, length * 0.92, plankH, stick, 0, plankY, arm + stick / 2);
                addBox(THREE, group, pieceMat, length * 0.92, plankH, stick, 0, plankY, -(arm + stick / 2));
            }
        }
    } else {
    uprightXs.forEach((x) => {
        [-depth / 2 + post / 2, depth / 2 - post / 2].forEach((z) => {
            addBox(THREE, group, uprightMat, post, height, post, x, height / 2, z);
        });
        if (isAsrs) {
            const xBrace = x;
            const z0 = -depth / 2 + post;
            const z1 = depth / 2 - post;
            const span = Math.hypot(z1 - z0, height * 0.72);
            const angle = Math.atan2(z1 - z0, height * 0.72);
            addBox(
                THREE,
                group,
                uprightMat,
                post * 0.45,
                span,
                post * 0.35,
                xBrace,
                height * 0.36,
                0,
                angle,
            );
        }
    });

    const shelfCount = levels;
    for (let level = 1; level <= shelfCount; level += 1) {
        const y = isAsrs
            ? Math.min(height - beam, level * pitch)
            : customShelfY(level, levels, height, beam, scale);
        if (y <= beam * 0.4) continue;
        addBox(THREE, group, beamMat, length, beam * 0.7, beam, 0, y, -depth / 2 + beam / 2);
        addBox(THREE, group, beamMat, length, beam * 0.7, beam, 0, y, depth / 2 - beam / 2);
        spans.forEach((span) => {
            const deckDepth = isAsrs ? depth * 0.78 : depth * 0.9;
            const deckY = y + beam * 0.45;
            addBox(
                THREE,
                group,
                deckMat,
                span.width * 0.86,
                Math.max(12 * scale, 0.012),
                deckDepth,
                span.center,
                deckY,
                0,
            );
        });
    }

    if (isAsrs) {
        const aisleZ = depth / 2 + 220 * scale;
        addBox(THREE, group, railMat, length, 40 * scale, 50 * scale, 0, 40 * scale, aisleZ);
        addBox(THREE, group, railMat, length, 40 * scale, 50 * scale, 0, height - 30 * scale, aisleZ);
        const bayIndex = Math.min(
            spans.length,
            Math.max(1, Number(highlightBay) || Math.ceil(spans.length / 2)),
        ) - 1;
        const mastSpan = spans[bayIndex] || { center: 0, width: length / bays };
        const mastX = mastSpan.center;
        addBox(THREE, group, uprightMat, 70 * scale, height, 90 * scale, mastX, height / 2, aisleZ);
        const carriageLevel = Math.min(levels, Math.max(1, Number(highlightLevel) || Math.ceil(levels / 2)));
        const carriageY = Math.min(height - beam * 2, carriageLevel * pitch);
        addBox(THREE, group, beamMat, mastSpan.width * 0.55, 70 * scale, 160 * scale, mastX, carriageY, aisleZ - 20 * scale);
    }

    if (highlighted) {
        const bayIndex = Math.min(spans.length, Math.max(1, Number(highlightBay) || 1)) - 1;
        const slotSpan = spans[bayIndex] || { center: 0, width: length / bays };
        const levelIndex = Math.min(levels, Math.max(1, Number(highlightLevel) || 1));
        const slotX = slotSpan.center;
        const shelfY = isAsrs
            ? Math.min(height - beam, levelIndex * pitch)
            : customShelfY(levelIndex, levels, height, beam, scale);
        const deckY = shelfY + beam * 0.45;
        const above = levelIndex < levels
            ? (isAsrs
                ? Math.min(height - beam, (levelIndex + 1) * pitch)
                : customShelfY(levelIndex + 1, levels, height, beam, scale))
            : deckY + 220 * scale;
        const slotHeight = Math.min(Math.max(70 * scale, (above - deckY) * 0.42), 220 * scale);
        const slotY = deckY + slotHeight / 2;
        addBox(THREE, group, slotMat, slotSpan.width * 0.72, slotHeight, depth * 0.62, slotX, slotY, 0);
        const marker = addBox(THREE, group, slotMat, 160 * scale, 220 * scale, 160 * scale, slotX, height + 180 * scale, 0);
        if (marker) marker.rotation.y = Math.PI / 4;
        const sprite = makeLabelSprite(THREE, highlightLabel || rack.name || 'Rack');
        sprite.position.set(0, height + Math.max(0.6, 420 * scale), 0);
        sprite.scale.set(Math.max(length * 0.55, 3.2), Math.max(length * 0.16, 0.9), 1);
        group.add(sprite);
    }
    }

    const theta = ((Number(rack.rotation_deg) || 0) * Math.PI) / 180;
    group.position.set(
        (Number(rack.position_x) || 0) * scale + modelOffset.x,
        floorY,
        (Number(rack.position_y) || 0) * scale + modelOffset.z,
    );
    group.rotation.y = theta;
    group.name = `warehouse_rack_${rack.id}`;
    group.userData = {
        isRack: true,
        rackId: rack.id,
        rackName: rack.name,
    };
    return group;
}
