import * as THREE from 'three';
import { resolveWallBaseElevationMm } from '../project/projectUtils';
import { isPointInPolygon } from './utils';
import {
  buildAllDoorOpenings,
  buildDoorOpeningZone,
  distPointToSegment2D,
  doorMatchesWall,
  getWallRunGeometry,
  isPointInDoorPassage,
  isInDoorMovementZone,
  isPointInClosedDoorVolume,
  openingMatchesWall,
} from './tourWallCollision';
import TourMobileControls, { shouldUseTourMobileControls } from './tourMobileControls';
import { isDoorOpen, toggleDoorContainer } from './doorInteraction';
import { rackLocalPoint, rackWorldFrame, rackWorldPoint } from '../warehouse/rackSpecs';

const TOUR = {
  WALK_SPEED: 32,
  FLY_SPEED: 36,
  SPRINT_MULTIPLIER: 1.65,
  PLAYER_RADIUS_MM: 220,
  EYE_HEIGHT_MM: 1650,
  FLOOR_THICKNESS_MM: 150,
  DOOR_GAP_MARGIN_MM: 35,
  MOVE_SUBSTEP_MM: 45,
  MOUSE_SENSITIVITY: 0.0022,
  MIN_PITCH: -1.15,
  MAX_PITCH: 1.05,
  FOV_DEFAULT: 72,
  FOV_MIN: 52,
  FOV_MAX: 92,
  ZOOM_WHEEL_STEP: 1.8,
  PLAY_MARGIN_FACTOR: 0.85,
  PLAY_MARGIN_MIN: 100,
  WALL_SAMPLE_OFFSET_MM: 250,
  DOOR_INTERACT_MAX_DIST_MM: 2800,
  // Hide dock doors past this distance while walking. The site is large;
  // drawing every door through the walls is what makes the tour stall.
  DOOR_DRAW_SHOW_MM: 45000,
  DOOR_DRAW_HIDE_MM: 60000,
  // Walking only needs the hall in front of you. The orbit view keeps its own far plane.
  TOUR_VIEW_DISTANCE_MM: 90000,
};

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

export default class RoomTourController {
  constructor(instance) {
    this.instance = instance;
    this.active = false;
    this.placementMode = false;
    this.pendingSpawn = null;
    this.placementMarker = null;
    this.keys = new Set();
    this.floorZones = [];
    this.doorOpenings = [];
    this.playBounds = null;
    this.defaultGroundY = 0;
    this.player = { x: 0, y: 0, z: 0 };
    this.yaw = 0;
    this.pitch = 0;
    this.fov = TOUR.FOV_DEFAULT;
    this.playerRadius = TOUR.PLAYER_RADIUS_MM * instance.scalingFactor;
    this.eyeHeight = TOUR.EYE_HEIGHT_MM * instance.scalingFactor;
    this.hud = null;
    this.lastFrameTime = performance.now();
    this.pointerLocked = false;
    this.pointerLockRetryAfter = 0;
    this.savedControlsEnabled = true;
    this.savedCameraFov = instance.camera.fov;

    this.handleKeyDown = this.handleKeyDown.bind(this);
    this.handleKeyUp = this.handleKeyUp.bind(this);
    this.handleMouseMove = this.handleMouseMove.bind(this);
    this.handleWheel = this.handleWheel.bind(this);
    this.handlePointerLockChange = this.handlePointerLockChange.bind(this);
    this.handleCanvasClick = this.handleCanvasClick.bind(this);
    this.handleHudStartClick = this.handleHudStartClick.bind(this);
    this.mobileControls = new TourMobileControls(this);
    this.facingDoor = null;
    this.doorPrompt = null;
    this.doorLookRaycaster = new THREE.Raycaster();
    this._lookOrigin = new THREE.Vector3();
    this._lookDirection = new THREE.Vector3();
    this._doorPromptWorld = new THREE.Vector3();
    this._doorPromptBox = new THREE.Box3();
    this.exteriorWalls = new WeakMap();
    this.savedCameraFar = null;
  }

  isPlacing() {
    return this.placementMode;
  }

  isWalking() {
    return this.active;
  }

  buildFloorZones() {
    const { instance } = this;
    const scale = instance.scalingFactor;
    const offset = instance.modelOffset || { x: 0, z: 0 };
    const rooms = instance.project?.rooms || [];
    const zones = [];

    rooms.forEach((room) => {
      if (!room.room_points || room.room_points.length < 3) {
        return;
      }
      const floorThicknessMm = room.floor_thickness || TOUR.FLOOR_THICKNESS_MM;
      const baseElevationMm = room.base_elevation_mm ?? 0;
      const roomHeightMm = room.height ?? room.room_height ?? 3000;
      zones.push({
        roomId: room.id,
        polygon: room.room_points.map((point) => ({
          x: point.x * scale + offset.x,
          y: point.y * scale + offset.z,
        })),
        floorY: baseElevationMm * scale + floorThicknessMm * scale,
        ceilingY: baseElevationMm * scale + roomHeightMm * scale,
      });
    });

    this.floorZones = zones;
    return zones;
  }

  buildDoorOpenings() {
    this.doorOpenings = buildAllDoorOpenings(
      this.instance,
      TOUR.DOOR_GAP_MARGIN_MM,
      this.playerRadius
    );
    return this.doorOpenings;
  }

  isAlongDoorOpening(x, z, wallId = null) {
    const { instance } = this;
    if (wallId != null) {
      return this.doorOpenings.some((opening) => (
        openingMatchesWall(opening, wallId)
        && isPointInDoorPassage([opening], x, z, instance)
      ));
    }
    return isPointInDoorPassage(this.doorOpenings, x, z, instance);
  }

  findDoorOpeningAt(x, z) {
    return this.doorOpenings.find((opening) => isPointInDoorPassage([opening], x, z, this.instance));
  }

  getWallGeometry(wall) {
    return getWallRunGeometry(this.instance, wall);
  }

