// Utility functions for mesh creation in Three.js
// Note: CSG operations are handled via vertex manipulation instead of three-csg-ts

import { THREE_CONFIG } from './threeConfig';
import { DIMENSION_CONFIG } from './DimensionConfig';
import {
  CUT_L_ALU_LONG_MM,
  CUT_L_ALU_SHORT_MM,
  CUT_L_ALU_THICK_MM,
  CUT_L_FASTENER_DIA_MM,
  CUT_L_FASTENER_SPACING_MM,
  ceilingThicknessMmForWall,
  resolveCutLRebateMm,
} from './ceilingLJoint';
import {
  createFatLineSegmentsFromEdgesGeometry,
  createFatLineSegmentsFromPositions,
} from './wideLineUtils';
import { refreshDoorHardware } from './staticBatch';
import { resolveWallBaseElevationMm } from '../project/projectUtils';
import { cutLRebateFacesPositiveZ, getWallInteriorNormalModel } from './wallInteriorSide';
import { buildIntersectionsFromJoints } from '../panel/wallPanelCalculationUtils';
import {
  resolveWallLayerHeights,
  WALL_LAYER_JOINT_FACE_MM,
  WALL_LAYER_JOINT_PROUD_MM,
} from '../panel/wallHeightLayers';
import {
  buildWallOffsetOptions,
  calculateOffsetPoints,
  getRoomsLinkedToWall,
  resolve45CutForceShouldFlip,
} from './drawing';
import {
  createWallSurfaceMaterial,
  finishPanelSurfaceMesh,
  prepareWallSurfaceGeometry,
  ensureWallSurfaceDetail,
  applyWallFaceSideMaterials,
} from './wallSurfaceTextures';
import {
  addColdRoomSurround,
  addSectionalHeadgear,
  addSlideRunningGear,
  buildInsulatedLeaf,
  createDoorLook,
  leafLocalWindows,
} from './doorAppearance';

/** Millimetres the door should rise. None, or a thickness of 0, is no floor. */
function drawnFloorThicknessMm(room) {
  if (!room) return null;
  const type = String(room.floor_type || '').trim().toLowerCase();
  if (type === 'none') return 0;
  const thickness = Number(room.floor_thickness);
  return Number.isFinite(thickness) ? thickness : null;
}

/** Remove horizontal edges near Y=0 so wall bases don't z-fight the floor while orbiting. */
function stripNearBottomHorizontalEdges(THREE, edgesGeometry, yEps = 0.08) {
  const pos = edgesGeometry.attributes.position;
  if (!pos || pos.count < 2) return edgesGeometry;
  const kept = [];
  for (let i = 0; i < pos.count; i += 2) {
    const y1 = pos.getY(i);
    const y2 = pos.getY(i + 1);
    const nearBottom = y1 <= yEps && y2 <= yEps;
    const nearlyHorizontal = Math.abs(y1 - y2) <= yEps;
    if (nearBottom && nearlyHorizontal) continue;
    kept.push(
      pos.getX(i), y1, pos.getZ(i),
      pos.getX(i + 1), y2, pos.getZ(i + 1)
    );
  }
  edgesGeometry.dispose();
  const filtered = new THREE.BufferGeometry();
  filtered.setAttribute('position', new THREE.Float32BufferAttribute(kept, 3));
  return filtered;
}

/**
 * Drop fake "cuts" across a wall's long faces.
 *
 * A partial-height 45° / butt-in (fill-gap meeting a taller wall) inserts extra
 * vertices on the joint edge so the miter can stop at the overlap. Earcut then
 * fans those points to the far corner, and EdgesGeometry treats the spanning
 * triangle edges as unmatched boundaries — a diagonal from the joining wall's
 * top down to the opposite bottom corner. Real cap outlines are axis-aligned
 * in local XY; 45° miters live on the end faces (Z varies).
 */
function stripInteriorCapDiagonals(THREE, edgesGeometry, wallThickness, axisEps = 0.08) {
  const pos = edgesGeometry.attributes.position;
  if (!pos || pos.count < 2) return edgesGeometry;
  const zLo = 0;
  const zHi = Number(wallThickness) || 0;
  const kept = [];
  for (let i = 0; i < pos.count; i += 2) {
    const x1 = pos.getX(i);
    const y1 = pos.getY(i);
    const z1 = pos.getZ(i);
    const x2 = pos.getX(i + 1);
    const y2 = pos.getY(i + 1);
    const z2 = pos.getZ(i + 1);
    const sameZ = Math.abs(z1 - z2) <= axisEps;
    const onCap = sameZ && (
      (Math.abs(z1 - zLo) <= axisEps && Math.abs(z2 - zLo) <= axisEps)
      || (Math.abs(z1 - zHi) <= axisEps && Math.abs(z2 - zHi) <= axisEps)
    );
    const spansX = Math.abs(x2 - x1) > axisEps;
    const spansY = Math.abs(y2 - y1) > axisEps;
    if (onCap && spansX && spansY) continue;
    kept.push(x1, y1, z1, x2, y2, z2);
  }
  edgesGeometry.dispose();
  const filtered = new THREE.BufferGeometry();
  filtered.setAttribute('position', new THREE.Float32BufferAttribute(kept, 3));
  return filtered;
}

/**
 * Joint context for the interior-face rule, in the shape the 2D plan uses. Memoised on the
 * identity of the wall/joint arrays so a rebuild recomputes it but each door in a build does
 * not.
 */
function getDoorSideJointContext(instance) {
  const walls = instance.walls || [];
  const joints = instance.joints || [];
  const cached = instance._doorSideJointContext;
  if (cached && cached.wallsRef === walls && cached.jointsRef === joints) {
    return cached.context;
  }
  const project = instance?.project;
  const width = Number(project?.width);
  const length = Number(project?.length);
  const context = {
    intersections: buildIntersectionsFromJoints(walls, joints),
    allWalls: walls,
    siteBox: width > 0 && length > 0
      ? { minX: 0, minY: 0, maxX: width, maxY: length }
      : null,
  };
  instance._doorSideJointContext = { wallsRef: walls, jointsRef: joints, context };
  return context;
}

/** World-mm vertical span of a wall (supports gap-fill). */
function getWallVerticalRangeMm(wall, project = null) {
  if (!wall) return { bottom: 0, top: 0 };
  if (
    wall.fill_gap_mode &&
    wall.gap_fill_height != null &&
    wall.gap_base_position != null
  ) {
    const bottom = Number(wall.gap_base_position) || 0;
    return { bottom, top: bottom + (Number(wall.gap_fill_height) || 0) };
  }
  const bottom = resolveWallBaseElevationMm(wall, project);
  return { bottom, top: bottom + (Number(wall.height) || 0) };
}

/**
 * Local-Y band (mesh coords, Y=0 at this wall base) where a joint should apply —
 * only the vertical overlap with the joining wall. Used by both 45° cuts and butt-in
 * setbacks, since neither should shape the part of the wall the joining wall never reaches.
 */
function rangesOverlapMm(a, b, project) {
  const ra = getWallVerticalRangeMm(a, project);
  const rb = getWallVerticalRangeMm(b, project);
  return Math.min(ra.top, rb.top) > Math.max(ra.bottom, rb.bottom) + 0.5;
}

/** Gap-fill sits on the lower wall, so the two ranges meet at one height. */
function rangesTouchMm(a, b, project) {
  const ra = getWallVerticalRangeMm(a, project);
  const rb = getWallVerticalRangeMm(b, project);
  return Math.abs(ra.top - rb.bottom) <= 2 || Math.abs(rb.top - ra.bottom) <= 2;
}

function wallsShareAxis(a, b) {
  const aH = Math.abs(a.start_y - a.end_y) < 1;
  const aV = Math.abs(a.start_x - a.end_x) < 1;
  const bH = Math.abs(b.start_y - b.end_y) < 1;
  const bV = Math.abs(b.start_x - b.end_x) < 1;
  if (aH && bH) return Math.abs(a.start_y - b.start_y) < 1;
  if (aV && bV) return Math.abs(a.start_x - b.start_x) < 1;
  return false;
}

function endpointsTouch(a, b, tol = 120) {
  const pts = (w) => [
    [Number(w.start_x), Number(w.start_y)],
    [Number(w.end_x), Number(w.end_y)],
  ];
  return pts(a).some((p) => pts(b).some((q) => Math.hypot(p[0] - q[0], p[1] - q[1]) <= tol));
}

/**
 * A drop-down strip is a gap-fill that sits above a lower wall. The 45° joint
 * is stored on that lower wall, which the strip does not overlap, so the miter
 * was skipped. Apply the same corner to the colinear wall that does overlap.
 */
function withColinearHeightStandIns(joints, walls, project) {
  if (!joints?.length || !walls?.length) return joints || [];
  const byId = new Map(walls.map((w) => [String(w.id), w]));
  const seen = new Set(joints.map((j) => `45_cut|${j.wall_1}|${j.wall_2}`));
  joints.forEach((j) => {
    if (j.joining_method !== '45_cut') return;
    seen.add(`45_cut|${j.wall_2}|${j.wall_1}`);
  });
  const extra = [];
  joints.forEach((j) => {
    if (j.joining_method !== '45_cut') return;
    const a = byId.get(String(j.wall_1));
    const b = byId.get(String(j.wall_2));
    if (!a || !b || rangesOverlapMm(a, b, project)) return;
    [[a, b], [b, a]].forEach(([keep, partner]) => {
      walls.forEach((stand) => {
        if (String(stand.id) === String(keep.id) || String(stand.id) === String(partner.id)) return;
        if (!wallsShareAxis(stand, partner) || !endpointsTouch(stand, partner)) return;
        if (!rangesOverlapMm(keep, stand, project)) return;
        const key = `45_cut|${keep.id}|${stand.id}`;
        const reverse = `45_cut|${stand.id}|${keep.id}`;
        if (seen.has(key) || seen.has(reverse)) return;
        seen.add(key);
        extra.push({
          ...j,
          wall_1: keep.id,
          wall_2: stand.id,
          id: `${j.id || 'joint'}-h${stand.id}`,
        });
      });
    });
  });
  return extra.length ? joints.concat(extra) : joints;
}

function getJointOverlapLocalYBand(thisWall, joiningWall, scale, project, thisBaseMm, thisHeightScaled) {
  const a = getWallVerticalRangeMm(thisWall, project);
  const b = getWallVerticalRangeMm(joiningWall, project);
  const overlapBottom = Math.max(a.bottom, b.bottom);
  const overlapTop = Math.min(a.top, b.top);
  if (!(overlapTop > overlapBottom + 0.5)) {
    return { min: 0, max: 0, valid: false };
  }
  const min = Math.max(0, (overlapBottom - thisBaseMm) * scale);
  const max = Math.min(thisHeightScaled, (overlapTop - thisBaseMm) * scale);
  return { min, max, valid: max > min + 1e-6 };
}

// Calculate intersection point between two line segments
// If allowExtended is true, returns intersection even if outside segments (for extension)
function calculateLineIntersection(x1, y1, x2, y2, x3, y3, x4, y4, allowExtended = false) {
  const denominator = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4);
  if (Math.abs(denominator) < 1e-10) {
    // Lines are parallel or coincident
    return null;
  }
  const t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denominator;
  const u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denominator;
  // Calculate intersection point
  const intersectionX = x1 + t * (x2 - x1);
  const intersectionZ = y1 + t * (y2 - y1);
  // If allowExtended, return intersection even if outside segments
  if (allowExtended) {
    return {
      x: intersectionX,
      z: intersectionZ,
      t, // Parameter for first line (0 = start, 1 = end, <0 or >1 = extended)
      u  // Parameter for second line
    };
  }
  // Check if intersection is within both line segments
  if (t >= 0 && t <= 1 && u >= 0 && u <= 1) {
    return {
      x: intersectionX,
      z: intersectionZ,
      t,
      u
    };
  }
  return null;
}

/**
 * Unit plan normal of the second face, matching the 2D wall.
 * The saved start/end is one face. The other face is a full thickness
 * away from the interior (flipped inward when that side would leave the site).
 * 3D used to extrude toward the model center instead, which put the second
 * face on the opposite side and then stretched a tip out by another thickness.
 */
export function planFaceOffsetUnit(wall, instance) {
  if (!wall) return null;
  const thickness = Math.max(1, Number(wall.thickness) || 100);
  const project = instance?.project;
  const width = Number(project?.width);
  const length = Number(project?.length);
  let centerX = width / 2;
  let centerY = length / 2;
  if (!(centerX > 0) || !(centerY > 0)) {
    const mc = instance?.calculateModelCenter?.();
    const scale = instance?.scalingFactor || 1;
    centerX = (mc?.x || 0) / scale;
    centerY = (mc?.z || 0) / scale;
  }
  const center = { x: centerX, y: centerY };
  const rooms = Array.isArray(project?.rooms) ? project.rooms : [];
  const offsetOpts = buildWallOffsetOptions(wall, rooms) || {};
  if (center.x > 0 && center.y > 0) {
    offsetOpts.siteBox = { minX: 0, minY: 0, maxX: center.x * 2, maxY: center.y * 2 };
  }
  const walls = instance?.walls || [];
  const intersections = buildIntersectionsFromJoints(walls, instance?.joints || []);
  const forcedFlip = resolve45CutForceShouldFlip(wall, intersections, walls);
  if (typeof forcedFlip === 'boolean') offsetOpts.forceShouldFlip = forcedFlip;
  const isPartition = String(wall.application_type || '').toLowerCase() === 'partition';
  if (isPartition || getRoomsLinkedToWall(wall, rooms).length >= 2) {
    offsetOpts.skipPolygonProbe = true;
  }
  const faces = calculateOffsetPoints(
    Number(wall.start_x),
    Number(wall.start_y),
    Number(wall.end_x),
    Number(wall.end_y),
    thickness,
    center,
    1,
    offsetOpts
  );
  const ox = (faces?.line1?.[0]?.x ?? 0) - (faces?.line2?.[0]?.x ?? 0);
  const oz = (faces?.line1?.[0]?.y ?? 0) - (faces?.line2?.[0]?.y ?? 0);
  const len = Math.hypot(ox, oz);
  if (len < 1e-6) return null;
  return { x: ox / len, z: oz / len };
}

function getWallInwardNormalXZ(startX, startZ, endX, endZ, modelCenter) {
  const dirX = endX - startX;
  const dirZ = endZ - startZ;
  const len = Math.hypot(dirX, dirZ) || 1;
  const ux = dirX / len;
  const uz = dirZ / len;
  let nx = -uz;
  let nz = ux;
  const midX = (startX + endX) / 2;
  const midZ = (startZ + endZ) / 2;
  const toCenterX = (modelCenter?.x ?? midX) - midX;
  const toCenterZ = (modelCenter?.z ?? midZ) - midZ;
  if (nx * toCenterX + nz * toCenterZ < 0) {
    nx = -nx;
    nz = -nz;
  }
  return { x: nx, z: nz };
}

/** Local-X along wall run (0 at start → length at end). */
function projectLocalXAlongWall(px, pz, startX, startZ, endX, endZ) {
  const dx = endX - startX;
  const dz = endZ - startZ;
  const len = Math.hypot(dx, dz) || 1;
  return ((px - startX) * dx + (pz - startZ) * dz) / len;
}

/**
 * True thickness miter in local wall X for a 45_cut joint.
 * Intersect outer/inner faces (same as 2D slant miters); fall back to
 * inset = T / tan(meetAng/2) which equals T for 90° joints.
 *
 * Returns { xOuter, xInner } in mesh local X (along the wall).
 */
function compute45MiterLocalXs({
  finalStartX,
  finalStartZ,
  finalEndX,
  finalEndZ,
  finalNormX,
  finalNormZ,
  thisThickness,
  oSX,
  oSZ,
  oEX,
  oEZ,
  otherNormX,
  otherNormZ,
  otherThickness,
  atStart,
  cutOnInner = true
}) {
  const wallLen = Math.hypot(finalEndX - finalStartX, finalEndZ - finalStartZ) || 1;
  const jointLocalX = atStart ? 0 : wallLen;

  const thisOuter0 = { x: finalStartX, z: finalStartZ };
  const thisOuter1 = { x: finalEndX, z: finalEndZ };
  const thisInner0 = {
    x: finalStartX + finalNormX * thisThickness,
    z: finalStartZ + finalNormZ * thisThickness
  };
  const thisInner1 = {
    x: finalEndX + finalNormX * thisThickness,
    z: finalEndZ + finalNormZ * thisThickness
  };
  const otherOuter0 = { x: oSX, z: oSZ };
  const otherOuter1 = { x: oEX, z: oEZ };
  const otherInner0 = {
    x: oSX + otherNormX * otherThickness,
    z: oSZ + otherNormZ * otherThickness
  };
  const otherInner1 = {
    x: oEX + otherNormX * otherThickness,
    z: oEZ + otherNormZ * otherThickness
  };

  const hit = (a0, a1, b0, b1) =>
    calculateLineIntersection(a0.x, a0.z, a1.x, a1.z, b0.x, b0.z, b1.x, b1.z, true);

  const hitOO = hit(thisOuter0, thisOuter1, otherOuter0, otherOuter1);
  const hitII = hit(thisInner0, thisInner1, otherInner0, otherInner1);
  const hitOI = hit(thisOuter0, thisOuter1, otherInner0, otherInner1);
  const hitIO = hit(thisInner0, thisInner1, otherOuter0, otherOuter1);

  const jointX = atStart ? finalStartX : finalEndX;
  const jointZ = atStart ? finalStartZ : finalEndZ;
  const tAvg = (thisThickness + otherThickness) / 2;
  const maxDist = tAvg * 4 + 0.08;

  const nearJoint = (p) =>
    p && Number.isFinite(p.x) && Number.isFinite(p.z) && Math.hypot(p.x - jointX, p.z - jointZ) <= maxDist;

  const wallUx = (finalEndX - finalStartX) / wallLen;
  const wallUz = (finalEndZ - finalStartZ) / wallLen;
  const away = atStart ? { x: wallUx, z: wallUz } : { x: -wallUx, z: -wallUz };
  const oLen = Math.hypot(oEX - oSX, oEZ - oSZ) || 1;
  const oUx = (oEX - oSX) / oLen;
  const oUz = (oEZ - oSZ) / oLen;
  const dOtherStart = Math.hypot(jointX - oSX, jointZ - oSZ);
  const dOtherEnd = Math.hypot(jointX - oEX, jointZ - oEZ);
  const otherAway =
    dOtherStart <= dOtherEnd ? { x: oUx, z: oUz } : { x: -oUx, z: -oUz };
  const cosAng = Math.max(-1, Math.min(1, away.x * otherAway.x + away.z * otherAway.z));
  const meetAng = Math.acos(cosAng);
  const half = meetAng / 2;
  const sinHalf = Math.sin(half);
  const expectedSep = sinHalf > 0.08 ? tAvg / sinHalf : tAvg * Math.SQRT2;

  const pairCandidates = [];
  if (nearJoint(hitOO) && nearJoint(hitII)) pairCandidates.push([hitOO, hitII]);
  if (nearJoint(hitOI) && nearJoint(hitIO)) pairCandidates.push([hitOI, hitIO]);

  let bestPair = null;
  for (const [h1, h2] of pairCandidates) {
    const sep = Math.hypot(h1.x - h2.x, h1.z - h2.z);
    if (sep < tAvg * 0.2 || sep > tAvg * 5) continue;
    const midDist = Math.hypot((h1.x + h2.x) / 2 - jointX, (h1.z + h2.z) / 2 - jointZ);
    const score = Math.abs(sep - expectedSep) + midDist * 0.35;
    if (!bestPair || score < bestPair.score) {
      bestPair = { h1, h2, score };
    }
  }

  if (bestPair) {
    const alongN = (p) =>
      (p.x - finalStartX) * finalNormX + (p.z - finalStartZ) * finalNormZ;
    const n1 = alongN(bestPair.h1);
    const n2 = alongN(bestPair.h2);
    const outerHit = n1 <= n2 ? bestPair.h1 : bestPair.h2;
    const innerHit = n1 <= n2 ? bestPair.h2 : bestPair.h1;
    return {
      xOuter: projectLocalXAlongWall(
        outerHit.x,
        outerHit.z,
        finalStartX,
        finalStartZ,
        finalEndX,
        finalEndZ
      ),
      xInner: projectLocalXAlongWall(
        innerHit.x,
        innerHit.z,
        finalStartX,
        finalStartZ,
        finalEndX,
        finalEndZ
      )
    };
  }

  // Fallback: angle-aware inset (90° → inset = thickness).
  // A very shallow meet makes tan(half) tiny and the inset enormous, which
  // draws a wall-length spike past the corner. Keep it within a few thicknesses.
  const safeHalf = Math.max(half, 1e-3);
  const rawInset = thisThickness / Math.tan(safeHalf);
  const insetCap = Math.max(thisThickness, otherThickness, 1e-4) * 4;
  const inset = Number.isFinite(rawInset) ? Math.max(0, Math.min(rawInset, insetCap)) : 0;
  if (cutOnInner) {
    return {
      xOuter: jointLocalX,
      xInner: atStart ? jointLocalX + inset : jointLocalX - inset
    };
  }
  return {
    xOuter: atStart ? jointLocalX + inset : jointLocalX - inset,
    xInner: jointLocalX
  };
}

function spansClearOfOpenings(length, cutouts, y) {
  const gaps = [];
  (cutouts || []).forEach((cutout) => {
    let y0 = null;
    let y1 = null;
    if (cutout.doorInfo) {
      y0 = cutout.floorThickness;
      y1 = cutout.floorThickness + cutout.height;
    } else if (cutout.windowInfo) {
      y0 = cutout.bottomY;
      y1 = cutout.topY;
    }
    if (y0 == null || !(y > y0 + 1e-4 && y < y1 - 1e-4)) return;
    const start = Math.max(0, Math.min(cutout.start, cutout.end));
    const end = Math.min(length, Math.max(cutout.start, cutout.end));
    if (end > start) gaps.push([start, end]);
  });
  gaps.sort((a, b) => a[0] - b[0]);
  const spans = [];
  let cursor = 0;
  gaps.forEach(([start, end]) => {
    if (start > cursor + 0.002) spans.push([cursor, start]);
    cursor = Math.max(cursor, end);
  });
  if (cursor < length - 0.002) spans.push([cursor, length]);
  return spans;
}

/**
 * Aluminium cover centered on each layer joint, on both faces.
 * Local space matches the extruded wall: X along the wall, Y up, Z through the thickness.
 */
function addWallLayerAluminiumLines(instance, wallMesh, spec) {
  const heights = resolveWallLayerHeights(spec.totalHeightMm, spec.heightLayers);
  if (!heights || heights.length < 2 || !(spec.wallLength > 0.01) || !(spec.wallThickness > 0.001)) return;

  const scale = instance.scalingFactor || 0.01;
  const THREE = instance.THREE;
  const lineH = WALL_LAYER_JOINT_FACE_MM * scale;
  const lineT = WALL_LAYER_JOINT_PROUD_MM * scale;
  const material = makeStdMaterial(THREE, THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {});
  material.polygonOffset = true;
  material.polygonOffsetFactor = -2;
  material.polygonOffsetUnits = -2;

  let bottomMm = 0;
  for (let i = 0; i < heights.length - 1; i += 1) {
    bottomMm += heights[i];
    const y = bottomMm * scale;
    const spans = spansClearOfOpenings(spec.wallLength, spec.cutouts, y);
    spans.forEach(([start, end]) => {
      const width = end - start;
      if (width < lineT) return;
      const geometry = new THREE.BoxGeometry(width, lineH, lineT);
      const gap = 0.5 * scale;
      const faceZ = [-(lineT / 2) - gap, spec.wallThickness + (lineT / 2) + gap];
      faceZ.forEach((z) => {
        const mesh = new THREE.Mesh(geometry, material);
        mesh.position.set((start + end) / 2, y, z);
        mesh.castShadow = false;
        mesh.receiveShadow = false;
        mesh.renderOrder = 4;
        mesh.userData.isWallLayerJoint = true;
        wallMesh.add(mesh);
      });
    });
  }
}

/**
 * Partial-height joint (a shorter wall, or a gap-fill wall, meeting a taller one).
 * The step is part of the outline. Dragging vertices of a rectangle after the fact
 * left a diagonal crease from the step down across the face.
 * `faceX(atStart, y, inner)` is the local X of that tip.
 */
