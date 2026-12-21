// SPDX-License-Identifier: MIT
import React from "react";
import { Composition } from "remotion";
import { ExplainerCore, T1ASpec } from "./ExplainerCore";

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="ExplainerCore"
      component={ExplainerCore}
      durationInFrames={600}
      fps={30}
      width={1920}
      height={1080}
      calculateMetadata={({ props }) => {
        const p = props as { spec?: T1ASpec; totalFrames?: number };
        return {
          durationInFrames: p.totalFrames || (p.spec as unknown as { long_frames?: number })?.long_frames || 600,
          fps: p.spec?.fps || 30,
          width: p.spec?.width || 1920,
          height: p.spec?.height || 1080,
        };
      }}
      defaultProps={{
        spec: {
          width: 1920,
          height: 1080,
          fps: 30,
          scene: {
            background_hex: "#F8FAFC",
            grid_hex: "#E2E8F0",
            ink_hex: "#0F172A",
            secondary_bar_hex: "#0D9488",
            accent_hex: "#2563EB",
            frosted_pill_blur_sigma_px: 12,
            easing_cubic_bezier: [0.22, 1.0, 0.36, 1.0],
            pill_stat: "782 FPS",
            pill_label: "CANONICAL X264",
            bars: [],
            word_timeline: [],
          },
        },
        fontBase64: "",
      }}
    />
  );
};
