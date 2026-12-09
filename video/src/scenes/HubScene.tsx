import React from "react";
import { AbsoluteFill, Img, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import type { HubScene as T } from "../types";
import { C, FONT, useLayout } from "../lib/theme";
import { alpha, bezier, clamp01, lerp, overshoot } from "../lib/anim";
import { FadeUp } from "./common";

const flipEase = (x: number) => 1 - Math.pow(1 - x, 3); // retournement rapide, fin ralentie (retour de l'auteur shotcraft)
const OUT = bezier(0, 0, 0.2, 1);
const ramp = (f: number, a: number, d: number, e: (x: number) => number) => e(clamp01((f - a) / Math.max(1e-6, d)));

/** Carte des connexions — portée de « integration-hub-map » (video-shotcraft, Apache-2.0) :
 *  la pièce centrale se retourne (rapide puis lente) avec un éclat lumineux quand elle passe sur la tranche ;
 *  les satellites apparaissent avec un léger dépassement ; les conduits lumineux se tracent vers le centre
 *  (petite onde à l'arrivée), puis des impulsions en comète circulent en continu vers le centre. */
export const HubScene: React.FC<{ scene: T; dur: number }> = ({ scene }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, width, height, pad } = useLayout();
  const items = (scene.items || []).slice(0, 8);
  const n = Math.max(1, items.length);
  const t = f / fps;
  const cx = width / 2;
  const cy = height * (scene.title ? (portrait ? 0.56 : 0.56) : 0.5);
  const rx = portrait ? width * 0.33 : width * 0.33;
  const ry = portrait ? height * 0.27 : height * (scene.title ? 0.28 : 0.33);
  const tile = (portrait ? 300 : 280) * u;

  const flip = ramp(f, 0.1 * fps, 1.0 * fps, flipEase);
  const angle = lerp(180, 0, flip);
  const edge = 1 - Math.min(1, Math.abs(angle - 90) / 40);
  const bloom = Math.max(0, edge);

  const sats = items.map((name, i) => {
    const a = -Math.PI / 2 + (i / n) * Math.PI * 2 + (n % 2 === 0 ? Math.PI / n : 0);
    return { name, x: cx + Math.cos(a) * rx, y: cy + Math.sin(a) * ry, t0: 0.75 + i * 0.12 };
  });

  return (
    <AbsoluteFill style={{ background: "radial-gradient(120% 90% at 50% 50%, #121a36 0%, #0a0f1f 55%, #070a14 100%)", fontFamily: FONT, overflow: "hidden" }}>
      <AbsoluteFill style={{ background: `radial-gradient(28% 26% at 50% ${(cy / height) * 100}%, ${alpha(C.cta, 0.32 + 0.4 * bloom)}, transparent 70%)` }} />
      {[0.62, 0.78].map((s, i) => (
        <div key={i} style={{ position: "absolute", left: cx - (width * s) / 2, top: cy - (height * s * 0.8) / 2, width: width * s, height: height * s * 0.8, borderRadius: 40 * u, border: `1px solid ${alpha(C.cyan, 0.08 - i * 0.03)}`, transform: `translate(${Math.sin(t * 0.4 + i) * 6 * u}px, ${Math.cos(t * 0.3 + i) * 4 * u}px)` }} />
      ))}
      {scene.title ? (
        <div style={{ position: "absolute", top: height * (portrait ? 0.09 : 0.07), left: pad, right: pad, textAlign: "center" }}>
          <FadeUp delay={0.15}>
            <div style={{ fontSize: (portrait ? 64 : 62) * u, fontWeight: 760, letterSpacing: "-0.03em", color: "#fff", lineHeight: 1.1 }}>{scene.title}</div>
          </FadeUp>
        </div>
      ) : null}

      <svg width={width} height={height} style={{ position: "absolute", inset: 0 }}>
        <defs>
          <linearGradient id="hubTube" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor={C.cyan} />
            <stop offset="100%" stopColor={C.cta} />
          </linearGradient>
        </defs>
        {sats.map((s, i) => {
          const grow = ramp(t, s.t0 + 0.2, 0.5, OUT);
          const len = Math.hypot(cx - s.x, cy - s.y);
          return (
            <g key={i}>
              <line x1={s.x} y1={s.y} x2={cx} y2={cy} stroke={alpha(C.cyan, 0.18)} strokeWidth={10 * u} strokeLinecap="round" pathLength={100} strokeDasharray={100} strokeDashoffset={100 - grow * 100} style={{ filter: `blur(${6 * u}px)` }} />
              <line x1={s.x} y1={s.y} x2={cx} y2={cy} stroke="url(#hubTube)" strokeWidth={3 * u} strokeLinecap="round" pathLength={100} strokeDasharray={100} strokeDashoffset={100 - grow * 100} />
              <line x1={s.x} y1={s.y} x2={cx} y2={cy} stroke="#ffffff" strokeOpacity={0.55} strokeWidth={1 * u} pathLength={100} strokeDasharray={100} strokeDashoffset={100 - grow * 100} />
              {grow > 0 && grow < 1 ? <circle cx={lerp(s.x, cx, grow)} cy={lerp(s.y, cy, grow)} r={7 * u} fill="#fff" style={{ filter: `drop-shadow(0 0 ${10 * u}px ${C.cyan})` }} /> : null}
              {grow >= 1
                ? [0, 0.5].map((off, j) => {
                    const ph = ((t - (s.t0 + 0.7)) * (0.9 * 220 * u / Math.max(1, len) * 2) + off + i * 0.13) % 1;
                    if (ph < 0) return null;
                    return (
                      <g key={j}>
                        <line x1={lerp(s.x, cx, Math.max(0, ph - 0.12))} y1={lerp(s.y, cy, Math.max(0, ph - 0.12))} x2={lerp(s.x, cx, ph)} y2={lerp(s.y, cy, ph)} stroke={alpha(C.cyan, 0.7)} strokeWidth={5 * u} strokeLinecap="round" />
                        <circle cx={lerp(s.x, cx, ph)} cy={lerp(s.y, cy, ph)} r={5 * u} fill="#fff" style={{ filter: `drop-shadow(0 0 ${8 * u}px ${C.cyan})` }} />
                      </g>
                    );
                  })
                : null}
            </g>
          );
        })}
        {sats.map((s, i) => {
          const rip = ramp(t, s.t0 + 0.7, 0.6, OUT);
          return rip > 0 && rip < 1 ? <circle key={i} cx={cx} cy={cy} r={tile * 0.55 + rip * 90 * u} fill="none" stroke={alpha(C.cyan, 0.5 * (1 - rip))} strokeWidth={2 * u} /> : null;
        })}
      </svg>

      <div style={{ position: "absolute", left: cx - tile / 2, top: cy - tile / 2, width: tile, height: tile, perspective: 1600 * u }}>
        <div style={{
          width: "100%", height: "100%", borderRadius: 48 * u, transform: `rotateY(${angle}deg) scale(${lerp(1.25, 1, flip)})`,
          background: angle > 90 ? "linear-gradient(160deg, #1d2a5c, #0f1736)" : "linear-gradient(180deg, #FFFFFF 0%, #EEF3FB 100%)",
          boxShadow: `0 30px 80px -20px rgba(0,0,0,0.6), 0 0 ${80 * u}px ${alpha(C.cta, 0.45)}, inset 0 ${2 * u}px 0 rgba(255,255,255,0.9)`,
          display: "flex", alignItems: "center", justifyContent: "center", flexDirection: "column", gap: 12 * u,
        }}>
          {angle <= 90 ? (
            scene.center ? (
              <div style={{ fontSize: Math.min(54, 420 / Math.max(4, scene.center.length)) * u, fontWeight: 800, color: C.ink, textAlign: "center", padding: 18 * u, letterSpacing: "-0.02em" }}>{scene.center}</div>
            ) : (
              <Img src={staticFile("logo-flugia.svg")} style={{ width: tile * 0.74 }} />
            )
          ) : null}
        </div>
      </div>
      <AbsoluteFill style={{ background: `radial-gradient(40% 40% at 50% ${(cy / height) * 100}%, rgba(255,255,255,${0.85 * bloom}), transparent 70%)`, pointerEvents: "none" }} />

      {sats.map((s, i) => {
        const p = ramp(t, s.t0, 0.45, overshoot);
        const lit = ramp(t, s.t0 + 0.7, 0.3, OUT);
        const fs = (portrait ? 34 : 32) * u;
        return (
          <div key={i} style={{
            position: "absolute", left: s.x, top: s.y, transform: `translate(-50%, -50%) scale(${p})`, opacity: clamp01(p * 1.4),
            padding: `${16 * u}px ${28 * u}px`, borderRadius: 999, whiteSpace: "nowrap", fontSize: fs, fontWeight: 650, color: "#fff",
            background: `linear-gradient(180deg, ${alpha("#ffffff", 0.14)}, ${alpha("#ffffff", 0.05)})`, border: `1px solid ${alpha("#ffffff", 0.22)}`,
            boxShadow: `0 10px 30px rgba(0,0,0,0.35), 0 0 ${26 * lit * u}px ${alpha(C.cyan, 0.55 * lit)}`,
            backdropFilter: "blur(10px)",
          }}>
            <span style={{ display: "inline-block", width: 12 * u, height: 12 * u, borderRadius: 6 * u, marginRight: 14 * u, background: lit > 0.5 ? C.cyan : "rgba(255,255,255,0.4)", boxShadow: lit > 0.5 ? `0 0 ${12 * u}px ${C.cyan}` : undefined }} />
            {s.name}
          </div>
        );
      })}
    </AbsoluteFill>
  );
};