  getWallBaseY(wall) {
    const scale = this.instance.scalingFactor;
    if (
      wall.fill_gap_mode
      && wall.gap_base_position != null
    ) {
      return Number(wall.gap_base_position) * scale;
    }
    return resolveWallBaseElevationMm(wall, this.instance.project) * scale;
  }

  /** Matches wall mesh vertical extent in meshUtils (base elevation + height). */
  getWallTopY(wall) {
    const scale = this.instance.scalingFactor;
    if (
      wall.fill_gap_mode
      && wall.gap_fill_height != null
      && wall.gap_base_position != null
    ) {
      return (
        Number(wall.gap_base_position) * scale
        + Number(wall.gap_fill_height) * scale
      );
    }
    const baseY = resolveWallBaseElevationMm(wall, this.instance.project) * scale;
    const heightMm = Number(wall.height) || 3000;
    return baseY + heightMm * scale;
  }

  wallIntersectsPlayerBody(wall, playerY = this.player.y) {
    const scale = this.instance.scalingFactor;
    const baseY = this.getWallBaseY(wall);
    const topY = this.getWallTopY(wall);
    const bodyBottom = playerY + 40 * scale;
    const bodyTop = playerY + Math.max(this.eyeHeight, 1750 * scale);
    return bodyTop > baseY && bodyBottom < topY;
  }

  isAboveWallTop(wall, playerY = this.player.y) {
    const clearanceY = playerY + this.eyeHeight;
    return clearanceY >= this.getWallTopY(wall);
  }

  isExteriorWall(wall) {
    if (this.exteriorWalls.has(wall)) {
      return this.exteriorWalls.get(wall);
    }
    let exterior = true;
    if (this.floorZones.length) {
      const scale = this.instance.scalingFactor;
      const offset = this.instance.modelOffset || { x: 0, z: 0 };
      const midX = ((wall.start_x + wall.end_x) / 2) * scale + offset.x;
      const midZ = ((wall.start_y + wall.end_y) / 2) * scale + offset.z;
      const nx = -(wall.end_y - wall.start_y);
      const nz = wall.end_x - wall.start_x;
      const len = Math.hypot(nx, nz) || 1;
      const off = TOUR.WALL_SAMPLE_OFFSET_MM * scale;
      const side1 = { x: midX + (nx / len) * off, y: midZ + (nz / len) * off };
      const side2 = { x: midX - (nx / len) * off, y: midZ - (nz / len) * off };
      const in1 = this.floorZones.some((zone) => isPointInPolygon(side1, zone.polygon));
      const in2 = this.floorZones.some((zone) => isPointInPolygon(side2, zone.polygon));
      exterior = !(in1 && in2);
    }
    this.exteriorWalls.set(wall, exterior);
    return exterior;
  }

  isFlying() {
    const mobile = this.mobileControls?.isActive();
    return this.keys.has('space') || this.keys.has('altleft')
      || (mobile && (this.mobileControls.isUpPressed() || this.mobileControls.isDownPressed()));
  }

  getVerticalBounds() {
    let minY = this.defaultGroundY;
    let maxY = this.defaultGroundY + 30;
    if (this.floorZones.length) {
      minY = Math.min(this.defaultGroundY, ...this.floorZones.map((zone) => zone.floorY));
      maxY = Math.max(
        ...this.floorZones.map((zone) => zone.ceilingY ?? zone.floorY + 10)
      );
    }
    const margin = 500 * this.instance.scalingFactor;
    return { minY: minY - margin, maxY: maxY + margin };
  }

  clampVerticalPosition() {
    const { minY, maxY } = this.getVerticalBounds();
    this.player.y = clamp(this.player.y, minY, maxY);
  }

  findFloorZoneAt(x, z, referenceY = this.player.y) {
    const point = { x, y: z };
    let best = null;
    let bestDelta = Infinity;

    this.floorZones.forEach((zone) => {
      if (!isPointInPolygon(point, zone.polygon)) {
        return;
      }
      const delta = Math.abs(zone.floorY - referenceY);
      if (delta < bestDelta) {
        bestDelta = delta;
        best = zone;
      }
    });

    return best;
  }

  isInsideAnyRoom(x, z) {
    return this.findFloorZoneAt(x, z) != null;
  }

  isEffectivelyInside(x, z) {
    if (this.isInsideAnyRoom(x, z)) {
      return true;
    }
    return isPointInDoorPassage(this.doorOpenings, x, z, this.instance);
  }

  isBlockedByWall(x, z, floorY = null) {
    if (isPointInClosedDoorVolume(this.doorOpenings, x, z, this.instance, this.playerRadius)) {
      return true;
    }

    // Disable all wall collision inside the door approach zone (main wall + jambs).
    if (isInDoorMovementZone(this.doorOpenings, x, z, this.playerRadius, this.instance)) {
      return false;
    }

    const insideRoom = this.isInsideAnyRoom(x, z);

    for (const wall of this.instance.walls || []) {
      if (!this.wallIntersectsPlayerBody(wall)) {
        continue;
      }

      if (this.isAboveWallTop(wall)) {
        continue;
      }

      const geom = this.getWallGeometry(wall);
      const minDist = distPointToSegment2D(x, z, geom.ax, geom.az, geom.bx, geom.bz);
      const exterior = this.isExteriorWall(wall);

      if (insideRoom && exterior) {
        continue;
      }

      if (exterior) {
        if (minDist < geom.halfThickness + this.playerRadius * 0.25) {
          return true;
        }
        continue;
      }

      if (minDist < geom.halfThickness + this.playerRadius * 0.35) {
        return true;
      }
    }

    return this.isBlockedByRack(x, z, floorY == null ? this.player.y : floorY);
  }

