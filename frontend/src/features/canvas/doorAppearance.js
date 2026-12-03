// Cold-room door drawing, matching the virtual-tour doors:
// an insulated frame around the opening, a foam leaf in an aluminium
// casing rail, and the hardware on that leaf (kick, lock, hinges, or
// the sliding edge gear and track). Sizes follow each project's door.

import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';

export function createDoorLook(THREE) {
  const M = (params) => new THREE.MeshStandardMaterial(params);
  return {
    white: M({ color: 0xf4f5f6, roughness: 0.42, metalness: 0.18 }),
    leaf: M({ color: 0xf3f1ec, roughness: 0.38, metalness: 0.28, envMapIntensity: 0.42 }),
    alu: M({ color: 0xd5dce4, roughness: 0.22, metalness: 0.88 }),
    steel: M({ color: 0xb7bcc2, roughness: 0.26, metalness: 0.88 }),
    black: M({ color: 0x1b1e23, roughness: 0.42, metalness: 0.4 }),
    brass: M({ color: 0xc6a15b, roughness: 0.35, metalness: 0.82 }),
    gasket: M({ color: 0x2a2e32, roughness: 0.92, metalness: 0 }),
    foam: M({ color: 0xc7a06e, roughness: 0.95, metalness: 0 }),
    beige: M({ color: 0xf1eee8, roughness: 0.42, metalness: 0.22, envMapIntensity: 0.36 }),
    galv: M({ color: 0xb4bbc1, roughness: 0.38, metalness: 0.85 }),
    spring: M({ color: 0xd8dde2, roughness: 0.25, metalness: 0.95 }),
    glass: new THREE.MeshPhysicalMaterial({
      color: 0xd8e2ea,
      roughness: 0.06,
      metalness: 0.04,
      transparent: true,
      opacity: 0.45,
      envMapIntensity: 1.1,
      transmission: 0.2,
      thickness: 0.06,
      ior: 1.45,
      side: THREE.DoubleSide,
    }),
  };
}

function mm(scale, value) {
  return (Number(value) || 0) * scale;
}

function addBox(THREE, parent, material, sx, sy, sz, x, y, z) {
  if (!(sx > 0.004 && sy > 0.004 && sz > 0.004)) return null;
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), material);
  mesh.position.set(x, y, z);
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.userData.isDoorHardware = true;
  parent.add(mesh);
  return mesh;
}

function addCyl(THREE, parent, material, radius, height, x, y, z, rotX = 0, rotZ = 0, segments = 12) {
  if (!(radius > 0.002 && height > 0.004)) return null;
  const mesh = new THREE.Mesh(new THREE.CylinderGeometry(radius, radius, height, segments), material);
  mesh.position.set(x, y, z);
  mesh.rotation.x = rotX;
  mesh.rotation.z = rotZ;
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.userData.isDoorHardware = true;
  parent.add(mesh);
  return mesh;
}

function subtractSpans(left, right, holes) {
  let spans = [{ left, right }];
  holes.forEach((hole) => {
    const next = [];
    spans.forEach((span) => {
      const holeLeft = Math.max(hole.left, span.left);
      const holeRight = Math.min(hole.right, span.right);
      if (holeRight - holeLeft <= 0.008) {
        next.push(span);
        return;
      }
      if (holeLeft - span.left > 0.008) next.push({ left: span.left, right: holeLeft });
      if (span.right - holeRight > 0.008) next.push({ left: holeRight, right: span.right });
    });
    spans = next;
  });
  return spans;
}

function windowRects(windows, width, height, scale) {
  return (windows || []).map((window) => {
    const ww = Math.max(0, Number(window.width) || 0) * scale;
    const hh = Math.max(0, Number(window.height) || 0) * scale;
    const px = Number(window.position_x);
    const py = Number(window.position_y);
    const cx = ((Number.isFinite(px) ? px : 0.5) - 0.5) * width;
    const cy = ((Number.isFinite(py) ? py : 0.5) - 0.5) * height;
    return {
      left: cx - ww / 2,
      right: cx + ww / 2,
      bottom: cy - hh / 2,
      top: cy + hh / 2,
      cx,
      cy,
    };
  }).filter((rect) => rect.right - rect.left > 0.04 && rect.top - rect.bottom > 0.04);
}

/** Clip authored windows (0–1 across the whole door) onto one leaf. */
export function leafLocalWindows(windows, fullW, leafCenterX, leafW, scale) {
  if (!(fullW > 0.05 && leafW > 0.05)) return [];
  const limit = leafW / 2 - mm(scale, 36);
  if (limit <= mm(scale, 20)) return [];
  const out = [];
  (windows || []).forEach((window) => {
    const ww = Math.max(0, Number(window.width) || 0) * scale;
    const hh = Math.max(0, Number(window.height) || 0) * scale;
    if (ww < 0.04 || hh < 0.04) return;
    const cx = ((Number(window.position_x) || 0.5) - 0.5) * fullW;
    const local = cx - leafCenterX;
    const left = Math.max(local - ww / 2, -limit);
    const right = Math.min(local + ww / 2, limit);
    if (right - left < mm(scale, 40)) return;
    const clipped = right - left;
    const center = (left + right) / 2;
    out.push({
      ...window,
      position_x: center / leafW + 0.5,
      width: clipped / scale,
    });
  });
  return out;
}

