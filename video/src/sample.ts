import type { Storyboard } from "./types";

/** Storyboard d'exemple (Remotion Studio et test de rendu) */
export const SAMPLE: Storyboard = {
  title: "FLUGIA · présentation",
  format: "16:9",
  music: "none",
  scenes: [
    { type: "title", duration: 3.2, kicker: "AI Co-Workers pour PME", text: "Vos tâches répétitives, *enfin* déléguées.", sub: "Marketing, service client, ventes : vos collaborateurs IA s'en occupent.", transition: "fade" },
    { type: "screenshot", duration: 4, image: "sample-screen.png", title: "Un *tableau de bord* clair", caption: "Chaque action de vos Co-Workers, validée par vous avant envoi.", move: "rise", transition: "flash" },
    { type: "stat", duration: 3, value: "12", suffix: "h", label: "gagnées chaque semaine par une PME de 10 personnes", tone: "brand", transition: "slide" },
    { type: "list", duration: 4.2, title: "Prêt en *15 minutes*", items: ["Connectez vos outils", "Choisissez vos Co-Workers", "Validez, ils s'occupent du reste"], transition: "fade" },
    { type: "quote", duration: 3.6, text: "On a récupéré une demi-journée par semaine, *sans* changer nos outils.", author: "Sophie M.", role: "gérante d'une agence à Liège", transition: "fade" },
    { type: "outro", duration: 3, tagline: "Vos collaborateurs IA, sous votre contrôle.", cta: "Essai gratuit 15 jours · flugia.com" },
  ],
};