function buildSteppedJointGeometry(THREE, { shapeTop, thickness, cutouts, splitYs, faceX }) {
  const ys = [0, shapeTop];
  (splitYs || []).forEach((y) => {
    if (y > 0.01 && y < shapeTop - 0.01) ys.push(y);
  });
  ys.sort((a, b) => a - b);
  const unique = ys.filter((y, i) => i === 0 || y > ys[i - 1] + 1e-4);

  const edgePoints = (atStart) => {
    const pts = [];
    const push = (x, y) => {
      const prev = pts[pts.length - 1];
      if (prev && Math.abs(prev.x - x) < 1e-4 && Math.abs(prev.y - y) < 1e-4) return;
      pts.push({ x, y });
    };
    for (let i = 0; i < unique.length; i += 1) {
      const y = unique[i];
      if (i > 0) push(faceX(atStart, (unique[i - 1] + y) / 2, false), y);
      if (i < unique.length - 1) push(faceX(atStart, (y + unique[i + 1]) / 2, false), y);
    }
    return pts;
  };

  const startPts = edgePoints(true);
  const endPts = edgePoints(false);
  if (startPts.length < 2 || endPts.length < 2) return null;

  const shape = new THREE.Shape();
  shape.moveTo(startPts[0].x, startPts[0].y);
  for (let i = 1; i < startPts.length; i += 1) shape.lineTo(startPts[i].x, startPts[i].y);
  for (let i = endPts.length - 1; i >= 0; i -= 1) shape.lineTo(endPts[i].x, endPts[i].y);
  shape.closePath();

  const spanFor = (y0, y1) => {
    let left = -1e9;
    let right = 1e9;
    const steps = 4;
    for (let i = 0; i <= steps; i += 1) {
      const y = y0 + ((y1 - y0) * i) / steps;
      left = Math.max(left, faceX(true, y, false));
      right = Math.min(right, faceX(false, y, false));
    }
    return { left: left + 0.01, right: right - 0.01 };
  };

  (cutouts || []).forEach((cutout) => {
    let y0;
    let y1;
    if (cutout.doorInfo) {
      if (!(cutout.height > 0.02)) return;
      y0 = cutout.floorThickness || 0;
      y1 = y0 + cutout.height;
    } else if (cutout.windowInfo) {
      y0 = cutout.bottomY;
      y1 = cutout.topY;
    } else {
      return;
    }
    if (!(y1 > y0 + 0.02)) return;
    const span = spanFor(y0, y1);
    const x0 = Math.max(cutout.start, span.left);
    const x1 = Math.min(cutout.end, span.right);
    const hy0 = Math.max(y0, 0.01);
    const hy1 = Math.min(y1, shapeTop - 0.01);
    if (!(x1 > x0 + 0.02) || !(hy1 > hy0 + 0.02)) return;
    const hole = new THREE.Path();
    hole.moveTo(x0, hy0);
    hole.lineTo(x1, hy0);
    hole.lineTo(x1, hy1);
    hole.lineTo(x0, hy1);
    hole.lineTo(x0, hy0);
    shape.holes.push(hole);
  });

  return new THREE.ExtrudeGeometry(shape, { depth: thickness, bevelEnabled: false });
}

function shiftSteppedInnerFace(geometry, thickness, faceX) {
  const pos = geometry.attributes.position;
  const arr = pos.array;
  const tol = Math.max(0.04, thickness * 0.05);
  for (let i = 0; i < pos.count; i += 1) {
    const ix = i * 3;
    const x = arr[ix];
    const y = arr[ix + 1];
    const z = arr[ix + 2];
    if (z < thickness * 0.5) continue;
    for (const atStart of [true, false]) {
      const probes = [y, y - 0.003, y + 0.003];
      let matched = null;
      let best = tol;
      for (const sample of probes) {
        const outer = faceX(atStart, sample, false);
        const dist = Math.abs(x - outer);
        if (dist < best) {
          best = dist;
          matched = sample;
        }
      }
      if (matched == null) continue;
      arr[ix] = faceX(atStart, matched, true);
      break;
    }
  }
  pos.needsUpdate = true;
  // Unshare vertices so the step and the miter keep a hard edge.
  const flat = geometry.toNonIndexed();
  geometry.dispose();
  flat.computeVertexNormals();
  flat.computeBoundingBox();
  flat.computeBoundingSphere();
  return flat;
}