function addSlabWithOpenings(THREE, parent, material, width, height, depth, rects, z) {
  const x0 = -width / 2;
  const x1 = width / 2;
  const y0 = -height / 2;
  const y1 = height / 2;
  const cuts = rects || [];
  if (!cuts.length) {
    addBox(THREE, parent, material, width, height, depth, 0, 0, z);
    return;
  }
  const ys = [y0, y1];
  cuts.forEach((rect) => {
    ys.push(Math.max(y0, Math.min(y1, rect.bottom)));
    ys.push(Math.max(y0, Math.min(y1, rect.top)));
  });
  ys.sort((a, b) => a - b);
  for (let i = 0; i < ys.length - 1; i += 1) {
    const b0 = ys[i];
    const b1 = ys[i + 1];
    if (b1 - b0 <= 0.012) continue;
    const mid = (b0 + b1) / 2;
    const holes = cuts
      .filter((rect) => rect.bottom < mid - 0.001 && rect.top > mid + 0.001)
      .map((rect) => ({ left: rect.left, right: rect.right }));
    subtractSpans(x0, x1, holes).forEach((span) => {
      const spanW = span.right - span.left;
      if (spanW <= 0.012) return;
      addBox(THREE, parent, material, spanW, b1 - b0, depth, (span.left + span.right) / 2, mid, z);
    });
  }
}

function addGlazing(THREE, look, parent, rects, scale, z) {
  const lining = mm(scale, 22);
  rects.forEach((rect) => {
    const ww = rect.right - rect.left;
    const hh = rect.top - rect.bottom;
    const glassW = Math.max(0.02, ww - lining * 2);
    const glassH = Math.max(0.02, hh - lining * 2);
    const glass = new THREE.Mesh(new THREE.BoxGeometry(glassW, glassH, mm(scale, 10)), look.glass);
    glass.position.set(rect.cx, rect.cy, z);
    glass.userData.isDoorGlass = true;
    glass.renderOrder = 2;
    parent.add(glass);
    const frameT = mm(scale, 10);
    const faceZ = z + frameT * 0.2;
    addBox(THREE, parent, look.black, ww, lining, frameT, rect.cx, rect.top - lining / 2, faceZ);
    addBox(THREE, parent, look.black, ww, lining, frameT, rect.cx, rect.bottom + lining / 2, faceZ);
    const innerH = Math.max(0.01, hh - lining * 2);
    addBox(THREE, parent, look.black, lining, innerH, frameT, rect.left + lining / 2, rect.cy, faceZ);
    addBox(THREE, parent, look.black, lining, innerH, frameT, rect.right - lining / 2, rect.cy, faceZ);
  });
}

function railChannel(THREE, length, railW, axis, outerSign, metal, railDepth, front) {
  const group = new THREE.Group();
  const wall = Math.min(railW * 0.16, Math.max(railDepth * 0.2, 0.008));
  const lip = railW / 2 - wall / 2;
  const backT = Math.max(0.006, Math.min(wall, railDepth * 0.22));
  if (axis === 'y') {
    const back = addBox(THREE, group, metal, railW, length, backT, 0, 0, -front * railDepth * 0.32);
    const outer = addBox(THREE, group, metal, wall, length, railDepth, outerSign * lip, 0, front * railDepth * 0.04);
    const inner = addBox(THREE, group, metal, wall, length, railDepth * 0.7, -outerSign * lip, 0, -front * railDepth * 0.06);
    if (back) group.add(back);
    if (outer) group.add(outer);
    if (inner) group.add(inner);
  } else {
    const back = addBox(THREE, group, metal, length, railW, backT, 0, 0, -front * railDepth * 0.32);
    const outer = addBox(THREE, group, metal, length, wall, railDepth, 0, outerSign * lip, front * railDepth * 0.04);
    const inner = addBox(THREE, group, metal, length, wall, railDepth * 0.7, 0, -outerSign * lip, -front * railDepth * 0.06);
    if (back) group.add(back);
    if (outer) group.add(outer);
    if (inner) group.add(inner);
  }
  return group;
}

