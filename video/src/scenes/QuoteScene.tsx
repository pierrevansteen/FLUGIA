import React from "react";
import { AbsoluteFill } from "remotion";
import type { QuoteScene as T } from "../types";
import { C, GRAD, useLayout } from "../lib/theme";
import { Backdrop, FadeUp, StampWords } from "./common";

/** Citation / témoignage : guillemet de marque, texte estampé, signature */
export const QuoteScene: React.FC<{ scene: T; dur: number }> = ({ scene }) => {
  const { u, portrait, pad } = useLayout();
  const words = String(scene.text || "").split(/\s+/).length;
  const size = (portrait ? (words > 14 ? 60 : 72) : words > 16 ? 66 : 80) * u;
  return (
    <Backdrop tone="dark">
      <AbsoluteFill style={{ padding: pad * 1.2, justifyContent: "center" }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 40 * u, maxWidth: 1500 * u }}>
          <div style={{ fontSize: 190 * u, lineHeight: 0.6, fontWeight: 800, backgroundImage: GRAD, WebkitBackgroundClip: "text", backgroundClip: "text", color: "transparent", height: 110 * u }}>“</div>
          <StampWords text={scene.text} size={size} color="#FFFFFF" accent={C.cyan} align="left" delay={6} weight={650} />
          {scene.author ? (
            <FadeUp delay={1.2}>
              <div style={{ fontSize: 34 * u, color: "rgba(255,255,255,0.72)", fontWeight: 600 }}>
                {scene.author}
                {scene.role ? <span style={{ fontWeight: 400, color: "rgba(255,255,255,0.5)" }}> · {scene.role}</span> : null}
              </div>
            </FadeUp>
          ) : null}
        </div>
      </AbsoluteFill>
    </Backdrop>
  );
};
