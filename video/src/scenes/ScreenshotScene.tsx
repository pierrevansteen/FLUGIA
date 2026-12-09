import React from "react";
import { AbsoluteFill, Img, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import type { ScreenshotScene as T } from "../types";
import { C, FONT, useLayout } from "../lib/theme";
import { bezier, lerp, power2InOut, proEase, tw } from "../lib/anim";
import { FadeUp, StampWords } from "./common";

const src = (s: string) => (/^(https?:|data:)/.test(s) ? s : staticFile(s.replace(/^\/+/, "")));
const rise = bezier(0.16, 1, 0.3, 1);

/** Capture réelle du produit dans un cadre (navigateur / téléphone), avec un mouvement de caméra :
 *  push = poussée lente vers l'écran, pan = défilement de la page, rise = l'écran se redresse en montant (crane-rise) */
export const ScreenshotScene: React.FC<{ scene: T; dur: number }> = ({ scene, dur }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const { u, portrait, square, width, height, pad } = useLayout();
  const t = frame / fps;
  const move = scene.move || "push";
  const frameKind = scene.frame || (portrait ? "phone" : "browser");
  const hasText = Boolean(scene.title || scene.caption);
  const life = Math.min(1, frame / Math.max(1, dur));

  // Entrée de l'appareil (0,9 s), puis mouvement continu pendant le reste de la scène
  const enter = tw(t, 0.1, 0.9, move === "rise" ? rise : proEase);
  const push = move === "push" ? 1 + 0.07 * power2InOut(life) : 1;
  const tilt = move === "rise" ? lerp(22, 0, enter) : 0;
  const lift = lerp(move === "rise" ? 160 : 60, 0, enter) * u;
  const scroll = move === "pan" ? power2InOut(Math.max(0, Math.min(1, (t - 0.8) / Math.max(0.5, dur / fps - 1.4)))) : 0;

  // Dimensions du cadre selon le format et la place laissée au texte
  const side = !portrait && hasText;
  const boxW = portrait ? width - 2 * pad : side ? width * 0.56 : width * (square ? 0.84 : 0.74);
  const boxH = portrait ? height * (hasText ? 0.6 : 0.74) : side ? height * 0.66 : height * (hasText ? 0.66 : 0.8);
  const phone = frameKind === "phone";
  const devW = phone ? Math.min(boxW, boxH * 0.48) : boxW;
  const devH = phone ? devW / 0.48 : Math.min(boxH, boxW * 0.62);
  const radius = (phone ? 56 : 22) * u;
  const bar = frameKind === "browser" ? 52 * u : 0;

  const device = (
    <div
      style={{
        width: devW, height: devH, borderRadius: radius, overflow: "hidden", position: "relative",
        background: "#fff", border: phone ? `${12 * u}px solid #0F0F0F` : `1px solid ${C.line}`,
        boxShadow: `0 ${40 * u}px ${90 * u}px rgba(19,52,203,0.18), 0 ${6 * u}px ${18 * u}px rgba(15,15,15,0.08)`,
        transform: `perspective(${2400 * u}px) translateY(${lift}px) rotateX(${tilt}deg) scale(${push})`,
        opacity: enter, transformOrigin: "50% 100%",
      }}
    >
      {frameKind === "browser" ? (
        <div style={{ height: bar, background: C.soft, display: "flex", alignItems: "center", gap: 10 * u, padding: `0 ${20 * u}px`, borderBottom: `1px solid ${C.line}` }}>
          {["#FF5F57", "#FEBC2E", "#28C840"].map((c) => (
            <span key={c} style={{ width: 14 * u, height: 14 * u, borderRadius: "50%", background: c }} />
          ))}
          <span style={{ marginLeft: 18 * u, flex: 1, height: 28 * u, borderRadius: 14 * u, background: "#fff", border: `1px solid ${C.line}`, fontFamily: FONT, fontSize: 16 * u, color: C.muted, display: "flex", alignItems: "center", paddingLeft: 16 * u }}>
            flugia.com
          </span>
        </div>
      ) : null}
      <div style={{ position: "absolute", top: bar, left: 0, right: 0, bottom: 0, overflow: "hidden" }}>
        <Img
          src={src(scene.image)}
          style={{
            width: "100%", height: move === "pan" ? "auto" : "100%", objectFit: "cover", objectPosition: "50% 0%",
            transform: move === "pan" ? `translateY(${-scroll * 55}%)` : undefined, display: "block",
          }}
        />
      </div>
    </div>
  );

  const text = hasText ? (
    <div style={{ display: "flex", flexDirection: "column", gap: 26 * u, maxWidth: side ? width * 0.32 : "100%", textAlign: side ? "left" : "center" }}>
      {scene.title ? (
        <StampWords text={scene.title} size={(portrait ? 76 : side ? 72 : 64) * u} color={C.ink} accent={C.cta} align={side ? "left" : "center"} delay={10} />
      ) : null}
      {scene.caption ? (
        <FadeUp delay={0.8}>
          <div style={{ fontFamily: FONT, fontSize: (portrait ? 38 : 34) * u, lineHeight: 1.4, color: C.muted, fontWeight: 500 }}>{scene.caption}</div>
        </FadeUp>
      ) : null}
    </div>
  ) : null;

  return (
    <AbsoluteFill style={{ background: `linear-gradient(180deg, #FFFFFF 0%, ${C.soft} 100%)`, fontFamily: FONT }}>
      <AbsoluteFill style={{ background: "radial-gradient(55% 45% at 65% 55%, rgba(67,97,238,0.10), transparent 70%)" }} />
      <AbsoluteFill
        style={{
          padding: pad, display: "flex", alignItems: "center", justifyContent: "center",
          flexDirection: side ? "row" : "column", gap: (side ? 90 : 56) * u,
        }}
      >
        {side ? (
          <>
            {text}
            {device}
          </>
        ) : (
          <>
            {text}
            {device}
          </>
        )}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