function addRivets(THREE, parent, material, points, scale) {
  if (!points.length) return;
  const geo = new THREE.CylinderGeometry(mm(scale, 7), mm(scale, 7), mm(scale, 5), 8);
  const mesh = new THREE.InstancedMesh(geo, material, points.length);
  const matrix = new THREE.Matrix4();
  const quat = new THREE.Quaternion().setFromEuler(new THREE.Euler(Math.PI / 2, 0, 0));
  const pos = new THREE.Vector3();
  points.forEach(([x, y, z], index) => {
    pos.set(x, y, z);
    matrix.compose(pos, quat, new THREE.Vector3(1, 1, 1));
    mesh.setMatrixAt(index, matrix);
  });
  mesh.userData.isDoorHardware = true;
  parent.add(mesh);
}

function tubeAlong(THREE, points, radius, material) {
  if (points.length < 2 || !(radius > 0.001)) return null;
  const curve = new THREE.CatmullRomCurve3(points.map(([x, y, z]) => new THREE.Vector3(x, y, z)));
  const mesh = new THREE.Mesh(new THREE.TubeGeometry(curve, 18, radius, 6, false), material);
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.userData.isDoorHardware = true;
  return mesh;
}

function addSwingHardware(THREE, look, cover, { width, height, face, hingeOnRight, scale, coverT }) {
  const hinge = hingeOnRight ? 1 : -1;
  const latch = -hinge;
  const skin = face * (coverT / 2);
  const faceZ = skin + face * mm(scale, 3);
  const kickH = Math.min(mm(scale, 300), height * 0.28);
  const kick = addBox(
    THREE,
    cover,
    look.steel,
    Math.max(0.05, width - mm(scale, 36)),
    kickH,
    mm(scale, 4),
    0,
    -height / 2 + kickH / 2 + mm(scale, 16),
    faceZ
  );
  if (kick) {
    const rivetY = -height / 2 + kickH + mm(scale, 12);
    const span = width - mm(scale, 80);
    addRivets(THREE, cover, look.steel, Array.from({ length: 7 }, (_, i) => [
      -span / 2 + (span * i) / 6,
      rivetY,
      faceZ + face * mm(scale, 4),
    ]), scale);
  }

  const lockX = latch * Math.min(width * 0.34, width / 2 - mm(scale, 70));
  const lockY = Math.min(mm(scale, 40), height * 0.08);
  addBox(THREE, cover, look.black, mm(scale, 75), mm(scale, 200), mm(scale, 32), lockX, lockY, skin + face * mm(scale, 16));
  addBox(THREE, cover, look.steel, mm(scale, 170), mm(scale, 26), mm(scale, 26), lockX + latch * mm(scale, -40), lockY + mm(scale, 50), skin + face * mm(scale, 36));
  addCyl(THREE, cover, look.steel, mm(scale, 12), mm(scale, 30), lockX, lockY + mm(scale, 50), skin + face * mm(scale, 28), Math.PI / 2, 0);
  addCyl(THREE, cover, look.brass, mm(scale, 11), mm(scale, 12), lockX, lockY - mm(scale, 60), skin + face * mm(scale, 24), Math.PI / 2, 0);

  const strapYs = [mm(scale, 320) - height / 2, 0, height / 2 - mm(scale, 280)];
  strapYs.forEach((y) => {
    const strapX = hinge * (width / 2 - mm(scale, 150));
    addBox(THREE, cover, look.steel, mm(scale, 260), mm(scale, 64), mm(scale, 8), strapX, y, skin + face * mm(scale, 6));
    addRivets(THREE, cover, look.steel, [50, 130, 210].map((dx) => [
      hinge * (width / 2 - mm(scale, dx)),
      y,
      skin + face * mm(scale, 12),
    ]), scale);
  });
}