export function createWallMesh(instance, wall) {
  // ALWAYS LOG FIRST - This verifies function is called in 3D
  console.log(`[3D Wall Mesh] Creating mesh for Wall ${wall.id}`, {
    wallId: wall.id,
    hasInstance: !!instance,
    hasJoints: !!instance.joints,
    jointsCount: instance.joints?.length || 0,
    hasWalls: !!instance.walls,
    wallsCount: instance.walls?.length || 0
  });

  // The full logic from instance.createWallMesh(wall), using 'instance' for context
  const { start_x, start_y, end_x, end_y, height, thickness, id, fill_gap_mode, gap_fill_height, gap_base_position, windows } = wall;
  const scale = instance.scalingFactor;
  const modelCenter = instance.calculateModelCenter();
  
  // DEBUG for Wall 7255 - check model center calculation
  if (id === 7255) {
    console.log(`[Model Center Debug] Wall ${id}:`, {
      hasProject: !!instance.project,
      projectWidth: instance.project?.width,
      projectLength: instance.project?.length,
      scalingFactor: scale,
      calculatedModelCenter: modelCenter,
      expectedCenter: instance.project ? {
        x: (instance.project.width / 2) * scale,
        z: (instance.project.length / 2) * scale
      } : 'N/A (using fallback)'
    });
  }
  // Snap endpoints to a fixed precision to avoid floating point misalignment
  function snap(val, precision = 0.01) {
    return Math.round(val / precision) * precision;
  }
  let startX = snap(start_x * scale);
  let startZ = snap(start_y * scale);
  let endX = snap(end_x * scale);
  let endZ = snap(end_y * scale);
  // Calculate the wall's midpoint
  const wallMidX = (startX + endX) / 2;
  const wallMidZ = (startZ + endZ) / 2;
  // Calculate the direction to the model center (model center is already scaled)
  const toCenterX = modelCenter.x - wallMidX;
  const toCenterZ = modelCenter.z - wallMidZ;

  // Determine if the wall is horizontal, vertical, or diagonal
  const isHorizontal = Math.abs(start_y - end_y) < 1e-6;
  const isVertical = Math.abs(start_x - end_x) < 1e-6;
  // Compute a consistent inward-facing normal based on model center
  // Use the wall direction and choose the perpendicular that points toward model center
  let finalNormX = 0;
  let finalNormZ = 0;
  {
    // Temporary direction using original (pre-flip) coordinates; will be recalculated after any flip as well
    const dirX0 = endX - startX;
    const dirZ0 = endZ - startZ;
    const len0 = Math.hypot(dirX0, dirZ0) || 1;
    const ux0 = dirX0 / len0;
    const uz0 = dirZ0 / len0;
    // Two perpendiculars; pick the one pointing toward model center
    let nx0 = -uz0;
    let nz0 = ux0;
    const dot0 = nx0 * toCenterX + nz0 * toCenterZ;
    if (dot0 < 0) {
      nx0 = -nx0;
      nz0 = -nz0;
    }
    finalNormX = nx0;
    finalNormZ = nz0;
  }
  // Wall thickness positioning logic will be handled here
  // (Joint flipping logic removed for now)

  const wallDoors = instance.doors.filter((d) => {
    const ids = [d.wall, d.linked_wall, d.wall_id].filter((entry) => entry != null);
    return ids.some((entry) => String(entry) === String(id));
  });
  const wallWindows = windows || [];
  // Determine wall height and base position based on gap-fill mode
  let basePositionY = 0;  // Default: floor level
  let wallHeight;
  let thisWallBaseMm = 0;
  if (fill_gap_mode && gap_fill_height !== null && gap_base_position !== null) {
    // Gap-fill mode: position wall at gap base, use gap height
    thisWallBaseMm = Number(gap_base_position) || 0;
    basePositionY = thisWallBaseMm * scale;
    wallHeight = gap_fill_height * scale;
  } else {
    const wallBaseElevation = resolveWallBaseElevationMm(wall, instance.project);

    // basePositionY is the Y position for the bottom of the wall in 3D space
    // The wall shape is bottom-aligned (Y=0 to Y=wallHeight in local coords)
    // Door holes are created as part of the wall mesh, so they automatically follow the wall's base position
    thisWallBaseMm = wallBaseElevation;
    basePositionY = wallBaseElevation * scale;
    wallHeight = height * scale;
  }
  const wallThickness = thickness * scale;
  // ============================================================================
  // WALL FLIPPING: second face matches the plan
  // ============================================================================
  // The saved line is one face. Local +Z is the other face, the same full
  // thickness offset the plan draws. Reverse start/end when the right-hand
  // normal points the other way, so the solid sits on the plan's second line.
  // A site-edge wall still offsets inward, same as the plan.
  // ============================================================================
  // Joints do NOT affect flipping decisions. Joints only affect:
  // - Wall extension (after flipping)
  // - Wall shortening (butt_in joints, after extension)
  // - 45° cut detection (after extension)
  // ============================================================================
  let finalStartX = startX;
  let finalStartZ = startZ;
  let finalEndX = endX;
  let finalEndZ = endZ;
  // Recorded here rather than inferred later from coordinates: joint extension and
  // butt-in shortening also move finalStart, so comparing it to startX would report a
  // swap that never happened and mirror door positions/hinges.
  let wallEndpointsSwapped = false;
  const faceOffset = planFaceOffsetUnit(wall, instance);
  {
    const dirX0 = endX - startX;
    const dirZ0 = endZ - startZ;
    const len0 = Math.hypot(dirX0, dirZ0) || 1;
    const ux0 = dirX0 / len0;
    const uz0 = dirZ0 / len0;
    // Right-hand perpendicular of start→end
    const rhx = -uz0;
    const rhz = ux0;
    const midX0 = (startX + endX) / 2;
    const midZ0 = (startZ + endZ) / 2;
    const toCenterX0 = modelCenter.x - midX0;
    const toCenterZ0 = modelCenter.z - midZ0;
    const rhDotCenter = faceOffset
      ? rhx * faceOffset.x + rhz * faceOffset.z
      : rhx * toCenterX0 + rhz * toCenterZ0;
    if (rhDotCenter < 0) {
      finalStartX = endX;
      finalStartZ = endZ;
      finalEndX = startX;
      finalEndZ = startZ;
      wallEndpointsSwapped = true;
    }
    if (id === 7255) {
      console.log(`[Flip Debug] Wall ${id} - unified flip:`, {
        isSlant: !isHorizontal && !isVertical,
        rhDotCenter,
        willFlip: rhDotCenter < 0,
        original: { start: { x: startX, z: startZ }, end: { x: endX, z: endZ } },
        final: { start: { x: finalStartX, z: finalStartZ }, end: { x: finalEndX, z: finalEndZ } }
      });
    }
  }
  // Recompute inward normal using final coordinates and final midpoint
  {
    const dirX = finalEndX - finalStartX;
    const dirZ = finalEndZ - finalStartZ;
    const len = Math.hypot(dirX, dirZ) || 1;
    const ux = dirX / len;
    const uz = dirZ / len;
    let nx = -uz;
    let nz = ux;
    const midX = (finalStartX + finalEndX) / 2;
    const midZ = (finalStartZ + finalEndZ) / 2;
    // Model center is already in scaled coordinates, don't scale again
    const toCenterX2 = modelCenter.x - midX;
    const toCenterZ2 = modelCenter.z - midZ;
    // Same side as the plan's second face. Falling back to the model center
    // only when that offset cannot be built.
    const dot = faceOffset
      ? nx * faceOffset.x + nz * faceOffset.z
      : nx * toCenterX2 + nz * toCenterZ2;
    
    // DEBUG for Wall 7255
    if (id === 7255) {
      console.log(`[Normal Debug] Wall ${id} - Normal calculation:`, {
        wallCoords: { start: { x: finalStartX, z: finalStartZ }, end: { x: finalEndX, z: finalEndZ } },
        wallDir: { x: dirX, z: dirZ, len, ux, uz },
        normalBeforeFlip: { x: nx, z: nz },
        midpoint: { x: midX, z: midZ },
        modelCenter: { x: modelCenter.x, z: modelCenter.z },
        toCenter: { x: toCenterX2, z: toCenterZ2 },
        dot,
        willFlip: dot < 0
      });
    }
    
    if (dot < 0) {
      nx = -nx;
      nz = -nz;
    }
    finalNormX = nx;
    finalNormZ = nz;
    
    // DEBUG for Wall 7255 - after flip
    if (id === 7255) {
      console.log(`[Normal Debug] Wall ${id} - Final normal:`, {
        finalNormal: { x: finalNormX, z: finalNormZ },
        note: "This normal points from outer face (database line) to inner face",
        expectedDirection: "Should point downward (positive Z) for Wall 7255"
      });
    }
  }
  // Remember the un-extended tips. A 45_cut only consumes the extension inside the
  // height band it shares with the joining wall, so the part of the end outside that
  // band has to be pulled back here or it protrudes past the mitred corner.
  const preExtStartX = finalStartX;
  const preExtStartZ = finalStartZ;
  const preExtEndX = finalEndX;
  const preExtEndZ = finalEndZ;
  // STEP 1: Extend perpendicular walls to surfaces BEFORE applying joint cuts
  // Simple logic: only extend if walls are perpendicular and not already touching
  if (instance.joints && instance.joints.length > 0) {
    instance.walls.forEach(otherWall => {
      if (String(otherWall.id) === String(id)) return;
      // Check if there's a joint between these walls
      const joint = instance.joints.find(j => 
        (String(j.wall_1) === String(id) && String(j.wall_2) === String(otherWall.id)) ||
        (String(j.wall_2) === String(id) && String(j.wall_1) === String(otherWall.id))
      );
      if (!joint) return; // No joint, skip
      // Get other wall coordinates
      const oSX = snap(otherWall.start_x * scale);
      const oSZ = snap(otherWall.start_y * scale);
      const oEX = snap(otherWall.end_x * scale);
      const oEZ = snap(otherWall.end_y * scale);
      const otherThickness = otherWall.thickness * scale;
      // Check if walls are perpendicular
      const otherIsHorizontal = Math.abs(otherWall.start_y - otherWall.end_y) < 1e-6;
      const otherIsVertical = Math.abs(otherWall.start_x - otherWall.end_x) < 1e-6;
      // Calculate other wall's normal
      // Model center is already in scaled coordinates, don't scale again
      const otherOff = planFaceOffsetUnit(otherWall, instance);
      const otherMidX = (oSX + oEX) / 2;
      const otherMidZ = (oSZ + oEZ) / 2;
      const toOtherCenterX = modelCenter.x - otherMidX;
      const toOtherCenterZ = modelCenter.z - otherMidZ;
      let otherNormX, otherNormZ;
      if (otherIsHorizontal) {
        otherNormX = 0;
        const signZ = otherOff ? otherOff.z : (toOtherCenterZ < 0 ? -1 : 1);
        otherNormZ = signZ >= 0 ? 1 : -1;
      } else if (otherIsVertical) {
        const signX = otherOff ? otherOff.x : (toOtherCenterX < 0 ? -1 : 1);
        otherNormX = signX >= 0 ? 1 : -1;
        otherNormZ = 0;
      } else {
        return; // Not perpendicular, skip
      }
      // Calculate other wall's surfaces
      const otherOuterX = oSX; // For vertical wall, X is constant
      const otherOuterZ = oSZ; // For horizontal wall, Z is constant
      const otherInnerX = oSX + otherNormX * otherThickness;
      const otherInnerZ = oSZ + otherNormZ * otherThickness;
      // Case 1: This wall is horizontal, other wall is vertical
      if (isHorizontal && otherIsVertical) {
        const thisZ = finalStartZ;
        const otherX = oSX;
        const rightmostX = Math.max(otherOuterX, otherInnerX);
        const leftmostX = Math.min(otherOuterX, otherInnerX);
        // Check if vertical wall's Z range overlaps with horizontal wall's Z
        // Partition tips are often inset by host thickness, so allow a thickness of slack.
        const otherMinZ = Math.min(oSZ, oEZ);
        const otherMaxZ = Math.max(oSZ, oEZ);
        const zSlop = otherThickness + 1e-6;
        if (thisZ < otherMinZ - zSlop || thisZ > otherMaxZ + zSlop) return;
        // Determine which endpoint to extend - find which is rightmost and leftmost
        const rightEndpointX = Math.max(finalStartX, finalEndX);
        const leftEndpointX = Math.min(finalStartX, finalEndX);
        const thisCenterX = (finalStartX + finalEndX) / 2;
        if (otherX > thisCenterX) {
          // Vertical wall is on RIGHT - extend rightmost endpoint to rightmost surface
          // Skip when already clear of the near (left) face — e.g. pre-inset partitions
          if (rightEndpointX <= leftmostX + 1e-9 && rightEndpointX < rightmostX) {
            // Update whichever endpoint is the rightmost one
            if (finalEndX > finalStartX) {
              finalEndX = rightmostX;
            } else {
              finalStartX = rightmostX;
            }
          }
        } else {
          // Vertical wall is on LEFT - extend leftmost endpoint to leftmost surface
          // Skip when already clear of the near (right) face — e.g. pre-inset partitions
          if (leftEndpointX >= rightmostX - 1e-9 && leftEndpointX > leftmostX) {
            // Update whichever endpoint is the leftmost one
            if (finalStartX < finalEndX) {
              finalStartX = leftmostX;
            } else {
              finalEndX = leftmostX;
            }
          }
        }
      }
      // Case 2: This wall is vertical, other wall is horizontal
      else if (isVertical && otherIsHorizontal) {
        const thisX = finalStartX;
        const otherZ = oSZ;
        const topmostZ = Math.max(otherOuterZ, otherInnerZ);
        const bottommostZ = Math.min(otherOuterZ, otherInnerZ);
        // Check if horizontal wall's X range overlaps with vertical wall's X
        // Allow endpoint touch (partition tips sit on host end).
        const otherMinX = Math.min(oSX, oEX);
        const otherMaxX = Math.max(oSX, oEX);
        const xSlop = otherThickness + 1e-6;
        if (thisX < otherMinX - xSlop || thisX > otherMaxX + xSlop) return;
        // Determine which endpoint to extend - find which is topmost and bottommost
        const topEndpointZ = Math.max(finalStartZ, finalEndZ);
        const bottomEndpointZ = Math.min(finalStartZ, finalEndZ);
        const thisCenterZ = (finalStartZ + finalEndZ) / 2;
        if (otherZ > thisCenterZ) {
          // Horizontal wall is on TOP - extend topmost endpoint to topmost surface
          // Also allow pre-inset tips that sit outside the host face slab (partition create).
          if (
            (topEndpointZ >= bottommostZ - 1e-9 && topEndpointZ < topmostZ)
            || (topEndpointZ < bottommostZ - 1e-9 && topEndpointZ >= bottommostZ - otherThickness - 1e-9)
          ) {
            if (finalEndZ > finalStartZ) {
              finalEndZ = topmostZ;
            } else {
              finalStartZ = topmostZ;
            }
          }
        } else {
          // Horizontal wall is on BOTTOM - extend bottommost endpoint to bottommost surface
          // Also allow pre-inset tips that sit outside the host face slab (partition create).
          if (
            (bottomEndpointZ <= topmostZ + 1e-9 && bottomEndpointZ > bottommostZ)
            || (bottomEndpointZ > topmostZ + 1e-9 && bottomEndpointZ <= topmostZ + otherThickness + 1e-9)
          ) {
            if (finalStartZ < finalEndZ) {
              finalStartZ = bottommostZ;
            } else {
              finalEndZ = bottommostZ;
            }
          }
        }
      }
    });
  }
  // ============================================================================
  // STEP 1.5: BUTT-IN JOINT SHORTENING
  // ============================================================================
  // After extension, apply butt_in joint shortening
  // For butt_in joints, wall_1 should be shortened by the joining wall's thickness
  // wall_2 should remain extended (already done above)
  // This happens AFTER extension, so the wall first extends to meet, then shortens back
  // ============================================================================
  const wallDx = finalEndX - finalStartX;
  const wallDz = finalEndZ - finalStartZ;
  const wallLength = Math.hypot(wallDx, wallDz);
  const wallDirX = wallLength > 0 ? wallDx / wallLength : 0;
  const wallDirZ = wallLength > 0 ? wallDz / wallLength : 0;
  // Check for butt_in joints at start and end
  // CRITICAL: We need to check ALL butt_in joints and shorten BOTH sides if needed
  // A wall can have multiple butt_in joints - one at start and one at end
  const buttInJoints = instance.joints ? instance.joints.filter(j => 
    j.joining_method === 'butt_in' && (String(j.wall_1) === String(id) || String(j.wall_2) === String(id))
  ) : [];
  // Track which sides need to be shortened
  let shouldShortenStart = false;
  let shouldShortenEnd = false;
  let startShorteningThickness = 0;
  let endShorteningThickness = 0;
  // Heights over which the joining wall is actually present. The setback below shortens the
  // whole wall, so anywhere outside these bands has to be pushed back out to full length —
  // otherwise a wall butting into a shorter one is left hanging in mid-air above it.
  let startButtBand = null;
  let endButtBand = null;
  const mergeButtBand = (atStart, band) => {
    if (!band?.valid) return;
    const current = atStart ? startButtBand : endButtBand;
    const merged = current
      ? { min: Math.min(current.min, band.min), max: Math.max(current.max, band.max) }
      : { min: band.min, max: band.max };
    if (atStart) startButtBand = merged;
    else endButtBand = merged;
  };
  if (buttInJoints.length > 0) {
    buttInJoints.forEach(j => {
      // Find the other wall in this joint
      const otherWallId = j.wall_1 === id ? j.wall_2 : j.wall_1;
      const otherWall = instance.walls.find(w => String(w.id) === String(otherWallId));
      if (!otherWall) return;
      // Check if THIS wall is wall_1 (the one that should be shortened)
      const isWall1 = String(j.wall_1) === String(id);
      // Get the joining wall's thickness
      const joiningWallThickness = (otherWall.thickness || wallThickness) * scale;
      // Get other wall coordinates to find intersection
      let oSX = snap(otherWall.start_x * scale);
      let oSZ = snap(otherWall.start_y * scale);
      let oEX = snap(otherWall.end_x * scale);
      let oEZ = snap(otherWall.end_y * scale);
      // Calculate intersection point
      const intersection = calculateLineIntersection(
        finalStartX, finalStartZ, finalEndX, finalEndZ,
        oSX, oSZ, oEX, oEZ,
        true // allowExtended = true
      );
      if (!intersection) return;
      const jointX = snap(intersection.x);
      const jointZ = snap(intersection.z);
      // In a T the joint lands mid-span on the through wall and on a tip of the wall that
      // butts into it, so the tip owner is the one to shorten no matter which slot it holds
      // in the joint record. Corners have a tip on both walls and stay on the wall_1 rule,
      // otherwise both sides would pull back and open a gap.
      const otherTipTol = Math.max(joiningWallThickness, wallThickness) * 1.5;
      const otherPassesThrough =
        Math.hypot(jointX - oSX, jointZ - oSZ) > otherTipTol &&
        Math.hypot(jointX - oEX, jointZ - oEZ) > otherTipTol;
      if (!isWall1 && !otherPassesThrough) return;
      // Check if joint is at start or end
      const startDist = Math.hypot(jointX - finalStartX, jointZ - finalStartZ);
      const endDist = Math.hypot(jointX - finalEndX, jointZ - finalEndZ);
      // Solve for where the tip has to land instead of subtracting a fixed thickness.
      // The saved line is one face. The other face is a full thickness away, on the
      // same side the plan draws. The tip stops on whichever of those two faces is
      // nearer this wall's body. That covers a slanted meeting, pulls back a tip
      // drawn through the host, and leaves a tip that is already flush alone.
      const otherLen = Math.hypot(oEX - oSX, oEZ - oSZ) || 1;
      const oux = (oEX - oSX) / otherLen;
      const ouz = (oEZ - oSZ) / otherLen;
      const sinBetween = Math.abs(wallDirX * ouz - wallDirZ * oux);
      if (sinBetween < 0.1) return; // near-colinear: no face to stop against
      const hostFace = planFaceOffsetUnit(otherWall, instance);
      let onx = -ouz;
      let onz = oux;
      if (hostFace) {
        onx = hostFace.x;
        onz = hostFace.z;
      } else if (onx * (modelCenter.x - (oSX + oEX) / 2) + onz * (modelCenter.z - (oSZ + oEZ) / 2) < 0) {
        onx = -onx;
        onz = -onz;
      }
      // Where this wall's line crosses the joining wall's far face, relative to the joint.
      const farFaceHit = calculateLineIntersection(
        finalStartX, finalStartZ, finalEndX, finalEndZ,
        oSX + onx * joiningWallThickness, oSZ + onz * joiningWallThickness,
        oEX + onx * joiningWallThickness, oEZ + onz * joiningWallThickness,
        true
      );
      if (!farFaceHit) return;
      // Project both face crossings onto the wall; the larger one lies toward the end tip.
      const alongJoint = jointX * wallDirX + jointZ * wallDirZ;
      const alongFar = farFaceHit.x * wallDirX + farFaceHit.z * wallDirZ;
      const nearFaceForStart = Math.max(alongJoint, alongFar);
      const nearFaceForEnd = Math.min(alongJoint, alongFar);
      const startInset = nearFaceForStart - (finalStartX * wallDirX + finalStartZ * wallDirZ);
      const endInset = (finalEndX * wallDirX + finalEndZ * wallDirZ) - nearFaceForEnd;
      // The joint must belong to this tip, otherwise the through wall of a T would be cut.
      // Scaled by 1/sin because an oblique meeting puts the faces further apart.
      const tipJointLimit = (joiningWallThickness * 3) / sinBetween + 1e-6;
      const insetEps = Math.max(1e-6, wallThickness * 1e-3);
      const isCloserToStart = startDist < endDist;

      // Split-host T: same tip may also be 45° to the colinear partner (e.g. 8709↔8715
      // 45° + 8709↔8716 butt-in). Do not pull the tip back — that reopens the corner gap.
      const has45CutAtSameEnd = (instance.joints || []).some((j45) => {
        if (j45.joining_method !== '45_cut') return false;
        if (String(j45.wall_1) !== String(id) && String(j45.wall_2) !== String(id)) return false;
        const other45Id = String(j45.wall_1) === String(id) ? j45.wall_2 : j45.wall_1;
        const other45 = instance.walls.find((w) => String(w.id) === String(other45Id));
        if (!other45) return false;
        const hit45 = calculateLineIntersection(
          finalStartX, finalStartZ, finalEndX, finalEndZ,
          snap(other45.start_x * scale), snap(other45.start_y * scale),
          snap(other45.end_x * scale), snap(other45.end_y * scale),
          true
        );
        if (!hit45) return false;
        const dStart45 = Math.hypot(hit45.x - finalStartX, hit45.z - finalStartZ);
        const dEnd45 = Math.hypot(hit45.x - finalEndX, hit45.z - finalEndZ);
        return isCloserToStart ? dStart45 < dEnd45 : dEnd45 < dStart45;
      });
      if (has45CutAtSameEnd) return;

      const overlapBand = getJointOverlapLocalYBand(
        wall,
        otherWall,
        scale,
        instance.project,
        thisWallBaseMm,
        wallHeight
      );
      // The two walls never share a height, so there is no face to butt against anywhere.
      // Setting the tip back here would just open a gap along the whole wall.
      if (!overlapBand.valid) return;
      if (isCloserToStart && startDist <= tipJointLimit && startInset > insetEps) {
        shouldShortenStart = true;
        // Several butt-ins can share a tip: obey the one demanding the deepest setback
        startShorteningThickness = Math.max(startShorteningThickness, startInset);
        mergeButtBand(true, overlapBand);
      }
      if (!isCloserToStart && endDist <= tipJointLimit && endInset > insetEps) {
        shouldShortenEnd = true;
        endShorteningThickness = Math.max(endShorteningThickness, endInset);
        mergeButtBand(false, overlapBand);
      }
      // Debug logging for wall 7185
      if (id === 7185) {
        console.log(`[Butt-In Debug] Wall ${id} - Joint ${j.id} with wall ${otherWallId}:`, {
          isWall1,
          intersection: { x: jointX, z: jointZ },
          thisWallStart: { x: finalStartX, z: finalStartZ },
          thisWallEnd: { x: finalEndX, z: finalEndZ },
          startDist,
          endDist,
          startInset,
          endInset,
          tipJointLimit,
          otherPassesThrough,
          isCloserToStart,
          shouldShortenStart,
          shouldShortenEnd,
          joiningWallThickness
        });
      }
    });
    // Apply shortening to BOTH sides if needed
    if (shouldShortenStart) {
      // Shorten the wall by moving the start point inward along the wall direction
      // Move inward by the joining wall's thickness
      const originalStartX = finalStartX;
      const originalStartZ = finalStartZ;
      finalStartX = finalStartX + wallDirX * startShorteningThickness;
      finalStartZ = finalStartZ + wallDirZ * startShorteningThickness;
      console.log(`[Butt-In Joint] Wall ${id} (wall_1) - START shortened by ${startShorteningThickness}mm:`, {
        wallId: id,
        jointCount: buttInJoints.length,
        startShorteningThickness,
        originalStart: { x: originalStartX, z: originalStartZ },
        shortenedStart: { x: finalStartX, z: finalStartZ }
      });
    }
    if (shouldShortenEnd) {
      // Shorten the wall by moving the end point inward along the wall direction
      // Move inward by the joining wall's thickness
      const originalEndX = finalEndX;
      const originalEndZ = finalEndZ;
      finalEndX = finalEndX - wallDirX * endShorteningThickness;
      finalEndZ = finalEndZ - wallDirZ * endShorteningThickness;
      console.log(`[Butt-In Joint] Wall ${id} (wall_1) - END shortened by ${endShorteningThickness}mm:`, {
        wallId: id,
        jointCount: buttInJoints.length,
        endShorteningThickness,
        originalEnd: { x: originalEndX, z: originalEndZ },
        shortenedEnd: { x: finalEndX, z: finalEndZ }
      });
    }
  }
  // The setback above moved the whole tip. Where the joining wall only covers part of this
  // wall's height, the rest must be handed back its length in the mesh below.
  const buttBandEps = Math.max(wallHeight * 1e-4, 1e-3);
  const isPartialBand = (band) =>
    !!band && (band.min > buttBandEps || band.max < wallHeight - buttBandEps);
  const startButtPushOut =
    shouldShortenStart && isPartialBand(startButtBand) ? startShorteningThickness : 0;
  const endButtPushOut =
    shouldShortenEnd && isPartialBand(endButtBand) ? endShorteningThickness : 0;
  // STEP 1b: For slant / non-ortho 45_cut joints, snap this wall's nearer tip to the
  // centerline intersection (STEP 1 only extends axis-aligned H↔V pairs).
  if (instance.joints && instance.joints.length > 0) {
    instance.joints.forEach((j) => {
      if (j.joining_method !== '45_cut') return;
      if (String(j.wall_1) !== String(id) && String(j.wall_2) !== String(id)) return;
      const otherWallId = String(j.wall_1) === String(id) ? j.wall_2 : j.wall_1;
      const otherWall = instance.walls.find((w) => String(w.id) === String(otherWallId));
      if (!otherWall) return;
      const otherIsH = Math.abs(otherWall.start_y - otherWall.end_y) < 1e-6;
      const otherIsV = Math.abs(otherWall.start_x - otherWall.end_x) < 1e-6;
      const thisAxis = isHorizontal || isVertical;
      const otherAxis = otherIsH || otherIsV;
      if (thisAxis && otherAxis) return;

      const oSX = snap(otherWall.start_x * scale);
      const oSZ = snap(otherWall.start_y * scale);
      const oEX = snap(otherWall.end_x * scale);
      const oEZ = snap(otherWall.end_y * scale);
      const intersection = calculateLineIntersection(
        finalStartX,
        finalStartZ,
        finalEndX,
        finalEndZ,
        oSX,
        oSZ,
        oEX,
        oEZ,
        true
      );
      if (!intersection) return;
      const jx = snap(intersection.x);
      const jz = snap(intersection.z);
      const startDist = Math.hypot(jx - finalStartX, jz - finalStartZ);
      const endDist = Math.hypot(jx - finalEndX, jz - finalEndZ);
      const snapTol = Math.max(0.2, wallThickness * 3);
      if (startDist <= endDist && startDist < snapTol) {
        finalStartX = jx;
        finalStartZ = jz;
      } else if (endDist < startDist && endDist < snapTol) {
        finalEndX = jx;
        finalEndZ = jz;
      }
    });
  }
  // How far each tip travelled outward during extension, measured along the wall.
  // Negative means the tip moved inward (butt-in shortening), which needs no pull-back.
  const extDx = finalEndX - finalStartX;
  const extDz = finalEndZ - finalStartZ;
  const extLen = Math.hypot(extDx, extDz) || 1;
  const extUx = extDx / extLen;
  const extUz = extDz / extLen;
  const startExtensionDist = Math.max(
    0,
    -((finalStartX - preExtStartX) * extUx + (finalStartZ - preExtStartZ) * extUz)
  );
  const endExtensionDist = Math.max(
    0,
    (finalEndX - preExtEndX) * extUx + (finalEndZ - preExtEndZ) * extUz
  );
  // STEP 2: Now detect 45° cut joints using extended coordinates
  // After extension, walls meet at exact intersection points, so we can detect joints accurately
  let hasStart45 = false;
  let hasEnd45 = false;
  let startJointInfo = null;
  let endJointInfo = null;
  let startMiterXs = null;
  let endMiterXs = null;
  // Determine which face to cut from (inner vs outer) at start/end based on joining wall side
  let startCutOnInner = false;
  let endCutOnInner = false;
  // Height band for partial miters (taller wall joining shorter wall)
  let startCutYMin = 0;
  let startCutYMax = wallHeight;
  let endCutYMin = 0;
  let endCutYMax = wallHeight;
  let startCutYInitialized = false;
  let endCutYInitialized = false;
  const mergeCutYBand = (atStart, band) => {
    if (!band?.valid) return;
    if (atStart) {
      if (!startCutYInitialized) {
        startCutYMin = band.min;
        startCutYMax = band.max;
        startCutYInitialized = true;
      } else {
        startCutYMin = Math.min(startCutYMin, band.min);
        startCutYMax = Math.max(startCutYMax, band.max);
      }
    } else if (!endCutYInitialized) {
      endCutYMin = band.min;
      endCutYMax = band.max;
      endCutYInitialized = true;
    } else {
      endCutYMin = Math.min(endCutYMin, band.min);
      endCutYMax = Math.max(endCutYMax, band.max);
    }
  };
  // Same reach as the plan: a tip within one wall thickness of the crossing is
  // at the joint. A stored long tip already sits on the other wall's far face,
  // one thickness past the line crossing, so a 10 mm test never sees it and the
  // miter is skipped. Any stretch applied above is added on top of that reach.
  const planJointTolMm = DIMENSION_CONFIG.WALL_JOINT_TOLERANCE_MM ?? 35;
  const tipReachFor = (otherWall) => {
    const thisThkMm = Number(thickness) || 100;
    const otherThkMm = Number(otherWall?.thickness) || thisThkMm;
    const partition = String(wall.application_type || '').toLowerCase() === 'partition';
    const reachMm = partition
      ? Math.max(planJointTolMm, thisThkMm * 2 + 1, otherThkMm + 1)
      : Math.max(planJointTolMm, thisThkMm + 1, otherThkMm + 1);
    return reachMm * scale;
  };
  // After extension, check for 45_cut joints at the extended endpoints
  // Use the intersection points that were already calculated during extension
  const jointsFor45 = withColinearHeightStandIns(instance.joints, instance.walls, instance.project);
  if (jointsFor45.length) {
    jointsFor45.forEach(j => {
      if (j.joining_method === '45_cut' && (String(j.wall_1) === String(id) || String(j.wall_2) === String(id))) {
        // Find the other wall in this joint
        const otherWallId = String(j.wall_1) === String(id) ? j.wall_2 : j.wall_1;
        const otherWall = instance.walls.find(w => String(w.id) === String(otherWallId));
        if (otherWall) {
          // Get other wall coordinates
          let oSX = snap(otherWall.start_x * scale);
          let oSZ = snap(otherWall.start_y * scale);
          let oEX = snap(otherWall.end_x * scale);
          let oEZ = snap(otherWall.end_y * scale);
          // Calculate intersection using extended coordinates of THIS wall
          // and original coordinates of OTHER wall (it will be extended when processed)
          const intersection = calculateLineIntersection(
            finalStartX, finalStartZ, finalEndX, finalEndZ,
            oSX, oSZ, oEX, oEZ,
            true // allowExtended = true for 45_cut to find intersections even if extended
          );
          if (!intersection) {
            // Skip if no intersection found
            return; // Continue to next joint
          }
          // Use the intersection point (snapped for precision)
          const jointX = snap(intersection.x);
          const jointZ = snap(intersection.z);
          // After extension, check if this joint is at start or end of THIS wall
          // Use lenient tolerance to account for floating point precision after extension
          const startDist = Math.hypot(jointX - finalStartX, jointZ - finalStartZ);
          const endDist = Math.hypot(jointX - finalEndX, jointZ - finalEndZ);
          // Determine which endpoint is closer to the intersection
          const isCloserToStart = startDist < endDist;
          const jointTolerance = tipReachFor(otherWall);
          const startJointTolerance = jointTolerance + startExtensionDist;
          const endJointTolerance = jointTolerance + endExtensionDist;
          const cutYBand = getJointOverlapLocalYBand(
            wall,
            otherWall,
            scale,
            instance.project,
            thisWallBaseMm,
            wallHeight
          );
          // A drop strip sits on the lower wall, so their ranges only touch.
          // The joint is still real: miter this wall for its whole height.
          if (!cutYBand.valid) {
            if (!rangesTouchMm(wall, otherWall, instance.project)) return;
            cutYBand = { min: 0, max: wallHeight, valid: true };
          }
          // Check if joint is at start endpoint (after extension)
          // Use the closer endpoint if within tolerance, or if significantly closer than the other
          if (isCloserToStart && startDist < startJointTolerance) {
            hasStart45 = true;
            mergeCutYBand(true, cutYBand);
            // Determine if the joining wall lies on the inner side (along inward normal) or outer side
            const joinMidX = (oSX + oEX) / 2;
            const joinMidZ = (oSZ + oEZ) / 2;
            const toJoinX = joinMidX - finalStartX;
            const toJoinZ = joinMidZ - finalStartZ;
            startCutOnInner = (toJoinX * finalNormX + toJoinZ * finalNormZ) > 0;
            // Slant-aware face miter whenever THIS or the OTHER wall is slant.
            // Ortho↔ortho stays on the original ±thickness path (do not set miterXs).
            const otherIsH = Math.abs(otherWall.start_y - otherWall.end_y) < 1e-6;
            const otherIsV = Math.abs(otherWall.start_x - otherWall.end_x) < 1e-6;
            const thisIsSlant = !isHorizontal && !isVertical;
            const otherIsSlant = !otherIsH && !otherIsV;
            if (thisIsSlant || otherIsSlant) {
              const otherNorm = planFaceOffsetUnit(otherWall, instance)
                || getWallInwardNormalXZ(oSX, oSZ, oEX, oEZ, modelCenter);
              const otherThk = (Number(otherWall.thickness) || 0) * scale;
              startMiterXs = compute45MiterLocalXs({
                finalStartX,
                finalStartZ,
                finalEndX,
                finalEndZ,
                finalNormX,
                finalNormZ,
                thisThickness: wallThickness,
                oSX,
                oSZ,
                oEX,
                oEZ,
                otherNormX: otherNorm.x,
                otherNormZ: otherNorm.z,
                otherThickness: otherThk,
                atStart: true,
                cutOnInner: startCutOnInner
              });
            }
            startJointInfo = {
              otherWall,
              jointPoint: { x: finalStartX, z: finalStartZ },
              miterXs: startMiterXs
            };
            console.log(`[45° Cut Debug] Wall ${id} - START 45_cut detected:`, {
              wallId: id,
              otherWallId: otherWall.id,
              startDist,
              jointTolerance,
              finalStartX,
              finalStartZ,
              jointX,
              jointZ,
              startCutOnInner,
              thisIsSlant,
              otherIsSlant,
              startMiterXs,
              cutYBand: { min: startCutYMin, max: startCutYMax }
            });
          }
          // Check if joint is at end endpoint (after extension)
          // Use the closer endpoint if within tolerance, or if significantly closer than the other
          if (!isCloserToStart && endDist < endJointTolerance) {
            hasEnd45 = true;
            mergeCutYBand(false, cutYBand);
            const joinMidX = (oSX + oEX) / 2;
            const joinMidZ = (oSZ + oEZ) / 2;
            const toJoinX = joinMidX - finalEndX;
            const toJoinZ = joinMidZ - finalEndZ;
            endCutOnInner = (toJoinX * finalNormX + toJoinZ * finalNormZ) > 0;
            const otherIsH = Math.abs(otherWall.start_y - otherWall.end_y) < 1e-6;
            const otherIsV = Math.abs(otherWall.start_x - otherWall.end_x) < 1e-6;
            const thisIsSlant = !isHorizontal && !isVertical;
            const otherIsSlant = !otherIsH && !otherIsV;
            if (thisIsSlant || otherIsSlant) {
              const otherNorm = planFaceOffsetUnit(otherWall, instance)
                || getWallInwardNormalXZ(oSX, oSZ, oEX, oEZ, modelCenter);
              const otherThk = (Number(otherWall.thickness) || 0) * scale;
              endMiterXs = compute45MiterLocalXs({
                finalStartX,
                finalStartZ,
                finalEndX,
                finalEndZ,
                finalNormX,
                finalNormZ,
                thisThickness: wallThickness,
                oSX,
                oSZ,
                oEX,
                oEZ,
                otherNormX: otherNorm.x,
                otherNormZ: otherNorm.z,
                otherThickness: otherThk,
                atStart: false,
                cutOnInner: endCutOnInner
              });
            }
            endJointInfo = {
              otherWall,
              jointPoint: { x: finalEndX, z: finalEndZ },
              miterXs: endMiterXs
            };
            console.log(`[45° Cut Debug] Wall ${id} - END 45_cut detected:`, {
              wallId: id,
              otherWallId: otherWall.id,
              endDist,
              jointTolerance,
              finalEndX,
              finalEndZ,
              jointX,
              jointZ,
              endCutOnInner,
              thisIsSlant,
              otherIsSlant,
              endMiterXs
            });
          }
        }
      }
    });
  }
  // Debug: Log final 45_cut detection results
  if (hasStart45 || hasEnd45) {
    console.log(`[45° Cut Debug] Wall ${id} - FINAL:`, {
      hasStart45,
      hasEnd45,
      startCutOnInner,
      endCutOnInner
    });
  }
  // Extension already happened in STEP 1 above
  // The 45° cut detection in STEP 2 uses the extended coordinates
  // No need to extend again here
  // console.log('[45° Cut Debug] Final result for wall:', id, 'hasStart45:', hasStart45, 'hasEnd45:', hasEnd45);
  // Calculate wall length using final coordinates (after extension)
  const finalDx = finalEndX - finalStartX;
  const finalDz = finalEndZ - finalStartZ;
  const finalWallLength = Math.hypot(finalDx, finalDz);
  wall._tourRun = {
    ax: finalStartX + instance.modelOffset.x,
    az: finalStartZ + instance.modelOffset.z,
    bx: finalEndX + instance.modelOffset.x,
    bz: finalEndZ + instance.modelOffset.z,
    runLength: finalWallLength,
    halfThickness: wallThickness / 2,
    fullThickness: wallThickness,
  };
  // A miter is applied later by pulling the end-face vertices through the thickness, so a
  // partial-height band needs real vertices at its boundaries. A plain rectangle only has
  // corners at y=0 and y=wallHeight, so a band such as [0, shorterWallTop] moved the bottom
  // corner and left the top one, and the quad between them interpolated into a tapered blade
  // instead of a miter that stops at the joining wall's top.
  // Two points a hair apart give the miter a square step to end on.
  // A butt-in setback needs the same treatment for the same reason, so both share this.
  const cutStepEps = Math.max(wallHeight * 1e-4, 1e-3);
  const buildMiterEdgeYs = (active, cutMin, cutMax) => {
    if (!active) return [];
    const ys = [];
    if (cutMin > 0) ys.push(cutMin - cutStepEps, cutMin);
    if (cutMax < wallHeight) ys.push(cutMax, cutMax + cutStepEps);
    return ys
      .filter((y) => y > cutStepEps && y < wallHeight - cutStepEps)
      .sort((a, b) => a - b)
      .filter((y, i, list) => i === 0 || y > list[i - 1] + cutStepEps * 0.5);
  };
  // A tip is never both mitred and butted: the butt-in pass skips a tip that has a 45° cut.
  const startBandYs = hasStart45
    ? buildMiterEdgeYs(true, startCutYMin, startCutYMax)
    : buildMiterEdgeYs(startButtPushOut > 0, startButtBand?.min ?? 0, startButtBand?.max ?? wallHeight);
  const endBandYs = hasEnd45
    ? buildMiterEdgeYs(true, endCutYMin, endCutYMax)
    : buildMiterEdgeYs(endButtPushOut > 0, endButtBand?.min ?? 0, endButtBand?.max ?? wallHeight);
  const startMiterEdgeYs = startBandYs;
  const endMiterEdgeYs = endBandYs;

  // Cut L: the interior top is rebated by the ceiling thickness. The outer
  // tongue stays full height and is added after the body is extruded.
  const cutLRebateMm = resolveCutLRebateMm(wall, instance.project?.rooms, wallHeight / scale);
  const cutL = cutLRebateMm ? {
    ledgeY: wallHeight - cutLRebateMm.rebateDepth * scale,
    rebateDepth: cutLRebateMm.rebateDepth * scale,
    tongueWidth: cutLRebateMm.tongue * scale,
    gap: cutLRebateMm.gap * scale,
  } : null;
  const shapeTop = cutL ? cutL.ledgeY : wallHeight;
  const belowShapeTop = (y) => y < shapeTop - cutStepEps;

  const wallShape = new instance.THREE.Shape();
  // console.log('[45° Cut Debug] Creating wall shape for wall:', id, 'hasStart45:', hasStart45, 'hasEnd45:', hasEnd45);
  // Face is otherwise a pure rectangle (length X, height Y). Miter is applied in geometry later.
  wallShape.moveTo(0, 0);
  for (const y of startMiterEdgeYs) {
    if (!belowShapeTop(y)) continue;
    wallShape.lineTo(0, y);
  }
  wallShape.lineTo(0, shapeTop);
  wallShape.lineTo(finalWallLength, shapeTop);
  for (let i = endMiterEdgeYs.length - 1; i >= 0; i -= 1) {
    if (!belowShapeTop(endMiterEdgeYs[i])) continue;
    wallShape.lineTo(finalWallLength, endMiterEdgeYs[i]);
  }
  wallShape.lineTo(finalWallLength, 0);
  wallShape.lineTo(0, 0);
  // Add door cutouts
  // IMPORTANT: When wall start/end points are flipped (based on model center positioning only),
  // door positions must also be flipped to maintain correct visual placement.
  // A door at position 0.3 on the original wall should appear at position 0.7 on the flipped wall.
  // NOTE: Flipping is ONLY based on model center, NOT on joints.
  const wasWallFlipped = wallEndpointsSwapped;
  if (wasWallFlipped && wallDoors.length > 0) {
    // Wall was flipped, door positions will be adjusted
  }
  wallDoors.sort((a, b) => a.position_x - b.position_x);
  const cutouts = wallDoors.map(door => {
    const isSlideDoor = (door.door_type === 'slide');
    const isCurtainDoor = door.door_type === 'dock' || door.door_type === 'sectional';
    const isDoubleSidedSlide = isSlideDoor && door.configuration === 'double_sided';
    const doorWidth = door.width * scale;
    // For double-sided slide doors, use full door width (both panels need to fit)
    // For single slide doors, use 95% (slight gap for sliding)
    // For dock and sectional doors, use 100% (exact fit)
    // For swing doors, use 105% (slight overlap for door swing)
    const cutoutWidth = doorWidth * (isDoubleSidedSlide ? 1.0 : isSlideDoor ? 0.95 : isCurtainDoor ? 1.0 : 1.05);
    const doorHeight = door.height * scale * 1.02;
    
    // Get floor thickness to raise the cutout (matching door mesh positioning)
    // Floors are positioned at baseElevation and extend upward by floorThickness
    // Door cutout should start at floorThickness (top of floor) to match door mesh position
    let floorThickness = 150 * scale; // Default: 150mm
    if (instance.project && instance.project.rooms) {
      // Get room for this door
      const room = instance.project.rooms.find(r => r.id === door.room);
      const roomsContainingWall = [];
      instance.project.rooms.forEach(r => {
        const roomWalls = Array.isArray(r.walls) ? r.walls : [];
        const hasWall = roomWalls.some(w => {
          const wallId = typeof w === 'object' ? w.id : w;
          return String(wallId) === String(id);
        });
        if (hasWall) roomsContainingWall.push(r);
      });
      const floorThicknesses = roomsContainingWall
        .map(drawnFloorThicknessMm)
        .filter((thickness) => thickness !== null);
      if (floorThicknesses.length > 0) {
        floorThickness = Math.max(...floorThicknesses) * scale;
      } else if (drawnFloorThicknessMm(room) !== null) {
        floorThickness = drawnFloorThicknessMm(room) * scale;
      }
    }
    
    // If wall was flipped, flip the door position
    const adjustedPositionX = wasWallFlipped ? (1 - door.position_x) : door.position_x;
    const doorPos = adjustedPositionX * finalWallLength;
    
    // Calculate cutout bounds
    const cutoutStart = Math.max(0, doorPos - cutoutWidth / 2);
    const cutoutEnd = Math.min(finalWallLength, doorPos + cutoutWidth / 2);
    
    // Debug logging for door cutout positioning
    if (isDoubleSidedSlide) {
      console.log(`[Door Cutout] Door ${door.id} (double-sided slide):`, {
        doorPositionX: door.position_x,
        adjustedPositionX: adjustedPositionX,
        wasWallFlipped: wasWallFlipped,
        finalWallLength: finalWallLength,
        doorPos: doorPos,
        doorWidth: doorWidth,
        cutoutWidth: cutoutWidth,
        cutoutStart: cutoutStart,
        cutoutEnd: cutoutEnd,
        cutoutCenter: (cutoutStart + cutoutEnd) / 2,
        floorThickness: floorThickness,
        doorHeight: doorHeight,
        cutoutBottomY: floorThickness,
        cutoutTopY: floorThickness + doorHeight
      });
    }
    
    return {
      start: cutoutStart,
      end: cutoutEnd,
      height: doorHeight,
      floorThickness: floorThickness, // Store floor thickness for cutout positioning
      doorInfo: door
    };
  });
  
  // Add window cutouts
  const windowCutouts = wallWindows.map(window => {
    const windowWidth = window.width * scale;
    const windowHeight = window.height * scale;
    
    // If wall was flipped, flip the window position
    const adjustedPositionX = wasWallFlipped ? (1 - window.position_x) : window.position_x;
    const windowPos = adjustedPositionX * finalWallLength;
    
    // Calculate window position vertically (position_y is 0-1, where 0 is bottom, 1 is top)
    // Window center Y position relative to wall height
    const windowCenterY = window.position_y * wallHeight;
    const windowBottomY = windowCenterY - windowHeight / 2;
    const windowTopY = windowCenterY + windowHeight / 2;
    
    // Calculate cutout bounds
    const cutoutStart = Math.max(0, windowPos - windowWidth / 2);
    const cutoutEnd = Math.min(finalWallLength, windowPos + windowWidth / 2);
    
    return {
      start: cutoutStart,
      end: cutoutEnd,
      bottomY: Math.max(0, windowBottomY),
      topY: Math.min(wallHeight, windowTopY),
      windowInfo: window
    };
  });
  
  // Combine door and window cutouts
  const allCutouts = [...cutouts, ...windowCutouts];

  // Openings stay in the wall body. The rebate above the ledge is ceiling, not wall.
  if (cutL) {
    const openingLimit = cutL.ledgeY - Math.max(scale * 2, 0.02);
    for (const cutout of allCutouts) {
      if (cutout.doorInfo) {
        const bottom = cutout.floorThickness || 0;
        if (bottom + cutout.height > openingLimit) {
          cutout.height = Math.max(0, openingLimit - bottom);
        }
      } else if (cutout.windowInfo && cutout.topY > openingLimit) {
        cutout.topY = Math.max(cutout.bottomY, openingLimit);
      }
    }
  }
  
  // Shape already closed above
  for (const cutout of allCutouts) {
    const hole = new instance.THREE.Path();
    // Check if this is a door cutout or window cutout
    if (cutout.doorInfo) {
      if (!(cutout.height > 0.02)) continue;
      // Door cutout starts at floorThickness (top of floor) and extends upward by doorHeight
      const cutoutBottomY = cutout.floorThickness;
      const cutoutTopY = cutout.floorThickness + cutout.height;
      hole.moveTo(cutout.start, cutoutBottomY);
      hole.lineTo(cutout.end, cutoutBottomY);
      hole.lineTo(cutout.end, cutoutTopY);
      hole.lineTo(cutout.start, cutoutTopY);
      hole.lineTo(cutout.start, cutoutBottomY);
    } else if (cutout.windowInfo) {
      if (!(cutout.topY > cutout.bottomY + 0.02)) continue;
      // Window cutout
      hole.moveTo(cutout.start, cutout.bottomY);
      hole.lineTo(cutout.end, cutout.bottomY);
      hole.lineTo(cutout.end, cutout.topY);
      hole.lineTo(cutout.start, cutout.topY);
      hole.lineTo(cutout.start, cutout.bottomY);
    } else {
      continue;
    }
    wallShape.holes.push(hole);
  }
  const extrudeSettings = {
    depth: wallThickness,
    bevelEnabled: false
  };
  // A butt-in that only covers part of the height needs the same vertex pass, to hand the
  // uncovered part of the tip its length back.
  const startOutOfBandShift = hasStart45
    ? (startMiterEdgeYs.length > 0 ? startExtensionDist : 0)
    : -startButtPushOut;
  const endOutOfBandShift = hasEnd45
    ? (endMiterEdgeYs.length > 0 ? -endExtensionDist : 0)
    : endButtPushOut;
  const needsSteppedJoint = startMiterEdgeYs.length > 0 || endMiterEdgeYs.length > 0;
  const startFaceAt = (inner) => {
    if (startMiterXs && Number.isFinite(startMiterXs.xOuter) && Number.isFinite(startMiterXs.xInner)) {
      return inner ? startMiterXs.xInner : startMiterXs.xOuter;
    }
    const w = startCutOnInner ? (inner ? 1 : 0) : (inner ? 0 : 1);
    return w * wallThickness;
  };
  const endFaceAt = (inner) => {
    if (endMiterXs && Number.isFinite(endMiterXs.xOuter) && Number.isFinite(endMiterXs.xInner)) {
      return inner ? endMiterXs.xInner : endMiterXs.xOuter;
    }
    const w = endCutOnInner ? (inner ? 1 : 0) : (inner ? 0 : 1);
    return finalWallLength - w * wallThickness;
  };
  // Outside the joint the wall stops at the back of the miter. The extended
  // tip would otherwise run through the joining wall.
  const startInsetX = Math.max(startFaceAt(false), startFaceAt(true), startOutOfBandShift);
  const endInsetX = Math.min(endFaceAt(false), endFaceAt(true), finalWallLength + endOutOfBandShift);
  const faceX = (atStart, y, inner) => {
    const bandMin = atStart
      ? (hasStart45 ? startCutYMin : (startButtBand?.min ?? 0))
      : (hasEnd45 ? endCutYMin : (endButtBand?.min ?? 0));
    const bandMax = atStart
      ? (hasStart45 ? startCutYMax : (startButtBand?.max ?? wallHeight))
      : (hasEnd45 ? endCutYMax : (endButtBand?.max ?? wallHeight));
    const active = atStart
      ? (hasStart45 || startButtPushOut > 0)
      : (hasEnd45 || endButtPushOut > 0);
    const inBand = active && y >= bandMin - 1e-4 && y <= bandMax + 1e-4;
    if (atStart) {
      if (hasStart45) {
        if (!inBand) return startInsetX;
        if (startMiterXs && Number.isFinite(startMiterXs.xOuter) && Number.isFinite(startMiterXs.xInner)) {
          return inner ? startMiterXs.xInner : startMiterXs.xOuter;
        }
        const w = startCutOnInner ? (inner ? 1 : 0) : (inner ? 0 : 1);
        return w * wallThickness;
      }
      if (startButtPushOut > 0) return inBand ? 0 : -startButtPushOut;
      return 0;
    }
    if (hasEnd45) {
      if (!inBand) return endInsetX;
      if (endMiterXs && Number.isFinite(endMiterXs.xOuter) && Number.isFinite(endMiterXs.xInner)) {
        return inner ? endMiterXs.xInner : endMiterXs.xOuter;
      }
      const w = endCutOnInner ? (inner ? 1 : 0) : (inner ? 0 : 1);
      return finalWallLength - w * wallThickness;
    }
    if (endButtPushOut > 0) return inBand ? finalWallLength : finalWallLength + endButtPushOut;
    return finalWallLength;
  };

  let wallGeometry = null;
  let usedSteppedJoint = false;
  if (needsSteppedJoint) {
    try {
      const splitYs = [];
      const pushSplit = (min, max) => {
        if (min > 0.01 && min < shapeTop - 0.01) splitYs.push(min);
        if (max > 0.01 && max < shapeTop - 0.01) splitYs.push(max);
      };
      if (startMiterEdgeYs.length > 0) {
        pushSplit(hasStart45 ? startCutYMin : (startButtBand?.min ?? 0), hasStart45 ? startCutYMax : (startButtBand?.max ?? wallHeight));
      }
      if (endMiterEdgeYs.length > 0) {
        pushSplit(hasEnd45 ? endCutYMin : (endButtBand?.min ?? 0), hasEnd45 ? endCutYMax : (endButtBand?.max ?? wallHeight));
      }
      wallGeometry = buildSteppedJointGeometry(instance.THREE, {
        shapeTop,
        thickness: wallThickness,
        cutouts: allCutouts,
        splitYs,
        faceX,
      });
      if (wallGeometry) {
        wallGeometry = shiftSteppedInnerFace(wallGeometry, wallThickness, faceX);
        usedSteppedJoint = true;
      }
    } catch (error) {
      console.warn(`[3D Wall Mesh] Stepped joint failed for wall ${id}, using the vertex miter.`, error);
      wallGeometry = null;
    }
  }
  if (!wallGeometry) {
    wallGeometry = new instance.THREE.ExtrudeGeometry(wallShape, extrudeSettings);
    wallGeometry.computeVertexNormals();
  }
  const wallMaterial = createWallSurfaceMaterial(instance.THREE, instance.renderer);
  let wallMesh = new instance.THREE.Mesh(wallGeometry, wallMaterial);
  // Apply 45° cuts using boolean operations if needed
  if (!usedSteppedJoint && (hasStart45 || hasEnd45 || startOutOfBandShift !== 0 || endOutOfBandShift !== 0)) {
    console.log(`[45° Cut Debug] Wall ${id} - Applying 45° cuts:`, {
      hasStart45,
      hasEnd45,
      startCutOnInner,
      endCutOnInner,
      finalWallLength,
      wallHeight,
      wallThickness,
      startBand: [startCutYMin, startCutYMax],
      endBand: [endCutYMin, endCutYMax],
      startBandMm: [startCutYMin / scale, startCutYMax / scale],
      endBandMm: [endCutYMin / scale, endCutYMax / scale],
      wallHeightMm: wallHeight / scale,
      startStepYs: startMiterEdgeYs,
      endStepYs: endMiterEdgeYs,
      startPartial: startMiterEdgeYs.length > 0,
      endPartial: endMiterEdgeYs.length > 0,
      startButtBand,
      endButtBand,
      startButtPushOut,
      endButtPushOut,
      startOutOfBandShift,
      endOutOfBandShift
    });
    wallMesh = apply45DegreeCuts(
      instance,
      wallMesh,
      hasStart45,
      hasEnd45,
      finalWallLength,
      wallHeight,
      wallThickness,
      startCutOnInner,
      endCutOnInner,
      // Band of the joint that owns each tip, so the out-of-band shift is measured against
      // the right heights whether the tip is mitred or butted.
      hasStart45 ? startCutYMin : (startButtBand?.min ?? 0),
      hasStart45 ? startCutYMax : (startButtBand?.max ?? wallHeight),
      hasEnd45 ? endCutYMin : (endButtBand?.min ?? 0),
      hasEnd45 ? endCutYMax : (endButtBand?.max ?? wallHeight),
      startMiterXs,
      endMiterXs,
      startOutOfBandShift,
      endOutOfBandShift
    );
    console.log(`[45° Cut Debug] Wall ${id} - 45° cuts applied successfully`);
    // IMPORTANT: After applying cuts, we need to update the geometry
    // The geometry was modified, so we need to ensure it's properly updated
    wallMesh.geometry.attributes.position.needsUpdate = true;
    wallMesh.geometry.computeBoundingBox();
    wallMesh.geometry.computeVertexNormals();
  } else {
    console.log(`[45° Cut Debug] Wall ${id} - No 45° cuts detected for this wall`);
  }
  prepareWallSurfaceGeometry(instance.THREE, wallMesh.geometry);
  ensureWallSurfaceDetail(instance.THREE, wallMesh, instance.renderer);
  wallMesh.userData.isWall = true;
  // Draw after the ceiling so a shared face shows the wall panel, not a blend.
  wallMesh.renderOrder = 2;
  wallMesh.castShadow = true;
  // Cast-only: wall self-receive causes shadow acne that blinks while orbiting
  wallMesh.receiveShadow = false;
  wallMesh.rotation.y = -Math.atan2(finalDz, finalDx);
  // Position the mesh so the saved line is one face and thickness follows the plan's second face
  wallMesh.position.set(finalStartX + instance.modelOffset.x, basePositionY, finalStartZ + instance.modelOffset.z);
  // IMPORTANT: Create edges AFTER cuts are applied, so edges reflect the modified geometry
  // Use a threshold angle to filter out nearly-coplanar edges (internal edges we don't want to see)
  // Default threshold is 1 degree, but we increase it to ~15 degrees to hide internal edges
  // This prevents unwanted lines from appearing on walls (like vertical lines from geometry artifacts)
  const edgeThreshold = 15; // degrees - only show edges with dihedral angle > 15 degrees
  let edgeLines = null;
  if (THREE_CONFIG.EDGE_LINES?.ENABLED) {
    const edges = new instance.THREE.EdgesGeometry(wallMesh.geometry, edgeThreshold);
    // Drop earcut diagonals on the long faces (partial 45° / fill-gap joints)
    const noCapDiags = stripInteriorCapDiagonals(instance.THREE, edges, wallThickness, 0.08);
    // Drop bottom horizontal edges — they z-fight floor/ground and blink while orbiting
    const filtered = stripNearBottomHorizontalEdges(instance.THREE, noCapDiags, 0.08);
    edgeLines = createFatLineSegmentsFromEdgesGeometry(filtered, {
      color: THREE_CONFIG.EDGE_LINES?.COLOR ?? 0x94a3b8,
      linewidth: THREE_CONFIG.EDGE_LINES?.LINEWIDTH ?? THREE_CONFIG.RENDERER.SCREEN_LINE_WIDTH_PX,
      transparent: (THREE_CONFIG.EDGE_LINES?.OPACITY ?? 1) < 1,
      opacity: THREE_CONFIG.EDGE_LINES?.OPACITY ?? 1,
      depthTest: true,
      depthWrite: false,
      renderOrder: 2,
    });
  }
  
  // Debug: Log edge count for wall 7083 to help diagnose the line issue
  if (id === 7083 && edgeLines) {
    console.log(`[Wall 7083 Edge Debug] edge lines enabled`, {
      edgeThreshold,
      geometryVertices: wallMesh.geometry.attributes.position.count,
      geometryFaces: wallMesh.geometry.attributes.position.count / 3
    });
  }
  
  if (edgeLines) {
    wallMesh.add(edgeLines);
  }
  
  // Add black outlines for door and window holes (cutouts)
  // Door holes are in the wall's local coordinate system:
  // - X: along the wall (0 to finalWallLength)
  // - Y: vertical (0 to wallHeight, with cutout at floorThickness to floorThickness + height)
  // - Z: wall thickness (0 to wallThickness, cutout is at z = 0, the outer face)
  
  // Debug: Log cutout info for wall 7083
  if (id === 7083) {
    console.log(`[Wall 7083 Cutout Debug] allCutouts count: ${allCutouts.length}`, {
      cutouts: cutouts.map(c => ({ start: c.start, end: c.end, height: c.height, doorInfo: c.doorInfo?.id })),
      windowCutouts: windowCutouts.map(c => ({ start: c.start, end: c.end, bottomY: c.bottomY, topY: c.topY })),
      wallDoors: wallDoors.map(d => ({ id: d.id, wall: d.wall })),
      wallWindows: wallWindows.length,
      finalWallLength: finalWallLength
    });
  }
  
  // Skip outline creation if there are no cutouts
  if (allCutouts.length === 0) {
    if (id === 7083) {
      console.log(`[Wall 7083] No cutouts to draw outlines for`);
    }
  } else {
    for (const cutout of allCutouts) {
    // Validate cutout data - skip invalid cutouts that could cause unwanted lines
    if (cutout.start === undefined || cutout.end === undefined || 
        isNaN(cutout.start) || isNaN(cutout.end) ||
        cutout.start >= cutout.end || cutout.start < 0 || cutout.end > finalWallLength) {
      if (id === 7083) {
        console.warn(`[Wall 7083] Skipping invalid cutout:`, cutout);
      }
      continue;
    }
    
    let cutoutBottomY, cutoutTopY;
    if (cutout.doorInfo) {
      if (!cutout.floorThickness || !cutout.height || 
          isNaN(cutout.floorThickness) || isNaN(cutout.height) ||
          cutout.height <= 0) {
        if (id === 7083) {
          console.warn(`[Wall 7083] Skipping invalid door cutout:`, cutout);
        }
        continue;
      }
      cutoutBottomY = cutout.floorThickness;
      cutoutTopY = cutout.floorThickness + cutout.height;
    } else if (cutout.windowInfo) {
      if (cutout.bottomY === undefined || cutout.topY === undefined ||
          isNaN(cutout.bottomY) || isNaN(cutout.topY) ||
          cutout.bottomY >= cutout.topY || cutout.topY > wallHeight) {
        if (id === 7083) {
          console.warn(`[Wall 7083] Skipping invalid window cutout:`, cutout);
        }
        continue;
      }
      cutoutBottomY = cutout.bottomY;
      cutoutTopY = cutout.topY;
    } else {
      continue;
    }
    
    // Validate Y coordinates
    if (cutoutBottomY < 0 || cutoutTopY > wallHeight || cutoutBottomY >= cutoutTopY) {
      if (id === 7083) {
        console.warn(`[Wall 7083] Skipping cutout with invalid Y coordinates:`, {
          cutoutBottomY,
          cutoutTopY,
          wallHeight
        });
      }
      continue;
    }
    
    // Hole rectangle outline in wall local space: X along wall, Y vertical, Z depth
    const vertices = new Float32Array([
      // Bottom edge
      cutout.start, cutoutBottomY, 0,
      cutout.end, cutoutBottomY, 0,
      // Right edge
      cutout.end, cutoutBottomY, 0,
      cutout.end, cutoutTopY, 0,
      // Top edge
      cutout.end, cutoutTopY, 0,
      cutout.start, cutoutTopY, 0,
      // Left edge
      cutout.start, cutoutTopY, 0,
      cutout.start, cutoutBottomY, 0
    ]);
    if (THREE_CONFIG.EDGE_LINES?.ENABLED) {
      const outlineLines = createFatLineSegmentsFromPositions(vertices, {
        color: THREE_CONFIG.EDGE_LINES?.COLOR_OPENING ?? 0x64748b,
        linewidth: THREE_CONFIG.EDGE_LINES?.LINEWIDTH ?? THREE_CONFIG.RENDERER.SCREEN_LINE_WIDTH_PX,
        transparent: (THREE_CONFIG.EDGE_LINES?.OPACITY ?? 1) < 1,
        opacity: THREE_CONFIG.EDGE_LINES?.OPACITY ?? 1,
        depthTest: true,
        depthWrite: false,
        renderOrder: 2,
      });
      wallMesh.add(outlineLines);
    }
    
    if (id === 7083) {
      console.log(`[Wall 7083] Created cutout outline:`, {
        start: cutout.start,
        end: cutout.end,
        bottomY: cutoutBottomY,
        topY: cutoutTopY,
        type: cutout.doorInfo ? 'door' : 'window'
      });
    }
    }
  }
  
  for (const cutout of cutouts) {
    const mid = (cutout.start + cutout.end) / 2;
    const centerX = finalStartX + (finalDx / finalWallLength) * mid;
    const centerZ = finalStartZ + (finalDz / finalWallLength) * mid;
    const doorX = centerX + instance.modelOffset.x;
    const doorZ = centerZ + instance.modelOffset.z;
    
    // Ensure windows are preserved when setting calculatedPosition
    const doorInfo = cutout.doorInfo;
    const isDoubleSidedSlide = doorInfo.door_type === 'slide' && doorInfo.configuration === 'double_sided';
    
    if (!doorInfo.calculatedPosition) {
      doorInfo.calculatedPosition = {};
    }
    doorInfo.calculatedPosition = {
      x: doorX,
      z: doorZ,
      angle: Math.atan2(finalDz, finalDx),
      width: cutout.end - cutout.start,
      height: cutout.height,
      depth: wallThickness,
      wasWallFlipped: wasWallFlipped,
      wallId: String(id),
      runStartX: finalStartX + instance.modelOffset.x,
      runStartZ: finalStartZ + instance.modelOffset.z,
      runEndX: finalEndX + instance.modelOffset.x,
      runEndZ: finalEndZ + instance.modelOffset.z,
      runLength: finalWallLength,
      cutoutStart: cutout.start,
      cutoutEnd: cutout.end,
    };
    
    // Debug logging for door position calculation
    if (isDoubleSidedSlide) {
      console.log(`[Door Position] Door ${doorInfo.id} (double-sided slide) calculatedPosition:`, {
        cutoutStart: cutout.start,
        cutoutEnd: cutout.end,
        cutoutMid: mid,
        centerX: centerX,
        centerZ: centerZ,
        doorX: doorX,
        doorZ: doorZ,
        cutoutWidth: cutout.end - cutout.start,
        doorWidth: doorInfo.width * instance.scalingFactor
      });
    }
    
    // Debug: Log if door has windows
    if (doorInfo.windows && doorInfo.windows.length > 0) {
      console.log(`[createWallMesh] Door ${doorInfo.id} has ${doorInfo.windows.length} window(s) when setting calculatedPosition`);
    }
  }
  
  // Add window glass panels
  if (wallWindows.length > 0) {
    const glassCfg = THREE_CONFIG.MATERIALS.GLASS || {};
    const frameCfg = THREE_CONFIG.MATERIALS.WINDOW_FRAME || THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {};
    const glassMaterial = makeGlassMaterial(instance.THREE, glassCfg);
    const frameMaterial = makeStdMaterial(instance.THREE, frameCfg);
    const glassThickness = mmToWorld(scale, THREE_CONFIG.DOOR_DETAIL?.GLASS_THICKNESS_MM ?? 10);
    const liningW = mmToWorld(scale, THREE_CONFIG.DOOR_DETAIL?.GLAZING_LINING_MM ?? 22);
    const zMid = wallThickness / 2;
    
    // Find the corresponding window cutout for each window to get exact positioning
    for (const window of wallWindows) {
      const windowWidth_scaled = window.width * scale;
      const windowHeight_scaled = window.height * scale;
      
      // Find the matching cutout for this window
      const matchingCutout = windowCutouts.find(c => c.windowInfo.id === window.id);
      if (!matchingCutout) continue;
      
      // Calculate window center from cutout bounds
      const windowCenterX_local = (matchingCutout.start + matchingCutout.end) / 2;
      const windowCenterY_local = (matchingCutout.bottomY + matchingCutout.topY) / 2;
      const glassW = Math.max(0.02, windowWidth_scaled - liningW * 2);
      const glassH = Math.max(0.02, windowHeight_scaled - liningW * 2);
      
      const glassGeometry = new instance.THREE.BoxGeometry(glassW, glassH, glassThickness);
      const glassMesh = new instance.THREE.Mesh(glassGeometry, glassMaterial);
      glassMesh.position.set(windowCenterX_local, windowCenterY_local, zMid);
      glassMesh.userData.isDoorGlass = true;
      wallMesh.add(glassMesh);

      const liningInnerH = Math.max(0.01, windowHeight_scaled - liningW * 2);
      const topFrame = new instance.THREE.Mesh(
        new instance.THREE.BoxGeometry(windowWidth_scaled, liningW, wallThickness),
        frameMaterial
      );
      topFrame.position.set(windowCenterX_local, windowCenterY_local + windowHeight_scaled / 2 - liningW / 2, zMid);
      wallMesh.add(topFrame);
      const bottomFrame = new instance.THREE.Mesh(
        new instance.THREE.BoxGeometry(windowWidth_scaled, liningW, wallThickness),
        frameMaterial
      );
      bottomFrame.position.set(windowCenterX_local, windowCenterY_local - windowHeight_scaled / 2 + liningW / 2, zMid);
      wallMesh.add(bottomFrame);
      if (liningInnerH > 0.01) {
        const leftFrame = new instance.THREE.Mesh(
          new instance.THREE.BoxGeometry(liningW, liningInnerH, wallThickness),
          frameMaterial
        );
        leftFrame.position.set(windowCenterX_local - windowWidth_scaled / 2 + liningW / 2, windowCenterY_local, zMid);
        wallMesh.add(leftFrame);
        const rightFrame = new instance.THREE.Mesh(
          new instance.THREE.BoxGeometry(liningW, liningInnerH, wallThickness),
          frameMaterial
        );
        rightFrame.position.set(windowCenterX_local + windowWidth_scaled / 2 - liningW / 2, windowCenterY_local, zMid);
        wallMesh.add(rightFrame);
      }
    }
  }
  
  applyWallFaceSideMaterials(instance.THREE, wallMesh, instance.renderer, {
    side1: {
      side: 1,
      material: wall.inner_face_material || 'PPGI',
      thickness: wall.inner_face_thickness ?? 0.5,
    },
    side2: {
      side: 2,
      material: wall.outer_face_material || 'PPGI',
      thickness: wall.outer_face_thickness ?? 0.5,
    },
    // Local +Z is the plan's second face. Side 1 follows the drawn wall direction.
    side1OnPositiveZ: !wallEndpointsSwapped,
  });

  if (cutL) {
    const center = instance.calculateModelCenter?.();
    const centerModel = center
      ? { x: center.x / scale, y: center.z / scale }
      : null;
    // The ceiling rebate follows the room, not the 45° miter flip. That flip
    // keeps the wall thickness stable at a corner, and on a shared wall it
    // points the step into the neighbouring ceiling.
    const interiorNormal = getWallInteriorNormalModel(
      wall,
      instance.project?.rooms || [],
      centerModel,
      null
    );
    addCutLJointDetails(instance, wallMesh, {
      shapeTop,
      wallThickness,
      wallLength: finalWallLength,
      rebateDepth: cutL.rebateDepth,
      tongueWidth: cutL.tongueWidth,
      gap: cutL.gap,
      hasStart45: hasStart45 && startCutYMax >= shapeTop - 0.02,
      hasEnd45: hasEnd45 && endCutYMax >= shapeTop - 0.02,
      startCutOnInner,
      endCutOnInner,
      startMiterXs,
      endMiterXs,
      startSquareX: startMiterEdgeYs.length > 0 ? startInsetX : 0,
      endSquareX: endMiterEdgeYs.length > 0 ? endInsetX : finalWallLength,
      rebateFacesPositiveZ: cutLRebateFacesPositiveZ(
        interiorNormal,
        { x: finalNormX, y: finalNormZ }
      ),
    });
  }

  if (!fill_gap_mode) {
    addWallLayerAluminiumLines(instance, wallMesh, {
      wallLength: finalWallLength,
      wallThickness,
      totalHeightMm: height,
      heightLayers: wall.height_layers,
      cutouts: allCutouts,
    });
  }

  addStainlessJointTrim(instance, wallMesh, {
    wall,
    wallId: id,
    wallLength: finalWallLength,
    wallThickness,
    wallHeight,
    shapeTop,
    hasCutL: Boolean(cutL),
    hasStart45,
    hasEnd45,
    startCutOnInner,
    endCutOnInner,
    startMiterXs,
    endMiterXs,
    startCutYMin,
    startCutYMax,
    endCutYMin,
    endCutYMax,
    startOther: startJointInfo?.otherWall || null,
    endOther: endJointInfo?.otherWall || null,
    finalStartX,
    finalStartZ,
    finalEndX,
    finalEndZ,
    finalNormX,
    finalNormZ,
  });

  return wallMesh;
}

