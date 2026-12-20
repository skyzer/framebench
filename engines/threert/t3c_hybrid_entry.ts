// SPDX-License-Identifier: MIT
// FrameBench T3-C ThreeRT HybridRenderer (WebGPURenderer + Metal hardware RT) entry.
import * as THREE from "three/webgpu";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { HDRLoader } from "three/addons/loaders/HDRLoader.js";
import { applyGalleonPose, buildGalleonScene } from "./galleon_scene.ts";

export async function runHybridGalleon(totalFrames: number = 18) {
  const renderer = new THREE.WebGPURenderer({ antialias: true });
  document.body.appendChild(renderer.domElement);
  await renderer.init();
  renderer.setPixelRatio(1);
  renderer.setSize(window.innerWidth, window.innerHeight, false);
  renderer.toneMapping = THREE.AgXToneMapping;
  renderer.toneMappingExposure = 0.56;
  renderer.shadowMap.enabled = true;

  const rig = await buildGalleonScene(
    THREE,
    GLTFLoader,
    HDRLoader,
    "assets",
    window.innerWidth,
    window.innerHeight
  );

  let frameIdx = 0;
  renderer.setAnimationLoop(() => {
    applyGalleonPose(rig, frameIdx, totalFrames);
    renderer.render(rig.scene, rig.camera);
    frameIdx++;
  });
}
