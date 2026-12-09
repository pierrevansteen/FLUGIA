import React from "react";
import { AbsoluteFill, Img, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import type { OutroScene as T } from "../types";
import { C, FONT, GRAD, useLayout } from "../lib/theme";
import { bezier, lerp, tw } from "../lib/anim";
import { FadeUp } from "./common";

const land = bezier(0.16, 1, 0.3, 1);

/** Clôture : le logo se pose (léger zoom arrière + flou qui se dissipe), signature, appel à l'action.
 *  Le logo reste immobile au moins 1 s avant la fin (règle shotcraft : la marque doit respirer). */
export const OutroScene: React.FC<{ scene: T; dur: number }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait } = useLayout();
  const p = tw(frame / fps, 0.15, 0.9, land);
  const logoW = (portrait ? 620 : 700) * u;
  return (
    <AbsoluteFill style={{ background: "#FFFFFF", alignItems: "center", justifyContent: "center", fontFamily: FONT }}>
      <AbsoluteFill style={{ background: "radial-gradient(50% 45% at 50% 45%, rgba(76,201,240,0.14), transparent 70%)" }} />
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 44 * u }}>
        <Img
          src={staticFile("logo-flugia.svg")}
          style={{ width: logoW, opacity: p, transform: `scale(${lerp(1.18, 1, p)})`, filter: `blur(${(1 - p) * 10}px)` }}
        />
        <div style={{ width: 160 * u, height: 7 * u, borderRadius: 4 * u, background: GRAD, transform: `scaleX(${tw(frame / fps, 0.7, 0.6, land)})` }} />
        {scene.tagline ? (
          <FadeUp delay={0.9}>
            <div style={{ fontSize: (portrait ? 50 : 54) * u, fontWeight: 650, color: C.ink, letterSpacing: "-0.02em", textAlign: "center", maxWidth: 1400 * u, lineHeight: 1.25 }}>
              {scene.tagline}
            </div>
          </FadeUp>
        ) : null}
        {scene.cta ? (
          <FadeUp delay={1.3}>
            <div style={{ padding: `${18 * u}px ${44 * u}px`, borderRadius: 999, background: C.cta, color: "#fff", fontSize: 36 * u, fontWeight: 700, letterSpacing: "-0.01em" }}>
              {scene.cta}
            </div>
          </FadeUp>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};
