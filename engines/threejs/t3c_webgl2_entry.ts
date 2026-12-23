// SPDX-License-Identifier: MIT
// FrameBench T3-C Vanilla Three.js r187 WebGL2 entry (headless Chromium ANGLE Metal).
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { HDRLoader } from "three/addons/loaders/HDRLoader.js";
import { applyGalleonPose, buildGalleonScene } from "../threert/galleon_scene.ts";

declare global {
  interface Window {
    __ready?: boolean;
    __err?: string;
    __gl?: WebGLRenderingContext | WebGL2RenderingContext;
    __renderFrame?: (frameIdx: number, totalFrames: number) => void;
  }
}

async function main() {
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(1);
  renderer.setSize(window.innerWidth, window.innerHeight, false);
  renderer.toneMapping = THREE.AgXToneMapping;
  renderer.toneMappingExposure = 0.56;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  document.body.style.margin = "0";
  document.body.style.overflow = "hidden";
  document.body.appendChild(renderer.domElement);

  const rig = await buildGalleonScene(
    THREE,
    GLTFLoader,
    HDRLoader,
    "assets",
    window.innerWidth,
    window.innerHeight,
    { configureShadowFrustum: true }
  );

  window.__gl = renderer.getContext();
  window.__renderFrame = (frameIdx: number, totalFrames: number) => {
    applyGalleonPose(rig, frameIdx, totalFrames);
    renderer.render(rig.scene, rig.camera);
  };
  window.__ready = true;
}

main().catch((e) => {
  console.error(e);
  window.__err = String(e?.stack || e);
});
