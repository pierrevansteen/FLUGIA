import React from "react";
import { AbsoluteFill, Img, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import type { CompareScene as T } from "../types";
import { C, FONT, useLayout } from "../lib/theme";
import { bezier, clamp01, lerp } from "../lib/anim";
import { FadeUp } from "./common";

const src = (s: string) => (/^(https?:|data:)/.test(s) ? s : staticFile(s.replace(/^\/+/, "")));
const OUT = bezier(0, 0, 0.2, 1);
const SMOOTH = bezier(0.65, 0, 0.35, 1);
const ramp = (f: number, a: number, d: number, e: (x: number) => number) => e(clamp01((f - a) / Math.max(1e-6, d)));

/** Position du curseur (en % de largeur) — choré « before-after-slider-scrub » : petite reprise d'élan vers la gauche,
 *  lancer rapide jusqu'à 76 % avec retour à 70 %, temps d'arrêt, puis balayage lent (≈ 5× plus lent) jusqu'à 58 %. */
const posAt = (f: number, A: number) => {
  const PRE = 0.1 * A, T0 = 0.135 * A, FL = 0.25 * A, BO = 0.365 * A, HO = 0.54 * A;
  if (f < T0) return lerp(8, 6.5, ramp(f, PRE, T0 - PRE, SMOOTH));
  if (f < FL) return lerp(6.5, 76, ramp(f, T0, FL - T0, OUT));
  if (f < BO) return lerp(76, 70, ramp(f, FL, BO - FL, SMOOTH));
  if (f < HO) return 70;
  return lerp(70, 58, ramp(f, HO, A - HO, SMOOTH));
};

const Tag: React.FC<{ label: string; side: "left" | "right"; dark?: boolean; u: number }> = ({ label, side, dark, u }) => (
  <div style={{
    position: "absolute", top: 22 * u, [side]: 22 * u, height: 50 * u, padding: `0 ${22 * u}px 0 ${18 * u}px`, display: "flex", alignItems: "center", gap: 10 * u,
    borderRadius: 25 * u, background: dark ? C.ink : "rgba(255,255,255,0.9)", border: dark ? "1px solid rgba(255,255,255,0.08)" : "1px solid rgba(15,15,15,0.12)",
    boxShadow: "0 6px 18px rgba(11,16,32,0.14)", fontSize: 24 * u, fontWeight: 650, color: dark ? "#fff" : C.ink2, whiteSpace: "nowrap",
  }}>
    <span style={{ width: 10 * u, height: 10 * u, borderRadius: 5 * u, background: dark ? C.cyan : "#9AA3B2" }} />
    {label}
  </div>
);

/** Avant / après — portée de « before-after-slider-scrub » (video-shotcraft, Apache-2.0).
 *  La capture « avant » est rendue comme un état non traité (désaturée, voilée, légèrement floue) ; la capture « après »
 *  est révélée à gauche du curseur. Le bouton s'étire selon sa vitesse pendant le lancer. */
export const CompareScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, width, height, pad } = useLayout();
  const A = Math.max(1.6 * fps, Math.min(3.6 * fps, dur - 0.8 * fps));
  const pos = posAt(f, A);
  const vel = posAt(f + 0.5, A) - posAt(f - 0.5, A);
  const title = scene.title;
  const W = portrait ? width - 2 * pad * 0.6 : width * 0.8;
  const H = portrait ? height * (title ? 0.6 : 0.7) : height * (title ? 0.7 : 0.8);
  const top = title ? height * (portrait ? 0.24 : 0.2) : (height - H) / 2;
  const left = (width - W) / 2;
  const enter = ramp(f, 0, 0.6 * fps, OUT);
  const x = (pos / 100) * W;
  const stretch = 1 + Math.min(0.45, Math.abs(vel) * 0.09);
  const img: React.CSSProperties = { position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "cover", objectPosition: "top center" };

  return (
    <AbsoluteFill style={{ background: "linear-gradient(180deg, #F4F7FB 0%, #E9EEF6 100%)", fontFamily: FONT }}>
      {title ? (
        <div style={{ position: "absolute", top: height * (portrait ? 0.1 : 0.07), left: pad, right: pad, textAlign: "center" }}>
          <FadeUp delay={0.1}>
            <div style={{ fontSize: (portrait ? 64 : 62) * u, fontWeight: 760, letterSpacing: "-0.03em", color: C.ink, lineHeight: 1.1 }}>{title}</div>
          </FadeUp>
        </div>
      ) : null}
      <div style={{ position: "absolute", left, top, width: W, height: H, borderRadius: 26 * u, overflow: "hidden", background: "#fff",
        boxShadow: "0 40px 90px -30px rgba(11,16,32,0.45), 0 0 0 1px rgba(15,15,15,0.06)", opacity: enter, transform: `translateY(${(1 - enter) * 40 * u}px) scale(${lerp(0.97, 1, enter)})` }}>
        <div style={{ position: "absolute", inset: 0 }}>
          <Img src={src(scene.before)} style={{ ...img, filter: "grayscale(0.75) contrast(0.82) brightness(1.06) blur(1.6px)" }} />
          <div style={{ position: "absolute", inset: 0, background: "rgba(235,238,243,0.28)" }} />
          <Tag label={scene.beforeLabel || "Avant"} side="right" u={u} />
        </div>
        <div style={{ position: "absolute", inset: 0, clipPath: `inset(0 ${100 - pos}% 0 0)` }}>
          <Img src={src(scene.after)} style={img} />
          <Tag label={scene.afterLabel || "Avec FLUGIA"} side="left" dark u={u} />
        </div>
        <div style={{ position: "absolute", top: 0, bottom: 0, left: x - 1.5 * u, width: 3 * u, background: "#fff", boxShadow: "0 0 0 1px rgba(15,15,15,0.1), 0 0 24px rgba(11,16,32,0.25)" }} />
        <div style={{ position: "absolute", top: H / 2 - 38 * u, left: x - 38 * u, width: 76 * u, height: 76 * u, borderRadius: 38 * u, background: "#fff",
          boxShadow: `inset 0 ${2 * u}px 0 #fff, 0 10px 30px rgba(11,16,32,0.3), 0 0 0 ${4 * u}px rgba(67,97,238,0.25)`, transform: `scaleX(${stretch})`,
          display: "flex", alignItems: "center", justifyContent: "center", gap: 10 * u, filter: Math.abs(vel) > 1.5 ? `blur(${Math.min(3, Math.abs(vel) * 0.3)}px)` : undefined }}>
          <svg width={40 * u} height={24 * u} viewBox="0 0 40 24"><path d="M12 4 L4 12 L12 20 M28 4 L36 12 L28 20" stroke={C.cta} strokeWidth={3.5} fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </div>
      </div>
    </AbsoluteFill>
  );
};
