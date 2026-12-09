import React from "react";
import { Composition } from "remotion";
import { FlugiaVideo, totalFrames } from "./FlugiaVideo";
import { SIZES, type Storyboard } from "./types";
import { SAMPLE } from "./sample";

/** Une seule composition, entièrement pilotée par le storyboard (props) : format, durée et scènes. */
export const RemotionRoot: React.FC = () => (
  <Composition
    id="FlugiaVideo"
    component={FlugiaVideo as unknown as React.ComponentType<Record<string, unknown>>}
    durationInFrames={totalFrames(SAMPLE)}
    fps={30}
    width={1920}
    height={1080}
    defaultProps={SAMPLE as unknown as Record<string, unknown>}
    calculateMetadata={({ props }) => {
      const sb = props as unknown as Storyboard;
      const size = SIZES[sb.format] || SIZES["16:9"];
      return { durationInFrames: totalFrames(sb), fps: sb.fps || 30, width: size.width, height: size.height };
    }}
  />
);