function addSlideEdgeHardware(THREE, look, leaf, { width, height, depth, face, handleOnRight, scale, faceOnly = false }) {
  const edge = handleOnRight ? 1 : -1;
  const edgeX = edge * (width / 2);
  const faceZ = face * (depth / 2);
  if (!faceOnly) {
    addBox(THREE, leaf, look.alu, mm(scale, 20), height, Math.max(depth, mm(scale, 40)), edgeX + edge * mm(scale, 8), 0, 0);
  }
  const yb = -height / 2 + Math.min(mm(scale, 1100), height * 0.55);
  const blockZ = faceZ - face * mm(scale, 8);
  addBox(THREE, leaf, look.black, mm(scale, 30), mm(scale, 100), mm(scale, 60), edgeX + edge * mm(scale, 16), yb, blockZ);
  const hook = tubeAlong(THREE, [
    [edgeX + edge * mm(scale, 28), yb - mm(scale, 20), blockZ],
    [edgeX + edge * mm(scale, 90), yb - mm(scale, 20), blockZ],
    [edgeX + edge * mm(scale, 90), yb + mm(scale, 120), blockZ],
    [edgeX + edge * mm(scale, 36), yb + mm(scale, 120), blockZ],
  ], mm(scale, 9), look.steel);
  if (hook) leaf.add(hook);
  addCyl(THREE, leaf, look.black, mm(scale, 12), mm(scale, 40), edgeX + edge * mm(scale, 30), yb + mm(scale, 120), blockZ, 0, Math.PI / 2, 10);
  const lever = tubeAlong(THREE, [
    [edgeX + edge * mm(scale, 10), yb - mm(scale, 30), faceZ + face * mm(scale, 16)],
    [edgeX - edge * mm(scale, 40), yb - mm(scale, 180), faceZ + face * mm(scale, 36)],
    [edgeX - edge * mm(scale, 120), yb - mm(scale, 420), faceZ + face * mm(scale, 48)],
  ], mm(scale, 9), look.steel);
  if (lever) leaf.add(lever);
  addCyl(THREE, leaf, look.black, mm(scale, 14), mm(scale, 110), edgeX - edge * mm(scale, 90), yb - mm(scale, 360), faceZ + face * mm(scale, 42), 0.5, 0, 10);
  addCyl(THREE, leaf, look.black, mm(scale, 16), mm(scale, 18), edgeX + edge * mm(scale, 6), -height / 2 + height * 0.32, faceZ, 0, Math.PI / 2, 10);
  addBox(THREE, leaf, look.steel, mm(scale, 6), mm(scale, 50), mm(scale, 30), edgeX, -height / 2 + height * 0.26, faceZ);
}

/**
 * One leaf: foam core, aluminium casing rail, and the outer cover.
 * Origin is the centre of the leaf. +Z times faceSign is the outside face.
 */
export function buildInsulatedLeaf(THREE, look, {
  style,
  width,
  height,
  depth,
  faceSign = 1,
  hingeOnRight = false,
  handleOnRight = false,
  windows = [],
  scale = 0.01,
}) {
  const leaf = new THREE.Group();
  const front = faceSign >= 0 ? 1 : -1;
  const railW = Math.min(mm(scale, 110), Math.max(mm(scale, 46), Math.min(width, height) * 0.12));
  const railDepth = Math.min(Math.max(depth * 0.8, mm(scale, 36)), depth);
  const rects = windowRects(windows, width, height, scale);

  const coreW = Math.max(0.04, width - railW * 2);
  const coreH = Math.max(0.04, height - railW * 2);
  const coreD = Math.max(mm(scale, 18), depth * 0.5);
  addSlabWithOpenings(THREE, leaf, look.foam, coreW, coreH, coreD, rects, -front * depth * 0.06);

  const sideSpan = Math.max(0.04, height - railW * 2);
  const top = railChannel(THREE, width, railW, 'x', 1, look.alu, railDepth, front);
  top.position.set(0, height / 2 - railW / 2, 0);
  const bottom = railChannel(THREE, width, railW, 'x', -1, look.alu, railDepth, front);
  bottom.position.set(0, -height / 2 + railW / 2, 0);
  const left = railChannel(THREE, sideSpan, railW, 'y', -1, look.alu, railDepth, front);
  left.position.set(-width / 2 + railW / 2, 0, 0);
  const right = railChannel(THREE, sideSpan, railW, 'y', 1, look.alu, railDepth, front);
  right.position.set(width / 2 - railW / 2, 0, 0);
  leaf.add(top, bottom, left, right);

  const coverT = Math.min(mm(scale, style === 'slide' ? 28 : 36), depth * 0.42);
  const coverZ = front * (depth / 2 - coverT / 2);
  const coverW = Math.max(0.05, width - mm(scale, 18));
  const coverH = Math.max(0.05, height - mm(scale, 18));
  if (style === 'slide') {
    addSlabWithOpenings(THREE, leaf, look.beige, coverW, coverH, coverT * 0.8, rects, coverZ);
    const trim = mm(scale, 22);
    const trimD = coverT + mm(scale, 8);
    addBox(THREE, leaf, look.alu, coverW + trim, trim, trimD, 0, height / 2 - trim / 2, coverZ);
    addBox(THREE, leaf, look.alu, coverW + trim, trim, trimD, 0, -height / 2 + trim / 2, coverZ);
    addBox(THREE, leaf, look.alu, trim, coverH, trimD, -width / 2 + trim / 2, 0, coverZ);
    addBox(THREE, leaf, look.alu, trim, coverH, trimD, width / 2 - trim / 2, 0, coverZ);
    const backT = Math.min(mm(scale, 16), depth * 0.22);
    const backZ = -front * (depth / 2 - backT / 2);
    addSlabWithOpenings(THREE, leaf, look.beige, coverW, coverH, backT, rects, backZ);
    addBox(THREE, leaf, look.alu, coverW + trim, trim, trimD, 0, height / 2 - trim / 2, backZ);
    addBox(THREE, leaf, look.alu, coverW + trim, trim, trimD, 0, -height / 2 + trim / 2, backZ);
    addBox(THREE, leaf, look.alu, trim, coverH, trimD, -width / 2 + trim / 2, 0, backZ);
    addBox(THREE, leaf, look.alu, trim, coverH, trimD, width / 2 - trim / 2, 0, backZ);
    addSlideEdgeHardware(THREE, look, leaf, { width, height, depth, face: front, handleOnRight, scale });
    addSlideEdgeHardware(THREE, look, leaf, { width, height, depth, face: -front, handleOnRight, scale, faceOnly: true });
  } else {
    const cover = new THREE.Group();
    if (!rects.length) {
      const radius = Math.min(coverW, coverH, coverT) * 0.08;
      const mesh = new THREE.Mesh(new RoundedBoxGeometry(coverW, coverH, coverT, 2, Math.max(radius, 0.004)), look.leaf);
      mesh.castShadow = false;
      mesh.receiveShadow = false;
      mesh.userData.isDoorHardware = true;
      cover.add(mesh);
    } else {
      addSlabWithOpenings(THREE, cover, look.leaf, coverW, coverH, coverT, rects, 0);
    }
    cover.position.z = coverZ;
    addSwingHardware(THREE, look, cover, { width: coverW, height: coverH, face: front, hingeOnRight, scale, coverT });
    leaf.add(cover);
    const backT = Math.min(mm(scale, 16), depth * 0.22);
    const backZ = -front * (depth / 2 - backT / 2);
    const back = new THREE.Group();
    back.position.z = backZ;
    addSlabWithOpenings(THREE, back, look.leaf, coverW, coverH, backT, rects, 0);
    addSwingHardware(THREE, look, back, { width: coverW, height: coverH, face: -front, hingeOnRight, scale, coverT: backT });
    leaf.add(back);
  }

  if (rects.length) addGlazing(THREE, look, leaf, rects, scale, front * depth * 0.05);
  leaf.userData.leafWidth = width;
  leaf.userData.leafHeight = height;
  leaf.userData.leafDepth = depth;
  return leaf;
}

