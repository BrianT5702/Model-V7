// Utility functions for Three.js scene setup and model building

import { OrbitControls, RoomEnvironment } from './threeInstance';
import earcut from 'earcut';
import { THREE_CONFIG } from './threeConfig';
import { createPanelSurfaceMaterial, finishPanelSurfaceMesh } from './wallSurfaceTextures';
import { createFatLineSegmentsFromEdgesGeometry } from './wideLineUtils';
import { ceilingInsetFromOuterFaceMm } from './ceilingLJoint';

export function addGrid(instance) {
  if (!THREE_CONFIG.GRID.SHOW_IN_3D) {
    return;
  }
  let size = instance.gridSize || 10000;
  
  if (instance.walls && instance.walls.length > 0 && typeof instance.getModelBounds === 'function') {
    try {
      const bounds = instance.getModelBounds();
      const modelWidth = Math.abs(bounds.maxX - bounds.minX);
      const modelDepth = Math.abs(bounds.maxZ - bounds.minZ);
      const modelSize = Math.max(modelWidth, modelDepth);
      size = Math.max(modelSize * 3, 5000);
      size = Math.ceil(size / 1000) * 1000;
    } catch (error) {
      console.warn('Could not calculate dynamic grid size, using default:', error);
    }
  }
  
  const divisions = Math.max(20, Math.min(100, Math.ceil(size / 100)));
  
  const gridHelper = new instance.THREE.GridHelper(size, divisions, 0x888888, 0xcccccc);
  gridHelper.position.y = 0.01;
  gridHelper.name = 'grid';
  instance.scene.add(gridHelper);
  instance.gridHelper = gridHelper;
}

/**
 * Daylight sky: blue overhead, pale warm horizon. Matches the reflection map.
 */
function paintDaylightSky(ctx, width, height) {
  const gradient = ctx.createLinearGradient(0, 0, 0, height);
  gradient.addColorStop(0, '#6aa6dc');
  gradient.addColorStop(0.4, '#b7d3eb');
  gradient.addColorStop(0.72, '#e7eef5');
  gradient.addColorStop(1, '#d5dde6');
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, width, height);
}

function createSkyGradientTexture(THREE) {
  const canvas = document.createElement('canvas');
  canvas.width = 4;
  canvas.height = 512;
  const ctx = canvas.getContext('2d');
  paintDaylightSky(ctx, 4, 512);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace || THREE.sRGBEncoding;
  texture.needsUpdate = true;
  return texture;
}

/** Equirectangular daylight used only as the reflection environment. */
function createDaylightEquirect(THREE) {
  const width = 512;
  const height = 256;
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  const sky = ctx.createLinearGradient(0, 0, 0, height);
  sky.addColorStop(0, '#6aa6dc');
  sky.addColorStop(0.36, '#b9d4ec');
  sky.addColorStop(0.5, '#f4f7f8');
  sky.addColorStop(0.58, '#d9d3c8');
  sky.addColorStop(1, '#8e8b86');
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, width, height);
  const sunX = width * 0.68;
  const sunY = height * 0.36;
  const sun = ctx.createRadialGradient(sunX, sunY, 2, sunX, sunY, 42);
  sun.addColorStop(0, 'rgba(255, 250, 236, 0.85)');
  sun.addColorStop(1, 'rgba(255, 250, 236, 0)');
  ctx.fillStyle = sun;
  ctx.beginPath();
  ctx.arc(sunX, sunY, 42, 0, Math.PI * 2);
  ctx.fill();
  const texture = new THREE.CanvasTexture(canvas);
  texture.mapping = THREE.EquirectangularReflectionMapping;
  texture.colorSpace = THREE.SRGBColorSpace || THREE.sRGBEncoding;
  texture.needsUpdate = true;
  return texture;
}

function createContactShadowTexture(THREE) {
  const size = 256;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, size * 0.08, size / 2, size / 2, size * 0.5);
  g.addColorStop(0, 'rgba(36, 40, 44, 0.5)');
  g.addColorStop(0.55, 'rgba(36, 40, 44, 0.32)');
  g.addColorStop(0.72, 'rgba(36, 40, 44, 0.14)');
  g.addColorStop(0.9, 'rgba(36, 40, 44, 0.03)');
  g.addColorStop(1, 'rgba(36, 40, 44, 0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  return texture;
}

/** Soft radial pad under the building (lighter than infinite ground). */
function createStudioPadTexture(THREE) {
  const size = 512;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, size * 0.08, size / 2, size / 2, size * 0.5);
  g.addColorStop(0, '#9aa8b8');
  g.addColorStop(0.55, '#7d8b9c');
  g.addColorStop(1, '#667588');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace || THREE.sRGBEncoding;
  texture.needsUpdate = true;
  return texture;
}

let concreteMap = null;
let contactShadeMap = null;

function hash2(x, y) {
  const n = Math.sin(x * 127.1 + y * 311.7) * 43758.5453;
  return n - Math.floor(n);
}

/** Fine cement grain. No slab joints. */
function createConcreteTexture(THREE) {
  if (concreteMap) return concreteMap;
  const size = 512;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#d5d5d2';
  ctx.fillRect(0, 0, size, size);
  const img = ctx.getImageData(0, 0, size, size);
  const data = img.data;
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const n = (hash2(x, y) - 0.5) * 10;
      const o = (y * size + x) * 4;
      data[o] = Math.max(0, Math.min(255, data[o] + n));
      data[o + 1] = Math.max(0, Math.min(255, data[o + 1] + n * 0.96));
      data[o + 2] = Math.max(0, Math.min(255, data[o + 2] + n * 0.9));
    }
  }
  ctx.putImageData(img, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace || THREE.sRGBEncoding;
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.needsUpdate = true;
  concreteMap = texture;
  return texture;
}

