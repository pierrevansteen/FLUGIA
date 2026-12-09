import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import type { TitleScene as T } from "../types";
import { toneColors, useLayout } from "../lib/theme";
import { power2InOut } from "../lib/anim";
import { Backdrop, FadeUp, Kicker, StampWords, Underline } from "./common";

/** Titre : mots estampés (Ink Press), trait de marque, sous-titre ; lente poussée pendant le temps de lecture */
export const TitleScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const frame = useCurrentFrame();
  const { u, portrait, pad } = useLayout();
  const c = toneColors(scene.tone);
  const words = String(scene.text || "").split(/\s+/).length;
  const size = (portrait ? (words > 6 ? 92 : 112) : words > 8 ? 104 : 128) * u;
  const breathe = 1 + 0.025 * power2InOut(Math.min(1, frame / Math.max(1, dur)));
  return (
    <Backdrop tone={scene.tone}>
      <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", padding: pad }}>
        <div style={{ transform: `scale(${breathe})`, display: "flex", flexDirection: "column", gap: 34 * u, maxWidth: portrait ? "100%" : 1500 * u, textAlign: "center" }}>
          {scene.kicker ? <Kicker text={scene.kicker} color={c.muted} /> : null}
          <StampWords text={scene.text} size={size} color={c.ink} accent={c.accent} gradientAccent={scene.tone !== "brand"} delay={6} />
          <Underline width={220 * u} start={18} />
          {scene.sub ? (
            <FadeUp delay={0.7}>
              <div style={{ fontSize: (portrait ? 40 : 42) * u, fontWeight: 500, color: c.muted, lineHeight: 1.35, letterSpacing: "-0.01em" }}>{scene.sub}</div>
            </FadeUp>
          ) : null}
        </div>
      </AbsoluteFill>
    </Backdrop>
  );
};
