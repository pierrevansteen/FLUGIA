import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import type { CardsScene as T } from "../types";
import { C, FONT, GRAD, useLayout } from "../lib/theme";
import { alpha, bezier, clamp01, lerp, overshoot } from "../lib/anim";
import { StampWords } from "./common";

const fly = bezier(0.55, 0, 0.25, 1);
const OUT = bezier(0, 0, 0.2, 1);
const ramp = (f: number, a: number, d: number, e: (x: number) => number) => e(clamp01((f - a) / Math.max(1e-6, d)));

export const splitCard = (raw: string) => {
  const s = String(raw || "");
  const m = s.split(/\s[—–-]\s|\s?:\s/);
  return m.length > 1 ? { title: m[0].trim(), text: m.slice(1).join(" — ").trim() } : { title: s.trim(), text: "" };
};

/** Distribution de cartes — portée de « deck-deal-flyin » (video-shotcraft, Apache-2.0) :
 *  la pile se tient sous un spot, se tasse (temps de préparation), puis les cartes partent dans l'ordre de lecture
 *  avec des intervalles qui raccourcissent (accélération franche), chacune plonge en arc (pic 1,06×),
 *  dépasse un peu et se pose ; la caméra recule pendant la donne, puis le titre monte mot à mot. */
export const CardsScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, width, height, pad } = useLayout();
  const k = fps / 30;
  const dark = scene.tone !== "light";
  const cards = (scene.items || []).slice(0, 6).map(splitCard);
  const n = Math.max(1, cards.length);
  const cols = portrait ? (n > 3 ? 2 : 1) : n <= 3 ? n : n === 4 ? 2 : 3;
  const rows = Math.ceil(n / cols);
  const hasTitle = Boolean(scene.title);
  const gridTop = hasTitle ? height * (portrait ? 0.3 : 0.3) : height * 0.14;
  const gridH = height * (portrait ? 0.6 : 0.62) - (hasTitle ? 0 : -height * 0.1);
  const gap = 30 * u;
  const gridW = portrait ? width - 2 * pad : Math.min(width * 0.82, cols * 520 * u + (cols - 1) * gap);
  const cw = (gridW - (cols - 1) * gap) / cols;
  const ch = Math.min((gridH - (rows - 1) * gap) / rows, cw * 0.72);
  const gx = (width - gridW) / 2;

  const stackX = width * (portrait ? 0.5 : 0.82) - cw / 2;
  const stackY = height * (portrait ? 0.9 : 0.86) - ch / 2;
  const PREP = 0.35 * fps;
  const DEAL = 0.6 * fps;
  const flight = 9 * k;
  const budget = Math.max(n * 3 * k, Math.min(dur * 0.45, 2.2 * fps));
  // intervalles qui raccourcissent : 1, r, r², … normalisés pour tenir dans le budget
  const r = 0.78;
  const weights = Array.from({ length: n }, (_, i) => Math.pow(r, i));
  const sumW = weights.reduce((a, b) => a + b, 0);
  const cues: number[] = [];
  let acc = DEAL;
  for (let i = 0; i < n; i++) { cues.push(acc); acc += (weights[i] / sumW) * (budget - flight); }
  const lastLand = cues[n - 1] + flight + 4 * k;
  const press = ramp(f, PREP * 0.3, PREP, OUT) * (1 - ramp(f, DEAL - 2 * k, 6 * k, OUT));
  const cam = lerp(1.1, 1, ramp(f, 0, lastLand, bezier(0.4, 0, 0.2, 1)));
  const light = ramp(f, DEAL, lastLand - DEAL, OUT);
  const ink = dark ? "#FFFFFF" : C.ink;

  return (
    <AbsoluteFill style={{ background: dark ? "linear-gradient(160deg, #141823 0%, #0B0E16 100%)" : "linear-gradient(180deg, #F6F8FC 0%, #E8EDF5 100%)", fontFamily: FONT, overflow: "hidden" }}>
      <AbsoluteFill style={{ background: `radial-gradient(30% 30% at ${((stackX + cw / 2) / width) * 100}% ${((stackY + ch / 2) / height) * 100}%, ${alpha(C.cyan, (dark ? 0.22 : 0.12) * (1 - light))}, transparent 70%)` }} />
      <AbsoluteFill style={{ background: `radial-gradient(55% 50% at 50% ${((gridTop + gridH / 2) / height) * 100}%, ${alpha(C.cta, (dark ? 0.24 : 0.1) * light)}, transparent 72%)` }} />
      {hasTitle ? (
        <div style={{ position: "absolute", top: height * (portrait ? 0.1 : 0.08), left: pad, right: pad }}>
          <StampWords text={scene.title!} size={(portrait ? 70 : 74) * u} color={ink} accent={C.cyan} delay={Math.round(lastLand - 6 * k)} />
        </div>
      ) : null}
      <AbsoluteFill style={{ transform: `scale(${cam})`, transformOrigin: "50% 55%" }}>
        {cards.map((c, i) => {
          const j = n - 1 - i; // l'ordre d'empilement : la première carte distribuée est sur le dessus
          const col = i % cols;
          const row = Math.floor(i / cols);
          const rowCount = row === rows - 1 ? n - row * cols : cols;
          const rowOffset = ((cols - rowCount) * (cw + gap)) / 2;
          const tx = gx + rowOffset + col * (cw + gap);
          const ty = gridTop + row * (ch + gap) + (gridH - (rows * ch + (rows - 1) * gap)) / 2;
          const sx = stackX - j * 4 * u;
          const sy = stackY - j * 6 * u + press * 30 * u;
          const pFly = ramp(f, cues[i], flight, fly);
          const pLand = ramp(f, cues[i] + flight, 6 * k, overshoot);
          const p = pFly < 1 ? pFly * 0.92 : 0.92 + 0.08 * pLand;
          const x = lerp(sx, tx, p);
          const y = lerp(sy, ty, p) - Math.sin(Math.min(1, pFly) * Math.PI) * 120 * u;
          const s = 1 + Math.sin(Math.min(1, pFly) * Math.PI) * 0.06 - (pFly >= 1 ? Math.sin(clamp01(pLand) * Math.PI) * 0.02 : 0);
          const rot = lerp(-8 + j * 2.5, 0, Math.min(1, p));
          const trail = pFly > 0 && pFly < 1;
          return (
            <div key={i} style={{
              position: "absolute", left: x, top: y, width: cw, height: ch, borderRadius: 22 * u, boxSizing: "border-box", padding: `${28 * u}px ${30 * u}px`,
              background: dark ? "linear-gradient(180deg, #FFFFFF 0%, #F3F6FB 100%)" : "#FFFFFF",
              boxShadow: `0 ${lerp(8, 28, Math.sin(Math.min(1, pFly) * Math.PI)) * u}px ${lerp(18, 60, Math.sin(Math.min(1, pFly) * Math.PI)) * u}px rgba(5,8,18,${dark ? 0.5 : 0.18}), 0 0 0 1px rgba(15,15,15,0.06)`,
              transform: `rotate(${rot}deg) scale(${s})`, filter: trail ? `blur(${Math.sin(pFly * Math.PI) * 1.6}px)` : undefined,
              zIndex: pFly > 0 ? 100 + i : j, display: "flex", flexDirection: "column", gap: 14 * u, overflow: "hidden",
            }}>
              <div style={{ display: "flex", alignItems: "center", gap: 16 * u }}>
                <div style={{ width: 54 * u, height: 54 * u, borderRadius: 16 * u, background: GRAD, color: "#fff", fontWeight: 800, fontSize: 28 * u, display: "flex", alignItems: "center", justifyContent: "center", flex: "none" }}>{i + 1}</div>
                <div style={{ fontSize: Math.min(42, 300 / Math.max(8, c.title.length) * 2.4) * u, fontWeight: 760, color: C.ink, letterSpacing: "-0.02em", lineHeight: 1.12 }}>{c.title}</div>
              </div>
              {c.text ? <div style={{ fontSize: 28 * u, fontWeight: 500, color: C.muted, lineHeight: 1.32 }}>{c.text}</div> : null}
              <div style={{ marginTop: "auto", height: 6 * u, width: "38%", borderRadius: 3 * u, background: GRAD, opacity: 0.85 }} />
            </div>
          );
        })}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
