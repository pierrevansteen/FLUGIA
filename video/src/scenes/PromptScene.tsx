import React from "react";
import { AbsoluteFill, Img, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import type { PromptScene as T } from "../types";
import { C, FONT, useLayout } from "../lib/theme";
import { alpha, bezier, clamp01, lerp, mixHex } from "../lib/anim";

const snappy = bezier(0.16, 1, 0.3, 1);
const smooth = bezier(0.65, 0, 0.35, 1);
const out = bezier(0, 0, 0.2, 1);
const ramp = (f: number, s: number, d: number, e: (x: number) => number) => e(clamp01((f - s) / Math.max(1e-6, d)));
const BARS = [30, 16, 24, 13, 20];

/** Barre de saisie en verre — portée de « glass-pill-dictation-typing » (video-shotcraft, Apache-2.0) :
 *  la barre arrive un peu grande et floue puis se pose ; le curseur précède le texte, la phrase s'écrit à vitesse
 *  constante ; la lueur bleue FLUGIA dans le verre se retire au fil de la frappe et laisse une barre neutre. */
export const PromptScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, width, height, pad } = useLayout();
  const k = fps / 30;
  const dark = scene.tone === "dark";
  const ink = dark ? "#FFFFFF" : C.ink;
  const ink2 = dark ? "rgba(255,255,255,0.62)" : C.muted;
  const text = String(scene.text || "").slice(0, 90);

  const PW = portrait ? width - pad * 1.2 : Math.min(width * 0.72, 1400 * u);
  const PH = (portrait ? 150 : 132) * u;
  const BTN = PH * 0.7;
  const avail = PW - 110 * u - BTN;
  const fs = Math.max(26 * u, Math.min(56 * u, avail / (Math.max(10, text.length) * 0.55)));

  const TYPE0 = 8 * k;
  const cpf = Math.max(0.6 * k, Math.min(2 * k, (dur * 0.62 - TYPE0) / Math.max(1, text.length)));
  const typeEnd = TYPE0 + text.length * cpf;
  const appear = ramp(f, 0, 2 * k, (x) => x);
  const land = ramp(f, 0, 20 * k, snappy);
  const s = lerp(1.25, 1, land);
  const defocus = 6 * (1 - ramp(f, 0, 14 * k, out));
  const n = Math.floor(clamp01((f - TYPE0) / Math.max(1, typeEnd - TYPE0)) * text.length + 1e-6);
  const caret = ramp(f, 2 * k, 2 * k, (x) => x) * (1 - ramp(f, typeEnd + 4 * k, 8 * k, out));
  const g = 1 - ramp(f, 10 * k, typeEnd - 2 * k, smooth);
  const breathe = 0.5 + 0.5 * Math.sin(f / (22 * k));
  const PX = (width - PW) / 2;
  const PY = height / 2 - PH / 2;

  return (
    <AbsoluteFill style={{ background: dark ? C.night : "#F4F7FB", overflow: "hidden", fontFamily: FONT }}>
      <div style={{ position: "absolute", left: PX + PW * 0.78, top: height / 2, width: 1100 * u, height: 900 * u, marginLeft: -550 * u, marginTop: -450 * u, borderRadius: "50%",
        background: `radial-gradient(ellipse 50% 50% at 50% 50%, ${alpha(C.cyan, 0.12 + 0.5 * g)} 0%, ${alpha(C.cyan, 0.08 + 0.3 * g)} 20%, ${alpha(C.cta, 0.04 + 0.2 * g)} 42%, ${alpha(C.cta, 0)} 75%)` }} />
      {[
        { x: 0.27, y: 0.43, r: 220, c: dark ? "#1b2550" : "#ffffff", a: 0.9 },
        { x: 0.43, y: 0.58, r: 160, c: "#a9c4ff", a: 0.3 },
        { x: 0.76, y: 0.57, r: 200, c: "#bfe9fb", a: 0.5 },
      ].map((b, i) => (
        <div key={i} style={{ position: "absolute", left: width * b.x - b.r * u + Math.sin(f / (40 * k) + i) * 6 * u, top: height * b.y - b.r * u, width: b.r * 2 * u, height: b.r * 2 * u, borderRadius: "50%", background: `radial-gradient(circle, ${alpha(b.c, b.a)} 0%, ${alpha(b.c, 0)} 70%)` }} />
      ))}
      <div style={{ position: "absolute", left: PX + PW * 0.35, width: PW * 0.75, top: PY + PH * 0.9, height: 220 * u, opacity: appear, background: `radial-gradient(ellipse 50% 40% at 60% 20%, ${alpha(C.cta, 0.2 * g)} 0%, ${alpha(C.cta, 0)} 72%)` }} />

      <div style={{
        position: "absolute", left: PX, top: PY, width: PW, height: PH, borderRadius: PH / 2, overflow: "hidden", boxSizing: "border-box",
        display: "flex", alignItems: "center", padding: `0 ${PH * 0.15}px 0 ${PH * 0.44}px`, opacity: appear,
        transform: `scale(${s})`, filter: defocus > 0.05 ? `blur(${defocus.toFixed(2)}px)` : undefined,
        background: dark
          ? `linear-gradient(180deg, ${alpha("#ffffff", 0.16)} 0%, ${alpha("#ffffff", 0.08)} 100%)`
          : `linear-gradient(180deg, ${alpha("#ffffff", 0.66)} 0%, ${alpha("#f7faff", 0.46)} 55%, ${alpha("#e6eef9", 0.55)} 100%)`,
        backdropFilter: "blur(26px) saturate(1.3)",
        border: `${1.5 * u}px solid ${alpha("#ffffff", dark ? 0.3 : 0.85)}`,
        boxShadow: `inset 0 ${2 * u}px 0 ${alpha("#ffffff", dark ? 0.35 : 0.95)}, inset 0 ${-10 * u}px ${24 * u}px ${alpha("#9fb3d9", 0.2)}, ` +
          `0 ${lerp(10, 4, land) * u}px ${lerp(20, 10, land) * u}px ${alpha("#0b1020", 0.12)}, 0 ${lerp(60, 36, land) * u}px ${70 * u}px ${-28 * u}px ${alpha("#0b1020", 0.4)}, ` +
          `0 0 ${60 * g * u}px ${alpha(C.cyan, 0.45 * g)}`,
      }}>
        <div style={{ position: "absolute", inset: 0, opacity: g, background: `linear-gradient(90deg, ${alpha(C.cta, 0)} 0%, ${alpha(C.cta, 0.14)} 38%, ${alpha(C.cta, 0.5)} 78%, ${alpha(C.cyan, 0.9)} 100%)` }} />
        <div style={{ position: "absolute", left: PH * 0.45, right: PH * 0.45, top: 3 * u, height: 1.5 * u, background: `linear-gradient(90deg, ${alpha("#ffffff", 0)}, ${alpha("#ffffff", 0.95)} 20%, ${alpha("#ffffff", 0.7)} 75%, ${alpha("#ffffff", 0)})` }} />
        <div style={{ position: "relative", fontSize: fs, fontWeight: 500, letterSpacing: "-0.015em", color: ink, whiteSpace: "pre", flex: "none", maxWidth: avail, overflow: "hidden" }}>{text.slice(0, n)}</div>
        <div style={{ position: "relative", width: 4 * u, height: fs * 1.1, marginLeft: 4 * u, borderRadius: 2, flex: "none", opacity: caret, background: mixHex(dark ? "#FFFFFF" : C.ink, C.cta, 0.8 * g) }} />
        <div style={{
          position: "relative", marginLeft: "auto", width: BTN, height: BTN, borderRadius: BTN / 2, flex: "none", boxSizing: "border-box",
          display: "flex", alignItems: "center", justifyContent: "center", gap: 6 * u,
          background: `linear-gradient(180deg, ${alpha("#ffffff", 0.35 * g)}, ${alpha("#ffffff", 0)}), ${alpha(C.cta, 0.92 * g)}`,
          border: `${1.5 * u}px solid ${g > 0.5 ? alpha("#ffffff", 0.5) : dark ? alpha("#ffffff", 0.3) : alpha(C.ink, 0.16 + 0.1 * (1 - g))}`,
          boxShadow: `0 ${6 * g * u}px ${18 * g * u}px ${-6 * u}px ${alpha(C.cta, 0.8 * g)}`,
        }}>
          {BARS.map((h, i) => (
            <div key={i} style={{ width: 5 * u, borderRadius: 3 * u, height: (h + 2.4 * Math.sin((f / k) * 0.5 + i * 1.7)) * u, background: mixHex(dark ? "#c7cbe0" : "#3f3f3f", "#ffffff", g) }} />
          ))}
        </div>
      </div>

      <div style={{ position: "absolute", left: 0, right: 0, bottom: (portrait ? 220 : 112) * u, display: "flex", justifyContent: "center", alignItems: "center", gap: 16 * u, opacity: ramp(f, 4 * k, 16 * k, out) * (0.9 + 0.1 * breathe) }}>
        <Img src={staticFile("logo-flugia.svg")} style={{ height: 30 * u, filter: dark ? "brightness(0) invert(1)" : undefined }} />
        {scene.label ? <span style={{ fontSize: 30 * u, fontWeight: 500, color: ink2 }}>· {scene.label}</span> : null}
      </div>
    </AbsoluteFill>
  );
};