/** Dark in the middle, clear at the edges. Laid across each wall on the ground. */
function createContactShadeTexture(THREE) {
  if (contactShadeMap) return contactShadeMap;
  const size = 64;
  const canvas = document.createElement('canvas');
  canvas.width = 4;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  const g = ctx.createLinearGradient(0, 0, 0, size);
  g.addColorStop(0, 'rgba(30, 28, 26, 0)');
  g.addColorStop(0.35, 'rgba(30, 28, 26, 0.28)');
  g.addColorStop(0.5, 'rgba(30, 28, 26, 0.42)');
  g.addColorStop(0.65, 'rgba(30, 28, 26, 0.28)');
  g.addColorStop(1, 'rgba(30, 28, 26, 0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 4, size);
  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  contactShadeMap = texture;
  return texture;
}

function disposeObject3D(instance, object) {
  if (!object) return;
  instance.scene?.remove(object);
  object.traverse?.((child) => {
    if (child.geometry) child.geometry.dispose();
    const mat = child.material;
    if (mat && !mat.userData?.sharedSite) mat.dispose();
  });
  if (object.geometry) object.geometry.dispose();
  if (object.material && !object.material.userData?.sharedSite) object.material.dispose();
}

/** Light grey cement. No wall shade. */
function paintGroundWithShade(THREE) {
  const size = 1024;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#d5d5d2';
  ctx.fillRect(0, 0, size, size);
  const specks = ctx.getImageData(0, 0, size, size);
  const data = specks.data;
  for (let i = 0; i < size * size; i += 7) {
    const n = (hash2(i % size, Math.floor(i / size)) - 0.5) * 8;
    const o = i * 4;
    data[o] = Math.max(0, Math.min(255, data[o] + n));
    data[o + 1] = Math.max(0, Math.min(255, data[o + 1] + n));
    data[o + 2] = Math.max(0, Math.min(255, data[o + 2] + n * 0.95));
  }
  ctx.putImageData(specks, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace || THREE.sRGBEncoding;
  texture.wrapS = THREE.ClampToEdgeWrapping;
  texture.wrapT = THREE.ClampToEdgeWrapping;
  texture.needsUpdate = true;
  return texture;
}

/**
 * The ground is the concrete floor. Wall shade is painted into that texture.
 */
export function updateSiteDressing(instance) {
  const THREE = instance.THREE;
  const cfg = THREE_CONFIG.SCENE;
  if (!THREE || typeof instance.getModelBounds !== 'function') return;
  disposeObject3D(instance, instance.siteSlab);
  disposeObject3D(instance, instance.wallContactGroup);
  instance.siteSlab = null;
  instance.wallContactGroup = null;
  const ground = instance.studioGround;
  if (!ground) return;
  const bounds = instance.getModelBounds();
  if (!Number.isFinite(bounds.minX) || !instance.walls?.length) return;

  const spanX = Math.max(bounds.maxX - bounds.minX, 4);
  const spanZ = Math.max(bounds.maxZ - bounds.minZ, 4);
  const margin = Math.max(spanX, spanZ, 80) * 3;
  const slabW = spanX + margin * 2;
  const slabD = spanZ + margin * 2;
  const cx = (bounds.minX + bounds.maxX) / 2;
  const cz = (bounds.minZ + bounds.maxZ) / 2;
  const next = paintGroundWithShade(THREE);
  next.wrapS = THREE.RepeatWrapping;
  next.wrapT = THREE.RepeatWrapping;
  next.repeat.set(slabW / 24, slabD / 24);
  const prev = ground.material.map;
  if (prev && prev !== concreteMap) prev.dispose();
  ground.material.map = next;
  ground.material.color.set(cfg.STUDIO_GROUND_COLOR);
  ground.material.needsUpdate = true;
  ground.scale.set(slabW, slabD, 1);
  ground.position.set(cx, cfg.STUDIO_GROUND_Y ?? 0, cz);
}

export function disposeSiteDressing(instance) {
  disposeObject3D(instance, instance.siteSlab);
  disposeObject3D(instance, instance.wallContactGroup);
  instance.siteSlab = null;
  instance.wallContactGroup = null;
}

/**
 * Contrast studio: cooler mid-tone sky/ground so the white building stands out.
 */
export function addStudioEnvironment(instance) {
  const cfg = THREE_CONFIG.SCENE;
  const THREE = instance.THREE;
  const bg = cfg.BACKGROUND_COLOR;

  if (cfg.USE_SKY_GRADIENT !== false) {
    try {
      instance.scene.background = createSkyGradientTexture(THREE);
    } catch (e) {
      instance.scene.background = new THREE.Color(bg);
    }
  } else {
    instance.scene.background = new THREE.Color(bg);
  }
  instance.renderer.setClearColor(bg, 1);

  if (cfg.FOG_FAR > cfg.FOG_NEAR && cfg.FOG_NEAR > 0) {
    instance.scene.fog = new THREE.Fog(cfg.FOG_COLOR, cfg.FOG_NEAR, cfg.FOG_FAR);
  } else {
    instance.scene.fog = null;
  }

  if (cfg.USE_IBL !== false) {
    try {
      const pmrem = new THREE.PMREMGenerator(instance.renderer);
      pmrem.compileEquirectangularShader();
      let envTex = null;
      let equirect = null;
      try {
        equirect = createDaylightEquirect(THREE);
        envTex = pmrem.fromEquirectangular(equirect).texture;
      } catch (skyError) {
        const room = new RoomEnvironment();
        envTex = pmrem.fromScene(room, 0.04).texture;
        room.dispose?.();
      }
      instance.scene.environment = envTex;
      if ('environmentIntensity' in instance.scene) {
        instance.scene.environmentIntensity = cfg.ENVIRONMENT_INTENSITY ?? 0.55;
      }
      equirect?.dispose();
      pmrem.dispose();
      instance._presentationEnvMap = envTex;
    } catch (e) {
      console.warn('Could not create studio IBL environment:', e);
    }
  }

  instance.studioPad = null;
  instance.contactShadow = null;

  if (!cfg.STUDIO_GROUND) {
    instance.studioGround = null;
    return;
  }

  const size = cfg.STUDIO_GROUND_SIZE;
  const geom = new THREE.PlaneGeometry(1, 1, 1, 1);
  const mat = new THREE.MeshBasicMaterial({
    color: cfg.STUDIO_GROUND_COLOR,
    side: THREE.FrontSide,
    depthWrite: true,
  });
  const ground = new THREE.Mesh(geom, mat);
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = cfg.STUDIO_GROUND_Y;
  ground.scale.set(size, size, 1);
  ground.receiveShadow = false;
  ground.castShadow = false;
  ground.name = 'studio_ground';
  ground.userData.isStudioGround = true;
  instance.scene.add(ground);
  instance.studioGround = ground;

  // Soft radial pad under the model (breaks the infinite flat void)
  if (cfg.STUDIO_PAD !== false) {
    try {
      const padGeom = new THREE.PlaneGeometry(1, 1, 1, 1);
      const padMat = new THREE.MeshStandardMaterial({
        map: createStudioPadTexture(THREE),
        color: 0xffffff,
        roughness: 0.9,
        metalness: 0.0,
        envMapIntensity: 0.25,
        side: THREE.FrontSide,
        depthWrite: true,
      });
      const pad = new THREE.Mesh(padGeom, padMat);
      pad.rotation.x = -Math.PI / 2;
      pad.position.y = cfg.STUDIO_GROUND_Y + 0.04;
      pad.receiveShadow = true;
      pad.castShadow = false;
      pad.name = 'studio_pad';
      pad.userData.isStudioPad = true;
      pad.scale.set(400, 400, 1);
      instance.scene.add(pad);
      instance.studioPad = pad;
    } catch (e) {
      instance.studioPad = null;
    }
  }

  // Soft contact blob — BasicMaterial so it won't fight real shadow maps
  if (cfg.CONTACT_SHADOW !== false) {
    try {
      const shadowGeom = new THREE.PlaneGeometry(1, 1, 1, 1);
      const shadowMat = new THREE.MeshBasicMaterial({
        map: createContactShadowTexture(THREE),
        transparent: true,
        opacity: 0.85,
        depthWrite: false,
        depthTest: true,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
        side: THREE.FrontSide,
      });
      const contactShadow = new THREE.Mesh(shadowGeom, shadowMat);
      contactShadow.rotation.x = -Math.PI / 2;
      contactShadow.position.y = cfg.STUDIO_GROUND_Y + 0.04;
      contactShadow.name = 'contact_shadow';
      contactShadow.userData.isContactShadow = true;
      contactShadow.renderOrder = 1;
      contactShadow.receiveShadow = false;
      contactShadow.castShadow = false;
      instance.scene.add(contactShadow);
      instance.contactShadow = contactShadow;
    } catch (e) {
      instance.contactShadow = null;
    }
  }
}

export function adjustModelScale(instance) {
  instance.camera.position.set(200, 200, 200);
  instance.camera.lookAt(0, 0, 0);
}

function measureBuildingBounds(instance) {
  const scale = instance.scalingFactor || THREE_CONFIG.SCALING_FACTOR || 0.01;
  const offsetX = instance.modelOffset?.x || 0;
  const offsetZ = instance.modelOffset?.z || 0;
  let minX = Infinity;
  let maxX = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;
  let maxTop = 0;

  (instance.walls || []).forEach((wall) => {
    const x1 = Number(wall.start_x) * scale + offsetX;
    const z1 = Number(wall.start_y) * scale + offsetZ;
    const x2 = Number(wall.end_x) * scale + offsetX;
    const z2 = Number(wall.end_y) * scale + offsetZ;
    if (![x1, z1, x2, z2].every(Number.isFinite)) return;
    minX = Math.min(minX, x1, x2);
    maxX = Math.max(maxX, x1, x2);
    minZ = Math.min(minZ, z1, z2);
    maxZ = Math.max(maxZ, z1, z2);
    const base = Number(wall.base_elevation_mm) || 0;
    const height = Number(wall.height) || 0;
    maxTop = Math.max(maxTop, (base + height) * scale);
  });

  const projectHeight = Number(instance.project?.height || instance.project?.calculated_height) || 0;
  if (projectHeight > 0) maxTop = Math.max(maxTop, projectHeight * scale);
  if (!Number.isFinite(minX) || maxX - minX < 0.01) return null;

  const spanY = Math.max(maxTop, 1);
  return {
    cx: (minX + maxX) / 2,
    cz: (minZ + maxZ) / 2,
    spanY,
    radius: 0.5 * Math.hypot(Math.max(maxX - minX, 1), spanY, Math.max(maxZ - minZ, 1)),
  };
}

function fittedCameraDistance(instance, radius, padding) {
  const camera = instance.camera;
  const fovY = ((camera?.fov || THREE_CONFIG.CAMERA.FOV) * Math.PI) / 180;
  const aspect = camera?.aspect > 0.2 ? camera.aspect : 1.6;
  const fovX = 2 * Math.atan(Math.tan(fovY / 2) * aspect);
  return (radius / Math.sin(Math.min(fovX, fovY) / 2)) * padding;
}

/**
 * Three-quarter view that fits the whole building in frame.
 * A fixed camera sits inside a large project and only shows a roof corner.
 * Pass azimuth (atan2 of x, z) to keep the same side of the building.
 */
export function getExteriorCameraFrame(instance, options = {}) {
  const bounds = measureBuildingBounds(instance);
  if (!bounds) return null;

  const { cx, cz, spanY, radius } = bounds;
  const cy = spanY / 2;
  const distance = fittedCameraDistance(instance, radius, 1.08);
  let direction;
  if (Number.isFinite(options.azimuth)) {
    // Same elevation as (1, 0.62, 1), swung to the caller's side.
    const y = 0.62;
    const horiz = Math.SQRT2;
    const len = Math.hypot(horiz, y);
    const horizScale = horiz / len;
    direction = new instance.THREE.Vector3(
      Math.sin(options.azimuth) * horizScale,
      y / len,
      Math.cos(options.azimuth) * horizScale
    );
  } else {
    direction = new instance.THREE.Vector3(1, 0.62, 1).normalize();
  }

  return {
    position: {
      x: cx + direction.x * distance,
      y: cy + direction.y * distance,
      z: cz + direction.z * distance,
    },
    target: { x: cx, y: cy, z: cz },
    distance,
    radius,
  };
}

/**
 * Overhead cutaway. Ceilings are hidden, so the camera looks down into the rooms
 * from the same side the user was already viewing.
 */
export function getInteriorCameraFrame(instance, azimuth) {
  const bounds = measureBuildingBounds(instance);
  if (!bounds) return null;

  const { cx, cz, spanY, radius } = bounds;
  const theta = Number.isFinite(azimuth) ? azimuth : Math.PI / 4;
  const phi = 0.58;
  const direction = new instance.THREE.Vector3(
    Math.sin(phi) * Math.sin(theta),
    Math.cos(phi),
    Math.sin(phi) * Math.cos(theta)
  );
  const distance = fittedCameraDistance(instance, radius, 1.04);
  const targetY = spanY * 0.36;

  return {
    position: {
      x: cx + direction.x * distance,
      y: targetY + direction.y * distance,
      z: cz + direction.z * distance,
    },
    target: { x: cx, y: targetY, z: cz },
    distance,
    radius,
  };
}

export function applyExteriorCameraFrame(instance) {
  const frame = getExteriorCameraFrame(instance);
  if (!frame || !instance.camera) return frame;
  instance.camera.position.set(frame.position.x, frame.position.y, frame.position.z);
  instance.camera.lookAt(frame.target.x, frame.target.y, frame.target.z);
  if (instance.camera.far < frame.distance + frame.radius * 4) {
    instance.camera.far = frame.distance + frame.radius * 4;
    instance.camera.updateProjectionMatrix();
  }
  if (instance.controls) {
    instance.controls.target.set(frame.target.x, frame.target.y, frame.target.z);
    instance.controls.maxDistance = Math.max(instance.controls.maxDistance || 0, frame.distance * 4);
    instance.controls.update();
  }
  return frame;
}

export function addLighting(instance) {
  const L = THREE_CONFIG.LIGHTING;
  const THREE = instance.THREE;

  const hemisphereLight = new THREE.HemisphereLight(
    L.HEMISPHERE_SKY,
    L.HEMISPHERE_GROUND,
    L.HEMISPHERE_INTENSITY
  );
  instance.scene.add(hemisphereLight);

  const ambientLight = new THREE.AmbientLight(L.AMBIENT_COLOR, L.AMBIENT_INTENSITY);
  instance.scene.add(ambientLight);

  const mainLight = new THREE.DirectionalLight(L.SUN_COLOR, L.SUN_INTENSITY);
  mainLight.position.set(L.SUN_POSITION.x, L.SUN_POSITION.y, L.SUN_POSITION.z);
  mainLight.castShadow = L.SHADOWS === true;

  const mapSize = L.SHADOW_MAP_SIZE || 2048;
  mainLight.shadow.mapSize.width = mapSize;
  mainLight.shadow.mapSize.height = mapSize;
  mainLight.shadow.camera.near = 1;
  mainLight.shadow.camera.far = 2500;
  mainLight.shadow.camera.left = -600;
  mainLight.shadow.camera.right = 600;
  mainLight.shadow.camera.top = 600;
  mainLight.shadow.camera.bottom = -600;
  // Stable shadow acne fix (blinking usually = bias too weak / soft PCF swimming)
  mainLight.shadow.bias = L.SHADOW_BIAS ?? -0.00025;
  mainLight.shadow.normalBias = L.SHADOW_NORMAL_BIAS ?? 0.06;
  mainLight.shadow.radius = L.SHADOW_RADIUS ?? 1;

  instance.scene.add(mainLight);
  mainLight.target.position.set(0, 0, 0);
  instance.scene.add(mainLight.target);

  const fillLight = new THREE.DirectionalLight(L.FILL_COLOR, L.FILL_INTENSITY);
  fillLight.position.set(L.FILL_POSITION.x, L.FILL_POSITION.y, L.FILL_POSITION.z);
  fillLight.castShadow = false;
  instance.scene.add(fillLight);

  const rimLight = new THREE.DirectionalLight(L.RIM_COLOR, L.RIM_INTENSITY);
  rimLight.position.set(L.RIM_POSITION.x, L.RIM_POSITION.y, L.RIM_POSITION.z);
  rimLight.castShadow = false;
  instance.scene.add(rimLight);

  instance.mainLight = mainLight;
  instance.fillLight = fillLight;
  instance.rimLight = rimLight;
}

export function fitMainLightShadows(instance) {
  if (!instance.mainLight || typeof instance.getModelBounds !== 'function') return;
  try {
    const bounds = instance.getModelBounds();
    const minX = bounds.minX;
    const maxX = bounds.maxX;
    const minZ = bounds.minZ;
    const maxZ = bounds.maxZ;
    const minY = bounds.minY ?? 0;
    const maxY = bounds.maxY ?? 50;
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const cz = (minZ + maxZ) / 2;
    const spanX = Math.max(Math.abs(maxX - minX), 20);
    const spanZ = Math.max(Math.abs(maxZ - minZ), 20);
    const spanY = Math.max(Math.abs(maxY - minY), 20);
    const half = Math.max(spanX, spanZ, spanY) * 0.85 + 60;

    const light = instance.mainLight;
    light.target.position.set(cx, cy, cz);
    light.target.updateMatrixWorld();
    const offset = new instance.THREE.Vector3(200, 340, 150).normalize().multiplyScalar(half * 2.4);
    light.position.set(cx + offset.x, cy + offset.y, cz + offset.z);

    const cam = light.shadow.camera;
    cam.left = -half;
    cam.right = half;
    cam.top = half;
    cam.bottom = -half;
    cam.near = Math.max(1, half * 0.05);
    cam.far = half * 5.5;
    cam.updateProjectionMatrix();
    light.shadow.needsUpdate = true;
    if (instance.renderer?.shadowMap) {
      instance.renderer.shadowMap.needsUpdate = true;
    }

    if (instance.studioPad) {
      const padScale = 1.85;
      instance.studioPad.position.x = cx;
      instance.studioPad.position.z = cz;
      instance.studioPad.scale.set(spanX * padScale, spanZ * padScale, 1);
    }

    if (instance.contactShadow) {
      const contactScale = 1.75;
      instance.contactShadow.position.set(cx, (THREE_CONFIG.SCENE.STUDIO_GROUND_Y ?? 0) + 0.04, cz);
      instance.contactShadow.scale.set(
        Math.max(spanX * contactScale, 8),
        Math.max(spanZ * contactScale, 8),
        1
      );
      instance.contactShadow.updateMatrix();
    }
  } catch (e) {
    // Non-fatal
  }
}

export function addControls(instance) {
  instance.controls = new OrbitControls(instance.camera, instance.renderer.domElement);
  instance.controls.maxDistance = 5000; // Increased from 1500 to allow more zoom out
  instance.controls.minDistance = 10;
  
  // Enable touch controls for mobile devices (pinch-to-zoom, pan, rotate)
  instance.controls.enableDamping = true;
  instance.controls.dampingFactor = 0.05;
  
  // Enable all touch gestures
  instance.controls.enablePan = true;
  instance.controls.enableZoom = true;
  instance.controls.enableRotate = true;
  
  // ONE touch = rotate/drag the model, TWO touches = zoom (dolly) and pan
  if (instance.THREE.TOUCH) {
    instance.controls.touches = {
      ONE: instance.THREE.TOUCH.ROTATE,
      TWO: instance.THREE.TOUCH.DOLLY_PAN,
    };
  }
  
  // Mouse button settings
  if (instance.THREE.MOUSE) {
    instance.controls.mouseButtons = {
      LEFT: instance.THREE.MOUSE.ROTATE,
      MIDDLE: instance.THREE.MOUSE.DOLLY,
      RIGHT: instance.THREE.MOUSE.PAN
    };
  }
  
  // Set the center of rotation to the model center if possible
  if (typeof instance.calculateModelCenter === 'function') {
    const center = instance.calculateModelCenter();
    instance.controls.target.set(center.x, 0, center.z);
    instance.controls.update();
  }
}

export function calculateModelOffset(instance) {
  // Example: center the model in the scene
  // You may want to calculate the bounding box and set instance.modelOffset
  instance.modelOffset = { x: 0, z: 0 };
}

// Calculate Cut L wall offsets for a room
function calculateCutLWallOffsets(room, walls) {
  const offsets = {};
  if (!room || !walls) return offsets;
  
  // Get walls for this room - handle both array of IDs and array of objects
  let roomWallIds = [];
  if (Array.isArray(room.walls)) {
    roomWallIds = room.walls.map(w => String(typeof w === 'object' ? w.id : w));
  }
  
  // Also try to find walls by proximity to room_points if room.walls is empty
  let wallsToCheck = [];
  if (roomWallIds.length > 0) {
    // Use walls from room.walls
    wallsToCheck = walls.filter(wall => roomWallIds.includes(String(wall.id)));
  } else if (room.room_points && Array.isArray(room.room_points) && room.room_points.length >= 3) {
    // Find walls by proximity to room_points (within 1mm tolerance)
    const tolerance = 1.0;
    wallsToCheck = walls.filter(wall => {
      return room.room_points.some(point => {
        const distToStart = Math.sqrt(Math.pow(point.x - wall.start_x, 2) + Math.pow(point.y - wall.start_y, 2));
        const distToEnd = Math.sqrt(Math.pow(point.x - wall.end_x, 2) + Math.pow(point.y - wall.end_y, 2));
        return distToStart < tolerance || distToEnd < tolerance;
      });
    });
  } else {
    // Fallback: check all walls
    wallsToCheck = walls;
  }
  
  wallsToCheck.forEach(wall => {
    if (wall.ceiling_joint_type === 'cut_l') {
      const offset = ceilingInsetFromOuterFaceMm(wall);
      offsets[wall.id] = offset;
      console.log(`[Cut L] Room ${room.id || 'unknown'}: Wall ${wall.id} - thickness: ${wall.thickness}mm, inset from outer face: ${offset}mm`);
    }
  });
  
  if (Object.keys(offsets).length === 0) {
    console.log(`[Cut L] Room ${room.id || 'unknown'}: No Cut L joints found (checked ${wallsToCheck.length} walls)`);
  }
  
  return offsets;
}

// Shrink room vertices based on Cut L offsets
function shrinkRoomVerticesForCutL(roomVertices, room, walls, scale, modelOffset) {
  const offsets = calculateCutLWallOffsets(room, walls);
  
  // If no Cut L joints, return original vertices
  if (Object.keys(offsets).length === 0) {
    return roomVertices;
  }
  
  // Calculate bounding box of original vertices (in 2D coordinates)
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  roomVertices.forEach(v => {
    const x = (v.x - modelOffset.x) / scale;
    const y = (v.z - modelOffset.z) / scale;
    minX = Math.min(minX, x);
    maxX = Math.max(maxX, x);
    minY = Math.min(minY, y);
    maxY = Math.max(maxY, y);
  });
  
  const originalBoundingBox = { min_x: minX, max_x: maxX, min_y: minY, max_y: maxY };
  
  // Adjust bounding box for Cut L offsets (similar to backend logic)
  const adjustedBoundingBox = { ...originalBoundingBox };
  const tolerance = 1.0;
  
  // Get walls that have offsets (only process walls with Cut L joints)
  const wallsWithOffsets = walls.filter(wall => offsets[wall.id]);
  
  console.log(`[Cut L Shrink] Room ${room.id || 'unknown'}: Processing ${wallsWithOffsets.length} walls with Cut L joints`);
  
  wallsWithOffsets.forEach(wall => {
    const offset = offsets[wall.id];
      const wallStartX = wall.start_x;
      const wallStartY = wall.start_y;
      const wallEndX = wall.end_x;
      const wallEndY = wall.end_y;
      
      // Debug: log wall position relative to bounding box
      const wallOnLeft = Math.abs(wallStartX - originalBoundingBox.min_x) < tolerance && Math.abs(wallEndX - originalBoundingBox.min_x) < tolerance;
      const wallOnRight = Math.abs(wallStartX - originalBoundingBox.max_x) < tolerance && Math.abs(wallEndX - originalBoundingBox.max_x) < tolerance;
      const wallOnBottom = Math.abs(wallStartY - originalBoundingBox.min_y) < tolerance && Math.abs(wallEndY - originalBoundingBox.min_y) < tolerance;
      const wallOnTop = Math.abs(wallStartY - originalBoundingBox.max_y) < tolerance && Math.abs(wallEndY - originalBoundingBox.max_y) < tolerance;
      
      if (!wallOnLeft && !wallOnRight && !wallOnBottom && !wallOnTop) {
        console.log(`[Cut L Shrink] Wall ${wall.id}: Not on boundary - start: (${wallStartX}, ${wallStartY}), end: (${wallEndX}, ${wallEndY}), bbox: (${originalBoundingBox.min_x}-${originalBoundingBox.max_x}, ${originalBoundingBox.min_y}-${originalBoundingBox.max_y})`);
      }
      
      // Check which boundary this wall touches and adjust (matching backend logic exactly)
    // LEFT BOUNDARY (min_x) - both endpoints on left boundary
    if (Math.abs(wallStartX - originalBoundingBox.min_x) < tolerance && 
        Math.abs(wallEndX - originalBoundingBox.min_x) < tolerance) {
      adjustedBoundingBox.min_x = Math.max(adjustedBoundingBox.min_x, originalBoundingBox.min_x + offset);
    }
    // RIGHT BOUNDARY (max_x) - both endpoints on right boundary
    else if (Math.abs(wallStartX - originalBoundingBox.max_x) < tolerance && 
             Math.abs(wallEndX - originalBoundingBox.max_x) < tolerance) {
      adjustedBoundingBox.max_x = Math.min(adjustedBoundingBox.max_x, originalBoundingBox.max_x - offset);
    }
    // BOTTOM BOUNDARY (min_y) - both endpoints on bottom boundary
    else if (Math.abs(wallStartY - originalBoundingBox.min_y) < tolerance && 
             Math.abs(wallEndY - originalBoundingBox.min_y) < tolerance) {
      adjustedBoundingBox.min_y = Math.max(adjustedBoundingBox.min_y, originalBoundingBox.min_y + offset);
    }
    // TOP BOUNDARY (max_y) - both endpoints on top boundary
    else if (Math.abs(wallStartY - originalBoundingBox.max_y) < tolerance && 
             Math.abs(wallEndY - originalBoundingBox.max_y) < tolerance) {
      adjustedBoundingBox.max_y = Math.min(adjustedBoundingBox.max_y, originalBoundingBox.max_y - offset);
    }
    // SPANNING / TOUCHING WALLS - check individual endpoints
    else {
      // Check Start Point
      if (Math.abs(wallStartX - originalBoundingBox.min_x) < tolerance) {
        adjustedBoundingBox.min_x = Math.max(adjustedBoundingBox.min_x, originalBoundingBox.min_x + offset);
      } else if (Math.abs(wallStartX - originalBoundingBox.max_x) < tolerance) {
        adjustedBoundingBox.max_x = Math.min(adjustedBoundingBox.max_x, originalBoundingBox.max_x - offset);
      } else if (Math.abs(wallStartY - originalBoundingBox.min_y) < tolerance) {
        adjustedBoundingBox.min_y = Math.max(adjustedBoundingBox.min_y, originalBoundingBox.min_y + offset);
      } else if (Math.abs(wallStartY - originalBoundingBox.max_y) < tolerance) {
        adjustedBoundingBox.max_y = Math.min(adjustedBoundingBox.max_y, originalBoundingBox.max_y - offset);
      }
      
      // Check End Point
      if (Math.abs(wallEndX - originalBoundingBox.min_x) < tolerance) {
        adjustedBoundingBox.min_x = Math.max(adjustedBoundingBox.min_x, originalBoundingBox.min_x + offset);
      } else if (Math.abs(wallEndX - originalBoundingBox.max_x) < tolerance) {
        adjustedBoundingBox.max_x = Math.min(adjustedBoundingBox.max_x, originalBoundingBox.max_x - offset);
      } else if (Math.abs(wallEndY - originalBoundingBox.min_y) < tolerance) {
        adjustedBoundingBox.min_y = Math.max(adjustedBoundingBox.min_y, originalBoundingBox.min_y + offset);
      } else if (Math.abs(wallEndY - originalBoundingBox.max_y) < tolerance) {
        adjustedBoundingBox.max_y = Math.min(adjustedBoundingBox.max_y, originalBoundingBox.max_y - offset);
      }
    }
  });
  
  // Check if bounding box was actually adjusted
  if (Math.abs(adjustedBoundingBox.min_x - originalBoundingBox.min_x) < 0.1 &&
      Math.abs(adjustedBoundingBox.max_x - originalBoundingBox.max_x) < 0.1 &&
      Math.abs(adjustedBoundingBox.min_y - originalBoundingBox.min_y) < 0.1 &&
      Math.abs(adjustedBoundingBox.max_y - originalBoundingBox.max_y) < 0.1) {
    return roomVertices; // No adjustment needed
  }
  
  // Adjust vertices based on which boundary they're on
  const adjustedVertices = roomVertices.map(v => {
    const x = (v.x - modelOffset.x) / scale;
    const y = (v.z - modelOffset.z) / scale;
    
    let adjustedX = x;
    let adjustedY = y;
    
    // Adjust x coordinate if on left or right boundary
    if (Math.abs(x - originalBoundingBox.min_x) < tolerance) {
      adjustedX = adjustedBoundingBox.min_x;
    } else if (Math.abs(x - originalBoundingBox.max_x) < tolerance) {
      adjustedX = adjustedBoundingBox.max_x;
    }
    
    // Adjust y coordinate if on bottom or top boundary
    if (Math.abs(y - originalBoundingBox.min_y) < tolerance) {
      adjustedY = adjustedBoundingBox.min_y;
    } else if (Math.abs(y - originalBoundingBox.max_y) < tolerance) {
      adjustedY = adjustedBoundingBox.max_y;
    }
    
    // Convert back to 3D coordinates
    return {
      x: adjustedX * scale + modelOffset.x,
      z: adjustedY * scale + modelOffset.z
    };
  });
  
  return adjustedVertices;
}

export function addCeiling(instance) {
  // Remove existing ceiling
  const existingCeiling = instance.scene.getObjectByName('ceiling');
  if (existingCeiling) {
    instance.scene.remove(existingCeiling);
  }

  // CRITICAL: Only create ceiling if there are declared rooms
  // Do not create ceiling based on wall endpoints alone
  if (!instance.project || !instance.project.rooms || instance.project.rooms.length === 0) {
    console.log('No rooms declared - skipping ceiling creation');
    return;
  }

  // Check if there are rooms with valid room_points
  const validRooms = instance.project.rooms.filter(room => 
    room.room_points && Array.isArray(room.room_points) && room.room_points.length >= 3
  );

  if (validRooms.length === 0) {
    console.log('No rooms with valid room_points - skipping ceiling creation');
    return;
  }

  // Calculate ceiling elevation based on room base elevation + room height (absolute values)
  // Don't add storey elevation since room.base_elevation_mm is already an absolute value
  // Use the maximum top elevation (highest room) for the ceiling
  let maxCeilingElevation = 0;
  validRooms.forEach(room => {
    const roomBaseElevation = room.base_elevation_mm ?? 0;
    const roomHeight = room.height ?? 0;
    const absoluteTop = roomBaseElevation + roomHeight;
    console.log(`[Ceiling] Room ${room.id}: baseElevation=${roomBaseElevation}mm, height=${roomHeight}mm, absoluteTop=${absoluteTop}mm`);
    if (absoluteTop > maxCeilingElevation) {
      maxCeilingElevation = absoluteTop;
    }
  });
  console.log(`[Ceiling] Final maxCeilingElevation: ${maxCeilingElevation}mm`);

  // Get the building footprint vertices (will use room points since rooms exist)
  let vertices = getBuildingFootprint(instance);
  if (vertices.length < 3) {
    return;
  }
  
  // Apply Cut L shrinking for fallback ceiling
  // For fallback ceiling, we shrink each room's vertices and then compute the combined footprint
  const shrunkRoomVerticesList = [];
  validRooms.forEach(room => {
    // Get room vertices in 3D coordinates
    if (!room.room_points || room.room_points.length < 3) return;
    
    const roomVertices = room.room_points.map(point => ({
      x: point.x * instance.scalingFactor + instance.modelOffset.x,
      z: point.y * instance.scalingFactor + instance.modelOffset.z
    }));
    
    // Shrink room vertices for Cut L joints
    const shrunkRoomVertices = shrinkRoomVerticesForCutL(
      roomVertices, 
      room, 
      instance.walls, 
      instance.scalingFactor, 
      instance.modelOffset
    );
    
    if (shrunkRoomVertices.length >= 3) {
      shrunkRoomVerticesList.push(shrunkRoomVertices);
    }
  });
  
  // If we have shrunk vertices from rooms, compute convex hull of all shrunk rooms
  // Otherwise use original vertices
  if (shrunkRoomVerticesList.length > 0) {
    // Flatten all shrunk room vertices
    const allShrunkVertices = shrunkRoomVerticesList.flat();
    // Compute convex hull of all shrunk room vertices
    vertices = computeConvexHull(allShrunkVertices);
  }
  // Create ceiling geometry with thickness extending downward
  // Use a reasonable default thickness for fallback ceiling
  const ceilingThickness = 150 * instance.scalingFactor; // 150mm default thickness
  
  // Function to find the closest wall to a point and return its height
  const findWallHeightAtPoint = (x, z, room) => {
    // Convert 3D coordinates back to 2D (divide by scaling factor and subtract offset)
    const pointX = (x - instance.modelOffset.x) / instance.scalingFactor;
    const pointY = (z - instance.modelOffset.z) / instance.scalingFactor;
    
    // Get walls for this room - room.walls can be array of IDs or wall objects
    let roomWallIds = [];
    if (Array.isArray(room.walls)) {
      roomWallIds = room.walls.map(w => (typeof w === 'object' ? w.id : w));
    }
    
    if (!roomWallIds.length && instance.walls) {
      // Try to find walls by matching room points to wall endpoints
      const roomPoints = room.room_points || [];
      roomWallIds = instance.walls.filter(wall => {
        // Check if wall endpoints match any room points
        return roomPoints.some(p => {
          const dist1 = Math.sqrt(Math.pow(p.x - wall.start_x, 2) + Math.pow(p.y - wall.start_y, 2));
          const dist2 = Math.sqrt(Math.pow(p.x - wall.end_x, 2) + Math.pow(p.y - wall.end_y, 2));
          return dist1 < 1 || dist2 < 1; // 1mm tolerance
        });
      }).map(w => w.id);
    }
    
    let closestWall = null;
    let minDistance = Infinity;
    
    // Find the closest wall to this point
    instance.walls.forEach(wall => {
      if (roomWallIds.length > 0 && !roomWallIds.includes(wall.id)) {
        return; // Skip walls not in this room
      }
      
      // Calculate distance from point to wall line segment
      const wallStartX = wall.start_x;
      const wallStartY = wall.start_y;
      const wallEndX = wall.end_x;
      const wallEndY = wall.end_y;
      
      // Vector from wall start to end
      const wallDx = wallEndX - wallStartX;
      const wallDy = wallEndY - wallStartY;
      const wallLengthSq = wallDx * wallDx + wallDy * wallDy;
      
      if (wallLengthSq === 0) {
        // Wall is a point, use distance to that point
        const dist = Math.sqrt(Math.pow(pointX - wallStartX, 2) + Math.pow(pointY - wallStartY, 2));
        if (dist < minDistance) {
          minDistance = dist;
          closestWall = wall;
        }
      } else {
        // Calculate projection of point onto wall line
        const t = Math.max(0, Math.min(1, ((pointX - wallStartX) * wallDx + (pointY - wallStartY) * wallDy) / wallLengthSq));
        const projX = wallStartX + t * wallDx;
        const projY = wallStartY + t * wallDy;
        const dist = Math.sqrt(Math.pow(pointX - projX, 2) + Math.pow(pointY - projY, 2));
        
        if (dist < minDistance) {
          minDistance = dist;
          closestWall = wall;
        }
      }
    });
    
    if (closestWall) {
      return closestWall.height || 0;
    }
    
    // Fallback: use room height if no wall found
    return room.height || 0;
  };
  
  // Function to calculate ceiling height at a vertex based on wall heights
  const calculateCeilingHeightAtVertex = (x, z) => {
    // Find which room this vertex belongs to
    let bestRoom = null;
    let minDistance = Infinity;
    
    validRooms.forEach(room => {
      if (!room.room_points || room.room_points.length < 3) return;
      
      // Convert 3D coordinates to 2D
      const pointX = (x - instance.modelOffset.x) / instance.scalingFactor;
      const pointY = (z - instance.modelOffset.z) / instance.scalingFactor;
      
      // Check if point is inside or near this room's polygon
      const roomPoints = room.room_points;
      let isInside = false;
      
      // Simple point-in-polygon test
      for (let i = 0, j = roomPoints.length - 1; i < roomPoints.length; j = i++) {
        const xi = roomPoints[i].x, yi = roomPoints[i].y;
        const xj = roomPoints[j].x, yj = roomPoints[j].y;
        const intersect = ((yi > pointY) !== (yj > pointY)) && (pointX < (xj - xi) * (pointY - yi) / (yj - yi) + xi);
        if (intersect) isInside = !isInside;
      }
      
      if (isInside) {
        // Point is inside this room
        const wallHeight = findWallHeightAtPoint(x, z, room);
        const roomBaseElevation = room.base_elevation_mm ?? 0;
        
        // Ceiling height = room base elevation + wall height (absolute values, no storey elevation)
        return (roomBaseElevation + wallHeight) * instance.scalingFactor;
      }
      
      // Calculate distance to room center as fallback
      const centerX = roomPoints.reduce((sum, p) => sum + p.x, 0) / roomPoints.length;
      const centerY = roomPoints.reduce((sum, p) => sum + p.y, 0) / roomPoints.length;
      const dist = Math.sqrt(Math.pow(pointX - centerX, 2) + Math.pow(pointY - centerY, 2));
      
      if (dist < minDistance) {
        minDistance = dist;
        bestRoom = room;
      }
    });
    
    // Use best room found
    if (bestRoom) {
      const wallHeight = findWallHeightAtPoint(x, z, bestRoom);
      const roomBaseElevation = bestRoom.base_elevation_mm ?? 0;
      
      // Ceiling height = room base elevation + wall height (absolute values, no storey elevation)
      return (roomBaseElevation + wallHeight) * instance.scalingFactor;
    }
    
    // Final fallback: use max ceiling elevation
    return maxCeilingElevation * instance.scalingFactor;
  };
  
  // Convert vertices to format required by earcut
  const flatVertices = [];
  vertices.forEach(vertex => {
    flatVertices.push(vertex.x);
    flatVertices.push(vertex.z);
  });
  // Triangulate the polygon
  const triangles = earcut(flatVertices);
  if (triangles.length === 0) {
    return;
  }
  
  // Create a map to store vertex heights based on actual wall heights
  // Heights are stored relative to maxCeilingElevation (so we subtract it to get relative height)
  const vertexHeightMap = new Map();
  for (let i = 0; i < flatVertices.length; i += 2) {
    const x = flatVertices[i];
    const z = flatVertices[i + 1];
    const key = `${x.toFixed(6)},${z.toFixed(6)}`;
    if (!vertexHeightMap.has(key)) {
      // Calculate absolute ceiling height at this vertex
      const absoluteHeight = calculateCeilingHeightAtVertex(x, z);
      // Convert to relative height (relative to maxCeilingElevation)
      const relativeHeight = absoluteHeight - (maxCeilingElevation * instance.scalingFactor);
      vertexHeightMap.set(key, relativeHeight);
    }
  }
  
  // Create the top surface (sloped ceiling)
  const topGeometry = new instance.THREE.BufferGeometry();
  const topPositions = new Float32Array(triangles.length * 3);
  
  for (let i = 0; i < triangles.length; i++) {
    const vertexIndex = triangles[i];
    const x = flatVertices[vertexIndex * 2];
    const z = flatVertices[vertexIndex * 2 + 1];
    const key = `${x.toFixed(6)},${z.toFixed(6)}`;
    const height = vertexHeightMap.get(key) || 0;
    
    topPositions[i * 3] = x;
    topPositions[i * 3 + 1] = height; // Top surface with slope
    topPositions[i * 3 + 2] = z;
  }
  topGeometry.setAttribute('position', new instance.THREE.BufferAttribute(topPositions, 3));
  topGeometry.computeVertexNormals();
  
  // Create the bottom surface (thickness bottom, also sloped to match top)
  const bottomGeometry = new instance.THREE.BufferGeometry();
  const bottomPositions = new Float32Array(triangles.length * 3);
  
  for (let i = 0; i < triangles.length; i++) {
    const vertexIndex = triangles[i];
    const x = flatVertices[vertexIndex * 2];
    const z = flatVertices[vertexIndex * 2 + 1];
    const key = `${x.toFixed(6)},${z.toFixed(6)}`;
    const height = vertexHeightMap.get(key) || 0;
    
    bottomPositions[i * 3] = x;
    bottomPositions[i * 3 + 1] = height - ceilingThickness; // Bottom surface follows slope, offset by thickness
    bottomPositions[i * 3 + 2] = z;
  }
  bottomGeometry.setAttribute('position', new instance.THREE.BufferAttribute(bottomPositions, 3));
  bottomGeometry.computeVertexNormals();
  
  // Create side walls to connect top and bottom surfaces
  const sideGeometry = new instance.THREE.BufferGeometry();
  const sidePositions = [];
  
  // For each edge of the room, create two triangles to form a side wall
  for (let i = 0; i < vertices.length; i++) {
    const current = vertices[i];
    const next = vertices[(i + 1) % vertices.length];
    
        // Calculate heights for current and next vertices
        const currentKey = `${current.x.toFixed(6)},${current.z.toFixed(6)}`;
        const nextKey = `${next.x.toFixed(6)},${next.z.toFixed(6)}`;
        const currentTopHeight = vertexHeightMap.get(currentKey) || 0;
        const nextTopHeight = vertexHeightMap.get(nextKey) || 0;
    const currentBottomHeight = currentTopHeight - ceilingThickness;
    const nextBottomHeight = nextTopHeight - ceilingThickness;
    
    // Side wall quad (two triangles) - connects top and bottom surfaces
    // Triangle 1
    sidePositions.push(
      current.x, currentTopHeight, current.z,                    // Top front
      next.x, nextTopHeight, next.z,                            // Top back
      current.x, currentBottomHeight, current.z                  // Bottom front
    );
    
    // Triangle 2
    sidePositions.push(
      next.x, nextTopHeight, next.z,                            // Top back
      next.x, nextBottomHeight, next.z,                          // Bottom back
      current.x, currentBottomHeight, current.z                   // Bottom front
    );
  }
  
  sideGeometry.setAttribute('position', new instance.THREE.BufferGeometry(new Float32Array(sidePositions), 3));
  sideGeometry.computeVertexNormals();
  
  // Merge all geometries into one
  const geometry = new instance.THREE.BufferGeometry();
  const mergedPositions = [];
  
  // Add top surface
  for (let i = 0; i < topPositions.length; i += 3) {
    mergedPositions.push(topPositions[i], topPositions[i + 1], topPositions[i + 2]);
  }
  
  // Add bottom surface
  for (let i = 0; i < bottomPositions.length; i += 3) {
    mergedPositions.push(bottomPositions[i], bottomPositions[i + 1], bottomPositions[i + 2]);
  }
  
  // Add side walls
  for (let i = 0; i < sidePositions.length; i += 3) {
    mergedPositions.push(sidePositions[i], sidePositions[i + 1], sidePositions[i + 2]);
  }
  
  geometry.setAttribute('position', new instance.THREE.BufferAttribute(new Float32Array(mergedPositions), 3));
  geometry.computeVertexNormals();
  const material = createPanelSurfaceMaterial(instance.THREE, instance.renderer, {
    side: instance.THREE.DoubleSide,
    depthWrite: true,
    depthTest: true,
  });
  // Create mesh
  const ceiling = new instance.THREE.Mesh(geometry, material);
  finishPanelSurfaceMesh(instance.THREE, ceiling, instance.renderer);
  ceiling.name = 'ceiling';
  // Walls use renderOrder 2 and must paint over this overlap.
  ceiling.renderOrder = 0;
  ceiling.position.y = maxCeilingElevation * instance.scalingFactor;
  
  if (THREE_CONFIG.EDGE_LINES?.ENABLED) {
    const edges = new instance.THREE.EdgesGeometry(geometry);
    const edgeLines = createFatLineSegmentsFromEdgesGeometry(edges, {
      color: THREE_CONFIG.EDGE_LINES?.COLOR ?? 0x94a3b8,
      linewidth: THREE_CONFIG.EDGE_LINES?.LINEWIDTH ?? THREE_CONFIG.RENDERER.SCREEN_LINE_WIDTH_PX,
      transparent: (THREE_CONFIG.EDGE_LINES?.OPACITY ?? 1) < 1,
      opacity: THREE_CONFIG.EDGE_LINES?.OPACITY ?? 1,
      depthTest: true,
      depthWrite: false,
      renderOrder: 0,
    });
    ceiling.add(edgeLines);
  }
  
  // Set shadow properties
  // Disable shadow receiving on ceiling to avoid dark shadow rectangles from walls
  ceiling.castShadow = false; // Ceilings don't need to cast shadows
  ceiling.receiveShadow = false; // Disable receiving shadows to prevent dark rectangles on ceiling surface
  
  // Store thickness in userData
  ceiling.userData = {
    isCeiling: true,
    thickness: ceilingThickness
  };
  
  instance.scene.add(ceiling);
}

export function addFloor(instance) {
  // Remove existing floor
  const existingFloor = instance.scene.getObjectByName('floor');
  if (existingFloor) {
    instance.scene.remove(existingFloor);
  }

  // CRITICAL: Only create floor if there are declared rooms
  // Do not create floor based on wall endpoints alone
  if (!instance.project || !instance.project.rooms || instance.project.rooms.length === 0) {
    console.log('No rooms declared - skipping floor creation');
    return;
  }

  // Check if there are rooms with valid room_points
  const validRooms = instance.project.rooms.filter(room => 
    room.room_points && Array.isArray(room.room_points) && room.room_points.length >= 3
  );

  if (validRooms.length === 0) {
    console.log('No rooms with valid room_points - skipping floor creation');
    return;
  }

  // Calculate floor elevation based on room base elevation (absolute value)
  // Don't add storey elevation since room.base_elevation_mm is already an absolute value
  // Use the minimum base elevation (lowest room) for the floor
  let minFloorElevation = Infinity;
  validRooms.forEach(room => {
    const roomBaseElevation = room.base_elevation_mm ?? 0;
    console.log(`[Floor] Room ${room.id}: baseElevation=${roomBaseElevation}mm`);
    if (roomBaseElevation < minFloorElevation) {
      minFloorElevation = roomBaseElevation;
    }
  });
  console.log(`[Floor] Final minFloorElevation: ${minFloorElevation}mm`);
  
  // If no valid elevation found, default to 0
  if (minFloorElevation === Infinity) {
    minFloorElevation = 0;
  }

  // Get the building footprint vertices (will use room points since rooms exist)
  let vertices = getBuildingFootprint(instance);
  if (vertices.length < 3) {
    return;
  }
  
  // Floor shrinking removed - using original footprint directly
  
  // Create floor geometry with thickness extending upward
  // Use a reasonable default thickness for fallback floor
  const floorThickness = 150 * instance.scalingFactor; // 150mm default thickness
  
  // Convert vertices to format required by earcut
  const flatVertices = [];
  vertices.forEach(vertex => {
    flatVertices.push(vertex.x);
    flatVertices.push(vertex.z);
  });
  
  // Triangulate the polygon
  const triangles = earcut(flatVertices);
  if (triangles.length === 0) {
    return;
  }
  
  // Create the top surface (floor top surface - at the top of the floor thickness)
  const topGeometry = new instance.THREE.BufferGeometry();
  const topPositions = new Float32Array(triangles.length * 3);
  
  for (let i = 0; i < triangles.length; i++) {
    const vertexIndex = triangles[i];
    const x = flatVertices[vertexIndex * 2];
    const z = flatVertices[vertexIndex * 2 + 1];
    topPositions[i * 3] = x;
    topPositions[i * 3 + 1] = 0.04; // On the ground, not a raised slab
    topPositions[i * 3 + 2] = z;
  }
  topGeometry.setAttribute('position', new instance.THREE.BufferAttribute(topPositions, 3));
  topGeometry.computeVertexNormals();
  
  // Create the bottom surface (ground level)
  const bottomGeometry = new instance.THREE.BufferGeometry();
  const bottomPositions = new Float32Array(triangles.length * 3);
  
  for (let i = 0; i < triangles.length; i++) {
    const vertexIndex = triangles[i];
    const x = flatVertices[vertexIndex * 2];
    const z = flatVertices[vertexIndex * 2 + 1];
    bottomPositions[i * 3] = x;
    bottomPositions[i * 3 + 1] = 0; // Bottom surface at Y=0 (ground level)
    bottomPositions[i * 3 + 2] = z;
  }
  bottomGeometry.setAttribute('position', new instance.THREE.BufferAttribute(bottomPositions, 3));
  bottomGeometry.computeVertexNormals();
  
  // Create side walls to connect top and bottom surfaces
  const sideGeometry = new instance.THREE.BufferGeometry();
  const sidePositions = [];
  
  // For each edge of the room, create two triangles to form a side wall
  for (let i = 0; i < vertices.length; i++) {
    const current = vertices[i];
    const next = vertices[(i + 1) % vertices.length];
    
            // Side wall quad (two triangles)
        // Triangle 1
        sidePositions.push(
          current.x, 0, current.z,                    // Bottom front (ground level)
          next.x, 0, next.z,                          // Bottom back (ground level)
          current.x, floorThickness, current.z         // Top front (floor top)
        );
        
        // Triangle 2
        sidePositions.push(
          next.x, 0, next.z,                          // Bottom back (ground level)
          next.x, floorThickness, next.z,              // Top back (floor top)
          current.x, floorThickness, current.z         // Top front (floor top)
        );
  }
  
  sideGeometry.setAttribute('position', new instance.THREE.BufferAttribute(new Float32Array(sidePositions), 3));
  sideGeometry.computeVertexNormals();

  const edgePositions = [];
  for (let i = 0; i < bottomPositions.length; i += 3) {
    edgePositions.push(bottomPositions[i], bottomPositions[i + 1], bottomPositions[i + 2]);
  }
  for (let i = 0; i < sidePositions.length; i += 3) {
    edgePositions.push(sidePositions[i], sidePositions[i + 1], sidePositions[i + 2]);
  }
  const edgeGeometry = new instance.THREE.BufferGeometry();
  edgeGeometry.setAttribute('position', new instance.THREE.BufferAttribute(new Float32Array(edgePositions), 3));
  edgeGeometry.computeVertexNormals();
  
  const material = createPanelSurfaceMaterial(instance.THREE, instance.renderer, {
    side: instance.THREE.FrontSide,
  });
  material.customProgramCacheKey = () => 'depth-behind-wall';
  material.onBeforeCompile = (shader) => {
    shader.vertexShader = shader.vertexShader.replace(
      '#include <project_vertex>',
      `#include <project_vertex>
      mvPosition.z -= 0.04;
      gl_Position = projectionMatrix * mvPosition;`
    );
  };
  
  const floor = new instance.THREE.Mesh(topGeometry, material);
  finishPanelSurfaceMesh(instance.THREE, floor, instance.renderer);
  floor.renderOrder = 0;
  floor.name = 'floor';
  
  // Position the floor at the calculated elevation (storey elevation + room base elevation)
  floor.position.y = minFloorElevation * instance.scalingFactor;
  
  // No floor edge lines — they z-fight wall bases
  
  // Set shadow properties
  floor.castShadow = false;
  floor.receiveShadow = false; // no receive: shadow acne blinks while orbiting
  
  // Store floor info in userData
  floor.userData = {
    isFloor: true,
    thickness: floorThickness
  };
  
  instance.scene.add(floor);
}

function getBuildingFootprint(instance) {
  // Priority 1: Use room boundary points (room_points) if available
  if (instance.project && instance.project.rooms && instance.project.rooms.length > 0) {
    // Filter rooms with valid room_points
    const validRooms = instance.project.rooms.filter(room => 
      room.room_points && Array.isArray(room.room_points) && room.room_points.length >= 3
    );
    
    if (validRooms.length === 1) {
      // Single room: use room points directly in their original order
      const room = validRooms[0];
      return room.room_points.map(point => ({
        x: point.x * instance.scalingFactor + instance.modelOffset.x,
        z: point.y * instance.scalingFactor + instance.modelOffset.z
      }));
    } else if (validRooms.length > 1) {
      // Multiple rooms: collect all points and compute convex hull for outer boundary
      const allRoomPoints = [];
      validRooms.forEach(room => {
        room.room_points.forEach(point => {
          allRoomPoints.push({
            x: point.x * instance.scalingFactor + instance.modelOffset.x,
            z: point.y * instance.scalingFactor + instance.modelOffset.z
          });
        });
      });
      
      // Remove duplicate points
      const uniquePoints = [];
      const pointSet = new Set();
      allRoomPoints.forEach(pt => {
        const key = `${pt.x.toFixed(4)},${pt.z.toFixed(4)}`;
        if (!pointSet.has(key)) {
          pointSet.add(key);
          uniquePoints.push(pt);
        }
      });
      
      if (uniquePoints.length >= 3) {
        return computeConvexHull(uniquePoints);
      }
    }
  }
  
  // Priority 2: Fallback to wall endpoints (original method)
  // Build a map of all wall endpoints and their connections
  const pointMap = new Map();
  const toKey = (x, z) => `${x.toFixed(4)},${z.toFixed(4)}`;
  const fromKey = (pt) => toKey(pt.x, pt.z);
  instance.walls.forEach(wall => {
    const start = {
      x: wall.start_x * instance.scalingFactor + instance.modelOffset.x,
      z: wall.start_y * instance.scalingFactor + instance.modelOffset.z
    };
    const end = {
      x: wall.end_x * instance.scalingFactor + instance.modelOffset.x,
      z: wall.end_y * instance.scalingFactor + instance.modelOffset.z
    };
    const startKey = fromKey(start);
    const endKey = fromKey(end);
    if (!pointMap.has(startKey)) pointMap.set(startKey, { pt: start, neighbors: new Set() });
    if (!pointMap.has(endKey)) pointMap.set(endKey, { pt: end, neighbors: new Set() });
    pointMap.get(startKey).neighbors.add(endKey);
    pointMap.get(endKey).neighbors.add(startKey);
  });
  // Find the leftmost, bottommost point to start
  let startKey = null;
  let minX = Infinity, minZ = Infinity;
  for (const [key, val] of pointMap.entries()) {
    if (val.pt.x < minX || (val.pt.x === minX && val.pt.z < minZ)) {
      minX = val.pt.x;
      minZ = val.pt.z;
      startKey = key;
    }
  }
  if (!startKey) {
    return [];
  }
  // Trace the outer boundary in order
  const boundary = [];
  const visited = new Set();
  let currentKey = startKey;
  let prevKey = null;
  let safety = 0;
  do {
    const current = pointMap.get(currentKey);
    boundary.push(current.pt);
    visited.add(currentKey);
    let nextKey = null;
    let minAngle = Infinity;
    for (const neighborKey of current.neighbors) {
      if (neighborKey === prevKey) continue;
      if (neighborKey === startKey && boundary.length > 2) {
        nextKey = neighborKey;
        break;
      }
      if (visited.has(neighborKey)) continue;
      if (prevKey) {
        const prev = pointMap.get(prevKey).pt;
        const curr = current.pt;
        const next = pointMap.get(neighborKey).pt;
        const angle = Math.atan2(next.z - curr.z, next.x - curr.x) - Math.atan2(curr.z - prev.z, curr.x - prev.x);
        const normAngle = ((angle + Math.PI * 3) % (Math.PI * 2)) - Math.PI;
        if (normAngle < minAngle) {
          minAngle = normAngle;
          nextKey = neighborKey;
        }
      } else {
        nextKey = neighborKey;
      }
    }
    if (!nextKey) break;
    prevKey = currentKey;
    currentKey = nextKey;
    safety++;
    if (safety > 1000) {
      break;
    }
  } while (currentKey !== startKey);
  if (boundary.length > 1 &&
      boundary[0].x === boundary[boundary.length - 1].x &&
      boundary[0].z === boundary[boundary.length - 1].z) {
    boundary.pop();
  }
  if (boundary.length < 3) {
    return [];
  }
  return boundary;
}

// Helper function to compute convex hull using Graham scan algorithm
function computeConvexHull(points) {
  if (points.length < 3) {
    return points;
  }
  
  // Create a copy to avoid mutating the original array
  const sortedPoints = [...points];
  
  // Find the bottom-most point (or leftmost in case of tie)
  let bottom = 0;
  for (let i = 1; i < sortedPoints.length; i++) {
    if (sortedPoints[i].z < sortedPoints[bottom].z || 
        (sortedPoints[i].z === sortedPoints[bottom].z && sortedPoints[i].x < sortedPoints[bottom].x)) {
      bottom = i;
    }
  }
  
  // Swap bottom point to first position
  [sortedPoints[0], sortedPoints[bottom]] = [sortedPoints[bottom], sortedPoints[0]];
  
  // Sort points by polar angle with respect to bottom point
  const pivot = sortedPoints[0];
  const rest = sortedPoints.slice(1);
  rest.sort((a, b) => {
    const angleA = Math.atan2(a.z - pivot.z, a.x - pivot.x);
    const angleB = Math.atan2(b.z - pivot.z, b.x - pivot.x);
    if (angleA !== angleB) {
      return angleA - angleB;
    }
    // If angles are equal, sort by distance
    const distA = Math.hypot(a.x - pivot.x, a.z - pivot.z);
    const distB = Math.hypot(b.x - pivot.x, b.z - pivot.z);
    return distA - distB;
  });
  
  // Build convex hull
  const hull = [sortedPoints[0], ...rest.slice(0, 1)];
  
  for (let i = 1; i < rest.length; i++) {
    while (hull.length > 1 && 
           crossProduct(hull[hull.length - 2], hull[hull.length - 1], rest[i]) <= 0) {
      hull.pop();
    }
    hull.push(rest[i]);
  }
  
  return hull;
}

// Helper function to calculate cross product for convex hull
function crossProduct(o, a, b) {
  return (a.x - o.x) * (b.z - o.z) - (a.z - o.z) * (b.x - o.x);
}

export function buildModel(instance) {
  // Remove existing walls, doors, ceilings, floors, and panel lines from the scene
  instance.scene.children = instance.scene.children.filter(child => {
    return !child.userData?.isWall && !child.userData?.isDoor && !child.name?.startsWith('ceiling') && !child.name?.startsWith('floor') && !child.userData?.isPanelLine && !child.userData?.isPanelLines && !child.userData?.isCeilingPanelLine;
  });

  // Clear door objects array
  instance.doorObjects = [];

  // Normalize door data: map linked_wall → wall
  instance.doors.forEach(d => {
    if (d.linked_wall && !d.wall) d.wall = d.linked_wall;
  });

  // Calculate panels for all walls
  const wallPanelsMap = instance.calculateWallPanels();

  // Create all walls
  instance.walls.forEach(wall => {
    const wallMesh = instance.createWallMesh(instance, wall);
    instance.scene.add(wallMesh);
    
    // Create panel division lines for this wall
    const panels = wallPanelsMap[wall.id];
    if (panels && panels.length > 1) {
      const panelLines = instance.createPanelDivisionLines(instance, wall, panels);
      if (panelLines) {
        instance.scene.add(panelLines);
      }
    }
  });

  // Create all doors
  instance.doors.forEach(door => {
    if (door.calculatedPosition) {
      const doorMesh = instance.createDoorMesh(instance, door, null);
      if (doorMesh) instance.scene.add(doorMesh);
    }
  });

  // Add ceiling after walls and doors are created
  addCeiling(instance);
  
  // Add floor after ceiling is created
  addFloor(instance);
} 