/** Storyboard d'une vidéo FLUGIA : la seule donnée d'entrée du rendu (props Remotion).
 *  Produit par l'interface de pilotage (Claude + édition humaine), validé côté Python avant rendu. */

export type Format = "16:9" | "9:16" | "1:1";
export type Transition = "fade" | "slide" | "flash" | "cut";

type Base = {
  /** Durée de la scène en secondes (transition comprise) */
  duration: number;
  /** Transition vers la scène suivante */
  transition?: Transition;
};

export type TitleScene = Base & {
  type: "title";
  /** Petit sur-titre en capitales (facultatif) */
  kicker?: string;
  /** Titre ; *mot* = mot mis en couleur */
  text: string;
  sub?: string;
  /** Fond : clair (défaut), sombre ou dégradé de marque */
  tone?: "light" | "dark" | "brand";
};

export type ScreenshotScene = Base & {
  type: "screenshot";
  /** URL de l'image (Supabase Storage signée, ou fichier de public/) */
  image: string;
  title?: string;
  caption?: string;
  /** Mouvement de caméra sur la capture */
  move?: "push" | "pan" | "rise";
  /** Cadre : fenêtre de navigateur, téléphone ou image seule */
  frame?: "browser" | "phone" | "none";
};

export type StatScene = Base & {
  type: "stat";
  value: string;
  prefix?: string;
  suffix?: string;
  label: string;
  tone?: "light" | "dark" | "brand";
};

export type ListScene = Base & {
  type: "list";
  title: string;
  items: string[];
};

export type QuoteScene = Base & {
  type: "quote";
  text: string;
  author?: string;
  role?: string;
};

export type OutroScene = Base & {
  type: "outro";
  tagline?: string;
  cta?: string;
};

/* ---- Scènes « signature » portées de la bibliothèque video-shotcraft (Apache-2.0), rendues paramétrables ---- */

/** brand-ink-open : réticule tracé à l'encre, nom lettre par lettre (letterpress), accroche tapée à la machine */
export type BrandScene = Base & { type: "brand"; name?: string; kicker?: string; tone?: "light" | "dark" | "brand" };

/** glass-pill-dictation-typing : barre de saisie en verre dépoli, la phrase s'écrit, la lueur se retire */
export type PromptScene = Base & { type: "prompt"; text: string; label?: string; tone?: "light" | "dark" };

/** value-stagger-gradient : barres qui montent en cascade, dégradé de valeurs, pulsation depuis le centre */
export type BarsScene = Base & { type: "bars"; title?: string; items: string[]; tone?: "light" | "dark" };

/** before-after-slider-scrub : curseur avant/après lancé puis balayé lentement sur deux captures */
export type CompareScene = Base & {
  type: "compare";
  before: string;
  after: string;
  beforeLabel?: string;
  afterLabel?: string;
  title?: string;
};

/** deck-deal-flyin : une pile de cartes distribuée en accélérant dans une grille */
export type CardsScene = Base & { type: "cards"; title?: string; items: string[]; tone?: "light" | "dark" };

/** integration-hub-map : pièce centrale qui se retourne, satellites reliés par des conduits lumineux */
export type HubScene = Base & { type: "hub"; title?: string; center?: string; items: string[] };

export type Scene =
  | TitleScene | ScreenshotScene | StatScene | ListScene | QuoteScene | OutroScene
  | BrandScene | PromptScene | BarsScene | CompareScene | CardsScene | HubScene;

export type Storyboard = {
  title?: string;
  format: Format;
  fps?: number;
  /** Musique : identifiant de public/music/<id>.mp3, ou "none" */
  music?: string;
  musicVolume?: number;
  scenes: Scene[];
};

export const SIZES: Record<Format, { width: number; height: number }> = {
  "16:9": { width: 1920, height: 1080 },
  "9:16": { width: 1080, height: 1920 },
  "1:1": { width: 1080, height: 1080 },
};

/** Durée d'une transition en images (sauf « cut » : 0) */
export const transitionFrames = (t: Transition | undefined, fps: number) =>
  t === "cut" ? 0 : t === "flash" ? Math.round(0.33 * fps) : Math.round(0.5 * fps);
