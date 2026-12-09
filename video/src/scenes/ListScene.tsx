import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import type { ListScene as T } from "../types";
import { C, FONT, GRAD, useLayout } from "../lib/theme";
import { bezier, lerp, tw } from "../lib/anim";
import { StampWords } from "./common";

const settle = bezier(0.16, 1, 0.3, 1);

/** Liste : les éléments se posent l'un après l'autre comme une pile de cartes (esprit « list-stack-press »),
 *  un seul mouvement par élément, puis temps de lecture */
export const ListScene: React.FC<{ scene: T; dur: number }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, pad, width } = useLayout();
  const t = frame / fps;
  const items = (scene.items || []).slice(0, 5);
  const gap = 0.32;
  return (
    <AbsoluteFill style={{ background: `linear-gradient(180deg, #FFFFFF 0%, ${C.soft} 100%)`, fontFamily: FONT, padding: pad, justifyContent: "center" }}>
      <div style={{ display: "flex", flexDirection: portrait ? "column" : "row", gap: (portrait ? 56 : 110) * u, alignItems: portrait ? "stretch" : "center" }}>
        <div style={{ flex: portrait ? undefined : "0 0 38%" }}>
          <StampWords text={scene.title} size={(portrait ? 84 : 86) * u} color={C.ink} accent={C.cta} align="left" delay={4} />
        </div>
        <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: 22 * u, maxWidth: portrait ? "100%" : width * 0.5 }}>
          {items.map((item, i) => {
            const p = tw(t, 0.45 + i * gap, 0.6, settle);
            return (
              <div
                key={i}
                style={{
                  display: "flex", alignItems: "center", gap: 26 * u, padding: `${(portrait ? 30 : 28) * u}px ${34 * u}px`,
                  background: "#fff", border: `1px solid ${C.line}`, borderRadius: 22 * u,
                  boxShadow: `0 ${14 * u}px ${34 * u}px rgba(19,52,203,${0.07 * p})`,
                  opacity: p, transform: `translateY(${lerp(46, 0, p) * u}px) scale(${lerp(0.96, 1, p)})`,
                }}
              >
                <span style={{ flex: `0 0 ${50 * u}px`, height: 50 * u, borderRadius: "50%", background: GRAD, color: "#fff", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 28 * u, fontWeight: 800 }}>
                  {i + 1}
                </span>
                <span style={{ fontSize: (portrait ? 42 : 40) * u, fontWeight: 600, color: C.ink, letterSpacing: "-0.015em", lineHeight: 1.25 }}>{item}</span>
              </div>
            );
          })}
        </div>
      </div>
    </AbsoluteFill>
  );
};