const STAINLESS_LEG_MM = 100;
const STAINLESS_THICK_MM = 3;
const STAINLESS_GAP_MM = 0.6;

function unitXZ(x, z) {
  const len = Math.hypot(x, z) || 1;
  return { x: x / len, z: z / len };
}

/** Keep `hint` perpendicular to `dir` so an angle leg sits flat on the face. */
function perpHint(dir, hint) {
  const d = unitXZ(dir.x, dir.z);
  const dot = hint.x * d.x + hint.z * d.z;
  let x = hint.x - dot * d.x;
  let z = hint.z - dot * d.z;
  if (Math.hypot(x, z) < 1e-4) {
    x = -d.z;
    z = d.x;
  }
  return unitXZ(x, z);
}

function ownsStainlessCorner(wallId, otherId) {
  const a = Number(wallId);
  const b = Number(otherId);
  if (Number.isFinite(a) && Number.isFinite(b) && a !== b) return a < b;
  return String(wallId) <= String(otherId);
}

function miterEndXs(atStart, cutOnInner, miterXs, wallLength, thickness) {
  const weight = (t) => (cutOnInner ? t : 1 - t);
  const xAt = (t) => {
    if (miterXs && Number.isFinite(miterXs.xOuter) && Number.isFinite(miterXs.xInner)) {
      return miterXs.xOuter * (1 - t) + miterXs.xInner * t;
    }
    return atStart ? weight(t) * thickness : wallLength - weight(t) * thickness;
  };
  return { xOuter: xAt(0), xInner: xAt(1) };
}

