import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import type { BarsScene as T } from "../types";
import { C, FONT, useLayout } from "../lib/theme";
import { alpha, bezier, clamp01, lerp, mixHex, power3Out } from "../lib/anim";
import { StampWords } from "./common";

const smooth = bezier(0.65, 0, 0.35, 1);
const seg = (x: number, a: number, b: number, e: (v: number) => number = (v) => v) => e(clamp01((x - a) / Math.max(1e-6, b - a)));

/** « Libellé : 42 » → { label, value (nombre), shown (texte affiché) } */
export const parseBar = (raw: string) => {
  const s = String(raw || "");
  const i = s.lastIndexOf(":");
  const label = (i >= 0 ? s.slice(0, i) : "").trim();
  const shown = (i >= 0 ? s.slice(i + 1) : s).trim();
  const value = parseFloat(shown.replace(/\s/g, "").replace(",", ".").replace(/[^0-9.\-]/g, "")) || 0;
  return { label, value, shown };
};

/** Barres en cascade — portée de « value-stagger-gradient » (video-shotcraft, Apache-2.0) :
 *  le décalage ne porte pas que sur le temps — le recul vertical et le flou d'entrée sont aussi des dégradés sur les barres,
 *  la teinte va du bleu FLUGIA au cyan ; second temps : une pulsation lumineuse part du centre. Hauteurs = vraies valeurs. */
export const BarsScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, width, height, pad } = useLayout();
  const dark = scene.tone === "dark";
  const bars = (scene.items || []).slice(0, 8).map(parseBar);
  const N = Math.max(1, bars.length);
  const max = Math.max(1e-9, ...bars.map((b) => Math.abs(b.value)));
  const t = f / Math.max(1, dur);
  const k = fps / 30;
  const Cn = (N - 1) / 2 || 1;

  const areaW = portrait ? width - 2 * pad : Math.min(width * 0.74, 1500 * u);
  const top = scene.title ? (portrait ? 0.3 : 0.3) * height : 0.16 * height;
  const base = height * (portrait ? 0.74 : 0.78);
  const hMax = base - top - 90 * u;
  const slot = areaW / N;
  const bw = Math.min(150 * u, slot * 0.58);
  const x0 = (width - areaW) / 2;
  const labelSize = Math.max(20, Math.min(34, 260 / N + 4)) * u;
  const valueSize = Math.max(26, Math.min(52, 330 / N + 6)) * u;
  const ink = dark ? "#FFFFFF" : C.ink;
  const muted = dark ? "rgba(255,255,255,0.62)" : C.muted;
  const pulseC = Math.sin(seg(t, 0.56, 0.78) * Math.PI);

  return (
    <AbsoluteFill style={{ background: dark ? "linear-gradient(180deg, #0e1222 0%, #0a0d18 100%)" : "linear-gradient(180deg, #FFFFFF 0%, #F3F6FB 100%)", fontFamily: FONT, overflow: "hidden" }}>
      <AbsoluteFill style={{ background: `radial-gradient(ellipse 46% 34% at 50% ${(base / height) * 100 - 8}%, ${alpha(C.cta, dark ? 0.22 : 0.1)}, ${alpha(C.cta, 0)} 70%)`, opacity: 0.35 + 0.65 * seg(t, 0.06, 0.5) + pulseC * 0.3 }} />
      {scene.title ? (
        <div style={{ position: "absolute", top: height * (portrait ? 0.12 : 0.09), left: pad, right: pad }}>
          <StampWords text={scene.title} size={(portrait ? 70 : 72) * u} color={ink} accent={C.cta} delay={2} />
        </div>
      ) : null}
      <div style={{ position: "absolute", left: x0 - 20 * u, width: areaW + 40 * u, top: base, height: 2 * u, background: dark ? "rgba(255,255,255,0.16)" : "rgba(15,15,15,0.12)", opacity: seg(f, 0, 8 * k) }} />
      {bars.map((b, i) => {
        const d = (i * 0.6) / Math.max(N, 1) * 0.18 + i * 0.012;
        const e = seg(t, 0.06 + d, 0.3 + d, power3Out);
        const k01 = N <= 1 ? 0 : i / (N - 1);
        const y0 = lerp(70, 22, k01) * u;
        const b0 = lerp(9, 2, k01);
        const distC = Math.abs(i - Cn) / Cn;
        const w = seg(t, 0.56 + distC * 0.12, 0.74 + distC * 0.12);
        const pulse = Math.sin(w * Math.PI);
        const h = Math.max(6 * u, (Math.abs(b.value) / max) * hMax) * e;
        const x = x0 + slot * i + (slot - bw) / 2;
        const top1 = mixHex(C.cta, C.cyan, k01);
        const deep = mixHex(C.deep, "#2a9fd0", k01);
        const blur = (1 - e) * b0;
        const bright = 1 + pulse * 0.35;
        const vIn = seg(t, 0.22 + d, 0.34 + d, power3Out);
        return (
          <React.Fragment key={i}>
            <div style={{
              position: "absolute", left: x, width: bw, top: base - h, height: h, borderRadius: 12 * u, opacity: e,
              background: `linear-gradient(180deg, ${top1} 0%, ${deep} 100%)`,
              boxShadow: `inset 0 ${1.5 * u}px 0 rgba(255,255,255,0.45), 0 0 ${30 * u}px ${alpha(C.cta, 0.18 + pulse * 0.25)}`,
              filter: `${blur > 0.02 ? `blur(${blur.toFixed(2)}px) ` : ""}brightness(${bright.toFixed(3)})`,
              transform: `translateY(${((1 - e) * y0).toFixed(2)}px)`, overflow: "hidden",
            }}>
              <div style={{ position: "absolute", left: 0, top: 0, bottom: 0, width: "34%", background: "linear-gradient(90deg, rgba(255,255,255,0.2), rgba(255,255,255,0))" }} />
            </div>
            <div style={{ position: "absolute", left: x, width: bw, top: base + 4 * u, height: h * 0.32, borderRadius: 12 * u, opacity: e * (dark ? 0.6 : 0.35), background: `linear-gradient(180deg, ${alpha(C.cta, 0.35)}, ${alpha(C.cta, 0)})`, filter: `blur(${2 + blur}px)` }} />
            <div style={{ position: "absolute", left: x - slot * 0.2, width: bw + slot * 0.4, top: base - h - valueSize * 1.35, textAlign: "center", fontSize: valueSize, fontWeight: 800, letterSpacing: "-0.03em", color: ink, opacity: vIn, transform: `translateY(${(1 - vIn) * 14 * u}px)`, fontVariantNumeric: "tabular-nums" }}>{b.shown}</div>
            <div style={{ position: "absolute", left: x0 + slot * i, width: slot, top: base + 22 * u, textAlign: "center", fontSize: labelSize, fontWeight: 600, color: muted, lineHeight: 1.2, opacity: seg(t, 0.1 + d, 0.3 + d, smooth), padding: `0 ${6 * u}px`, boxSizing: "border-box" }}>{b.label}</div>
          </React.Fragment>
        );
      })}
    </AbsoluteFill>
  );
};
