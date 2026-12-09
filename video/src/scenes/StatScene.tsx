import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import type { StatScene as T } from "../types";
import { toneColors, useLayout } from "../lib/theme";
import { bezier, power2InOut } from "../lib/anim";
import { Backdrop, FadeUp, Underline } from "./common";

const DIGITS = "0123456789";
const roll = bezier(0.25, 0.8, 0.25, 1);

/** Compteur à rouleaux : chaque chiffre défile jusqu'à sa valeur, 4 images d'écart
 *  (repris du DigitRoll de video-shotcraft, Apache-2.0) */
const DigitRoll: React.FC<{ value: string; delay: number; size: number; color: string }> = ({ value, delay, size, color }) => {
  const frame = useCurrentFrame();
  const lineH = size * 1.08;
  let k = 0;
  return (
    <span style={{ display: "inline-flex", height: lineH, overflow: "hidden", alignItems: "flex-start" }}>
      {value.split("").map((ch, i) => {
        const target = DIGITS.indexOf(ch);
        if (target < 0) {
          return <span key={i} style={{ fontSize: size, lineHeight: `${lineH}px`, color }}>{ch}</span>;
        }
        const d = delay + k++ * 4;
        const t = roll(Math.max(0, Math.min(1, (frame - d) / 26)));
        const offset = (10 + target) * t * lineH;
        return (
          <span key={i} style={{ display: "inline-block", height: lineH, overflow: "hidden" }}>
            <span style={{ display: "block", transform: `translateY(${-offset}px)` }}>
              {(DIGITS + DIGITS).split("").map((dg, j) => (
                <span key={j} style={{ display: "block", fontSize: size, lineHeight: `${lineH}px`, color }}>{dg}</span>
              ))}
            </span>
          </span>
        );
      })}
    </span>
  );
};

/** Chiffre clé : grand nombre qui se déroule, unité, libellé ; respiration pendant la lecture */
export const StatScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const frame = useCurrentFrame();
  const { u, portrait, pad } = useLayout();
  const c = toneColors(scene.tone);
  const len = (scene.prefix || "").length + String(scene.value).length + (scene.suffix || "").length;
  const size = (portrait ? (len > 6 ? 190 : 250) : len > 7 ? 230 : 300) * u;
  const breathe = 1 + 0.02 * power2InOut(Math.min(1, frame / Math.max(1, dur)));
  return (
    <Backdrop tone={scene.tone}>
      <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", padding: pad }}>
        <div style={{ transform: `scale(${breathe})`, textAlign: "center", display: "flex", flexDirection: "column", gap: 30 * u, alignItems: "center" }}>
          <div style={{ fontWeight: 800, letterSpacing: "-0.05em", color: c.ink, display: "flex", alignItems: "flex-start", fontVariantNumeric: "tabular-nums" }}>
            {scene.prefix ? <span style={{ fontSize: size * 0.55, lineHeight: `${size * 1.08}px`, color: c.accent, marginRight: 8 * u }}>{scene.prefix}</span> : null}
            <DigitRoll value={String(scene.value)} delay={6} size={size} color={c.ink} />
            {scene.suffix ? <span style={{ fontSize: size * 0.55, lineHeight: `${size * 1.08}px`, color: c.accent, marginLeft: 10 * u }}>{scene.suffix}</span> : null}
          </div>
          <Underline width={200 * u} start={30} />
          <FadeUp delay={1.1}>
            <div style={{ fontSize: (portrait ? 50 : 52) * u, fontWeight: 600, color: c.muted, letterSpacing: "-0.015em", lineHeight: 1.3, maxWidth: 1300 * u }}>{scene.label}</div>
          </FadeUp>
        </div>
      </AbsoluteFill>
    </Backdrop>
  );
};
