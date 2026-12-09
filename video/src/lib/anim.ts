/** Courbes et interpolations — reprises de video-shotcraft (workbench/src/cards/shared.tsx, Apache-2.0). */

export const clamp01 = (x: number) => Math.max(0, Math.min(1, x));
/** Progression 0→1 d'une animation qui commence à t0 (s) et dure d (s), avec une courbe */
export const tw = (t: number, t0: number, d: number, ease: (x: number) => number = power3Out) =>
  ease(clamp01((t - t0) / Math.max(1e-6, d)));
export const lerp = (a: number, b: number, p: number) => a + (b - a) * p;
export const linear = (x: number) => x;
export const power2Out = (x: number) => 1 - Math.pow(1 - x, 3);
export const power3Out = (x: number) => 1 - Math.pow(1 - x, 4);
export const power4Out = (x: number) => 1 - Math.pow(1 - x, 5);
export const power2InOut = (x: number) => (x < 0.5 ? 4 * x ** 3 : 1 - Math.pow(-2 * x + 2, 3) / 2);
/** Bézier cubique (x1,y1,x2,y2) comme en CSS — résolution de x par Newton puis dichotomie */
export const bezier = (x1: number, y1: number, x2: number, y2: number) => {
  const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
  const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
  const sx = (t: number) => ((ax * t + bx) * t + cx) * t;
  const sy = (t: number) => ((ay * t + by) * t + cy) * t;
  const dx = (t: number) => (3 * ax * t + 2 * bx) * t + cx;
  return (x: number) => {
    let t = x;
    for (let i = 0; i < 6; i++) {
      const e = sx(t) - x;
      const d = dx(t);
      if (Math.abs(e) < 1e-5 || Math.abs(d) < 1e-6) break;
      t -= e / d;
    }
    t = clamp01(t);
    return sy(t);
  };
};
/** Courbe d'entrée des mots du titre Ink Press (bezier(0.2,0.75,0.3,1)) */
export const stampEase = bezier(0.2, 0.75, 0.3, 1);
/** Courbe « professionnelle, sans rebond » (pipeline shotcraft : fintech/B2B) */
export const proEase = bezier(0, 0, 0.2, 1);

/** Courbe avec léger dépassement (atterrissage « press » des cartes) */
export const overshoot = bezier(0.34, 1.45, 0.64, 1);
/** Fondu progressif d'une couleur hexadécimale vers une autre */
export const mixHex = (a: string, b: string, t: number) => {
  const p = (h: string) => { const n = parseInt(h.replace("#", ""), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };
  const A = p(a), B = p(b);
  return `rgb(${A.map((v, i) => Math.round(v + (B[i] - v) * clamp01(t))).join(",")})`;
};
export const alpha = (hex: string, a: number) => {
  const n = parseInt(hex.replace("#", ""), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
};