function addStainlessBox(THREE, parent, material, length, height, depth, x, y, z, dir, normal) {
  if (!(length > 0.01) || !(height > 0.01) || !(depth > 0.001)) return;
  const xAxis = new THREE.Vector3(dir?.x ?? 1, 0, dir?.z ?? 0);
  const zAxis = new THREE.Vector3(normal?.x ?? 0, 0, normal?.z ?? 1);
  if (xAxis.lengthSq() < 1e-8 || zAxis.lengthSq() < 1e-8) return;
  xAxis.normalize();
  zAxis.normalize();
  zAxis.addScaledVector(xAxis, -xAxis.dot(zAxis));
  if (zAxis.lengthSq() < 1e-8) return;
  zAxis.normalize();
  // Quaternions cannot store a mirrored basis. The outer face normal points -Z,
  // which made the wide leg stand off the wall instead of lying on it.
  const yAxis = new THREE.Vector3().crossVectors(zAxis, xAxis);
  if (yAxis.y < 0) {
    zAxis.negate();
    yAxis.negate();
  }
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(length, height, depth), material);
  mesh.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(xAxis, yAxis, zAxis));
  mesh.position.set(x, y, z);
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.renderOrder = 4;
  mesh.userData.isStainlessJoint = true;
  mesh.name = 'stainlessJoint';
  parent.add(mesh);
}

/**
 * Stainless angle on a 45° corner: one on the inner edge, one on the outer edge.
 * One wall of a pair draws it, so the two angles do not stack.
 */
function addStainlessJointTrim(instance, wallMesh, spec) {
  const THREE = instance.THREE;
  const scale = instance.scalingFactor || 0.01;
  const {
    wall,
    wallId,
    wallLength,
    wallThickness,
    wallHeight,
    shapeTop,
    hasCutL,
    hasStart45,
    hasEnd45,
    startCutOnInner,
    endCutOnInner,
    startMiterXs,
    endMiterXs,
    startCutYMin,
    startCutYMax,
    endCutYMin,
    endCutYMax,
    startOther,
    endOther,
    finalStartX,
    finalStartZ,
    finalEndX,
    finalEndZ,
    finalNormX,
    finalNormZ,
  } = spec;
  if (!(wallLength > 0.05) || !(wallThickness > 0.02) || !(wallHeight > 0.05)) return;

  const leg = STAINLESS_LEG_MM * scale;
  const thick = Math.max(STAINLESS_THICK_MM * scale, 0.012);
  const gap = STAINLESS_GAP_MM * scale;
  const material = new THREE.MeshStandardMaterial({
    color: 0xf4f6f8,
    roughness: 0.16,
    metalness: 0.92,
    envMapIntensity: 1.05,
    emissive: 0x9aa3ab,
    emissiveIntensity: 0.22,
    polygonOffset: true,
    polygonOffsetFactor: -2,
    polygonOffsetUnits: -2,
  });

  const wallDirLen = Math.hypot(finalEndX - finalStartX, finalEndZ - finalStartZ) || 1;
  const wallUx = (finalEndX - finalStartX) / wallDirLen;
  const wallUz = (finalEndZ - finalStartZ) / wallDirLen;
  const center = instance.calculateModelCenter?.();

  const otherFrame = (other, jointX, jointZ) => {
    if (!other) return null;
    const sX = Number(other.start_x) * scale;
    const sZ = Number(other.start_y) * scale;
    const eX = Number(other.end_x) * scale;
    const eZ = Number(other.end_y) * scale;
    const span = Math.hypot(eX - sX, eZ - sZ) || 1;
    const ux = (eX - sX) / span;
    const uz = (eZ - sZ) / span;
    const away = Math.hypot(jointX - sX, jointZ - sZ) <= Math.hypot(jointX - eX, jointZ - eZ)
      ? { x: ux, z: uz }
      : { x: -ux, z: -uz };
    const dir = unitXZ(
      away.x * wallUx + away.z * wallUz,
      away.x * finalNormX + away.z * finalNormZ
    );
    const worldNorm = planFaceOffsetUnit(other, instance)
      || getWallInwardNormalXZ(sX, sZ, eX, eZ, center);
    const inward = unitXZ(
      worldNorm.x * wallUx + worldNorm.z * wallUz,
      worldNorm.x * finalNormX + worldNorm.z * finalNormZ
    );
    return { dir, inward };
  };

  const addVerticalAngle = (atStart, other, cutOnInner, miterXs, yMin, yMax) => {
    if (!other || !ownsStainlessCorner(wallId, other.id)) return;
    const frame = otherFrame(
      other,
      atStart ? finalStartX : finalEndX,
      atStart ? finalStartZ : finalEndZ
    );
    if (!frame) return;
    const ends = miterEndXs(atStart, cutOnInner, miterXs, wallLength, wallThickness);
    const y0 = Math.max(0, Number.isFinite(yMin) ? yMin : 0);
    const y1 = Math.min(wallHeight, Number.isFinite(yMax) ? yMax : wallHeight);
    if (y1 - y0 < leg * 0.5) return;
    const place = (x, z, faceNormal, yTop) => {
      const into = (wallLength / 2 - x) >= 0 ? 1 : -1;
      const along = { x: into, z: 0 };
      const roomOnFace = Math.max(thick * 2, into > 0 ? wallLength - x : x);
      const faceLeg = Math.min(leg, roomOnFace);
      const out = faceNormal.z >= 0 ? frame.inward : { x: -frame.inward.x, z: -frame.inward.z };
      const side = perpHint(frame.dir, out);
      const yMid = (y0 + yTop) / 2;
      const height = yTop - y0;
      addStainlessBox(
        THREE, wallMesh, material, faceLeg, height, thick,
        x + along.x * (faceLeg / 2) + faceNormal.x * (thick / 2 + gap),
        yMid,
        z + along.z * (faceLeg / 2) + faceNormal.z * (thick / 2 + gap),
        along,
        faceNormal
      );
      const returnLen = leg + thick;
      addStainlessBox(
        THREE, wallMesh, material, returnLen, height, thick,
        x + frame.dir.x * ((leg - thick) / 2) + side.x * (thick / 2 + gap),
        yMid,
        z + frame.dir.z * ((leg - thick) / 2) + side.z * (thick / 2 + gap),
        frame.dir,
        side
      );
    };
    const ceilingMm = ceilingThicknessMmForWall(wall, instance.project?.rooms);
    const ceilingDrop = Math.min(wallHeight * 0.35, Math.max(0.02, ceilingMm * scale));
    // A drop-down joint ends below this wall's top. The inner angle stops under
    // that lower ceiling instead of running up through it.
    const fullHeightJoint = y1 >= wallHeight - Math.max(ceilingDrop, wallHeight * 0.02);
    const innerTop = fullHeightJoint
      ? (hasCutL ? Math.min(y1, shapeTop) : y1 - ceilingDrop)
      : y1 - ceilingDrop;
    place(ends.xOuter, 0, { x: 0, z: -1 }, y1);
    place(ends.xInner, wallThickness, { x: 0, z: 1 }, Math.min(y1, innerTop));
  };

  if (hasStart45) {
    addVerticalAngle(true, startOther, startCutOnInner, startMiterXs, startCutYMin, startCutYMax);
  }
  if (hasEnd45) {
    addVerticalAngle(false, endOther, endCutOnInner, endMiterXs, endCutYMin, endCutYMax);
  }

  const kept = wallMesh.children.some((child) => child.material === material);
  if (!kept) material.dispose();
}

/**
 * Exterior tongue and the soffit aluminum angle.
 * Local space matches the extruded wall: X along the wall, Y up, Z from the
 * model-center face. The tongue stays on the face opposite the ceiling, which
 * is Z=0 except on a shared wall whose room is on that side.
 * The ceiling fills the rebate, so there is no infill pocket and no angle on top.
 */
function addCutLJointDetails(instance, wallMesh, spec) {
  const THREE = instance.THREE;
  const scale = instance.scalingFactor || 0.01;
  const {
    shapeTop,
    wallThickness,
    wallLength,
    rebateDepth,
    tongueWidth,
    hasStart45,
    hasEnd45,
    startCutOnInner,
    endCutOnInner,
    startMiterXs,
    endMiterXs,
    startSquareX = 0,
    endSquareX = wallLength,
    rebateFacesPositiveZ = true,
  } = spec;
  if (!(wallLength > 0.05) || !(rebateDepth > 0.01) || !(tongueWidth > 0.005)) return;

  // Tongue sits on the face opposite the ceiling. On a shared wall that face
  // can be the inner one, so the whole joint is mirrored through the wall.
  const zFromOuter = (z) => (rebateFacesPositiveZ ? z : wallThickness - z);
  const z0 = rebateFacesPositiveZ ? 0 : wallThickness - tongueWidth;
  const z1 = z0 + tongueWidth;
  // A square end stops short of the other wall's 45° face and leaves a wedge.
  // The lip uses that same 45° line, so the two ends meet.
  const miterX = (atStart, z) => {
    const t = wallThickness > 1e-6 ? Math.min(1, Math.max(0, z / wallThickness)) : 0;
    const slant = atStart ? startMiterXs : endMiterXs;
    if (slant && Number.isFinite(slant.xOuter) && Number.isFinite(slant.xInner)) {
      return slant.xOuter * (1 - t) + slant.xInner * t;
    }
    const cutOnInner = atStart ? startCutOnInner : endCutOnInner;
    const hasCut = atStart ? hasStart45 : hasEnd45;
    if (!hasCut) return atStart ? startSquareX : endSquareX;
    const w = cutOnInner ? t : (1 - t);
    return atStart ? w * wallThickness : wallLength - w * wallThickness;
  };
  const xs0 = miterX(true, z0);
  const xs1 = miterX(true, z1);
  const xe0 = miterX(false, z0);
  const xe1 = miterX(false, z1);
  if (Math.min(xe0, xe1) - Math.max(xs0, xs1) < 0.02 && (xe0 - xs0) < 0.02 && (xe1 - xs1) < 0.02) return;

  const shortLeg = CUT_L_ALU_SHORT_MM * scale;
  const longLeg = CUT_L_ALU_LONG_MM * scale;
  const angleT = Math.max(CUT_L_ALU_THICK_MM * scale, 0.012);
  const sink = Math.min(1.5 * scale, rebateDepth * 0.08);
  const yBot = shapeTop - sink;
  const yTop = shapeTop + rebateDepth;

  const mats = Array.isArray(wallMesh.material) ? wallMesh.material : [wallMesh.material];
  const side1OnPositiveZ = Boolean(wallMesh.userData.faceSides?.side1?.onPositiveZ);
  const tongueOnPositiveZ = !rebateFacesPositiveZ;
  const faceMat = (tongueOnPositiveZ === side1OnPositiveZ ? mats[1] : mats[2]) || mats[0];
  const tongueMat = faceMat ? faceMat.clone() : new THREE.MeshStandardMaterial({ color: 0xf4f4f2 });
  tongueMat.side = THREE.FrontSide;
  const tongueGeom = new THREE.BufferGeometry();
  // 0 start-z0-bot, 1 end-z0-bot, 2 end-z1-bot, 3 start-z1-bot, 4..7 the top.
  tongueGeom.setAttribute('position', new THREE.Float32BufferAttribute([
    xs0, yBot, z0, xe0, yBot, z0, xe1, yBot, z1, xs1, yBot, z1,
    xs0, yTop, z0, xe0, yTop, z0, xe1, yTop, z1, xs1, yTop, z1,
  ], 3));
  tongueGeom.setIndex([
    4, 6, 5, 4, 7, 6,
    0, 2, 3, 0, 1, 2,
    0, 5, 1, 0, 4, 5,
    3, 6, 7, 3, 2, 6,
    0, 7, 4, 0, 3, 7,
    1, 6, 2, 1, 5, 6,
  ]);
  // Split vertices so each face keeps its own normal. Shared corners were
  // tilting the rib map, which made the lip look like a different panel.
  const tongueSurface = tongueGeom.toNonIndexed();
  tongueGeom.dispose();
  tongueSurface.computeVertexNormals();
  prepareWallSurfaceGeometry(THREE, tongueSurface);
  const tongue = new THREE.Mesh(tongueSurface, tongueMat);
  ensureWallSurfaceDetail(THREE, tongue, instance.renderer);
  tongue.castShadow = true;
  tongue.receiveShadow = false;
  tongue.renderOrder = 2;
  tongue.userData.isCutLDetail = true;
  tongue.name = 'cutLTongue';
  wallMesh.add(tongue);

  // On a shared wall the lip is on the inner face, so a 45° cut leaves the
  // outer corner empty above the ledge. That wedge is the gap.
  const addOuterCornerWedge = (atStart) => {
    const has = atStart ? hasStart45 : hasEnd45;
    if (!has || !(z0 > 0.02)) return;
    const xTip = miterX(atStart, 0);
    const xTongue = miterX(atStart, z0);
    if (Math.abs(xTongue - xTip) < 0.02) return;
    const inward = atStart ? 1 : -1;
    const xIn = inward > 0 ? Math.max(xTip, xTongue) : Math.min(xTip, xTongue);
    const xC = xIn;
    const zC = Math.abs(xTip - xIn) < 1e-6 ? z0 : 0;
    const wedgeMat = tongueMat.clone();
    wedgeMat.side = THREE.DoubleSide;
    const wedgeGeom = new THREE.BufferGeometry();
    wedgeGeom.setAttribute('position', new THREE.Float32BufferAttribute([
      xTip, yBot, 0, xTongue, yBot, z0, xC, yBot, zC,
      xTip, yTop, 0, xTongue, yTop, z0, xC, yTop, zC,
    ], 3));
    wedgeGeom.setIndex([
      3, 4, 5,
      0, 2, 1,
      0, 3, 4, 0, 4, 1,
      1, 4, 5, 1, 5, 2,
      0, 5, 3, 0, 2, 5,
    ]);
    const wedgeSurface = wedgeGeom.toNonIndexed();
    wedgeGeom.dispose();
    wedgeSurface.computeVertexNormals();
    prepareWallSurfaceGeometry(THREE, wedgeSurface);
    const wedge = new THREE.Mesh(wedgeSurface, wedgeMat);
    ensureWallSurfaceDetail(THREE, wedge, instance.renderer);
    wedge.castShadow = true;
    wedge.receiveShadow = false;
    wedge.renderOrder = 2;
    wedge.userData.isCutLDetail = true;
    wedge.name = 'cutLTongue';
    wallMesh.add(wedge);
  };
  addOuterCornerWedge(true);
  addOuterCornerWedge(false);

  // Hardware stays on the straight run, clear of the mitred corner.
  const x0 = Math.max(xs0, xs1);
  const x1 = Math.min(xe0, xe1);
  const run = x1 - x0;
  if (run < 0.05) return;
  const midX = (x0 + x1) / 2;

  const angleMaterial = () => new THREE.MeshStandardMaterial({
    color: 0xC5C9CE,
    roughness: 0.32,
    metalness: 0.88,
    envMapIntensity: 0.55,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  });
  const addAngleLeg = (w, h, d, x, y, z) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), angleMaterial());
    mesh.position.set(x, y, z);
    mesh.castShadow = false;
    mesh.receiveShadow = false;
    mesh.renderOrder = 3;
    mesh.userData.isCutLDetail = true;
    mesh.name = 'cutLAngle';
    wallMesh.add(mesh);
  };

  const intDrop = 0.4 * scale;
  // The angle on top of the ceiling is omitted. The underside angle stays
  // on the soffit: short leg on the ceiling face, long leg along the soffit.
  addAngleLeg(run, shortLeg, angleT, midX, shapeTop - shortLeg / 2, zFromOuter(wallThickness + angleT / 2));
  addAngleLeg(run, angleT, longLeg, midX, shapeTop - angleT / 2 - intDrop, zFromOuter(wallThickness + longLeg / 2));

  const spacing = CUT_L_FASTENER_SPACING_MM * scale;
  const count = Math.min(40, Math.max(2, Math.round(run / spacing)));
  const fastenerR = (CUT_L_FASTENER_DIA_MM / 2) * scale;
  const fastenerH = 14 * scale;
  const fasteners = new THREE.InstancedMesh(
    new THREE.CylinderGeometry(fastenerR, fastenerR, fastenerH, 8),
    new THREE.MeshStandardMaterial({ color: 0x3a3d40, metalness: 0.72, roughness: 0.38 }),
    count
  );
  fasteners.userData.isCutLDetail = true;
  fasteners.name = 'cutLFasteners';
  fasteners.castShadow = false;
  fasteners.receiveShadow = false;
  fasteners.renderOrder = 3;
  const dummy = new THREE.Object3D();
  for (let i = 0; i < count; i += 1) {
    const t = count === 1 ? 0.5 : i / (count - 1);
    const x = x0 + run * (0.08 + t * 0.84);
    dummy.position.set(x, shapeTop - intDrop - angleT / 2, zFromOuter(wallThickness + longLeg * 0.55));
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    fasteners.setMatrixAt(i, dummy.matrix);
  }
  fasteners.instanceMatrix.needsUpdate = true;
  wallMesh.add(fasteners);
}