  /**
   * A rack is a solid column from the floor to above the ceiling.
   * The camera stops at the sides and cannot cross over the top.
   */
  isBlockedByRack(x, z, playerY = this.player.y) {
    const racks = this.instance.project?.warehouse_racks || [];
    if (!racks.length) return false;
    const scale = this.instance.scalingFactor;
    const offset = this.instance.modelOffset || { x: 0, z: 0 };
    const rooms = this.instance.project?.rooms || [];
    const bodyBottom = playerY;
    const bodyTop = playerY + Math.max(this.eyeHeight, 1750 * scale);
    for (let index = 0; index < racks.length; index += 1) {
      const rack = racks[index];
      const frame = rackWorldFrame(rack, scale, offset);
      const room = rooms.find((item) => String(item.id) === String(rack.room));
      const floorY = room
        ? ((Number(room.base_elevation_mm) || 0) + (Number(room.floor_thickness) || 0)) * scale
        : 0;
      const roomTop = room
        ? floorY + (Number(room.height ?? room.room_height) || 3000) * scale
        : floorY + frame.height;
      const columnTop = Math.max(roomTop, floorY + frame.height) + 2000 * scale;
      if (bodyTop < floorY - 100 * scale || bodyBottom > columnTop) continue;
      const local = rackLocalPoint(frame, x, z);
      if (
        Math.abs(local.x) <= frame.halfLength + this.playerRadius
        && Math.abs(local.z) <= frame.halfDepth + this.playerRadius
      ) {
        return true;
      }
    }
    return false;
  }

  findSpawnPoint() {
    const bounds = this.instance.getModelBounds();
    const centerX = (bounds.minX + bounds.maxX) / 2;
    const centerZ = (bounds.minZ + bounds.maxZ) / 2;
    const depth = bounds.maxZ - bounds.minZ;
    const margin = Math.max(40, depth * 0.28);

    let x = centerX;
    let z = bounds.maxZ + margin;
    let y = this.defaultGroundY;

    const doorSpawn = this.findDoorSpawnPoint();
    if (doorSpawn) {
      ({ x, y, z } = doorSpawn);
    }

    this.yaw = Math.atan2(centerX - x, centerZ - z);
    this.pitch = 0;

    return { x, y, z };
  }

  findDoorSpawnPoint() {
    const { instance } = this;
    const doors = instance.doors || [];
    if (!doors.length) {
      return null;
    }

    const bounds = instance.getModelBounds();
    const buildingCenterX = (bounds.minX + bounds.maxX) / 2;
    const buildingCenterZ = (bounds.minZ + bounds.maxZ) / 2;

    let best = null;
    let bestScore = Infinity;

    doors.forEach((door) => {
      const wall = (instance.walls || []).find((entry) => doorMatchesWall(door, entry.id));
      if (!wall) {
        return;
      }

      const opening = buildDoorOpeningZone(
        instance,
        wall,
        door,
        TOUR.DOOR_GAP_MARGIN_MM,
        this.playerRadius
      );
      const { centerX, centerZ, axisX, axisZ } = opening;
      const geom = getWallRunGeometry(instance, wall);
      const outsideOffset = geom.fullThickness + this.playerRadius * 2.5;

      const sample1 = {
        x: centerX + -axisZ * outsideOffset,
        z: centerZ + axisX * outsideOffset,
      };
      const sample2 = {
        x: centerX - -axisZ * outsideOffset,
        z: centerZ - axisX * outsideOffset,
      };
      const out1 = !this.isInsideAnyRoom(sample1.x, sample1.z);
      const out2 = !this.isInsideAnyRoom(sample2.x, sample2.z);
      const spawnX = out1 ? sample1.x : out2 ? sample2.x : centerX + -axisZ * outsideOffset;
      const spawnZ = out1 ? sample1.z : out2 ? sample2.z : centerZ + axisX * outsideOffset;
      const score = Math.hypot(spawnX - buildingCenterX, spawnZ - buildingCenterZ);

      if (score < bestScore && this.canStandAt(spawnX, spawnZ)) {
        bestScore = score;
        best = { x: spawnX, y: this.getFloorYAt(spawnX, spawnZ, this.defaultGroundY), z: spawnZ };
      }
    });

    return best;
  }

  computeDefaultGroundY() {
    if (!this.floorZones.length) {
      this.buildFloorZones();
    }
    if (!this.floorZones.length) {
      const groundY = this.instance.studioGround?.position.y ?? 0;
      return groundY + 0.05;
    }
    return Math.min(...this.floorZones.map((zone) => zone.floorY));
  }

  computePlayBounds() {
    const bounds = this.instance.getModelBounds();
    const width = bounds.maxX - bounds.minX;
    const depth = bounds.maxZ - bounds.minZ;
    const margin = Math.max(
      TOUR.PLAY_MARGIN_MIN,
      Math.max(width, depth) * TOUR.PLAY_MARGIN_FACTOR
    );
    return {
      minX: bounds.minX - margin,
      maxX: bounds.maxX + margin,
      minZ: bounds.minZ - margin,
      maxZ: bounds.maxZ + margin,
    };
  }

  getFloorYAt(x, z, referenceY = this.player.y) {
    const point = { x, y: z };
    let bestFloorY = null;
    let bestDelta = Infinity;

    // Stacked storeys share the same XZ footprint — pick the floor nearest current height.
    this.floorZones.forEach((zone) => {
      if (!isPointInPolygon(point, zone.polygon)) {
        return;
      }
      const delta = Math.abs(zone.floorY - referenceY);
      if (delta < bestDelta) {
        bestDelta = delta;
        bestFloorY = zone.floorY;
      }
    });

    if (bestFloorY != null) {
      return bestFloorY;
    }

    const inDoor = isPointInDoorPassage(this.doorOpenings, x, z, this.instance);
    if (inDoor) {
      const doorOpening = this.findDoorOpeningAt(x, z);
      if (doorOpening?.roomId != null) {
        const linkedZone = this.floorZones.find(
          (zone) => String(zone.roomId) === String(doorOpening.roomId)
        );
        if (linkedZone) {
          return linkedZone.floorY;
        }
      }
    }

    return this.defaultGroundY;
  }

  canStandAt(x, z, floorY = null) {
    if (!this.playBounds) {
      return true;
    }
    const { minX, maxX, minZ, maxZ } = this.playBounds;
    if (x < minX || x > maxX || z < minZ || z > maxZ) {
      return false;
    }
    return !this.isBlockedByWall(x, z, floorY);
  }