const DISTANCE_SKIN_NEAR_MM = 4500;
const DISTANCE_SKIN_FAR_MM = 6500;

let locatorFillMaterial = null;
let locatorFrameMaterial = null;

function locatorMaterials(THREE) {
  if (!locatorFillMaterial) {
    locatorFillMaterial = new THREE.MeshBasicMaterial({
      color: 0x3b82f6,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: -4,
      polygonOffsetUnits: -4,
    });
    locatorFrameMaterial = new THREE.MeshBasicMaterial({
      color: 0xf7f8fa,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: -2,
      polygonOffsetUnits: -2,
    });
  }
  return { fill: locatorFillMaterial, frame: locatorFrameMaterial };
}

/** Put a door back on its real materials if an older view had flattened it. */
function restoreDoorMaterials(door) {
  door.traverse((obj) => {
    if (!obj.isMesh || obj.userData?.isDoorLocator) return;
    if (obj.userData._nearMaterial && obj.material !== obj.userData._nearMaterial) {
      obj.material = obj.userData._nearMaterial;
    }
  });
}

function setDoorBodyVisible(door, visible) {
  door.traverse((obj) => {
    if (!obj.isMesh || obj.userData?.isDoorLocator) return;
    if (obj.userData._bodyWasVisible === undefined) {
      obj.userData._bodyWasVisible = obj.visible;
    }
    obj.visible = visible ? obj.userData._bodyWasVisible !== false : false;
  });
}

/** The object that actually swings, slides, or rolls. The plate is parented here. */
function movingDoorHosts(door) {
  const info = door.userData.doorInfo || {};
  const hosts = [];
  if (info.door_type === 'slide') {
    door.traverse((obj) => {
      if (obj.userData?.isSlidingLeaf) hosts.push(obj);
    });
  } else if (info.door_type === 'dock' || info.door_type === 'sectional') {
    const sections = info.coverPanel?.userData?.sections;
    if (sections?.length) hosts.push(...sections);
    else if (info.coverPanel) hosts.push(info.coverPanel);
  } else {
    door.children.forEach((child) => {
      const panel = child.children?.[0];
      if (!panel || panel.isMesh) return;
      if (panel.children?.some((entry) => entry.userData?.leafWidth)) hosts.push(panel);
    });
  }
  return hosts.length ? hosts : [door];
}

function leafOnHost(host) {
  let leaf = null;
  host.traverse((obj) => {
    if (obj.userData?.leafWidth) leaf = obj;
  });
  return leaf;
}

