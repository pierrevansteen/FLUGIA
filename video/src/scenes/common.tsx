import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { C, FONT, GRAD, toneColors, useLayout, type Tone } from "../lib/theme";
import { lerp, power3Out, stampEase, tw } from "../lib/anim";

/** Texte en mots : `*mot*` = mot d'accent (repris du titre Ink Press de video-shotcraft) */
export const parseWords = (text: string) => {
  // `*un ou plusieurs mots*` : les mots entre astérisques sont mis en couleur (accent qui peut couvrir plusieurs mots)
  const out: { text: string; accent: boolean }[] = [];
  let on = false;
  for (const raw of String(text || "").split(/\s+/).filter(Boolean)) {
    let w = raw;
    let accent = on;
    if (w.startsWith("*")) {
      accent = true;
      on = true;
      w = w.slice(1);
    }
    const m = w.match(/\*([.,;:!?…»)]*)$/);
    if (m) {
      w = w.slice(0, w.length - m[0].length) + m[1];
      on = false;
    }
    w = w.replace(/\*/g, "");
    if (w) out.push({ text: w, accent });
  }
  return out;
};

/** Mots « estampés » : chaque mot arrive par un léger zoom arrière + flou qui se dissipe, 4 images d'écart (Ink Press) */
export const StampWords: React.FC<{
  text: string;
  size: number;
  color: string;
  accent: string;
  delay?: number;
  weight?: number;
  align?: "center" | "left";
  gradientAccent?: boolean;
}> = ({ text, size, color, accent, delay = 4, weight = 750, align = "center", gradientAccent = true }) => {
  const frame = useCurrentFrame();
  const words = parseWords(text);
  return (
    <div
      style={{
        fontFamily: FONT, fontSize: size, fontWeight: weight, lineHeight: 1.08, color,
        letterSpacing: "-0.03em", display: "flex", flexWrap: "wrap",
        justifyContent: align === "center" ? "center" : "flex-start", columnGap: "0.24em", rowGap: "0.04em",
        textAlign: align,
      }}
    >
      {words.map((w, i) => {
        const d = delay + i * 4;
        const t = stampEase(Math.max(0, Math.min(1, (frame - d) / 9)));
        const accentStyle: React.CSSProperties = w.accent
          ? gradientAccent
            ? { backgroundImage: GRAD, WebkitBackgroundClip: "text", backgroundClip: "text", color: "transparent" }
            : { color: accent }
          : {};
        return (
          <span
            key={i}
            style={{
              display: "inline-block", opacity: t, transform: `scale(${1.28 - 0.28 * t})`,
              filter: `blur(${(1 - t) * 7}px)`, ...accentStyle,
            }}
          >
            {w.text}
          </span>
        );
      })}
    </div>
  );
};

/** Fond d'une scène selon le ton (clair, sombre, dégradé de marque), avec une lueur douce */
export const Backdrop: React.FC<{ tone?: Tone; children: React.ReactNode }> = ({ tone, children }) => {
  const colors = toneColors(tone);
  const glow =
    tone === "dark"
      ? "radial-gradient(60% 50% at 50% 38%, rgba(67,97,238,0.28), transparent 70%)"
      : tone === "brand"
        ? "radial-gradient(70% 60% at 30% 20%, rgba(255,255,255,0.18), transparent 70%)"
        : "radial-gradient(70% 55% at 50% 35%, rgba(76,201,240,0.10), transparent 70%)";
  return (
    <AbsoluteFill style={{ background: colors.bg, fontFamily: FONT }}>
      <AbsoluteFill style={{ background: glow }} />
      {children}
    </AbsoluteFill>
  );
};

/** Sur-titre en petites capitales avec trait de marque */
export const Kicker: React.FC<{ text: string; color: string; delay?: number; center?: boolean }> = ({ text, color, delay = 0, center = true }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u } = useLayout();
  const p = tw(frame / fps, delay / fps, 0.5, power3Out);
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 16 * u, justifyContent: center ? "center" : "flex-start", opacity: p, transform: `translateY(${lerp(14, 0, p) * u}px)` }}>
      <span style={{ width: 44 * u, height: 5 * u, borderRadius: 3 * u, background: GRAD }} />
      <span style={{ fontSize: 26 * u, fontWeight: 700, letterSpacing: "0.14em", textTransform: "uppercase", color }}>{text}</span>
    </div>
  );
};

/** Trait de marque qui se trace (images 16→34, Ink Press) */
export const Underline: React.FC<{ width: number; start?: number; center?: boolean }> = ({ width, start = 16, center = true }) => {
  const frame = useCurrentFrame();
  const { u } = useLayout();
  const p = stampEase(Math.max(0, Math.min(1, (frame - start) / 18)));
  return (
    <div style={{ height: 7 * u, width, borderRadius: 4 * u, background: GRAD, transform: `scaleX(${p})`, transformOrigin: center ? "50% 50%" : "0% 50%", margin: center ? "0 auto" : undefined }} />
  );
};

/** Montée douce + fondu, pour les textes secondaires */
export const FadeUp: React.FC<{ delay: number; children: React.ReactNode; dist?: number; style?: React.CSSProperties }> = ({ delay, children, dist = 24, style }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u } = useLayout();
  const p = tw(frame / fps, delay, 0.55, power3Out);
  return <div style={{ opacity: p, transform: `translateY(${lerp(dist, 0, p) * u}px)`, ...style }}>{children}</div>;
};

export const ink = C.ink;
