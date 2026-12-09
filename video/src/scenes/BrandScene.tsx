import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import type { BrandScene as T } from "../types";
import { C, FONT, GRAD, toneColors, useLayout } from "../lib/theme";
import { bezier } from "../lib/anim";
import { Backdrop } from "./common";

const draw = bezier(0.3, 0, 0.2, 1);
const press = bezier(0.2, 0.7, 0.25, 1);
const MONO = 'ui-monospace, SFMono-Regular, Menlo, "DejaVu Sans Mono", monospace';

/** Ouverture de marque — portée de « brand-ink-open » (video-shotcraft, Apache-2.0) :
 *  réticule tracé par une plume invisible → nom lettre par lettre (grand zoom → 1 + flou → net, reflet sous chaque lettre)
 *  → accroche tapée à la machine avec curseur bloc → pose immobile complète d'au moins 1 s. */
export const BrandScene: React.FC<{ scene: T; dur: number }> = ({ scene }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, width } = useLayout();
  const k = fps / 30;
  const c = toneColors(scene.tone);
  const name = (scene.name || "FLUGIA").slice(0, 28);
  const kicker = (scene.kicker || "").slice(0, 70);
  const accent = scene.tone === "brand" ? "#FFFFFF" : scene.tone === "dark" ? C.cyan : C.cta;

  const cl = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
  const vDraw = interpolate(f, [0, 9 * k], [100, 0], { ...cl, easing: draw });
  const hDraw = interpolate(f, [8 * k, 18 * k], [100, 0], cl);
  const crossFade = interpolate(f, [24 * k, 34 * k], [1, 0], cl);

  const per = 3 * k;
  const lettersDone = 10 * k + name.length * per + 12 * k;
  const kickStart = Math.min(lettersDone - 8 * k, 28 * k + name.length * k);
  const perChar = Math.max(0.6, Math.min(1.4, 22 / Math.max(1, kicker.length))) * k;
  const kickChars = Math.floor(Math.max(0, f - kickStart) / perChar);
  const kickDone = kickStart + kicker.length * perChar;
  const cursorOn = f >= kickStart && (f < kickDone || Math.floor((f - kickDone) / (6 * k)) % 2 === 0);

  const size = Math.min(portrait ? 180 : 210, ((portrait ? 0.86 : 0.8) * width) / u / (Math.max(4, name.length) * 0.66)) * u;

  return (
    <Backdrop tone={scene.tone}>
      <AbsoluteFill style={{ alignItems: "center", justifyContent: "center" }}>
        <div style={{ textAlign: "center" }}>
          <svg width={70 * u} height={70 * u} viewBox="0 0 64 64" style={{ display: "block", margin: `0 auto ${34 * u}px`, opacity: crossFade }}>
            <line x1={32} y1={2} x2={32} y2={62} stroke={accent} strokeWidth={5} strokeLinecap="round" pathLength={100} strokeDasharray={100} strokeDashoffset={vDraw} />
            <line x1={2} y1={32} x2={62} y2={32} stroke={accent} strokeWidth={5} strokeLinecap="round" pathLength={100} strokeDasharray={100} strokeDashoffset={hDraw} />
          </svg>
          <div style={{ fontFamily: FONT, fontSize: size, fontWeight: 800, color: c.ink, letterSpacing: "-0.03em", lineHeight: 1, whiteSpace: "pre", display: "inline-flex", alignItems: "flex-end" }}>
            {name.split("").map((ch, i) => {
              const d = 10 * k + i * per;
              const t = interpolate(f, [d, d + 12 * k], [0, 1], { ...cl, easing: press });
              const g = d + 12 * k;
              const glint = interpolate(f, [g - 4 * k, g, g + 4 * k], [0, 1, 0], cl);
              return (
                <span key={i} style={{ position: "relative", display: "inline-block", opacity: t, transform: `scale(${1.6 - 0.6 * t})`, transformOrigin: "center bottom", filter: `blur(${(1 - t) * 6}px)` }}>
                  {ch === " " ? " " : ch}
                  <span style={{ position: "absolute", left: "50%", bottom: -8 * u, transform: "translateX(-50%)", width: `${glint * 100}%`, height: 4 * u, background: scene.tone === "brand" ? "#fff" : GRAD, opacity: glint, borderRadius: 2 }} />
                </span>
              );
            })}
          </div>
          {kicker ? (
            <div style={{ fontFamily: MONO, fontSize: (portrait ? 30 : 28) * u, letterSpacing: "0.14em", color: c.muted, marginTop: 36 * u, textTransform: "uppercase", height: 34 * u, display: "flex", justifyContent: "center", alignItems: "center" }}>
              <span style={{ whiteSpace: "pre" }}>{kicker.slice(0, kickChars)}</span>
              <span style={{ display: "inline-block", width: 15 * u, height: 27 * u, marginLeft: 5 * u, background: accent, opacity: cursorOn ? 0.85 : 0 }} />
            </div>
          ) : null}
        </div>
      </AbsoluteFill>
    </Backdrop>
  );
};
