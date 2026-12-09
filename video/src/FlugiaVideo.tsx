import React from "react";
import { AbsoluteFill, Audio, interpolate, Sequence, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import { linearTiming, TransitionSeries } from "@remotion/transitions";
import { fade } from "@remotion/transitions/fade";
import { slide } from "@remotion/transitions/slide";
import type { Scene, Storyboard } from "./types";
import { transitionFrames } from "./types";
import { TitleScene } from "./scenes/TitleScene";
import { ScreenshotScene } from "./scenes/ScreenshotScene";
import { StatScene } from "./scenes/StatScene";
import { ListScene } from "./scenes/ListScene";
import { QuoteScene } from "./scenes/QuoteScene";
import { OutroScene } from "./scenes/OutroScene";
import { BrandScene } from "./scenes/BrandScene";
import { PromptScene } from "./scenes/PromptScene";
import { BarsScene } from "./scenes/BarsScene";
import { CompareScene } from "./scenes/CompareScene";
import { CardsScene } from "./scenes/CardsScene";
import { HubScene } from "./scenes/HubScene";
import { bezier } from "./lib/anim";

const renderScene = (scene: Scene, dur: number) => {
  switch (scene.type) {
    case "title": return <TitleScene scene={scene} dur={dur} />;
    case "screenshot": return <ScreenshotScene scene={scene} dur={dur} />;
    case "stat": return <StatScene scene={scene} dur={dur} />;
    case "list": return <ListScene scene={scene} dur={dur} />;
    case "quote": return <QuoteScene scene={scene} dur={dur} />;
    case "outro": return <OutroScene scene={scene} dur={dur} />;
    case "brand": return <BrandScene scene={scene} dur={dur} />;
    case "prompt": return <PromptScene scene={scene} dur={dur} />;
    case "bars": return <BarsScene scene={scene} dur={dur} />;
    case "compare": return <CompareScene scene={scene} dur={dur} />;
    case "cards": return <CardsScene scene={scene} dur={dur} />;
    case "hub": return <HubScene scene={scene} dur={dur} />;
    default: return null;
  }
};

export const sceneFrames = (s: Scene, fps: number) => Math.max(Math.round(0.8 * fps), Math.round((s.duration || 3) * fps));

/** Durée totale : somme des scènes moins les chevauchements des transitions */
export const totalFrames = (sb: Storyboard) => {
  const fps = sb.fps || 30;
  const scenes = sb.scenes || [];
  let total = 0;
  scenes.forEach((s, i) => {
    total += sceneFrames(s, fps);
    if (i < scenes.length - 1) total -= transitionFrames(s.transition, fps);
  });
  return Math.max(fps, total);
};

/** Éclair blanc qui couvre un raccord (repris du « flash cut » de video-shotcraft : pic à 40 %) */
const Flash: React.FC<{ dur: number }> = ({ dur }) => {
  const f = useCurrentFrame();
  const o = interpolate(f, [0, dur * 0.4, dur], [0, 0.9, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  return <AbsoluteFill style={{ pointerEvents: "none", opacity: o, background: "radial-gradient(ellipse at 50% 45%, #FFFFFF, #F4F8FFcc 55%, transparent 80%)" }} />;
};

const ease = bezier(0.65, 0, 0.35, 1);

export const FlugiaVideo: React.FC<Storyboard> = (sb) => {
  const { fps, durationInFrames } = useVideoConfig();
  const scenes = sb.scenes || [];
  const music = sb.music && sb.music !== "none" ? sb.music : null;
  const vol = sb.musicVolume ?? 0.55;

  // Début de chaque raccord (pour poser les éclairs « flash » au-dessus de la série)
  const flashes: { at: number; dur: number }[] = [];
  let cursor = 0;
  scenes.forEach((s, i) => {
    const d = sceneFrames(s, fps);
    const tr = i < scenes.length - 1 ? transitionFrames(s.transition, fps) : 0;
    if (i < scenes.length - 1 && s.transition === "flash") flashes.push({ at: cursor + d - tr, dur: tr });
    cursor += d - tr;
  });

  return (
    <AbsoluteFill style={{ background: "#FFFFFF" }}>
      <TransitionSeries>
        {scenes.map((s, i) => {
          const d = sceneFrames(s, fps);
          const tr = i < scenes.length - 1 ? transitionFrames(s.transition, fps) : 0;
          const presentation = s.transition === "slide" ? slide({ direction: "from-right" }) : fade();
          return (
            <React.Fragment key={i}>
              <TransitionSeries.Sequence durationInFrames={d}>{renderScene(s, d)}</TransitionSeries.Sequence>
              {tr > 0 ? (
                <TransitionSeries.Transition presentation={presentation} timing={linearTiming({ durationInFrames: tr, easing: ease })} />
              ) : null}
            </React.Fragment>
          );
        })}
      </TransitionSeries>
      {flashes.map((f, i) => (
        <Sequence key={i} from={f.at} durationInFrames={f.dur}>
          <Flash dur={f.dur} />
        </Sequence>
      ))}
      {music ? (
        <Audio
          src={staticFile(`music/${music}.mp3`)}
          volume={(f) =>
            vol *
            interpolate(f, [0, fps, durationInFrames - 1.6 * fps, durationInFrames], [0, 1, 1, 0], {
              extrapolateLeft: "clamp",
              extrapolateRight: "clamp",
            })
          }
        />
      ) : null}
    </AbsoluteFill>
  );
};