function apply45DegreeCuts(
  instance,
  wallMesh,
  hasStart45,
  hasEnd45,
  wallLength,
  wallHeight,
  wallThickness,
  startCutOnInner = true,
  endCutOnInner = true,
  startCutYMin = 0,
  startCutYMax = Infinity,
  endCutYMin = 0,
  endCutYMax = Infinity,
  startMiterXs = null,
  endMiterXs = null,
  // Signed local-X shift for end-face vertices OUTSIDE the joint's height band. A 45° cut
  // shifts them inward to undo its extension; a butt-in shifts them outward to undo its
  // setback. Either way the joint only shapes the height the joining wall actually reaches.
  startOutOfBandShift = 0,
  endOutOfBandShift = 0
) {
  console.log(`[apply45DegreeCuts] Called with:`, {
    hasStart45,
    hasEnd45,
    startCutOnInner,
    endCutOnInner,
    wallLength,
    wallHeight,
    wallThickness,
    startCutYMin,
    startCutYMax,
    endCutYMin,
    endCutYMax,
    startMiterXs,
    endMiterXs
  });
  const pos = wallMesh.geometry.attributes.position;
  const arr = pos.array;
  const vcount = pos.count;

  // Work in local geometry space (before rotation), get actual extents
  wallMesh.geometry.computeBoundingBox();
  const bbox = wallMesh.geometry.boundingBox;
  const minX = bbox.min.x, maxX = bbox.max.x;
  const minZ = bbox.min.z, maxZ = bbox.max.z;

  const lenX = Math.max(1e-8, Math.abs(maxX - minX));
  const thickness = Math.max(1e-8, maxZ - minZ);
  // CRITICAL: Use more lenient tolerance for vertex detection (at least 1cm or 0.1% of wall length)
  // This ensures vertices are detected correctly for extended walls with floating-point inaccuracies
  const epsEndX = Math.max(0.001 * lenX, 0.01);
  const yEps = Math.max(1e-4, (Number.isFinite(wallHeight) ? wallHeight : 1) * 1e-6);
  const startYLo = Number.isFinite(startCutYMin) ? startCutYMin : 0;
  const startYHi = Number.isFinite(startCutYMax) ? startCutYMax : Infinity;
  const endYLo = Number.isFinite(endCutYMin) ? endCutYMin : 0;
  const endYHi = Number.isFinite(endCutYMax) ? endCutYMax : Infinity;

  // Resolve slant miter line in local X (only when startMiterXs / endMiterXs provided).
  // Ortho walls keep the original ±thickness cut below — do not rewrite that path.
  const hasStartSlantMiter =
    startMiterXs &&
    Number.isFinite(startMiterXs.xOuter) &&
    Number.isFinite(startMiterXs.xInner);
  const hasEndSlantMiter =
    endMiterXs &&
    Number.isFinite(endMiterXs.xOuter) &&
    Number.isFinite(endMiterXs.xInner);

  console.log(`[apply45DegreeCuts] Geometry bounds:`, {
    minX,
    maxX,
    minZ,
    maxZ,
    lenX,
    thickness,
    epsEndX,
    vcount,
    hasStartSlantMiter,
    hasEndSlantMiter,
    startMiterXs,
    endMiterXs
  });

  let startCutCount = 0;
  let endCutCount = 0;
  let startPullBackCount = 0;
  let endPullBackCount = 0;

  for (let i = 0; i < vcount; i++) {
    const ix = i * 3;
    const x = arr[ix];
    const y = arr[ix + 1];
    const z = arr[ix + 2];

    // t=0 at OUTER face (z≈minZ), t=1 at INNER face (z≈maxZ)
    let t = (z - minZ) / thickness;
    if (t < 0) t = 0; else if (t > 1) t = 1;
    // Original ortho weighting (unchanged for normal walls)
    const wStart = startCutOnInner ? t : (1 - t);
    const wEnd = endCutOnInner ? t : (1 - t);

    // End cut
    if ((hasEnd45 || endOutOfBandShift !== 0) && Math.abs(x - maxX) < epsEndX) {
      if (y >= endYLo - yEps && y <= endYHi + yEps) {
        if (hasEnd45) {
          const oldX = arr[ix];
          if (hasEndSlantMiter) {
            arr[ix] = endMiterXs.xOuter * (1 - t) + endMiterXs.xInner * t;
          } else {
            // Original normal-wall path: pull by up to one thickness
            arr[ix] = x - wEnd * thickness;
          }
          endCutCount++;
          if (endCutCount <= 5) {
            console.log(`[apply45DegreeCuts] End cut vertex ${i}: x=${oldX} -> ${arr[ix]}, y=${y}, t=${t}, slant=${hasEndSlantMiter}`);
          }
        }
      } else if (endOutOfBandShift !== 0) {
        arr[ix] = x + endOutOfBandShift;
        endPullBackCount++;
      }
    }

    // Start cut
    if ((hasStart45 || startOutOfBandShift !== 0) && Math.abs(x - minX) < epsEndX) {
      if (y >= startYLo - yEps && y <= startYHi + yEps) {
        if (hasStart45) {
          const oldX = arr[ix];
          if (hasStartSlantMiter) {
            arr[ix] = startMiterXs.xOuter * (1 - t) + startMiterXs.xInner * t;
          } else {
            // Original normal-wall path: push by up to one thickness
            arr[ix] = x + wStart * thickness;
          }
          startCutCount++;
          if (startCutCount <= 5) {
            console.log(`[apply45DegreeCuts] Start cut vertex ${i}: x=${oldX} -> ${arr[ix]}, y=${y}, t=${t}, slant=${hasStartSlantMiter}`);
          }
        }
      } else if (startOutOfBandShift !== 0) {
        arr[ix] = x + startOutOfBandShift;
        startPullBackCount++;
      }
    }
  }
  console.log(`[apply45DegreeCuts] Applied cuts:`, {
    startCutCount,
    endCutCount,
    startPullBackCount,
    endPullBackCount,
    startOutOfBandShift,
    endOutOfBandShift,
    totalVertices: vcount
  });

  // CRITICAL: Force complete geometry update
  // For extended walls, recreate the position attribute to ensure Three.js recognizes changes
  pos.needsUpdate = true;
  
  // CRITICAL: Create a new Float32Array copy to ensure Three.js sees the changes
  // This is especially important for extended walls where geometry might be cached
  const modifiedArray = new Float32Array(arr);
  wallMesh.geometry.setAttribute('position', new instance.THREE.BufferAttribute(modifiedArray, 3));
  wallMesh.geometry.attributes.position.needsUpdate = true;
  
  // Recompute bounding box after vertex modifications
  wallMesh.geometry.computeBoundingBox();
  
  // Recompute normals - this is essential for proper rendering
  wallMesh.geometry.computeVertexNormals();
  
  // Force update of all attributes
  if (wallMesh.geometry.attributes.normal) {
    wallMesh.geometry.attributes.normal.needsUpdate = true;
  }
  
  // Force geometry to be marked as changed
  wallMesh.geometry.computeBoundingSphere();
  
  return wallMesh;
}

function mmToWorld(scale, mm) {
  return (Number(mm) || 0) * scale;
}

function makeStdMaterial(THREE, cfg = {}, extras = {}) {
  return new THREE.MeshStandardMaterial({
    color: cfg.color ?? 0xffffff,
    roughness: cfg.roughness ?? 0.5,
    metalness: cfg.metalness ?? 0,
    envMapIntensity: cfg.envMapIntensity ?? 0.4,
    transparent: cfg.transparent ?? false,
    opacity: cfg.opacity ?? 1,
    ...extras,
  });
}

function makeGlassMaterial(THREE, cfg = {}, extras = {}) {
  return new THREE.MeshPhysicalMaterial({
    color: cfg.color ?? 0xb9d4e2,
    roughness: cfg.roughness ?? 0.04,
    metalness: 0,
    transparent: true,
    opacity: cfg.opacity ?? 0.28,
    envMapIntensity: cfg.envMapIntensity ?? 1.35,
    transmission: 0.15,
    thickness: 0.08,
    ior: 1.45,
    side: THREE.DoubleSide,
    ...extras,
  });
}

function addDoorBox(instance, parent, material, sx, sy, sz, x, y, z, extraData = {}) {
  const mesh = new instance.THREE.Mesh(new instance.THREE.BoxGeometry(sx, sy, sz), material);
  mesh.position.set(x, y, z);
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.userData.isDoorHardware = true;
  Object.assign(mesh.userData, extraData);
  parent.add(mesh);
  return mesh;
}

function addDoorCylinder(instance, parent, material, radius, height, x, y, z, rotX = 0, rotZ = 0) {
  const mesh = new instance.THREE.Mesh(
    new instance.THREE.CylinderGeometry(radius, radius, height, 12),
    material
  );
  mesh.position.set(x, y, z);
  mesh.rotation.x = rotX;
  mesh.rotation.z = rotZ;
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.userData.isDoorHardware = true;
  parent.add(mesh);
  return mesh;
}

function getDoorDetail() {
  return THREE_CONFIG.DOOR_DETAIL || {};
}

function addAluminumDoorFrame(instance, parent, doorWidth, doorHeight, doorThickness, scale, offsetX = 0) {
  const d = getDoorDetail();
  const face = mmToWorld(scale, d.FRAME_FACE_MM ?? 32);
  const proud = mmToWorld(scale, d.FRAME_PROUD_MM ?? 4);
  // Keep the outer faces just outside the leaf so they are not coplanar (z-fighting).
  const skin = mmToWorld(scale, 1.5);
  const alu = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {});
  const depth = doorThickness + proud * 2;
  const ox = offsetX;
  addDoorBox(instance, parent, alu, doorWidth + skin * 2, face, depth, ox, doorHeight / 2 - face / 2 + skin, 0);
  addDoorBox(instance, parent, alu, doorWidth + skin * 2, face, depth, ox, -doorHeight / 2 + face / 2 - skin, 0);
  const sideH = Math.max(0.01, doorHeight - face * 2 + skin * 2);
  addDoorBox(instance, parent, alu, face, sideH, depth, ox - doorWidth / 2 + face / 2 - skin, 0, 0);
  addDoorBox(instance, parent, alu, face, sideH, depth, ox + doorWidth / 2 - face / 2 + skin, 0, 0);
}

function slideLeafOffsetZ(adjustedSide, wallDepth, doorThickness, scale) {
  const d = getDoorDetail();
  const clearance = mmToWorld(scale, d.SLIDE_CLEARANCE_MM ?? 12);
  const proud = mmToWorld(scale, d.FRAME_PROUD_MM ?? 4);
  const gap = clearance + proud;
  if (adjustedSide === 'exterior') {
    return -(doorThickness / 2 + gap);
  }
  return wallDepth + doorThickness / 2 + gap;
}

function slideTrackOffsetZ(adjustedSide, wallDepth, scale) {
  const d = getDoorDetail();
  const td = mmToWorld(scale, d.TRACK_DEPTH_MM ?? 62);
  const skin = mmToWorld(scale, 2);
  if (adjustedSide === 'exterior') {
    return -(td / 2 + skin);
  }
  return wallDepth + td / 2 + skin;
}

function addDoorPanelSeams(instance, parent, doorWidth, doorHeight, doorThickness, scale, offsetX = 0) {
  const d = getDoorDetail();
  const pitch = mmToWorld(scale, d.PANEL_PITCH_MM ?? 1150);
  if (doorWidth < pitch * 1.15) return;
  const seam = mmToWorld(scale, d.SEAM_MM ?? 2.8);
  const groove = mmToWorld(scale, 1.6);
  const seamMat = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {}, {
    color: 0x8b9298,
    metalness: 0.35,
    roughness: 0.48,
  });
  const count = Math.max(1, Math.floor(doorWidth / pitch));
  const innerH = doorHeight - mmToWorld(scale, (d.FRAME_FACE_MM ?? 32) * 2);
  if (innerH <= 0.01) return;
  const faceZ = doorThickness / 2 - groove / 2;
  for (let i = 1; i < count + 1; i += 1) {
    const x = -doorWidth / 2 + i * pitch;
    if (x <= -doorWidth / 2 + pitch * 0.15 || x >= doorWidth / 2 - pitch * 0.15) continue;
    addDoorBox(instance, parent, seamMat, seam, innerH, groove, offsetX + x, 0, faceZ);
    addDoorBox(instance, parent, seamMat, seam, innerH, groove, offsetX + x, 0, -faceZ);
  }
}

function addSlideLeafHandle(instance, leaf, doorWidth, doorHeight, doorThickness, scale, handleOnRight, faceZSign) {
  const d = getDoorDetail();
  const hw = mmToWorld(scale, d.HANDLE_WIDTH_MM ?? 28);
  const hh = Math.min(mmToWorld(scale, d.HANDLE_HEIGHT_MM ?? 520), doorHeight * 0.48);
  const hd = mmToWorld(scale, d.HANDLE_DEPTH_MM ?? 42);
  const inset = mmToWorld(scale, d.HANDLE_INSET_MM ?? 52);
  const black = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_HARDWARE || {});
  const alu = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {}, {
    metalness: 0.88,
    roughness: 0.22,
  });
  const x = handleOnRight ? doorWidth / 2 - inset : -doorWidth / 2 + inset;
  const y = -doorHeight * 0.04;
  const face = faceZSign * (doorThickness / 2);
  const plateT = mmToWorld(scale, 6);
  addDoorBox(instance, leaf, alu, hw * 1.35, hh + mmToWorld(scale, 36), plateT, x, y, face + faceZSign * (plateT / 2));
  const gripR = hw * 0.42;
  const gripZ = face + faceZSign * (hd * 0.55);
  addDoorCylinder(instance, leaf, black, gripR, hh, x, y, gripZ);
  const capH = mmToWorld(scale, 14);
  addDoorCylinder(instance, leaf, alu, gripR * 1.08, capH, x, y + hh / 2 - capH / 2, gripZ);
  addDoorCylinder(instance, leaf, alu, gripR * 1.08, capH, x, y - hh / 2 + capH / 2, gripZ);
}

function addSlideLeafHangers(instance, leaf, doorWidth, doorHeight, doorThickness, scale, faceZSign, trackZ, leafZ) {
  const d = getDoorDetail();
  const size = mmToWorld(scale, d.ROLLER_MM ?? 48);
  const black = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_HARDWARE || {});
  const yTop = doorHeight / 2;
  const wallSideZ = -faceZSign * (doorThickness / 2);
  const trackLocalZ = (Number.isFinite(trackZ) ? trackZ : leafZ) - (Number.isFinite(leafZ) ? leafZ : 0);
  const armZ = (wallSideZ + trackLocalZ) / 2;
  const armDepth = Math.max(size * 0.4, Math.abs(trackLocalZ - wallSideZ) + size * 0.2);
  const span = Math.max(doorWidth * 0.26, mmToWorld(scale, 180));
  [-span, span].forEach((x) => {
    addDoorBox(instance, leaf, black, size * 0.55, size * 1.15, size * 0.28, x, yTop + size * 0.15, wallSideZ);
    addDoorBox(instance, leaf, black, size * 0.4, size * 0.32, armDepth, x, yTop + size * 0.85, armZ);
    addDoorCylinder(instance, leaf, black, size * 0.18, size * 0.7, x, yTop + size * 1.05, trackLocalZ, Math.PI / 2, 0);
  });
}

function addSlideDoorTrack(instance, container, {
  openingWidth,
  doorHeight,
  scale,
  zPos,
  faceZSign = 1,
  slideSign = 0,
  extraTravel = 0,
}) {
  const d = getDoorDetail();
  const th = mmToWorld(scale, d.TRACK_HEIGHT_MM ?? 78);
  const td = mmToWorld(scale, d.TRACK_DEPTH_MM ?? 62);
  const gap = mmToWorld(scale, d.TRACK_GAP_MM ?? 10);
  const alu = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {}, {
    color: 0xc9d2da,
    metalness: 0.82,
    roughness: 0.24,
  });
  const travel = Math.abs(extraTravel);
  const length = openingWidth + travel + mmToWorld(scale, 120);
  const x = slideSign * (travel / 2);
  const y = doorHeight / 2 + gap + th / 2;
  const z = zPos;
  const mountT = mmToWorld(scale, 10);
  const backZ = z - faceZSign * (td / 2 - mountT / 2);
  addDoorBox(instance, container, alu, length, th + mmToWorld(scale, 16), mountT, x, y, backZ, { isSlideTrack: true });
  const track = addDoorBox(instance, container, alu, length, th, td, x, y, z, { isSlideTrack: true });
  addDoorBox(instance, container, alu, length, mmToWorld(scale, 10), td * 0.42, x, y - th / 2 + mmToWorld(scale, 5), z + faceZSign * (td * 0.18), { isSlideTrack: true });
  addDoorBox(instance, container, alu, length, mmToWorld(scale, 8), td * 0.85, x, y + th / 2 - mmToWorld(scale, 4), z, { isSlideTrack: true });
  return track;
}

function decorateSlideLeaf(instance, leaf, {
  doorWidth,
  doorHeight,
  doorThickness,
  scale,
  offsetX = 0,
  handleOnRight,
  faceZSign,
  trackZ,
  leafZ,
}) {
  addDoorPanelSeams(instance, leaf, doorWidth, doorHeight, doorThickness, scale, offsetX);
  addSlideLeafHangers(instance, leaf, doorWidth, doorHeight, doorThickness, scale, faceZSign, trackZ, leafZ);
  addSlideLeafHandle(instance, leaf, doorWidth, doorHeight, doorThickness, scale, handleOnRight, faceZSign);
}

function addDockSkinBox(instance, parent, material, width, height, depth, x, doorY, sectionTop, z = 0) {
  if (width <= 0.02 || height <= 0.01) return null;
  const mesh = addDoorBox(
    instance,
    parent,
    material,
    width,
    height,
    depth,
    x,
    doorY - sectionTop,
    z
  );
  mesh.userData.isDockSkin = true;
  mesh.userData.dockSectionTop = sectionTop;
  return mesh;
}

/** Side columns run the full slat height so the ribs beside a window match the slats above and below. */
function addDockSectionSkin(instance, section, {
  bottom,
  top,
  leafW,
  leafT,
  rects,
  material,
  z = 0,
}) {
  const overlapping = rects.filter((rect) => rect.top > bottom + 0.01 && rect.bottom < top - 0.01);
  if (overlapping.length === 0) {
    addDockSkinBox(instance, section, material, leafW, top - bottom, leafT, 0, (bottom + top) / 2, top, z);
    return;
  }
  const holes = overlapping.map((rect) => ({ left: rect.left, right: rect.right }));
  subtractHorizontalSpans(-leafW / 2, leafW / 2, holes).forEach((span) => {
    const spanW = span.right - span.left;
    addDockSkinBox(
      instance,
      section,
      material,
      spanW,
      top - bottom,
      leafT,
      (span.left + span.right) / 2,
      (bottom + top) / 2,
      top,
      z
    );
  });
  overlapping.forEach((rect) => {
    const x0 = Math.max(rect.left, -leafW / 2);
    const x1 = Math.min(rect.right, leafW / 2);
    if (x1 - x0 <= 0.02) return;
    const bands = [];
    if (rect.bottom > bottom + 0.01) bands.push([bottom, Math.min(rect.bottom, top)]);
    if (rect.top < top - 0.01) bands.push([Math.max(rect.top, bottom), top]);
    bands.forEach(([y0, y1]) => {
      addDockSkinBox(
        instance,
        section,
        material,
        x1 - x0,
        y1 - y0,
        leafT,
        (x0 + x1) / 2,
        (y0 + y1) / 2,
        top,
        z
      );
    });
  });
}

function subtractHorizontalSpans(left, right, holes) {
  let spans = [{ left, right }];
  holes.forEach((hole) => {
    const next = [];
    spans.forEach((span) => {
      const holeLeft = Math.max(hole.left, span.left);
      const holeRight = Math.min(hole.right, span.right);
      if (holeRight - holeLeft <= 0.01) {
        next.push(span);
        return;
      }
      if (holeLeft - span.left > 0.01) next.push({ left: span.left, right: holeLeft });
      if (span.right - holeRight > 0.01) next.push({ left: holeRight, right: span.right });
    });
    spans = next;
  });
  return spans;
}

function dockWindowRects(windows, leafW, leafH, scale) {
  return (windows || []).map((window) => {
    const ww = Math.max(0, Number(window.width) || 0) * scale;
    const hh = Math.max(0, Number(window.height) || 0) * scale;
    const px = Number(window.position_x);
    const py = Number(window.position_y);
    const cx = ((Number.isFinite(px) ? px : 0.5) - 0.5) * leafW;
    const cy = ((Number.isFinite(py) ? py : 0.5) - 0.5) * leafH;
    return {
      left: cx - ww / 2,
      right: cx + ww / 2,
      bottom: cy - hh / 2,
      top: cy + hh / 2,
      cx,
      cy,
      ww,
      hh,
    };
  }).filter((rect) => rect.ww > 0.04 && rect.hh > 0.04);
}

/** Point and tilt along a sectional-door rail. dist 0 is the bottom of the opening. */
export function dockRailPose(rail, dist) {
  const traveled = Math.max(0, dist);
  const { yBottom, radius: R, verticalLen, curveLen } = rail;
  const curveBaseY = yBottom + verticalLen;
  if (traveled <= verticalLen) {
    return { y: yBottom + traveled, face: 0, angle: 0 };
  }
  const curveEnd = verticalLen + Math.max(0, curveLen);
  if (curveLen > 0.0001 && traveled <= curveEnd) {
    const u = (traveled - verticalLen) / curveLen;
    const a = Math.PI - u * (Math.PI / 2);
    return {
      y: curveBaseY + R * Math.sin(a),
      face: R + R * Math.cos(a),
      angle: u * (Math.PI / 2),
    };
  }
  return {
    y: curveBaseY + R,
    face: R + (traveled - curveEnd),
    angle: Math.PI / 2,
  };
}

/** Park each slat on the rail. travel 0 is closed; travelOpen parks the curtain at the end of the rail. */
export function applySectionalDockPose(leaf, travel) {
  const rail = leaf?.userData?.rail;
  const sections = leaf?.userData?.sections;
  if (!rail || !sections) return;
  const t = Math.max(0, travel);
  leaf.userData.travel = t;
  sections.forEach((section, index) => {
    const pose = dockRailPose(rail, (index + 1) * rail.sectionH + t);
    section.position.y = pose.y;
    section.position.z = rail.faceSign * pose.face;
    section.rotation.x = rail.faceSign * pose.angle;
  });
  const cables = leaf.userData.liftCables;
  const shaftY = leaf.userData.cableShaftY;
  if (cables?.length && sections[0] && Number.isFinite(shaftY)) {
    const bottom = sections[0].position.y - rail.sectionH * Math.cos(sections[0].rotation.x);
    cables.forEach((cable) => {
      const len = Math.max(0.05, shaftY - bottom);
      const base = cable.userData.baseLen || len;
      cable.scale.y = len / base;
      cable.position.y = bottom + len / 2;
    });
  }
  let doorRoot = leaf.parent;
  while (doorRoot && !(doorRoot.userData?.isDoor && doorRoot.userData?.doorId)) {
    doorRoot = doorRoot.parent;
  }
  if (doorRoot?.userData?.hardwareRefs) {
    refreshDoorHardware(doorRoot);
  }
}

function addDockWindowSlice(instance, parent, rect, leafT, scale, sectionBottom, sectionTop, glassMaterial, frameMat) {
  const d = getDoorDetail();
  const frame = mmToWorld(scale, d.DOCK_FRAME_MM ?? 28);
  const glassT = mmToWorld(scale, d.GLASS_THICKNESS_MM ?? 10);
  const bead = mmToWorld(scale, 8);
  if (rect.ww <= frame * 2.2 || rect.hh <= frame * 2.2) return;
  if (rect.top <= sectionBottom + 0.01 || rect.bottom >= sectionTop - 0.01) return;

  const toY = (doorY) => doorY - sectionTop;
  const clipBar = (doorY0, doorY1, doorX, sx, doorZ) => {
    const y0 = Math.max(doorY0, sectionBottom);
    const y1 = Math.min(doorY1, sectionTop);
    if (y1 - y0 <= 0.01 || sx <= 0.01) return;
    addDoorBox(instance, parent, frameMat, sx, y1 - y0, bead, doorX, toY((y0 + y1) / 2), doorZ);
  };

  const innerBottom = rect.bottom + frame;
  const innerTop = rect.top - frame;
  const glassBottom = Math.max(innerBottom, sectionBottom);
  const glassTop = Math.min(innerTop, sectionTop);
  const glassW = rect.ww - frame * 2;
  if (glassTop - glassBottom > 0.02 && glassW > 0.02) {
    const glass = new instance.THREE.Mesh(
      new instance.THREE.BoxGeometry(glassW, glassTop - glassBottom, glassT),
      glassMaterial
    );
    glass.position.set(rect.cx, toY((glassBottom + glassTop) / 2), 0);
    glass.userData.isDoorGlass = true;
    glass.renderOrder = 2;
    parent.add(glass);
  }

  [-1, 1].forEach((side) => {
    const faceZ = side * (leafT / 2 + bead / 2);
    clipBar(rect.top - frame, rect.top, rect.cx, rect.ww, faceZ);
    clipBar(rect.bottom, rect.bottom + frame, rect.cx, rect.ww, faceZ);
    const innerH0 = rect.bottom + frame;
    const innerH1 = rect.top - frame;
    if (innerH1 > innerH0) {
      clipBar(innerH0, innerH1, rect.cx - rect.ww / 2 + frame / 2, frame, faceZ);
      clipBar(innerH0, innerH1, rect.cx + rect.ww / 2 - frame / 2, frame, faceZ);
    }
  });
}

function addDockRailArc(instance, parent, x, rail, faceSign, material, railW, railT) {
  const steps = 12;
  const start = rail.verticalLen;
  const end = rail.verticalLen + rail.curveLen;
  for (let step = 0; step < steps; step += 1) {
    const d0 = start + ((end - start) * step) / steps;
    const d1 = start + ((end - start) * (step + 1)) / steps;
    const p0 = dockRailPose(rail, d0);
    const p1 = dockRailPose(rail, d1);
    const dy = p1.y - p0.y;
    const df = p1.face - p0.face;
    const len = Math.hypot(dy, df);
    if (len < 0.001) continue;
    const seg = addDoorBox(
      instance,
      parent,
      material,
      railW,
      len,
      railT,
      x,
      (p0.y + p1.y) / 2,
      faceSign * ((p0.face + p1.face) / 2)
    );
    seg.rotation.x = Math.atan2(faceSign * df, dy);
  }
}