  /** A click on a rack is solid. Put the pin in the nearest open spot on that floor. */
  findOpenStand(x, z, floorY) {
    if (this.canStandAt(x, z, floorY)) {
      return { x, z };
    }
    const scale = this.instance.scalingFactor || 0.01;
    const step = 200 * scale;
    const racks = this.instance.project?.warehouse_racks || [];
    const offset = this.instance.modelOffset || { x: 0, z: 0 };
    const pushed = [];
    racks.forEach((rack) => {
      const frame = rackWorldFrame(rack, scale, offset);
      const local = rackLocalPoint(frame, x, z);
      const pad = this.playerRadius + 120 * scale;
      const halfL = frame.halfLength + pad;
      const halfD = frame.halfDepth + pad;
      if (Math.abs(local.x) > halfL || Math.abs(local.z) > halfD) {
        return;
      }
      const sideX = local.x >= 0 ? halfL : -halfL;
      const sideZ = local.z >= 0 ? halfD : -halfD;
      pushed.push(rackWorldPoint(frame, sideX, local.z));
      pushed.push(rackWorldPoint(frame, local.x, sideZ));
    });
    for (let index = 0; index < pushed.length; index += 1) {
      const point = pushed[index];
      if (this.canStandAt(point.x, point.z, floorY)) {
        return point;
      }
    }
    for (let ring = 1; ring <= 24; ring += 1) {
      const dist = step * ring;
      for (let sample = 0; sample < 8; sample += 1) {
        const angle = (sample / 8) * Math.PI * 2;
        const nx = x + Math.cos(angle) * dist;
        const nz = z + Math.sin(angle) * dist;
        if (this.canStandAt(nx, nz, floorY)) {
          return { x: nx, z: nz };
        }
      }
    }
    return null;
  }

  tryMoveAxis(dx, dz) {
    const scale = this.instance.scalingFactor;
    const substep = Math.max(TOUR.MOVE_SUBSTEP_MM * scale, this.playerRadius * 0.08);
    const dist = Math.hypot(dx, dz);

    if (dist < 1e-9) {
      return false;
    }

    const startX = this.player.x;
    const startZ = this.player.z;
    const steps = Math.max(1, Math.min(Math.ceil(dist / substep), 16));
    let lastGoodX = startX;
    let lastGoodZ = startZ;

    for (let step = 1; step <= steps; step += 1) {
      const t = step / steps;
      const nextX = startX + dx * t;
      const nextZ = startZ + dz * t;
      if (!this.canStandAt(nextX, nextZ)) {
        break;
      }
      lastGoodX = nextX;
      lastGoodZ = nextZ;
    }

    if (lastGoodX === startX && lastGoodZ === startZ) {
      return false;
    }

    this.player.x = lastGoodX;
    this.player.z = lastGoodZ;
    return true;
  }

  tryMove(dx, dz) {
    return this.tryMoveAxis(dx, dz);
  }

  getForwardVector() {
    return {
      x: Math.sin(this.yaw),
      z: Math.cos(this.yaw),
    };
  }

  getRightVector() {
    return {
      x: Math.cos(this.yaw),
      z: -Math.sin(this.yaw),
    };
  }

  updateCamera() {
    const { camera } = this.instance;
    const eyeY = this.player.y + this.eyeHeight;
    const cosPitch = Math.cos(this.pitch);

    camera.position.set(this.player.x, eyeY, this.player.z);
    camera.lookAt(
      this.player.x + Math.sin(this.yaw) * cosPitch,
      eyeY + Math.sin(this.pitch),
      this.player.z + Math.cos(this.yaw) * cosPitch
    );

    if (Math.abs(camera.fov - this.fov) > 0.01) {
      camera.fov = this.fov;
      camera.updateProjectionMatrix();
    }
  }

  hudMessage(pointerLocked) {
    if (shouldUseTourMobileControls()) {
      return '<strong>Tour</strong> — Left stick move (always run) · Right side look · FULL screen · Tap Open/Close door';
    }
    if (pointerLocked) {
      return '<strong>Tour</strong> — WASD move · Space up · Left Alt down · Shift sprint · E door · Mouse look · Scroll zoom · Esc exit';
    }
    return '<strong>Tour</strong> — Click the model to capture mouse · E to use doors · Esc exit';
  }

