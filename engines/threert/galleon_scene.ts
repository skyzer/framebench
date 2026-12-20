// SPDX-License-Identifier: MIT
// Shared FrameBench Track 3C (T3-C) Dutch Galleon Sunset Ocean World scene setup.
// Imported identically by ThreeRT HybridRenderer, ThreeRT PathTracedRenderer, and
// Vanilla Three.js WebGL2 so zero geometry, lighting, camera, or material drift exists
// between Three.js-ecosystem engines.
//
// Cross-engine portability disclosure:
// - Source blend (`galleon_ocean_world.blend`) has 267,416 evaluated triangles
//   (Dutch Galleon + 156,800-tri displaced 4 km ocean with Swell1 & Swell2 applied).
// - Blender's procedural DeepOceanWater Noise+Bump shader does not serialize into
//   glTF 2.0, so all Three.js-ecosystem engines share the identical portable
//   MeshPhysicalMaterial ocean below and Three.js's built-in neutral AgXToneMapping.

export interface GalleonRig {
  scene: any;
  camera: any;
  shipRoot: any;
  baseShipY: number;
}

export async function buildGalleonScene(
  THREE: any,
  GLTFLoader: any,
  HDRLoader: any,
  assetBase: string,
  width: number,
  height: number,
  options: { configureShadowFrustum?: boolean } = {}
): Promise<GalleonRig> {
  const scene = new THREE.Scene();

  const prefix = assetBase ? `${assetBase.replace(/\/$/, "")}/` : "";
  const hdrTex = await new HDRLoader().loadAsync(`${prefix}venice_sunset_2k.hdr`);
  hdrTex.mapping = THREE.EquirectangularReflectionMapping;
  scene.environment = hdrTex;
  scene.background = hdrTex;
  scene.environmentIntensity = 1.25;
  scene.backgroundIntensity = 1.25;
  scene.environmentRotation.y = 1.94;
  scene.backgroundRotation.y = 1.94;

  const gltf = await new GLTFLoader().loadAsync(`${prefix}galleon_ocean_world.glb`);
  scene.add(gltf.scene);

  let shipRoot: any | null = null;
  let oceanMesh: any | null = null;
  let baseShipY = -1.77311;
  const toRemove: any[] = [];

  gltf.scene.traverse((obj: any) => {
    if (obj.name === "ShipRoot") {
      shipRoot = obj;
      baseShipY = obj.position.y;
    }
    if (obj.isLight) toRemove.push(obj);
    if (obj.isMesh) {
      const m = obj.material;
      if (obj.name === "OceanSurface" || m?.name === "DeepOceanWater") {
        oceanMesh = obj;
        obj.material = new THREE.MeshPhysicalMaterial({
          color: new THREE.Color().setRGB(0.002, 0.014, 0.032, THREE.LinearSRGBColorSpace),
          roughness: 0.075,
          metalness: 0.0,
          ior: 1.333,
          clearcoat: 0.35,
          clearcoatRoughness: 0.06,
        });
        obj.receiveShadow = true;
      } else if (m) {
        obj.castShadow = true;
        obj.receiveShadow = true;
        m.side = THREE.DoubleSide;
      }
    }
  });
  for (const l of toRemove) l.parent?.remove(l);

  if (!shipRoot) throw new Error("galleon_ocean_world.glb missing required ShipRoot node");
  if (!oceanMesh) throw new Error("galleon_ocean_world.glb missing required OceanSurface mesh");

  // Exact Blender GoldenSun mapped Blender (x,y,z) -> glTF Y-up (x,z,-y)
  const sun = new THREE.DirectionalLight(
    new THREE.Color().setRGB(1.0, 0.65, 0.3, THREE.LinearSRGBColorSpace),
    3.6
  );
  sun.position.set(-0.5467 * 80, 0.18976 * 80, 0.81554 * 80);
  sun.castShadow = true;
  if (options.configureShadowFrustum && sun.shadow) {
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.near = 10;
    sun.shadow.camera.far = 220;
    const d = 38;
    sun.shadow.camera.left = -d;
    sun.shadow.camera.right = d;
    sun.shadow.camera.top = d;
    sun.shadow.camera.bottom = -d;
    sun.shadow.bias = -0.0005;
  }
  sun.target.position.set(0, 0, 0);
  scene.add(sun);
  scene.add(sun.target);

  // Exact Blender DeckLantern_0 & DeckLantern_1 parented to ShipRoot so they pitch/heave
  // with the ship hull (Blender local (0,9.8,5.8) & (0,2.0,4.4) -> glTF local (x,z,-y)).
  const l0 = new THREE.PointLight(
    new THREE.Color().setRGB(1.0, 0.58, 0.18, THREE.LinearSRGBColorSpace),
    55,
    18,
    2
  );
  l0.position.set(0.0, 5.8, -9.8);
  shipRoot.add(l0);

  const l1 = new THREE.PointLight(
    new THREE.Color().setRGB(1.0, 0.58, 0.18, THREE.LinearSRGBColorSpace),
    25,
    14,
    2
  );
  l1.position.set(0.0, 4.4, -2.0);
  shipRoot.add(l1);

  // Exact Blender HeroCam: 34mm lens on 36mm 16:9 sensor -> 33.1704 deg vertical FOV
  const fovY = 2.0 * Math.atan((36.0 * (9.0 / 16.0)) / (2.0 * 34.0)) * (180.0 / Math.PI);
  const camera = new THREE.PerspectiveCamera(fovY, width / height, 0.1, 6000);

  return { scene, camera, shipRoot, baseShipY };
}

export function applyGalleonPose(rig: GalleonRig, frameIdx: number, totalFrames: number): void {
  const radius = 54.0;
  const camZ = 9.2;
  const a0 = (-52.0 * Math.PI) / 180.0;
  const a1 = (-10.0 * Math.PI) / 180.0;
  const clamped = Math.min(Math.max(frameIdx, 0), Math.max(totalFrames - 1, 0));
  const u = totalFrames > 1 ? clamped / (totalFrames - 1) : 0.0;
  const ang = a0 + (a1 - a0) * u;
  const elev = camZ + 1.8 * Math.sin(Math.PI * u);

  rig.camera.position.set(radius * Math.cos(ang), elev, -radius * Math.sin(ang));
  rig.camera.lookAt(0.0, 11.8, 2.0);

  rig.shipRoot.rotation.set(
    (1.1 * Math.sin(2.0 * Math.PI * u) * Math.PI) / 180.0,
    0.0,
    -(2.2 * Math.cos(2.0 * Math.PI * u) * Math.PI) / 180.0
  );
  rig.shipRoot.position.y = rig.baseShipY + 0.25 * Math.sin(2.0 * Math.PI * u);
}
