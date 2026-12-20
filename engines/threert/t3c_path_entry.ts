// SPDX-License-Identifier: MIT
// FrameBench T3-C ThreeRT PathTracedRenderer (hardware Metal path tracing) entry.
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { HDRLoader } from "three/addons/loaders/HDRLoader.js";
import { PathTracedRenderer } from "@threert/three/path";
import { applyGalleonPose, buildGalleonScene } from "./galleon_scene.ts";

declare const __threertGpuCanvas: HTMLCanvasElement;
declare const __native: any;
declare const __FB_TOTAL_FRAMES__: number;
declare const __FB_ACCUM_PASSES__: number;
declare const __FB_OUT_DIR__: string;

const TOTAL_FRAMES = typeof __FB_TOTAL_FRAMES__ !== "undefined" ? __FB_TOTAL_FRAMES__ : 18;
const ACCUM_PASSES = typeof __FB_ACCUM_PASSES__ !== "undefined" ? __FB_ACCUM_PASSES__ : 4;
const OUT_DIR = typeof __FB_OUT_DIR__ !== "undefined" ? __FB_OUT_DIR__ : "/tmp/fb_t3c_path_out";

async function main() {
  const renderer = new PathTracedRenderer({
    canvas: __threertGpuCanvas,
    antialias: true,
    look: "three",
    exposure: "manual",
  });
  renderer.setPixelRatio(1);
  renderer.setSize(window.innerWidth, window.innerHeight, false);
  renderer.toneMapping = THREE.AgXToneMapping;
  renderer.toneMappingExposure = 0.56;
  await renderer.init();

  const rig = await buildGalleonScene(
    THREE,
    GLTFLoader,
    HDRLoader,
    "",
    window.innerWidth,
    window.innerHeight
  );

  let frameIdx = 0;
  let passIdx = 0;
  renderer.setAnimationLoop(() => {
    if (frameIdx >= TOTAL_FRAMES) return;
    if (passIdx === 0) {
      applyGalleonPose(rig, frameIdx, TOTAL_FRAMES);
    }
    renderer.render(rig.scene, rig.camera);
    passIdx++;
    if (passIdx >= ACCUM_PASSES) {
      const fStr = String(frameIdx).padStart(4, "0");
      __native.sys.shot(`${OUT_DIR}/frame_${fStr}.png`);
      frameIdx++;
      passIdx = 0;
      if (frameIdx >= TOTAL_FRAMES) {
        __native.sys.exit(0);
      }
    }
  });
}

main().catch((e) => {
  console.error(e);
  __native.sys.exit(1);
});