function makeLocatorPlate(THREE, width, height, depth) {
  const { fill, frame } = locatorMaterials(THREE);
  const group = new THREE.Group();
  group.name = 'doorDistanceLocator';
  group.userData.isDoorLocator = true;
  group.visible = false;
  group.renderOrder = 6;
  const frameT = Math.min(width, height) * 0.075;
  const addPlate = (material, sx, sy, sz) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), material);
    mesh.userData.isDoorLocator = true;
    mesh.raycast = () => {};
    mesh.renderOrder = 6;
    group.add(mesh);
  };
  addPlate(frame, width, height, depth);
  addPlate(
    fill,
    Math.max(0.05, width - frameT * 2),
    Math.max(0.05, height - frameT * 2),
    depth * 1.08
  );
  return group;
}

/**
 * Far away, a framed blue plate rides on the leaf. It swings and slides
 * with the door, so an open door does not stay covered.
 */
function ensureDoorLocators(door, THREE, scale) {
  if (door.userData._locators) return door.userData._locators;
  const plates = [];
  movingDoorHosts(door).forEach((host) => {
    const leaf = leafOnHost(host);
    let width = leaf?.userData?.leafWidth;
    let height = leaf?.userData?.leafHeight;
    let depth = Math.max(leaf?.userData?.leafDepth || 0, 40 * scale);
    let localCenter = null;
    if (!(width > 0.05 && height > 0.05)) {
      host.updateMatrixWorld(true);
      const inv = new THREE.Matrix4().copy(host.matrixWorld).invert();
      const box = new THREE.Box3();
      const part = new THREE.Box3();
      host.traverse((obj) => {
        if (!obj.isMesh || !obj.geometry || obj.userData?.isDoorLocator) return;
        if (!obj.geometry.boundingBox) obj.geometry.computeBoundingBox();
        part.copy(obj.geometry.boundingBox).applyMatrix4(obj.matrixWorld).applyMatrix4(inv);
        box.union(part);
      });
      if (!box.isEmpty()) {
        width = box.max.x - box.min.x;
        height = box.max.y - box.min.y;
        depth = Math.max(box.max.z - box.min.z, depth);
        localCenter = box.getCenter(new THREE.Vector3());
      }
    }
    if (!(width > 0.05 && height > 0.05)) {
      const info = door.userData.doorInfo || {};
      width = Math.max(0.25, (Number(info.width) || 900) * scale);
      height = Math.max(0.25, (Number(info.height) || 2100) * scale);
      depth = Math.max(depth, 40 * scale);
    }
    const plate = makeLocatorPlate(THREE, width, height, depth);
    if (leaf && leaf.parent === host) plate.position.copy(leaf.position);
    else if (localCenter) plate.position.copy(localCenter);
    host.add(plate);
    plates.push(plate);
  });
  door.userData._locators = plates;
  return plates;
}

/**
 * Far orbit: a framed blue plate shows where each door is.
 * Near, or during the tour, the real door comes back.
 */
export function updateDoorDistanceSkins(instance) {
  const doors = instance?.doorObjects;
  if (!doors?.length || !instance.THREE) return;
  const touring = Boolean(
    instance.roomTourController?.isPlacing?.()
    || instance.roomTourController?.isWalking?.()
  );
  const cam = instance.camera?.position;
  const scale = instance.scalingFactor || 0.01;
  const nearSq = (DISTANCE_SKIN_NEAR_MM * scale) ** 2;
  const farSq = (DISTANCE_SKIN_FAR_MM * scale) ** 2;
  const tmp = instance._doorDistancePoint || (instance._doorDistancePoint = new instance.THREE.Vector3());
  for (let i = 0; i < doors.length; i += 1) {
    const door = doors[i];
    if (door.userData._distanceBlue === true) {
      door.userData._distanceBlue = false;
      restoreDoorMaterials(door);
    }
    let showMarker = false;
    if (!touring && cam && typeof door.getWorldPosition === 'function') {
      door.getWorldPosition(tmp);
      const dx = tmp.x - cam.x;
      const dy = tmp.y - cam.y;
      const dz = tmp.z - cam.z;
      const distSq = dx * dx + dy * dy + dz * dz;
      const wasMarker = door.userData._distanceMarker === true;
      showMarker = wasMarker ? distSq > nearSq : distSq > farSq;
    }
    if (door.userData._distanceMarker === showMarker) continue;
    door.userData._distanceMarker = showMarker;
    if (showMarker) ensureDoorLocators(door, instance.THREE, scale);
    (door.userData._locators || []).forEach((plate) => {
      plate.visible = showMarker;
    });
    if (!showMarker) restoreDoorMaterials(door);
    setDoorBodyVisible(door, !showMarker);
  }
}

/**
 * Fixed frame around the wall opening: reveal liner, face trim, gasket,
 * threshold, and (on a swing door) the hinge barrels and closer.
 */