function ceilingThicknessMmForRoom(room) {
  // Same rule as the 3D ceiling shell: the plan thickness, otherwise 150mm.
  const planned = Number(room?.ceiling_plan?.ceiling_thickness);
  return Number.isFinite(planned) && planned > 0 ? planned : 150;
}

/**
 * Underside of the ceiling the rail can actually hit, in the door's local Y.
 * Uses the lowest soffit above the door head among rooms on this wall, so a
 * taller room on the same wall cannot send the vertical rail through the
 * ceiling in front of the door.
 */
function dockCeilingInnerLocal(room, wallData, rooms, doorBaseElevation, doorYPosition, doorHeight, scale) {
  const fallbackThickness = wallData ? ceilingThicknessMmForWall(wallData, rooms) : 150;
  const doorHeadWorld = doorYPosition + doorHeight / 2;
  const minClear = mmToWorld(scale, 20);
  const linked = wallData ? getRoomsLinkedToWall(wallData, rooms || []) : [];
  const pool = [];
  const seen = new Set();
  [...linked, ...(room ? [room] : [])].forEach((entry) => {
    if (!entry || entry.exclude_from_ceiling || seen.has(entry.id)) return;
    seen.add(entry.id);
    pool.push(entry);
  });

  const undersides = [];
  pool.forEach((entry) => {
    const heightMm = Number(entry.height);
    if (!(heightMm > 0)) return;
    const baseMm = Number(entry.base_elevation_mm);
    const baseWorld = Number.isFinite(baseMm) ? baseMm * scale : doorBaseElevation;
    const thicknessMm = ceilingThicknessMmForRoom(entry);
    const underside = baseWorld + heightMm * scale - mmToWorld(scale, thicknessMm);
    if (underside >= doorHeadWorld - minClear) undersides.push(underside);
  });

  if (!undersides.length && wallData) {
    const wallHeightMm = wallData.fill_gap_mode && wallData.gap_fill_height != null
      ? Number(wallData.gap_fill_height)
      : Number(wallData.height);
    if (wallHeightMm > 0) {
      const wallUnderside = doorBaseElevation + wallHeightMm * scale - mmToWorld(scale, fallbackThickness);
      if (wallUnderside >= doorHeadWorld - minClear) undersides.push(wallUnderside);
    }
  }

  if (!undersides.length) return null;
  return Math.min(...undersides) - doorYPosition;
}

/**
 * Sectional dock curtain. The rail rises straight while the ceiling leaves
 * room for the whole curtain. When that space runs out, the rail meets the
 * underside of the ceiling and follows it.
 * A window is cut only where the door actually has one.
 */
function createSectionalDockAssembly(instance, {
  door,
  cutoutWidth,
  doorHeight,
  doorThickness,
  wallDepth,
  adjustedSide,
  scale,
  ceilingInnerLocal = null,
}) {
  const d = getDoorDetail();
  const leafT = Math.max(doorThickness, mmToWorld(scale, 36));
  const faceGap = mmToWorld(scale, 8);
  const faceSign = adjustedSide === 'exterior' ? -1 : 1;
  const leafZ = adjustedSide === 'exterior'
    ? -(leafT / 2 + faceGap)
    : wallDepth + leafT / 2 + faceGap;

  const sideClear = mmToWorld(scale, 14);
  const leafW = Math.max(cutoutWidth - sideClear * 2, cutoutWidth * 0.86);
  const sectionPitch = mmToWorld(scale, d.DOCK_SECTION_MM ?? 190);
  const sectionCount = Math.max(4, Math.round(doorHeight / Math.max(sectionPitch, 0.05)));
  const sectionH = doorHeight / sectionCount;
  const grooveH = Math.min(mmToWorld(scale, d.DOCK_GROOVE_MM ?? 11), sectionH * 0.22);
  const panelH = Math.max(0.02, sectionH - grooveH);

  const trackW = mmToWorld(scale, d.DOCK_TRACK_WIDTH_MM ?? 62);
  const trackD = Math.max(mmToWorld(scale, d.DOCK_TRACK_DEPTH_MM ?? 78), leafT * 1.15);
  const hingeW = mmToWorld(scale, d.DOCK_HINGE_W_MM ?? 36);
  const hingeH = Math.min(mmToWorld(scale, d.DOCK_HINGE_H_MM ?? 44), panelH * 0.85);
  const hingeD = mmToWorld(scale, d.DOCK_HINGE_D_MM ?? 16);
  const clipW = mmToWorld(scale, d.DOCK_CLIP_W_MM ?? 46);
  const clipH = mmToWorld(scale, d.DOCK_CLIP_H_MM ?? 26);
  const sealH = mmToWorld(scale, d.DOCK_SEAL_MM ?? 26);
  const headerH = mmToWorld(scale, d.DOCK_HEADER_MM ?? 58);

  const look = createDoorLook(instance.THREE);
  const panelMat = look.leaf;
  const grooveMat = look.gasket;
  const trackMat = look.galv;
  const hingeMat = look.galv;
  const clipMat = look.alu;
  const sealMat = look.black;
  const headerMat = look.white;

  const rects = dockWindowRects(door.windows, leafW, doorHeight, scale);
  const pointInWindow = (x, y) => rects.some((rect) => (
    x > rect.left && x < rect.right && y > rect.bottom && y < rect.top
  ));
  const glassMaterial = makeGlassMaterial(instance.THREE, THREE_CONFIG.MATERIALS.GLASS || {}, { opacity: 0.42 });
  const windowFrameMat = makeStdMaterial(instance.THREE, THREE_CONFIG.MATERIALS.DOOR_HARDWARE || {}, {
    color: 0x141618,
    roughness: 0.42,
    metalness: 0.35,
  });

  const yBottom = -doorHeight / 2;
  const yTop = doorHeight / 2;
  const travelOpen = doorHeight + mmToWorld(scale, 40);
  const tail = mmToWorld(scale, 180);
  const parkAboveHead = travelOpen + tail;
  const ceilingGap = mmToWorld(scale, 10);
  const railW = mmToWorld(scale, 34);
  const railT = mmToWorld(scale, 46);
  const ceilingKnown = Number.isFinite(ceilingInnerLocal);
  const riseAvailable = ceilingKnown
    ? Math.max(0, ceilingInnerLocal - ceilingGap - yTop)
    : Infinity;
  // Horizontal slats turn their thickness upward, so the ceiling run sits
  // low enough that a parked panel stays under the soffit.
  const followClear = Math.max(railT / 2, leafT / 2) + ceilingGap;
  const riseToCenter = ceilingKnown
    ? Math.max(0, ceilingInnerLocal - followClear - yTop)
    : Infinity;

  let lift;
  let radius;
  let curveLen;
  let horizontalLen;
  if (riseAvailable >= parkAboveHead) {
    lift = parkAboveHead;
    radius = 0;
    curveLen = 0;
    horizontalLen = 0;
  } else {
    const desiredRadius = mmToWorld(scale, d.DOCK_RAIL_RADIUS_MM ?? 340);
    radius = Math.min(desiredRadius, riseToCenter);
    lift = Math.max(0, riseToCenter - radius);
    curveLen = radius * (Math.PI / 2);
    horizontalLen = Math.max(0, parkAboveHead - lift - curveLen);
  }
  const verticalLen = doorHeight + lift;
  const rail = {
    yBottom,
    yTop,
    radius,
    verticalLen,
    curveLen,
    sectionH,
    faceSign,
  };
  const horizontalY = yTop + lift + radius;
  const horizontalStart = radius;

  const frame = new instance.THREE.Object3D();
  frame.position.z = leafZ;
  [-1, 1].forEach((side) => {
    const x = side * (cutoutWidth / 2);
    addDoorBox(instance, frame, trackMat, trackW, doorHeight, trackD, x, 0, 0);
    addDoorBox(
      instance,
      frame,
      headerMat,
      trackW * 0.34,
      doorHeight,
      trackD * 0.42,
      x - side * (trackW * 0.28),
      0,
      faceSign * trackD * 0.12
    );
    if (lift > mmToWorld(scale, 8)) {
      addDoorBox(
        instance,
        frame,
        trackMat,
        railW,
        lift,
        railT,
        x,
        yTop + lift / 2,
        0
      );
    }
    if (curveLen > mmToWorld(scale, 8)) {
      addDockRailArc(instance, frame, x, rail, faceSign, trackMat, railW, railT);
    }
    if (horizontalLen > mmToWorld(scale, 8)) {
      addDoorBox(
        instance,
        frame,
        trackMat,
        railW,
        railT,
        horizontalLen,
        x,
        horizontalY,
        faceSign * (horizontalStart + horizontalLen / 2)
      );
    }
    const gapAboveRail = ceilingKnown
      ? ceilingInnerLocal - (horizontalY + railT / 2)
      : 0;
    const hangerSpan = Math.min(mmToWorld(scale, 48), Math.max(0, gapAboveRail));
    const hangerStep = mmToWorld(scale, 900);
    if (horizontalLen > hangerStep && hangerSpan > mmToWorld(scale, 18)) {
      for (let face = horizontalStart + hangerStep; face < horizontalStart + horizontalLen - mmToWorld(scale, 80); face += hangerStep) {
        addDoorBox(
          instance,
          frame,
          headerMat,
          mmToWorld(scale, 16),
          hangerSpan,
          mmToWorld(scale, 16),
          x,
          horizontalY + railT / 2 + hangerSpan / 2,
          faceSign * face
        );
      }
    }
    const braceDrop = Math.min(mmToWorld(scale, 40), radius * 0.35);
    if (radius - braceDrop > mmToWorld(scale, 20) && horizontalLen > mmToWorld(scale, 80)) {
      const braceFace = Math.min(horizontalLen * 0.28, mmToWorld(scale, 700));
      const braceLen = Math.hypot(radius - braceDrop, braceFace);
      const brace = addDoorBox(
        instance,
        frame,
        headerMat,
        mmToWorld(scale, 18),
        braceLen,
        mmToWorld(scale, 18),
        x,
        yTop + lift + (radius + braceDrop) / 2,
        faceSign * (braceFace / 2)
      );
      brace.rotation.x = Math.atan2(faceSign * braceFace, radius - braceDrop);
    }
  });
  addDoorBox(
    instance,
    frame,
    headerMat,
    Math.max(leafW * 0.92, cutoutWidth - trackW),
    headerH,
    trackD * 0.72,
    0,
    yTop - headerH / 2 + mmToWorld(scale, 8),
    faceSign * mmToWorld(scale, 4)
  );

  const leaf = new instance.THREE.Object3D();
  leaf.position.z = leafZ;
  const sections = [];
  const rollerR = mmToWorld(scale, 14);
  const rollerLen = mmToWorld(scale, 32);
  for (let i = 0; i < sectionCount; i += 1) {
    const bottom = yBottom + i * sectionH;
    const top = bottom + sectionH;
    const section = new instance.THREE.Object3D();
    section.userData.isDockSection = true;
    const toY = (doorY) => doorY - top;
    const skinT = Math.min(mmToWorld(scale, 14), leafT * 0.22);
    const backT = Math.min(mmToWorld(scale, 8), leafT * 0.16);
    const coreT = Math.max(mmToWorld(scale, 16), leafT - skinT - backT);
    const frontZ = faceSign * (coreT / 2 + skinT / 2);
    const backZ = -faceSign * (coreT / 2 + backT / 2);
    addDockSectionSkin(instance, section, {
      bottom, top, leafW, leafT: coreT, rects, material: look.foam, z: 0,
    });
    addDockSectionSkin(instance, section, {
      bottom, top, leafW, leafT: skinT, rects, material: panelMat, z: frontZ,
    });
    addDockSectionSkin(instance, section, {
      bottom, top, leafW, leafT: backT, rects, material: look.white, z: backZ,
    });
    const drawGroove = i > 0;
    if (drawGroove) {
      const grooveMid = bottom + grooveH / 2;
      const grooveHoles = rects
        .filter((rect) => rect.bottom < grooveMid && rect.top > grooveMid)
        .map((rect) => ({ left: rect.left, right: rect.right }));
      subtractHorizontalSpans(-leafW / 2, leafW / 2, grooveHoles).forEach((span) => {
        const spanW = span.right - span.left;
        if (spanW <= 0.02) return;
        addDoorBox(
          instance,
          section,
          grooveMat,
          spanW,
          Math.min(grooveH, mmToWorld(scale, 8)),
          mmToWorld(scale, 6),
          (span.left + span.right) / 2,
          toY(grooveMid),
          faceSign * (leafT / 2)
        );
      });
    }

    if (i > 0) {
      [-0.5, -0.17, 0.17, 0.5].forEach((fx) => {
        const hx = fx * (leafW - mmToWorld(scale, 80));
        if (pointInWindow(hx, top - sectionH * 0.15)) return;
        addDoorBox(
          instance,
          section,
          hingeMat,
          hingeW,
          hingeH,
          hingeD,
          hx,
          toY(top),
          -faceSign * (leafT / 2 + hingeD / 2)
        );
      });
    }
    [-1, 1].forEach((side) => {
      addDoorCylinder(
        instance,
        section,
        look.steel,
        rollerR,
        rollerLen,
        side * (leafW / 2 + rollerLen * 0.15),
        0,
        0,
        0,
        Math.PI / 2
      );
    });

    if (drawGroove && !pointInWindow(0, bottom + grooveH / 2)) {
      addDoorBox(
        instance,
        section,
        clipMat,
        clipW,
        clipH,
        mmToWorld(scale, 8),
        0,
        toY(bottom + grooveH / 2),
        faceSign * (leafT / 2 + mmToWorld(scale, 4))
      );
    }

    if (i === 0) {
      addDoorBox(
        instance,
        section,
        sealMat,
        leafW,
        sealH,
        leafT * 1.04,
        0,
        toY(yBottom + sealH / 2),
        faceSign * mmToWorld(scale, 2)
      );
    }
    if (i === sectionCount - 1) {
      addDoorBox(
        instance,
        section,
        clipMat,
        leafW,
        mmToWorld(scale, 22),
        leafT * 1.02,
        0,
        toY(yTop - mmToWorld(scale, 11)),
        0
      );
    }

    rects.forEach((rect) => addDockWindowSlice(
      instance,
      section,
      rect,
      leafT,
      scale,
      bottom,
      top,
      glassMaterial,
      windowFrameMat
    ));
    leaf.add(section);
    sections.push(section);
  }

  leaf.userData.isCoverPanel = true;
  leaf.userData.isSectionalLeaf = true;
  leaf.userData.rail = rail;
  leaf.userData.sections = sections;
  leaf.userData.travel = 0;
  leaf.userData.travelOpen = travelOpen;
  leaf.userData.travelProxy = { t: 0 };
  const gear = addSectionalHeadgear(instance.THREE, look, frame, {
    width: leafW,
    yTop,
    yBottom,
    faceSign,
    scale,
    ceilingInnerLocal,
  });
  leaf.userData.liftCables = gear.cables;
  leaf.userData.cableShaftY = gear.shaftY;
  leaf.visible = true;
  applySectionalDockPose(leaf, 0);

  return { frame, leaf };
}

// Helper function to create a door with window holes
// This creates the door in sections around windows, leaving actual holes
function createDoorWithWindows(instance, doorWidth, doorHeight, doorThickness, doorMaterial, windows, scale, offsetX = 0, edgeLineOffsetX = null) {
  void edgeLineOffsetX;
  const panelLeaf = (mesh) => {
    finishPanelSurfaceMesh(instance.THREE, mesh, instance.renderer);
    return mesh;
  };
  // If no windows, create a simple box door
  if (!windows || windows.length === 0) {
    const doorGeometry = new instance.THREE.BoxGeometry(doorWidth, doorHeight, doorThickness);
    if (offsetX !== 0) {
      doorGeometry.translate(offsetX, 0, 0);
    }
    const doorMesh = panelLeaf(new instance.THREE.Mesh(doorGeometry, doorMaterial));
    addAluminumDoorFrame(instance, doorMesh, doorWidth, doorHeight, doorThickness, scale, offsetX);
    return doorMesh;
  }
  
  // Create door in sections around windows
  const doorGroup = new instance.THREE.Group();
  
  // Sort windows by position for easier processing
  const sortedWindows = [...windows].sort((a, b) => {
    // Sort by Y position (bottom to top), then by X position (left to right)
    if (Math.abs(a.position_y - b.position_y) > 0.01) {
      return a.position_y - b.position_y;
    }
    return a.position_x - b.position_x;
  });
  
  // Calculate window bounds in door space
  const windowBounds = sortedWindows.map(window => {
    const windowCenterX = (window.position_x - 0.5) * doorWidth;
    const windowCenterY = (window.position_y - 0.5) * doorHeight;
    const windowWidth_scaled = window.width * scale;
    const windowHeight_scaled = window.height * scale;
    
    return {
      window,
      left: windowCenterX - windowWidth_scaled / 2,
      right: windowCenterX + windowWidth_scaled / 2,
      bottom: windowCenterY - windowHeight_scaled / 2,
      top: windowCenterY + windowHeight_scaled / 2,
      centerX: windowCenterX,
      centerY: windowCenterY,
      width: windowWidth_scaled,
      height: windowHeight_scaled
    };
  });
  
  // Create door sections
  // Top section (above all windows)
  const topWindowBound = Math.max(...windowBounds.map(w => w.top));
  if (topWindowBound < doorHeight / 2) {
    const topHeight = doorHeight / 2 - topWindowBound;
    if (topHeight > 0.01) {
      const topGeometry = new instance.THREE.BoxGeometry(doorWidth, topHeight, doorThickness);
      if (offsetX !== 0) {
        topGeometry.translate(offsetX, 0, 0);
      }
      const topMesh = panelLeaf(new instance.THREE.Mesh(topGeometry, doorMaterial));
      topMesh.position.y = doorHeight / 2 - topHeight / 2;
      doorGroup.add(topMesh);
    }
  }
  
  // Bottom section (below all windows)
  const bottomWindowBound = Math.min(...windowBounds.map(w => w.bottom));
  if (bottomWindowBound > -doorHeight / 2) {
    const bottomHeight = bottomWindowBound - (-doorHeight / 2);
    if (bottomHeight > 0.01) {
      const bottomGeometry = new instance.THREE.BoxGeometry(doorWidth, bottomHeight, doorThickness);
      if (offsetX !== 0) {
        bottomGeometry.translate(offsetX, 0, 0);
      }
      const bottomMesh = panelLeaf(new instance.THREE.Mesh(bottomGeometry, doorMaterial));
      bottomMesh.position.y = -doorHeight / 2 + bottomHeight / 2;
      doorGroup.add(bottomMesh);
    }
  }
  
  // Create sections between windows horizontally
  // Group windows by similar Y positions (same row)
  const windowRows = [];
  windowBounds.forEach(bound => {
    let addedToRow = false;
    for (let row of windowRows) {
      // Check if window is in same row (similar Y position)
      if (Math.abs(row[0].centerY - bound.centerY) < doorHeight * 0.1) {
        row.push(bound);
        addedToRow = true;
        break;
      }
    }
    if (!addedToRow) {
      windowRows.push([bound]);
    }
  });
  
  // For each row, create sections
  windowRows.forEach(row => {
    // Sort row by X position
    row.sort((a, b) => a.left - b.left);
    
    const rowTop = Math.max(...row.map(w => w.top));
    const rowBottom = Math.min(...row.map(w => w.bottom));
    const rowHeight = rowTop - rowBottom;
    const rowCenterY = (rowTop + rowBottom) / 2;
    
    // Left section (before first window)
    if (row[0].left > -doorWidth / 2) {
      const leftWidth = row[0].left - (-doorWidth / 2);
      if (leftWidth > 0.01) {
        const leftGeometry = new instance.THREE.BoxGeometry(leftWidth, rowHeight, doorThickness);
        if (offsetX !== 0) {
          leftGeometry.translate(offsetX, 0, 0);
        }
        const leftMesh = panelLeaf(new instance.THREE.Mesh(leftGeometry, doorMaterial));
        leftMesh.position.set((-doorWidth / 2 + leftWidth / 2), rowCenterY, 0);
        doorGroup.add(leftMesh);
      }
    }
    
    // Sections between windows
    for (let i = 0; i < row.length - 1; i++) {
      const gapWidth = row[i + 1].left - row[i].right;
      if (gapWidth > 0.01) {
        const gapGeometry = new instance.THREE.BoxGeometry(gapWidth, rowHeight, doorThickness);
        if (offsetX !== 0) {
          gapGeometry.translate(offsetX, 0, 0);
        }
        const gapMesh = panelLeaf(new instance.THREE.Mesh(gapGeometry, doorMaterial));
        gapMesh.position.set((row[i].right + row[i + 1].left) / 2, rowCenterY, 0);
        doorGroup.add(gapMesh);
      }
    }
    
    // Right section (after last window)
    if (row[row.length - 1].right < doorWidth / 2) {
      const rightWidth = doorWidth / 2 - row[row.length - 1].right;
      if (rightWidth > 0.01) {
        const rightGeometry = new instance.THREE.BoxGeometry(rightWidth, rowHeight, doorThickness);
        if (offsetX !== 0) {
          rightGeometry.translate(offsetX, 0, 0);
        }
        const rightMesh = panelLeaf(new instance.THREE.Mesh(rightGeometry, doorMaterial));
        rightMesh.position.set((row[row.length - 1].right + doorWidth / 2) / 2, rowCenterY, 0);
        doorGroup.add(rightMesh);
      }
    }
  });
  
  addAluminumDoorFrame(instance, doorGroup, doorWidth, doorHeight, doorThickness, scale, offsetX);
  
  return doorGroup;
}

// Helper function to add window glass in the holes
function addWindowGlass(instance, doorMesh, windows, doorWidth, doorHeight, doorThickness, scale, offsetX = 0, zPos = 0) {
  if (!windows || windows.length === 0) return;

  const glassCfg = THREE_CONFIG.MATERIALS.GLASS || {};
  const frameCfg = THREE_CONFIG.MATERIALS.WINDOW_FRAME || THREE_CONFIG.MATERIALS.DOOR_ALUMINUM || {};
  const glassMaterial = makeGlassMaterial(instance.THREE, glassCfg);
  const frameMaterial = makeStdMaterial(instance.THREE, frameCfg);
  const revealMat = makeStdMaterial(instance.THREE, frameCfg, {
    color: 0x5a6167,
    metalness: 0.18,
    roughness: 0.62,
    envMapIntensity: 0.2,
  });
  const d = getDoorDetail();
  const glassThickness = mmToWorld(scale, d.GLASS_THICKNESS_MM ?? 10);
  const liningW = mmToWorld(scale, d.GLAZING_LINING_MM ?? 22);
  const beadT = mmToWorld(scale, 10);

  windows.forEach((window) => {
    const windowCenterX = (window.position_x - 0.5) * doorWidth;
    const windowCenterY = (window.position_y - 0.5) * doorHeight;
    const windowWidth_scaled = window.width * scale;
    const windowHeight_scaled = window.height * scale;
    const cx = windowCenterX + offsetX;
    const cy = windowCenterY;
    const glassW = Math.max(0.02, windowWidth_scaled - liningW * 2);
    const glassH = Math.max(0.02, windowHeight_scaled - liningW * 2);

    const windowGeometry = new instance.THREE.BoxGeometry(glassW, glassH, glassThickness);
    const windowGlass = new instance.THREE.Mesh(windowGeometry, glassMaterial);
    windowGlass.position.set(cx, cy, zPos);
    windowGlass.userData.isDoorGlass = true;
    windowGlass.renderOrder = 2;
    doorMesh.add(windowGlass);

    const liningInnerH = Math.max(0.01, windowHeight_scaled - liningW * 2);
    addDoorBox(instance, doorMesh, revealMat, windowWidth_scaled, liningW, doorThickness, cx, cy + windowHeight_scaled / 2 - liningW / 2, zPos);
    addDoorBox(instance, doorMesh, revealMat, windowWidth_scaled, liningW, doorThickness, cx, cy - windowHeight_scaled / 2 + liningW / 2, zPos);
    if (liningInnerH > 0.01) {
      addDoorBox(instance, doorMesh, revealMat, liningW, liningInnerH, doorThickness, cx - windowWidth_scaled / 2 + liningW / 2, cy, zPos);
      addDoorBox(instance, doorMesh, revealMat, liningW, liningInnerH, doorThickness, cx + windowWidth_scaled / 2 - liningW / 2, cy, zPos);
    }

    const faceZ = doorThickness / 2 - beadT / 2;
    [-1, 1].forEach((side) => {
      const z = zPos + side * faceZ;
      addDoorBox(instance, doorMesh, frameMaterial, windowWidth_scaled, liningW, beadT, cx, cy + windowHeight_scaled / 2 - liningW / 2, z);
      addDoorBox(instance, doorMesh, frameMaterial, windowWidth_scaled, liningW, beadT, cx, cy - windowHeight_scaled / 2 + liningW / 2, z);
      if (liningInnerH > 0.01) {
        addDoorBox(instance, doorMesh, frameMaterial, liningW, liningInnerH, beadT, cx - windowWidth_scaled / 2 + liningW / 2, cy, z);
        addDoorBox(instance, doorMesh, frameMaterial, liningW, liningInnerH, beadT, cx + windowWidth_scaled / 2 - liningW / 2, cy, z);
      }
    });
  });
}