  createDoorPrompt() {
    if (this.doorPrompt) {
      return;
    }
    const prompt = document.createElement('button');
    prompt.type = 'button';
    prompt.className = 'tour-door-prompt';
    prompt.style.display = 'none';
    prompt.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      this.interactWithFacingDoor();
    });
    this.instance.uiContainer.appendChild(prompt);
    this.doorPrompt = prompt;
  }

  removeDoorPrompt() {
    if (this.doorPrompt?.parentNode) {
      this.doorPrompt.parentNode.removeChild(this.doorPrompt);
    }
    this.doorPrompt = null;
  }

  findFacingDoor() {
    const { instance } = this;
    const doors = instance.doorObjects || [];
    if (!doors.length) {
      return null;
    }

    const maxDist = TOUR.DOOR_INTERACT_MAX_DIST_MM * instance.scalingFactor;
    const eyeY = this.player.y + this.eyeHeight;
    const cosPitch = Math.cos(this.pitch);
    const direction = this._lookDirection;
    direction.set(
      Math.sin(this.yaw) * cosPitch,
      Math.sin(this.pitch),
      Math.cos(this.yaw) * cosPitch
    ).normalize();
    const origin = this._lookOrigin.set(this.player.x, eyeY, this.player.z);
    const reach = maxDist + 6;
    const reachSq = reach * reach;

    const panelMeshes = [];
    for (let i = 0; i < doors.length; i += 1) {
      const door = doors[i];
      if (!door.visible) continue;
      const dx = door.position.x - this.player.x;
      const dz = door.position.z - this.player.z;
      if (dx * dx + dz * dz > reachSq) continue;
      door.traverse((child) => {
        if (child.isMesh && child.visible) panelMeshes.push(child);
      });
    }

    if (panelMeshes.length) {
      this.doorLookRaycaster.set(origin, direction);
      this.doorLookRaycaster.far = maxDist;
      this.doorLookRaycaster.camera = instance.camera;
      const hits = this.doorLookRaycaster.intersectObjects(panelMeshes, false);

      for (const hit of hits) {
        let doorObj = hit.object;
        while (doorObj && !doorObj.userData?.doorId) {
          doorObj = doorObj.parent;
        }
        if (doorObj?.userData?.doorInfo) {
          return {
            container: doorObj,
            doorInfo: doorObj.userData.doorInfo,
            distance: hit.distance,
          };
        }
      }
    }

    const forward = this.getForwardVector();
    let best = null;
    let bestScore = Infinity;
    this.doorOpenings.forEach((opening) => {
      const dx = opening.centerX - this.player.x;
      const dz = opening.centerZ - this.player.z;
      const dist = Math.hypot(dx, dz);
      if (dist > maxDist) {
        return;
      }
      const facing = (dx * forward.x + dz * forward.z) / (dist || 1);
      if (facing < 0.55) {
        return;
      }
      const score = dist / Math.max(facing, 0.01);
      if (score < bestScore) {
        const container = doors.find((entry) => (
          String(entry.userData?.doorInfo?.id) === String(opening.doorId)
        ));
        if (container) {
          bestScore = score;
          best = {
            container,
            doorInfo: container.userData.doorInfo,
            distance: dist,
          };
        }
      }
    });
    return best;
  }

  positionDoorPromptNearDoor() {
    const prompt = this.doorPrompt;
    const facing = this.facingDoor;
    const { instance } = this;
    if (!prompt || !facing?.container || !instance?.camera || !instance?.container) {
      return;
    }

    const world = this._doorPromptWorld;
    this._doorPromptBox.setFromObject(facing.container);
    this._doorPromptBox.getCenter(world);
    // Sit the label slightly above the door mid-point (PUBG-style world prompt)
    world.y = this._doorPromptBox.min.y
      + (this._doorPromptBox.max.y - this._doorPromptBox.min.y) * 0.62;

    world.project(instance.camera);
    const behind = world.z < -1 || world.z > 1;
    if (behind) {
      prompt.style.visibility = 'hidden';
      return;
    }

    const width = instance.container.clientWidth || 1;
    const height = instance.container.clientHeight || 1;
    const x = (world.x * 0.5 + 0.5) * width;
    const y = (-world.y * 0.5 + 0.5) * height;
    const margin = 28;
    const clampedX = Math.max(margin, Math.min(width - margin, x));
    const clampedY = Math.max(margin, Math.min(height - margin, y));

    prompt.style.visibility = 'visible';
    prompt.style.left = `${clampedX}px`;
    prompt.style.top = `${clampedY}px`;
    prompt.style.bottom = 'auto';
    prompt.style.transform = 'translate(-50%, -130%)';
  }

  updateDoorPrompt() {
    if (!this.active) {
      return;
    }
    this.createDoorPrompt();
    this.facingDoor = this.findFacingDoor();
    if (!this.doorPrompt) {
      return;
    }

    if (!this.facingDoor) {
      this.doorPrompt.style.display = 'none';
      this.doorPrompt.classList.remove('tour-door-prompt--world');
      return;
    }

    const open = isDoorOpen(this.instance, this.facingDoor.doorInfo);
    const label = open ? 'Close door' : 'Open door';
    const mobile = shouldUseTourMobileControls();
    const keyHint = mobile ? '' : ' (E)';
    this.doorPrompt.textContent = `${label}${keyHint}`;
    this.doorPrompt.setAttribute('aria-label', label);
    this.doorPrompt.style.display = 'block';

    if (mobile) {
      this.doorPrompt.classList.add('tour-door-prompt--world');
      this.positionDoorPromptNearDoor();
    } else {
      this.doorPrompt.classList.remove('tour-door-prompt--world');
      this.doorPrompt.style.visibility = 'visible';
      this.doorPrompt.style.left = '50%';
      this.doorPrompt.style.top = '';
      this.doorPrompt.style.bottom = '88px';
      this.doorPrompt.style.transform = 'translateX(-50%)';
    }
  }

  interactWithFacingDoor() {
    if (!this.facingDoor?.container) {
      this.facingDoor = this.findFacingDoor();
    }
    if (!this.facingDoor?.container) {
      return false;
    }
    toggleDoorContainer(this.instance, this.facingDoor.container);
    this.updateDoorPrompt();
    return true;
  }

  placementHudMessage(hasSpawn, invalid = false) {
    if (invalid) {
      return '<strong>Choose start</strong> — That spot is blocked. Click another point on the floor.';
    }
    if (hasSpawn) {
      return [
        '<strong>Choose start</strong> — Starting point set.',
        '<button type="button" class="tour-start-btn" style="margin:0 6px;padding:4px 12px;border:none;border-radius:6px;background:#7c3aed;color:#fff;font-size:12px;font-weight:600;cursor:pointer;pointer-events:auto;">Start tour</button>',
        'Enter · click elsewhere to move · Esc cancel',
      ].join(' ');
    }
    return '<strong>Choose start</strong> — Click the floor to pick where your tour begins · Esc cancel';
  }

  updatePlacementHud(invalid = false) {
    if (!this.hud) {
      return;
    }
    this.hud.innerHTML = this.placementHudMessage(Boolean(this.pendingSpawn), invalid);
    const btn = this.hud.querySelector('.tour-start-btn');
    if (btn) {
      btn.addEventListener('click', this.handleHudStartClick);
    }
  }

  handleHudStartClick(event) {
    event.preventDefault();
    event.stopPropagation();
    this.confirmPlacement();
  }

  collectPlacementPickTargets() {
    const targets = [];
    this.instance.scene.traverse((child) => {
      if (!child.isMesh || !child.visible) {
        return;
      }
      if (child.userData?.isFloor || child.name?.toLowerCase().includes('floor')) {
        targets.push(child);
      }
    });
    if (this.instance.studioGround?.visible) {
      targets.push(this.instance.studioGround);
    }
    return targets;
  }

  createPlacementMarker() {
    const scale = this.instance.scalingFactor;
    const group = new THREE.Group();
    group.name = 'tour-placement-marker';

    const ringGeom = new THREE.RingGeometry(160 * scale, 260 * scale, 32);
    const ringMat = new THREE.MeshBasicMaterial({
      color: 0x7c3aed,
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.9,
    });
    const ring = new THREE.Mesh(ringGeom, ringMat);
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = 6 * scale;

    const pinGeom = new THREE.SphereGeometry(110 * scale, 16, 16);
    const pinMat = new THREE.MeshBasicMaterial({ color: 0xa78bfa });
    const pin = new THREE.Mesh(pinGeom, pinMat);
    pin.position.y = 130 * scale;

    const stemGeom = new THREE.CylinderGeometry(28 * scale, 28 * scale, 120 * scale, 10);
    const stem = new THREE.Mesh(stemGeom, pinMat);
    stem.position.y = 60 * scale;

    group.add(ring);
    group.add(stem);
    group.add(pin);
    group.visible = false;
    this.instance.scene.add(group);
    this.placementMarker = group;
  }

  updatePlacementMarker(x, y, z) {
    if (!this.placementMarker) {
      return;
    }
    this.placementMarker.position.set(x, y, z);
    this.placementMarker.visible = true;
    this.placementMarker.updateMatrixWorld(true);
    this.instance._renderRequested = true;
  }

  removePlacementMarker() {
    if (!this.placementMarker) {
      return;
    }
    this.placementMarker.traverse((child) => {
      if (child.geometry) {
        child.geometry.dispose();
      }
      if (child.material) {
        child.material.dispose();
      }
    });
    this.instance.scene.remove(this.placementMarker);
    this.placementMarker = null;
  }

  pickFloorPoint(event) {
    const rect = this.instance.renderer.domElement.getBoundingClientRect();
    const mouse = new THREE.Vector2(
      ((event.clientX - rect.left) / rect.width) * 2 - 1,
      -((event.clientY - rect.top) / rect.height) * 2 + 1
    );
    this.instance.raycaster.setFromCamera(mouse, this.instance.camera);
    const targets = this.collectPlacementPickTargets();
    const hits = targets.length
      ? this.instance.raycaster.intersectObjects(targets, false)
      : [];
    if (hits.length) {
      const { point } = hits[0];
      const zone = this.findFloorZoneAt(point.x, point.z, point.y);
      return { x: point.x, z: point.z, y: zone?.floorY ?? point.y };
    }

    if (!this.floorZones.length) {
      this.buildFloorZones();
    }
    const ray = this.instance.raycaster.ray;
    let best = null;
    this.floorZones.forEach((zone) => {
      if (Math.abs(ray.direction.y) < 1e-8) {
        return;
      }
      const t = (zone.floorY - ray.origin.y) / ray.direction.y;
      if (t <= 0) {
        return;
      }
      const x = ray.origin.x + ray.direction.x * t;
      const z = ray.origin.z + ray.direction.z * t;
      if (!isPointInPolygon({ x, y: z }, zone.polygon)) {
        return;
      }
      if (!best || t < best.t) {
        best = { t, x, z, y: zone.floorY };
      }
    });
    return best;
  }

  handlePlacementClick(event) {
    if (!this.placementMode) {
      return;
    }

    const picked = this.pickFloorPoint(event);
    if (!picked) {
      this.updatePlacementHud(true);
      this.instance._renderRequested = true;
      return;
    }

    const stand = this.findOpenStand(picked.x, picked.z, picked.y);
    if (!stand) {
      this.updatePlacementHud(true);
      this.instance._renderRequested = true;
      return;
    }

    const y = this.getFloorYAt(stand.x, stand.z, picked.y);
    this.pendingSpawn = { x: stand.x, y, z: stand.z };
    this.updatePlacementMarker(stand.x, y, stand.z);
    this.updatePlacementHud(false);
  }

  prepareTourEnvironment() {
    this.exteriorWalls = new WeakMap();
    this.buildFloorZones();
    this.buildDoorOpenings();
    this.defaultGroundY = this.computeDefaultGroundY();
    this.playBounds = this.computePlayBounds();
    const walls = this.instance.walls || [];
    for (let i = 0; i < walls.length; i += 1) {
      this.isExteriorWall(walls[i]);
    }
  }

  beginWalkingFromPendingSpawn() {
    const spawn = this.pendingSpawn;
    if (!spawn) {
      return false;
    }

    this.removePlacementMarker();
    this.placementMode = false;
    this.pendingSpawn = null;
    document.body.style.cursor = 'default';

    this.player = { x: spawn.x, y: spawn.y, z: spawn.z };
    const lookDir = new THREE.Vector3();
    this.instance.camera.getWorldDirection(lookDir);
    this.yaw = Math.atan2(lookDir.x, lookDir.z);
    this.pitch = 0;
    this.fov = TOUR.FOV_DEFAULT;
    this.lastFrameTime = performance.now();
    this.active = true;
    this.savedCameraFov = this.instance.camera.fov;
    this.savedCameraFar = this.instance.camera.far;
    const tourFar = TOUR.TOUR_VIEW_DISTANCE_MM * (this.instance.scalingFactor || 0.01);
    this.instance.camera.far = Math.max(tourFar, 80);
    this.instance.camera.updateProjectionMatrix();

    if (this.instance.controls) {
      this.savedControlsEnabled = this.instance.controls.enabled;
      this.instance.controls.enabled = false;
      if (typeof this.instance.controls.disconnect === 'function') {
        this.instance.controls.disconnect();
      }
    }

    window.removeEventListener('keydown', this.handleKeyDown);
    this.attachWalkingListeners();
    this.mobileControls.enable();
    this.createDoorPrompt();
    if (this.hud) {
      this.hud.innerHTML = this.hudMessage(false);
    }
    if (typeof this.instance.setCeilingsVisible === 'function') {
      this.instance.setCeilingsVisible(true);
    }
    this.updateCamera();
    return true;
  }

  confirmPlacement() {
    if (!this.placementMode || !this.pendingSpawn) {
      return false;
    }
    return this.beginWalkingFromPendingSpawn();
  }

  createHud() {
    const hud = document.createElement('div');
    hud.className = 'walk-tour-hud';
    hud.style.cssText = [
      'position:absolute',
      'left:50%',
      'bottom:16px',
      'transform:translateX(-50%)',
      'max-width:92%',
      'padding:10px 16px',
      'border-radius:10px',
      'background:rgba(15,23,42,0.82)',
      'color:#f8fafc',
      'font-size:13px',
      'line-height:1.45',
      'text-align:center',
      'pointer-events:none',
      'z-index:20',
      'box-shadow:0 4px 16px rgba(0,0,0,0.25)',
    ].join(';');
    hud.innerHTML = this.placementHudMessage(false);
    this.instance.uiContainer.appendChild(hud);
    this.hud = hud;
  }

  removeHud() {
    if (this.hud?.parentNode) {
      this.hud.parentNode.removeChild(this.hud);
    }
    this.hud = null;
  }

  attachPlacementListeners() {
    window.addEventListener('keydown', this.handleKeyDown);
  }

  attachWalkingListeners() {
    window.addEventListener('keydown', this.handleKeyDown);
    window.addEventListener('keyup', this.handleKeyUp);
    document.addEventListener('mousemove', this.handleMouseMove);
    document.addEventListener('pointerlockchange', this.handlePointerLockChange);
    this.instance.renderer.domElement.addEventListener('click', this.handleCanvasClick);
    this.instance.renderer.domElement.addEventListener('wheel', this.handleWheel, { passive: false });
  }

  attachListeners() {
    this.attachWalkingListeners();
  }

  detachListeners() {
    window.removeEventListener('keydown', this.handleKeyDown);
    window.removeEventListener('keyup', this.handleKeyUp);
    document.removeEventListener('mousemove', this.handleMouseMove);
    document.removeEventListener('pointerlockchange', this.handlePointerLockChange);
    this.instance.renderer.domElement.removeEventListener('click', this.handleCanvasClick);
    this.instance.renderer.domElement.removeEventListener('wheel', this.handleWheel);
    if (document.pointerLockElement === this.instance.renderer.domElement) {
      document.exitPointerLock();
    }
    this.keys.clear();
    this.pointerLocked = false;
    document.body.style.cursor = 'default';
  }

  handleKeyDown(event) {
    if (!this.placementMode && !this.active) {
      return;
    }
    const key = event.key.toLowerCase();
    const code = event.code?.toLowerCase() ?? '';

    if (this.placementMode) {
      if (key === 'escape') {
        event.preventDefault();
        this.instance.setTourActive(false);
        return;
      }
      if (key === 'enter' && this.pendingSpawn) {
        event.preventDefault();
        this.confirmPlacement();
      }
      return;
    }

    if (['w', 'a', 's', 'd', 'shift', 'arrowup', 'arrowdown', 'arrowleft', 'arrowright'].includes(key)) {
      event.preventDefault();
      this.keys.add(key);
    }
    if (code === 'space') {
      event.preventDefault();
      this.keys.add('space');
    }
    if (code === 'altleft') {
      event.preventDefault();
      this.keys.add('altleft');
    }
    if (key === 'e' && this.active) {
      event.preventDefault();
      this.interactWithFacingDoor();
    }
    if (key === 'escape' && this.active) {
      this.instance.setTourActive(false);
    }
  }

  handleKeyUp(event) {
    const key = event.key.toLowerCase();
    const code = event.code?.toLowerCase() ?? '';
    this.keys.delete(key);
    if (code === 'space') {
      this.keys.delete('space');
    }
    if (code === 'altleft') {
      this.keys.delete('altleft');
    }
  }

  handleMouseMove(event) {
    if (!this.active || !this.pointerLocked) {
      return;
    }
    this.yaw -= event.movementX * TOUR.MOUSE_SENSITIVITY;
    this.pitch -= event.movementY * TOUR.MOUSE_SENSITIVITY;
    this.pitch = clamp(this.pitch, TOUR.MIN_PITCH, TOUR.MAX_PITCH);
  }

  handleWheel(event) {
    if (!this.active) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    this.fov = clamp(
      this.fov + event.deltaY * TOUR.ZOOM_WHEEL_STEP * 0.01,
      TOUR.FOV_MIN,
      TOUR.FOV_MAX
    );
  }

  requestPointerLockSafe() {
    if (!this.active || this.pointerLocked || shouldUseTourMobileControls()) {
      return;
    }
    if (performance.now() < this.pointerLockRetryAfter) {
      return;
    }

    const el = this.instance.renderer.domElement;
    if (!el?.requestPointerLock) {
      return;
    }

    const result = el.requestPointerLock();
    if (result && typeof result.then === 'function') {
      result.catch(() => {
        // Browser blocks immediate re-lock after Esc — wait briefly, then click again.
        this.pointerLockRetryAfter = performance.now() + 450;
      });
    }
  }

  handlePointerLockChange() {
    const locked = document.pointerLockElement === this.instance.renderer.domElement;
    if (!locked && this.pointerLocked) {
      this.pointerLockRetryAfter = performance.now() + 450;
    }
    this.pointerLocked = locked;
    document.body.style.cursor = this.pointerLocked ? 'none' : 'default';
    if (this.hud) {
      this.hud.innerHTML = this.hudMessage(this.pointerLocked);
    }
  }

  handleCanvasClick() {
    if (!shouldUseTourMobileControls()) {
      this.requestPointerLockSafe();
    }
  }

  beginPlacement() {
    if (this.placementMode || this.active) {
      return false;
    }

    if (!this.instance.walls?.length) {
      return false;
    }

    const meshAligned = (this.instance.doors || []).length === 0
      || (this.instance.doors || []).every((door) => {
        const wall = (this.instance.walls || []).find((entry) => doorMatchesWall(door, entry.id));
        return wall?._tourRun && door.calculatedPosition?.cutoutStart != null;
      });
    if (!meshAligned && typeof this.instance.buildModel === 'function') {
      this.instance.buildModel();
    }

    (this.instance.doors || []).forEach((door) => {
      if (door.linked_wall && !door.wall) {
        door.wall = door.linked_wall;
      }
    });

    this.instance.animationManager?.killCameraAnimations?.();
    this.prepareTourEnvironment();

    if (this.instance.tourRoomLabels) {
      this.instance.tourRoomLabels.rebuild();
      this.instance.tourRoomLabels.setActive(true);
    }

    this.placementMode = true;
    this.pendingSpawn = null;
    this.createPlacementMarker();
    this.createHud();
    this.attachPlacementListeners();
    document.body.style.cursor = 'crosshair';
    return true;
  }

  activate() {
    return this.beginPlacement();
  }

  deactivate() {
    if (!this.placementMode && !this.active) {
      return;
    }
    this.placementMode = false;
    this.active = false;
    this.pendingSpawn = null;
    this.facingDoor = null;
    this.mobileControls.disable();
    this.removeDoorPrompt();
    this.detachListeners();
    this.removePlacementMarker();
    this.removeHud();
    document.body.style.cursor = 'default';

    this.instance.tourRoomLabels?.setActive(false);
    this.restoreTourDoors();

    if (typeof this.instance.setCeilingsVisible === 'function') {
      this.instance.setCeilingsVisible(true);
    }

    this.instance.camera.fov = this.savedCameraFov;
    if (this.savedCameraFar != null) {
      this.instance.camera.far = this.savedCameraFar;
      this.savedCameraFar = null;
    }
    this.instance.camera.updateProjectionMatrix();

    if (this.instance.controls) {
      if (typeof this.instance.controls.connect === 'function') {
        this.instance.controls.connect(this.instance.renderer.domElement);
      }
      this.instance.controls.enabled = this.savedControlsEnabled;
      this.instance.controls.update();
    }
  }

  restoreTourDoors() {
    const doors = this.instance?.doorObjects || [];
    for (let i = 0; i < doors.length; i += 1) {
      doors[i].visible = true;
      if (doors[i].userData) doors[i].userData._tourDoorShown = true;
    }
  }

  updateTourDoorDistance() {
    const scale = this.instance.scalingFactor || 0.01;
    const show = TOUR.DOOR_DRAW_SHOW_MM * scale;
    const hide = TOUR.DOOR_DRAW_HIDE_MM * scale;
    const showSq = show * show;
    const hideSq = hide * hide;
    const px = this.player.x;
    const pz = this.player.z;
    const doors = this.instance.doorObjects || [];
    for (let i = 0; i < doors.length; i += 1) {
      const door = doors[i];
      const dx = door.position.x - px;
      const dz = door.position.z - pz;
      const distSq = dx * dx + dz * dz;
      const shown = door.userData?._tourDoorShown !== false;
      const next = shown ? distSq <= hideSq : distSq <= showSq;
      if (door.visible !== next) door.visible = next;
      if (door.userData) door.userData._tourDoorShown = next;
    }
  }

  update() {
    if (!this.active) {
      return;
    }

    this.instance.animationManager?.killCameraAnimations?.();
    this.updateTourDoorDistance();

    const now = performance.now();
    const delta = Math.min((now - this.lastFrameTime) / 1000, 0.05);
    this.lastFrameTime = now;

    const forward = this.getForwardVector();
    const right = this.getRightVector();
    let moveX = 0;
    let moveZ = 0;

    if (this.keys.has('w') || this.keys.has('arrowup')) {
      moveX += forward.x;
      moveZ += forward.z;
    }
    if (this.keys.has('s') || this.keys.has('arrowdown')) {
      moveX -= forward.x;
      moveZ -= forward.z;
    }
    if (this.keys.has('a') || this.keys.has('arrowleft')) {
      moveX += right.x;
      moveZ += right.z;
    }
    if (this.keys.has('d') || this.keys.has('arrowright')) {
      moveX -= right.x;
      moveZ -= right.z;
    }

    if (this.mobileControls.isActive()) {
      const stick = this.mobileControls.getStick();
      if (stick.x !== 0 || stick.y !== 0) {
        // Match keyboard A/D: stick left = +right, stick right = -right (same as A/D keys).
        // Forward uses -stick.y so stick up walks forward.
        moveX += forward.x * (-stick.y) + right.x * (-stick.x);
        moveZ += forward.z * (-stick.y) + right.z * (-stick.x);
      }
    }

    const len = Math.hypot(moveX, moveZ);
    if (len > 0) {
      const sprint = (this.keys.has('shift') || this.mobileControls.isSprintPressed())
        ? TOUR.SPRINT_MULTIPLIER
        : 1;
      const speed = TOUR.WALK_SPEED * sprint * delta;
      this.tryMove((moveX / len) * speed, (moveZ / len) * speed);
    }

    const flying = this.isFlying();
    if (flying) {
      const sprint = (this.keys.has('shift') || this.mobileControls.isSprintPressed())
        ? TOUR.SPRINT_MULTIPLIER
        : 1;
      const flySpeed = TOUR.FLY_SPEED * sprint * delta;
      if (this.keys.has('space') || (this.mobileControls.isActive() && this.mobileControls.isUpPressed())) {
        this.player.y += flySpeed;
      }
      if (this.keys.has('altleft') || (this.mobileControls.isActive() && this.mobileControls.isDownPressed())) {
        this.player.y -= flySpeed;
      }
      this.clampVerticalPosition();
    }
    this.updateDoorPrompt();
    this.updateCamera();
  }

  dispose() {
    this.deactivate();
    this.mobileControls.dispose();
  }
}