export function addColdRoomSurround(THREE, look, parent, {
  openingW,
  openingH,
  wallDepth,
  faceSign = 1,
  scale = 0.01,
  style = 'swing',
  hingeOnRight = false,
  doubleSwing = false,
}) {
  if (!(openingW > 0.08 && openingH > 0.08)) return;
  const front = faceSign >= 0 ? 1 : -1;
  const trim = Math.min(mm(scale, 90), openingW * 0.16, openingH * 0.1);
  const trimT = mm(scale, 18);
  const overlap = mm(scale, 10);
  const linerT = Math.min(mm(scale, style === 'dock' ? 14 : 24), openingW * 0.08);
  const linerD = Math.max(mm(scale, 28), wallDepth - mm(scale, 8));
  const linerZ = wallDepth / 2;

  const linerH = Math.max(0.05, openingH - linerT * 2);
  addBox(THREE, parent, look.white, linerT, linerH, linerD, -openingW / 2 + linerT / 2 + mm(scale, 2), 0, linerZ);
  addBox(THREE, parent, look.white, linerT, linerH, linerD, openingW / 2 - linerT / 2 - mm(scale, 2), 0, linerZ);
  addBox(THREE, parent, look.white, openingW - linerT * 2, linerT, linerD, 0, openingH / 2 - linerT / 2 - mm(scale, 2), linerZ);

  addOpeningFace(THREE, look, parent, {
    openingW, openingH, wallDepth, front, trim, trimT, overlap, scale, style, hingeOnRight, doubleSwing,
  });
  addOpeningFace(THREE, look, parent, {
    openingW, openingH, wallDepth, front: -front, trim, trimT, overlap, scale, style, hingeOnRight, doubleSwing,
  });
}

function addOpeningFace(THREE, look, parent, {
  openingW, openingH, wallDepth, front, trim, trimT, overlap, scale, style, hingeOnRight, doubleSwing,
}) {
  const wallFace = front > 0 ? wallDepth : 0;
  const trimZ = wallFace + front * (trimT / 2 + mm(scale, 2));
  const jambW = trim + overlap;
  const jambX = openingW / 2 + trim / 2 - overlap / 2;
  const jambH = openingH + trim;
  addBox(THREE, parent, look.white, jambW, jambH, trimT, -jambX, trim / 2, trimZ);
  addBox(THREE, parent, look.white, jambW, jambH, trimT, jambX, trim / 2, trimZ);
  addBox(
    THREE,
    parent,
    look.white,
    openingW + trim * 2,
    trim + overlap,
    trimT,
    0,
    openingH / 2 + trim / 2 - overlap / 2,
    trimZ
  );

  const gW = mm(scale, 18);
  const gD = mm(scale, 16);
  const gZ = wallFace + front * (mm(scale, 6) + gD / 2);
  const gH = Math.max(0.05, openingH - mm(scale, 36));
  addBox(THREE, parent, look.gasket, gW, gH, gD, -openingW / 2 + mm(scale, 30), 0, gZ);
  addBox(THREE, parent, look.gasket, gW, gH, gD, openingW / 2 - mm(scale, 30), 0, gZ);
  addBox(THREE, parent, look.gasket, Math.max(0.05, openingW - mm(scale, 70)), gW, gD, 0, openingH / 2 - mm(scale, 28), gZ);
  addBox(THREE, parent, look.gasket, Math.max(0.05, openingW - mm(scale, 70)), gW, gD, 0, -openingH / 2 + mm(scale, 28), gZ);

  addBox(
    THREE,
    parent,
    look.alu,
    openingW + mm(scale, 50),
    mm(scale, 22),
    mm(scale, 100),
    0,
    -openingH / 2 + mm(scale, 11),
    wallFace + front * mm(scale, 36)
  );

  if (style !== 'swing') return;
  const sides = doubleSwing ? [-1, 1] : [hingeOnRight ? 1 : -1];
  sides.forEach((side) => {
    const x = side * (openingW / 2 + mm(scale, 6));
    const barrelZ = trimZ + front * mm(scale, 12);
    [-openingH / 2 + mm(scale, 340), 0, openingH / 2 - mm(scale, 260)].forEach((y) => {
      addCyl(THREE, parent, look.steel, mm(scale, 24), mm(scale, 150), x, y, barrelZ);
    });
    addBox(
      THREE,
      parent,
      look.black,
      mm(scale, 180),
      mm(scale, 42),
      mm(scale, 36),
      side * openingW * 0.22,
      openingH / 2 - mm(scale, 70),
      trimZ + front * mm(scale, 20)
    );
  });
}

