import { useVideoConfig } from "remotion";
import { loadFont } from "@remotion/google-fonts/Inter";

/** Charte FLUGIA (flugia.com) : Inter, bleus de marque, dégradé du logo. */
const { fontFamily } = loadFont("normal", { weights: ["400", "500", "600", "700", "800"], subsets: ["latin", "latin-ext"] });

export const FONT = `${fontFamily}, -apple-system, "Segoe UI", Arial, sans-serif`;
export const C = {
  ink: "#0F0F0F",
  ink2: "#3F3F3F",
  muted: "#6B7280",
  line: "#DFE6EF",
  soft: "#EEF2F7",
  paper: "#FFFFFF",
  cta: "#4361EE",
  deep: "#1334CB",
  main: "#008CFC",
  cyan: "#4CC9F0",
  night: "#0B1020",
};
export const GRAD = `linear-gradient(90deg, ${C.cta} 0%, ${C.cyan} 100%)`;

export type Tone = "light" | "dark" | "brand";
export const toneColors = (tone: Tone | undefined) =>
  tone === "dark"
    ? { bg: C.night, ink: "#FFFFFF", muted: "rgba(255,255,255,0.66)", accent: C.cyan }
    : tone === "brand"
      ? { bg: `linear-gradient(135deg, ${C.deep} 0%, ${C.cta} 55%, ${C.cyan} 100%)`, ink: "#FFFFFF", muted: "rgba(255,255,255,0.8)", accent: "#FFFFFF" }
      : { bg: C.paper, ink: C.ink, muted: C.muted, accent: C.cta };

/** Mise à l'échelle commune aux trois formats : u = 1 sur 1080 px de petit côté */
export const useLayout = () => {
  const { width, height } = useVideoConfig();
  const u = Math.min(width, height) / 1080;
  const portrait = height > width;
  const square = width === height;
  return { width, height, u, portrait, square, pad: (portrait ? 80 : 120) * u };
};