export function createDoorMesh(instance, door, wall) {
  if (!door.calculatedPosition) {
    return null;
  }
  
  // Debug: Log door windows
  if (door.windows && door.windows.length > 0) {
    console.log(`[Door ${door.id}] Has ${door.windows.length} window(s):`, door.windows);
  } else {
    console.log(`[Door ${door.id}] No windows found. Door object:`, door);
  }
  
  // IMPORTANT: This function handles door mesh creation with wall flipping adjustments.
  // When walls are flipped (based on model center positioning only), three things must be adjusted:
  // 1. Door positions - to maintain correct relative placement along the wall
  // 2. Door opening directions - to maintain correct swing/slide behavior
  // 3. Hinge positions - to maintain correct hinge placement relative to the door opening
  // NOTE: Flipping is ONLY based on model center, NOT on joints.
  //
  // DOOR ELEVATION POSITIONING:
  // - ALL doors (swing/slide/dock) are positioned consistently at: doorBaseElevation + doorHeight/2
  // - This centers the door vertically on the wall opening, regardless of door type, side, or direction
  // - doorBaseElevation matches the wall's base position exactly (using same logic as wall mesh)
  // - The door opening in the wall starts at doorBaseElevation and has height doorHeight
  //
  // BASE ELEVATION NOTE:
  // - If wall has base_elevation_manual=true, use wall's base_elevation_mm (absolute value, no storey)
  // - Otherwise, use minimum room base_elevation_mm from all rooms containing the wall (absolute value, no storey)
  // - This matches exactly how walls are positioned in createWallMesh()
  const { x: doorPosX, z: doorPosZ, angle: wallAngle, width: cutoutWidth, height: doorHeight, depth: wallDepth, wasWallFlipped } = door.calculatedPosition;
  const scale = instance.scalingFactor;
  const { width, thickness, door_type, swing_direction, slide_direction, side, configuration } = door;
  
  // Find the wall data object from the door's wall reference
  // The 'wall' parameter might be null or a Three.js mesh, so we need to look it up from instance.walls
  // Doors can reference walls via: door.wall, door.wall_id, or door.linked_wall
  const wallId = door.wall || door.wall_id || door.linked_wall;
  const wallData = wallId ? instance.walls?.find(w => 
    String(w.id) === String(wallId) || 
    String(w.id) === String(door.wall) || 
    String(w.id) === String(door.wall_id) || 
    String(w.id) === String(door.linked_wall)
  ) : null;
  const hasManualBaseElevation = wallData && wallData.base_elevation_manual;
  
  // Get room data for comparison
  const room = instance.project?.rooms?.find(r => r.id === door.room);
  
  // Helper function to get the correct base elevation for door positioning
  // CRITICAL: Match wall mesh positioning logic exactly (meshUtils.js lines 102-168)
  // Walls use absolute base elevations (no storey elevation added)
  // Doors must use the same logic to align properly with walls
  const getDoorBaseElevation = () => {
    // Check for gap-fill mode first (matches wall mesh logic)
    if (wallData && wallData.fill_gap_mode && wallData.gap_base_position !== null && wallData.gap_base_position !== undefined) {
      // Gap-fill mode: position at gap base (matches wall mesh positioning)
      const gapBasePosition = wallData.gap_base_position * scale;
      console.log(`[Door ${door.id}] Using gap-fill base position: ${gapBasePosition}mm`);
      return gapBasePosition;
    }
    
    // If wall has manual base elevation, use it (ignoring room base elevation)
    if (hasManualBaseElevation && wallData) {
      // Use wall's base_elevation_mm directly (absolute value, no storey elevation)
      // This matches exactly how walls are positioned in createWallMesh
      const wallBaseElevation = wallData.base_elevation_mm ?? 0;
      
      console.log(`[Door ${door.id}] Using wall base elevation (manual): ${wallBaseElevation * scale}mm (absolute value, no storey)`);
      return wallBaseElevation * scale;
    }
    
    // Default: use minimum room base elevation from rooms containing this wall
    // This matches exactly how walls are positioned when not manually set
    let roomBaseElevation = 0;
    let roomsContainingWallCount = 0;
    
    // Try to find rooms containing this wall if wallData exists
    if (instance.project && instance.project.rooms && wallData) {
      const roomsContainingWall = [];
      const targetWallId = String(wallData.id);
      
      // Get rooms from instance.project.rooms that contain this wall
      instance.project.rooms.forEach(r => {
        const roomWalls = Array.isArray(r.walls) ? r.walls : [];
        const hasWall = roomWalls.some(w => {
          const wallId = typeof w === 'object' ? w.id : w;
          return String(wallId) === targetWallId;
        });
        
        if (hasWall) {
          roomsContainingWall.push(r);
        }
      });
      
      roomsContainingWallCount = roomsContainingWall.length;
      
      // Get minimum base_elevation_mm from rooms containing this wall (absolute value)
      if (roomsContainingWall.length > 0) {
        const baseElevations = roomsContainingWall
          .map(r => r.base_elevation_mm)
          .filter(elev => elev !== undefined && elev !== null && !isNaN(elev))
          .map(elev => Number(elev));
        
        if (baseElevations.length > 0) {
          roomBaseElevation = Math.min(...baseElevations);
        } else {
          // Fallback to door's room base_elevation_mm if no room base elevations found
          roomBaseElevation = (room?.base_elevation_mm !== undefined && room?.base_elevation_mm !== null && !isNaN(room.base_elevation_mm)) 
            ? Number(room.base_elevation_mm) 
            : 0;
        }
      } else {
        // No rooms found containing this wall, fallback to door's room base_elevation_mm
        roomBaseElevation = (room?.base_elevation_mm !== undefined && room?.base_elevation_mm !== null && !isNaN(room.base_elevation_mm)) 
          ? Number(room.base_elevation_mm) 
          : 0;
      }
    } else if (room) {
      // If wallData not found but room exists, use room's base elevation
      roomBaseElevation = (room.base_elevation_mm !== undefined && room.base_elevation_mm !== null && !isNaN(room.base_elevation_mm))
        ? Number(room.base_elevation_mm)
        : 0;
    } else {
      // Final fallback: use 0 (floor level)
      // This should only happen if wall and room data are both unavailable
      roomBaseElevation = 0;
      console.warn(`[Door ${door.id}] WARNING: No wall or room data found, using floor level (0mm)`);
    }
    
    console.log(`[Door ${door.id}] Using room base elevation: ${roomBaseElevation * scale}mm (wallData: ${wallData ? 'found' : 'not found'}, room: ${room ? 'found' : 'not found'}, roomsContainingWall: ${roomsContainingWallCount})`);
    return roomBaseElevation * scale;
  };
  
  const doorBaseElevation = getDoorBaseElevation();
  
  // Get floor thickness to raise door above the floor
  // Floors are positioned at baseElevation and extend upward by floorThickness
  // Doors should sit on top of the floor, so we add floorThickness to the base elevation
  // Try to get floor thickness from rooms containing the wall (similar to base elevation logic)
  let floorThickness = 150 * scale; // Default: 150mm
  if (instance.project && instance.project.rooms && wallData) {
    const roomsContainingWall = [];
    const targetWallId = String(wallData.id);
    
    // Get rooms from instance.project.rooms that contain this wall
    instance.project.rooms.forEach(r => {
      const roomWalls = Array.isArray(r.walls) ? r.walls : [];
      const hasWall = roomWalls.some(w => {
        const wallId = typeof w === 'object' ? w.id : w;
        return String(wallId) === targetWallId;
      });
      
      if (hasWall) {
        roomsContainingWall.push(r);
      }
    });
    
    // Get floor thickness from rooms containing this wall (use first available)
    if (roomsContainingWall.length > 0) {
      const floorThicknesses = roomsContainingWall
        .map(drawnFloorThicknessMm)
        .filter((thickness) => thickness !== null);
      
      if (floorThicknesses.length > 0) {
        // The thickest slab on this wall. A thinner value lets that slab pass through the leaf.
        floorThickness = Math.max(...floorThicknesses) * scale;
      } else if (drawnFloorThicknessMm(room) !== null) {
        floorThickness = drawnFloorThicknessMm(room) * scale;
      }
    } else if (drawnFloorThicknessMm(room) !== null) {
      floorThickness = drawnFloorThicknessMm(room) * scale;
    }
  } else if (drawnFloorThicknessMm(room) !== null) {
    floorThickness = drawnFloorThicknessMm(room) * scale;
  }
  
  // CRITICAL: All doors should be positioned consistently at (doorBaseElevation + floorThickness) + doorHeight/2
  // This positions the door on top of the floor and centers it vertically on the wall opening
  // Formula: door sits on floor top, so bottom is at (baseElevation + floorThickness), center is at (baseElevation + floorThickness + doorHeight/2)
  const doorYPosition = doorBaseElevation + floorThickness + (doorHeight / 2);
  
  // Debug logging for door positioning
  console.log(`[Door ${door.id}] Positioning:`, {
    doorBaseElevation: doorBaseElevation,
    floorThickness: floorThickness,
    doorHeight: doorHeight,
    doorYPosition: doorYPosition,
    wallId: wallId,
    wallDataFound: !!wallData,
    hasManualBaseElevation: hasManualBaseElevation,
    roomFound: !!room,
    roomFloorThickness: room?.floor_thickness,
    doorType: door_type,
    side: side
  });
  // IMPORTANT: When wall start/end points are flipped, door properties must be adjusted:
  // 1. Swing doors: flip swing direction to maintain correct visual behavior
  // 2. Slide doors: flip side (interior/exterior) to maintain correct visual behavior
  // Local +X runs start→end of the *final* wall, so a reversed wall mirrors left/right.
  const adjustedSwingDirection = wasWallFlipped ? (swing_direction === 'right' ? 'left' : 'right') : swing_direction;
  const adjustedSlideDirection = wasWallFlipped
    ? (slide_direction === 'right' ? 'left' : 'right')
    : slide_direction;

  // Resolve the authored side against the wall's real interior face (same rule as the 2D
  // plan) and re-express it in this door's local space, where +Z is the extrusion
  // direction. Downstream code can then treat 'interior' as "+Z" unconditionally.
  // Previously the side was flipped on any reversed wall and the interior was assumed to be
  // whichever face pointed at the model center, so doors on partitions and concave plans
  // opened on the wrong face.
  const interiorNormal = wallData
    ? getWallInteriorNormalModel(
        wallData,
        instance.project?.rooms || [],
        (() => {
          const center = instance.calculateModelCenter?.();
          if (!center || !scale) return null;
          return { x: center.x / scale, y: center.z / scale };
        })(),
        getDoorSideJointContext(instance)
      )
    : null;
  let localPlusZIsInterior = true;
  if (interiorNormal) {
    const localZx = -Math.sin(wallAngle);
    const localZy = Math.cos(wallAngle);
    localPlusZIsInterior = localZx * interiorNormal.x + localZy * interiorNormal.y > 0;
  }
  const adjustedSide = localPlusZIsInterior
    ? side
    : (side === 'interior' ? 'exterior' : 'interior');
  // Calculate door width to match cutout width calculation in createWallMesh
  // For double-sided slide doors: use 100% (1.0) to match cutout
  // For single slide doors: use 95% (0.95) to match cutout
  // For dock and sectional doors: use 100% (1.0) to match cutout
  // For swing doors: use 105% (1.05) to match cutout
  const isSlideDoor = (door_type === 'slide');
  const isCurtainDoor = door_type === 'dock' || door_type === 'sectional';
  const isDoubleSidedSlide = isSlideDoor && configuration === 'double_sided';
  const doorWidthMultiplier = isDoubleSidedSlide ? 1.0 : isSlideDoor ? 0.95 : isCurtainDoor ? 1.0 : 1.05;
  const doorWidth = width * scale * doorWidthMultiplier;
  const doorThickness = thickness * instance.scalingFactor;
  const look = createDoorLook(instance.THREE);
  const faceSign = adjustedSide === 'interior' ? 1 : -1;
  const leafDepth = Math.max(doorThickness, mmToWorld(scale, 70));
  if (door_type === 'slide') {
    if (configuration === 'double_sided') {
      // Create double sliding doors
      // Each panel should be exactly half the door width so they touch edge-to-edge when closed
      const halfWidth = doorWidth / 2; // Exactly half - no gap, no overlap
      const doorContainer = new instance.THREE.Object3D();
      doorContainer.position.set(doorPosX, doorYPosition, doorPosZ);
      doorContainer.rotation.y = -wallAngle;
      const leafZ = slideLeafOffsetZ(adjustedSide, wallDepth, leafDepth, scale) + faceSign * mmToWorld(scale, 18);
      const leftDoor = buildInsulatedLeaf(instance.THREE, look, {
        style: 'slide',
        width: halfWidth,
        height: doorHeight,
        depth: leafDepth,
        faceSign,
        handleOnRight: true,
        windows: leafLocalWindows(door.windows, doorWidth, -halfWidth / 2, halfWidth, scale),
        scale,
      });
      const rightDoor = buildInsulatedLeaf(instance.THREE, look, {
        style: 'slide',
        width: halfWidth,
        height: doorHeight,
        depth: leafDepth,
        faceSign,
        handleOnRight: false,
        windows: leafLocalWindows(door.windows, doorWidth, halfWidth / 2, halfWidth, scale),
        scale,
      });
      leftDoor.position.set(-halfWidth / 2, 0, leafZ);
      rightDoor.position.set(halfWidth / 2, 0, leafZ);
      leftDoor.userData.origPosition = { x: leftDoor.position.x, z: leafZ };
      rightDoor.userData.origPosition = { x: rightDoor.position.x, z: leafZ };
      leftDoor.userData.isSlidingLeaf = true;
      rightDoor.userData.isSlidingLeaf = true;
      doorContainer.add(leftDoor);
      doorContainer.add(rightDoor);
      doorContainer.userData.isDoor = true;
      doorContainer.userData.doorId = `door_${door.id}`;
      doorContainer.userData.doorInfo = {
        ...door,
        adjustedSlideDirection: adjustedSlideDirection,
        adjustedSide: adjustedSide
      };
      instance.doorObjects.push(doorContainer);
      instance.doorStates.set(`door_${door.id}`, false);
      addColdRoomSurround(instance.THREE, look, doorContainer, {
        openingW: cutoutWidth,
        openingH: doorHeight,
        wallDepth,
        faceSign,
        scale,
        style: 'slide',
      });
      const slideDistance = halfWidth * 0.9;
      addSlideRunningGear(instance.THREE, look, doorContainer, [leftDoor, rightDoor], {
        openingW: doorWidth,
        openingH: doorHeight,
        scale,
        faceSign,
        slideSign: 0,
        extraTravel: slideDistance * 2,
        leafZ,
        leafDepth,
      });
      return doorContainer;
    } else {
      // Single sliding door
      // Create door container to handle rotation and position
      const doorContainer = new instance.THREE.Object3D();
      // Position door centered vertically on wall opening (consistent for all door types)
      doorContainer.position.set(doorPosX, doorYPosition, doorPosZ);
      doorContainer.rotation.y = -wallAngle;
      
      const slideDirectionSign = adjustedSlideDirection === 'right' ? 1 : -1;
      const leafZ = slideLeafOffsetZ(adjustedSide, wallDepth, leafDepth, scale) + faceSign * mmToWorld(scale, 18);
      const doorMesh = buildInsulatedLeaf(instance.THREE, look, {
        style: 'slide',
        width: doorWidth,
        height: doorHeight,
        depth: leafDepth,
        faceSign,
        handleOnRight: slideDirectionSign < 0,
        windows: leafLocalWindows(door.windows, doorWidth, 0, doorWidth, scale),
        scale,
      });
      doorMesh.position.z = leafZ;
      doorContainer.add(doorMesh);
      doorMesh.userData.origPosition = { x: 0, z: leafZ };
      doorMesh.userData.isSlidingLeaf = true;
      doorContainer.userData.isDoor = true;
      doorContainer.userData.doorId = `door_${door.id}`;
      doorContainer.userData.doorInfo = {
        ...door,
        adjustedSlideDirection: adjustedSlideDirection,
        adjustedSide: adjustedSide
      };
      instance.doorObjects.push(doorContainer);
      instance.doorStates.set(`door_${door.id}`, false);
      addColdRoomSurround(instance.THREE, look, doorContainer, {
        openingW: cutoutWidth,
        openingH: doorHeight,
        wallDepth,
        faceSign,
        scale,
        style: 'slide',
      });
      const slideDistance = doorWidth * 0.9;
      addSlideRunningGear(instance.THREE, look, doorContainer, [doorMesh], {
        openingW: doorWidth,
        openingH: doorHeight,
        scale,
        faceSign,
        slideSign: slideDirectionSign,
        extraTravel: slideDistance,
        leafZ,
        leafDepth,
      });
      return doorContainer;
    }
  }
  // === SWING DOOR IMPLEMENTATION ===
  else if (door_type === 'swing') {
    if (configuration === 'double_sided') {
      const halfWidth = doorWidth * 0.5;
      const doorContainer = new instance.THREE.Object3D();
      // Position door centered vertically on wall opening (consistent for all door types)
      doorContainer.position.set(doorPosX, doorYPosition, doorPosZ);
      doorContainer.rotation.y = -wallAngle;
      const leftPivot = new instance.THREE.Object3D();
      leftPivot.position.set(-cutoutWidth/2 + 0.1, 0, 0);
      doorContainer.add(leftPivot);
      const rightPivot = new instance.THREE.Object3D();
      rightPivot.position.set(cutoutWidth/2 - 0.1, 0, 0);
      doorContainer.add(rightPivot);
      const panelW = Math.max(halfWidth - mmToWorld(scale, 16), halfWidth * 0.9);
      const leafZ = faceSign > 0
        ? wallDepth + mmToWorld(scale, 28) - leafDepth / 2
        : -mmToWorld(scale, 28) + leafDepth / 2;
      const leftSpin = new instance.THREE.Group();
      const leftLeaf = buildInsulatedLeaf(instance.THREE, look, {
        style: 'swing',
        width: panelW,
        height: doorHeight,
        depth: leafDepth,
        faceSign,
        hingeOnRight: false,
        windows: leafLocalWindows(door.windows, doorWidth, -doorWidth / 4, panelW, scale),
        scale,
      });
      leftLeaf.position.set(-doorWidth / 4 - leftPivot.position.x, 0, leafZ);
      leftSpin.add(leftLeaf);
      const rightSpin = new instance.THREE.Group();
      const rightLeaf = buildInsulatedLeaf(instance.THREE, look, {
        style: 'swing',
        width: panelW,
        height: doorHeight,
        depth: leafDepth,
        faceSign,
        hingeOnRight: true,
        windows: leafLocalWindows(door.windows, doorWidth, doorWidth / 4, panelW, scale),
        scale,
      });
      rightLeaf.position.set(doorWidth / 4 - rightPivot.position.x, 0, leafZ);
      rightSpin.add(rightLeaf);
      leftPivot.add(leftSpin);
      rightPivot.add(rightSpin);
      addColdRoomSurround(instance.THREE, look, doorContainer, {
        openingW: cutoutWidth,
        openingH: doorHeight,
        wallDepth,
        faceSign,
        scale,
        style: 'swing',
        doubleSwing: true,
      });
      
      doorContainer.userData.isDoor = true;
      doorContainer.userData.doorId = `door_${door.id}`;
      doorContainer.userData.doorInfo = {
        ...door,
        adjustedSwingDirection: adjustedSwingDirection,
        adjustedSide: adjustedSide
      };
      instance.doorObjects.push(doorContainer);
      instance.doorStates.set(`door_${door.id}_left`, false);
      instance.doorStates.set(`door_${door.id}_right`, false);
      return doorContainer;
    } else {
      const hingeOnRight = adjustedSwingDirection === 'right';
      const doorContainer = new instance.THREE.Object3D();
      // Position door centered vertically on wall opening (consistent for all door types)
      doorContainer.position.set(doorPosX, doorYPosition, doorPosZ);
      doorContainer.rotation.y = -wallAngle;
      // The hinge sits at the same physical end of the opening as the 2D plan symbol.
      // `adjustedSwingDirection` already accounts for a reversed wall, so it must not be
      // re-flipped here, and the mounting side only decides which way the leaf swings
      // (see baseDir below) — never which end it is hinged on.
      const effectiveHingeOnRight = hingeOnRight;
      const pivotX = effectiveHingeOnRight ? cutoutWidth/2 - 0.1 : -cutoutWidth/2 + 0.1;
      const pivot = new instance.THREE.Object3D();
      pivot.position.set(pivotX, 0, 0);
      doorContainer.add(pivot);
      const leafW = Math.max(doorWidth - mmToWorld(scale, 28), doorWidth * 0.9);
      const leafZ = faceSign > 0
        ? wallDepth + mmToWorld(scale, 28) - leafDepth / 2
        : -mmToWorld(scale, 28) + leafDepth / 2;
      const doorPanel = new instance.THREE.Group();
      const leaf = buildInsulatedLeaf(instance.THREE, look, {
        style: 'swing',
        width: leafW,
        height: doorHeight,
        depth: leafDepth,
        faceSign,
        hingeOnRight: effectiveHingeOnRight,
        windows: leafLocalWindows(door.windows, doorWidth, 0, leafW, scale),
        scale,
      });
      leaf.position.set(-pivot.position.x, 0, leafZ);
      doorPanel.add(leaf);
      pivot.add(doorPanel);
      addColdRoomSurround(instance.THREE, look, doorContainer, {
        openingW: cutoutWidth,
        openingH: doorHeight,
        wallDepth,
        faceSign,
        scale,
        style: 'swing',
        hingeOnRight: effectiveHingeOnRight,
      });
      
      doorContainer.userData.isDoor = true;
      doorContainer.userData.doorId = `door_${door.id}`;
      doorContainer.userData.doorInfo = {
        ...door,
        adjustedSwingDirection: adjustedSwingDirection,
        adjustedSide: adjustedSide,
        effectiveHingeOnRight: effectiveHingeOnRight
      };
      instance.doorObjects.push(doorContainer);
      instance.doorStates.set(`door_${door.id}`, false);
      return doorContainer;
    }
  }
  // === DOCK / SECTIONAL DOOR IMPLEMENTATION ===
  else if (door_type === 'dock' || door_type === 'sectional') {
    // Sectional curtain in the wall opening. Tracks stay put; the leaf rolls up.
    const doorContainer = new instance.THREE.Object3D();
    doorContainer.position.set(doorPosX, doorYPosition, doorPosZ);
    doorContainer.rotation.y = -wallAngle;
    const ceilingInnerLocal = dockCeilingInnerLocal(
      room,
      wallData,
      instance.project?.rooms || [],
      doorBaseElevation,
      doorYPosition,
      doorHeight,
      scale
    );
    const { frame, leaf } = createSectionalDockAssembly(instance, {
      door,
      cutoutWidth,
      doorHeight,
      doorThickness,
      wallDepth,
      adjustedSide,
      scale,
      ceilingInnerLocal,
    });
    doorContainer.add(frame);
    doorContainer.add(leaf);
    addColdRoomSurround(instance.THREE, look, doorContainer, {
      openingW: cutoutWidth,
      openingH: doorHeight,
      wallDepth,
      faceSign,
      scale,
      style: 'dock',
    });
    doorContainer.userData.isDoor = true;
    doorContainer.userData.doorId = `door_${door.id}`;
    doorContainer.userData.doorInfo = {
      ...door,
      adjustedSide,
      coverPanel: leaf,
    };
    instance.doorObjects.push(doorContainer);
    instance.doorStates.set(`door_${door.id}`, false);
    return doorContainer;
  }
  return null;
}