/** Header track, hanger rollers on the leaves, floor guides and wedges. */
export function addSlideRunningGear(THREE, look, container, leaves, {
  openingW,
  openingH,
  scale = 0.01,
  faceSign = 1,
  slideSign = 0,
  extraTravel = 0,
  leafZ = 0,
  leafDepth = 0.05,
}) {
  const front = faceSign >= 0 ? 1 : -1;
  const travel = Math.abs(extraTravel);
  const length = openingW + travel + mm(scale, 140);
  const trackX = slideSign * (travel / 2);
  const railY = openingH / 2 + mm(scale, 80);
  const railZ = leafZ + front * (leafDepth / 2 + mm(scale, 28));
  const trackH = mm(scale, 48);
  const trackD = mm(scale, 60);
  addBox(THREE, container, look.alu, length, trackH, trackD, trackX, railY, railZ);
  addBox(THREE, container, look.white, length + mm(scale, 20), mm(scale, 140), mm(scale, 120), trackX, railY + mm(scale, 70), railZ + front * mm(scale, 20));
  addBox(THREE, container, look.black, mm(scale, 28), mm(scale, 64), mm(scale, 46), trackX + slideSign * (length / 2 - mm(scale, 30)), railY, railZ);

  (leaves || []).forEach((leaf) => {
    const w = leaf.userData.leafWidth || openingW;
    [-0.32, 0.32].forEach((factor) => {
      const x = factor * w;
      const y = openingH / 2 + mm(scale, 36);
      const z = front * (leafDepth / 2 + mm(scale, 28));
      addBox(THREE, leaf, look.steel, mm(scale, 64), mm(scale, 110), mm(scale, 12), x, y, z);
      addCyl(THREE, leaf, look.black, mm(scale, 32), mm(scale, 24), x, railY, z, Math.PI / 2, 0);
    });
  });

  const floorY = -openingH / 2 + mm(scale, 28);
  const guideZ = leafZ + front * mm(scale, 30);
  [-1, 1].forEach((side) => {
    const reach = side * (openingW / 2 + (side === Math.sign(slideSign || 1) ? travel : 0));
    addBox(THREE, container, look.black, mm(scale, 70), mm(scale, 50), mm(scale, 80), reach, floorY, guideZ);
  });
  [-0.35, 0.35].forEach((factor) => {
    addBox(THREE, container, look.steel, mm(scale, 140), mm(scale, 36), mm(scale, 80), factor * openingW, -openingH / 2 + mm(scale, 16), guideZ);
  });
}

/**
 * Torsion shaft, spring, drums and lift cables above a sectional curtain.
 * Cables stay real meshes so the open animation can shorten them.
 */
export function addSectionalHeadgear(THREE, look, parent, {
  width,
  yTop,
  yBottom,
  faceSign = 1,
  scale = 0.01,
  ceilingInnerLocal = null,
}) {
  const front = faceSign >= 0 ? 1 : -1;
  const wanted = yTop + mm(scale, 260);
  let shaftY = wanted;
  if (Number.isFinite(ceilingInnerLocal)) shaftY = Math.min(wanted, ceilingInnerLocal - mm(scale, 80));
  if (shaftY < yTop + mm(scale, 100)) return { cables: [], shaftY: yTop };

  const sz = front * mm(scale, 160);
  const shaftLen = width + mm(scale, 360);
  addCyl(THREE, parent, look.galv, mm(scale, 18), shaftLen, 0, shaftY, sz, 0, Math.PI / 2);

  const springLen = Math.min(mm(scale, 900), width * 0.36);
  const springR = mm(scale, 52);
  const pts = [];
  const steps = 72;
  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    const a = t * Math.PI * 2 * 16;
    pts.push(new THREE.Vector3(
      -springLen / 2 + t * springLen,
      shaftY + Math.cos(a) * springR,
      sz + Math.sin(a) * springR
    ));
  }
  const spring = new THREE.Mesh(
    new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts), steps, mm(scale, 7), 5, false),
    look.spring
  );
  spring.userData.isDoorHardware = true;
  parent.add(spring);
  [-1, 1].forEach((side) => {
    addCyl(THREE, parent, look.galv, mm(scale, 58), mm(scale, 46), side * (springLen / 2 + mm(scale, 30)), shaftY, sz, 0, Math.PI / 2);
  });

  const cables = [];
  const drop = Math.max(mm(scale, 80), shaftY - yBottom);
  [-1, 1].forEach((side) => {
    const x = side * (width / 2 + mm(scale, 20));
    addCyl(THREE, parent, look.galv, mm(scale, 70), mm(scale, 56), x, shaftY, sz, 0, Math.PI / 2);
    addBox(THREE, parent, look.galv, mm(scale, 16), mm(scale, 260), mm(scale, 16), side * (width / 2 + mm(scale, 90)), shaftY - mm(scale, 70), front * mm(scale, 40));
    const cable = addCyl(THREE, parent, look.spring, mm(scale, 4), drop, x, yBottom + drop / 2, sz - front * mm(scale, 70), 0, 0, 8);
    if (cable) {
      cable.userData.baseLen = drop;
      cables.push(cable);
    }
  });
  return { cables, shaftY };
}
