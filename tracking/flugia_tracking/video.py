"""Création vidéo : brief → storyboard (Claude, méthode video-shotcraft) → rendu MP4 (Remotion) → lecture dans l'interface.

Étapes :
  1. brief       : objectif, public, message, format (16:9, 9:16, 1:1), durée, ton, captures du produit ;
  2. storyboard  : Claude compose une suite de scènes (titre, capture animée, chiffre, liste, citation, clôture)
                   en suivant les règles de mise en scène de video-shotcraft ; l'équipe la modifie librement ;
  3. rendu       : un travail GitHub Actions (workflow video.yml) rend la vidéo avec le moteur Remotion du dossier
                   video/ (adapté de video-shotcraft, Apache-2.0), puis la dépose dans Supabase Storage ;
  4. lecture     : l'interface affiche la vidéo (lien signé temporaire) et propose le téléchargement.

Stockage : Supabase Storage (bucket « videos » privé) si SUPABASE_URL et SUPABASE_SERVICE_ROLE_KEY sont définis ;
sinon un dossier local (tracking/data/videos), pratique pour essayer sur un poste.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import requests

ROOT = Path(__file__).resolve().parent.parent          # tracking/
REPO = ROOT.parent                                     # racine du dépôt
VIDEO_DIR = REPO / "video"                             # moteur Remotion
LOCAL_STORE = ROOT / "data" / "videos"
BUCKET = os.environ.get("VIDEO_BUCKET", "videos")
MODEL = os.environ.get("VIDEO_MODEL", "claude-opus-5-5")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ui_videos (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
        maj_le TEXT NOT NULL,
        cree_par TEXT,
        titre TEXT NOT NULL,
        format TEXT NOT NULL DEFAULT '16:9',
        brief TEXT,
        storyboard TEXT,
        statut TEXT NOT NULL DEFAULT 'brouillon',
        erreur TEXT,
        fichier TEXT,
        duree DOUBLE PRECISION,
        demande_le TEXT,
        rendu_le TEXT
    )""",
]
# Colonnes ajoutées avec la réalisation sur mesure (réalisateur IA) : ajoutées à la volée si elles manquent
COLONNES_AJOUTEES = {"mode": "TEXT NOT NULL DEFAULT 'studio'", "agent": "TEXT"}
MODES = {"studio": "Studio rapide", "sur_mesure": "Réalisation sur mesure"}

STATUTS = {
    "brouillon": "Brouillon",
    "en_file": "En attente de rendu",
    "rendu": "Rendu en cours",
    "agent_storyboard": "Le réalisateur IA écrit le storyboard",
    "a_valider": "Storyboard à valider",
    "agent_realisation": "Réalisation en cours",
    "pret": "Prête",
    "erreur": "Erreur de rendu",
}
FORMATS = {"16:9": "Paysage 16:9 · site, YouTube, LinkedIn", "9:16": "Vertical 9:16 · Reels, Stories, TikTok", "1:1": "Carré 1:1 · fil LinkedIn, Instagram"}
TRANSITIONS = {"fade": "Fondu", "slide": "Glissement", "flash": "Éclair", "cut": "Coupe sèche"}

# Musiques libres de droits (Mixkit Stock Music Free License, usage commercial sans mention), téléchargées au rendu.
# Sélection reprise de video-shotcraft (assets/audio/ATTRIBUTION.md).
MUSIQUES = {
    "none": ("Sans musique", None),
    "house-vibez": ("House Vibez · énergique, 123 BPM", "https://assets.mixkit.co/music/745/745.mp3"),
    "cat-walk": ("Cat Walk · house élégante, 129 BPM", "https://assets.mixkit.co/music/371/371.mp3"),
    "tonight-hiphop": ("Tonight · hip-hop posé, 103 BPM", "https://assets.mixkit.co/music/841/841.mp3"),
    "nba-type": ("G Eazy NBA type · hip-hop lent, 86 BPM", "https://assets.mixkit.co/music/403/403.mp3"),
}

# Types de scènes : libellé, champs (clé, libellé, type) — partagé par l'interface et par le schéma donné à Claude
SCENES = {
    "title": ("Titre", [("kicker", "Sur-titre", "text"), ("text", "Titre (*mot* = en couleur)", "text"), ("sub", "Sous-titre", "text"),
                        ("tone", "Fond", "tone")]),
    "screenshot": ("Capture animée", [("image", "Capture", "image"), ("title", "Titre", "text"), ("caption", "Légende", "text"),
                                       ("move", "Mouvement", "move"), ("frame", "Cadre", "frame")]),
    "stat": ("Chiffre clé", [("value", "Valeur (chiffres)", "text"), ("prefix", "Avant", "text"), ("suffix", "Unité", "text"),
                             ("label", "Libellé", "text"), ("tone", "Fond", "tone")]),
    "list": ("Liste", [("title", "Titre", "text"), ("items", "Éléments (un par ligne)", "lines")]),
    "quote": ("Citation", [("text", "Citation", "text"), ("author", "Auteur", "text"), ("role", "Fonction", "text")]),
    "outro": ("Clôture logo", [("tagline", "Signature", "text"), ("cta", "Appel à l'action", "text")]),
    # Scènes « signature » portées de la bibliothèque video-shotcraft (moteur : video/src/scenes/*Scene.tsx)
    "brand": ("Ouverture de marque", [("name", "Nom (FLUGIA par défaut)", "text"), ("kicker", "Accroche tapée à la machine", "text"),
                                      ("tone", "Fond", "tone")]),
    "prompt": ("Demande tapée", [("text", "Phrase tapée dans la barre (70 caractères max.)", "text"),
                                 ("label", "Libellé sous la barre", "text"), ("tone", "Fond", "tone2")]),
    "bars": ("Barres de chiffres", [("title", "Titre", "text"), ("items", "Barres « Libellé : valeur » (une par ligne, 2 à 8)", "lines"),
                                    ("tone", "Fond", "tone2")]),
    "compare": ("Avant / après", [("before", "Capture « avant »", "image"), ("after", "Capture « après »", "image"),
                                  ("beforeLabel", "Étiquette avant", "text"), ("afterLabel", "Étiquette après", "text"),
                                  ("title", "Titre", "text")]),
    "cards": ("Cartes distribuées", [("title", "Titre", "text"), ("items", "Cartes « Titre — texte » (une par ligne, 2 à 6)", "lines"),
                                     ("tone", "Fond", "tone2")]),
    "hub": ("Carte des connexions", [("title", "Titre", "text"), ("center", "Texte central (logo FLUGIA si vide)", "text"),
                                     ("items", "Outils ou partenaires (un par ligne, 3 à 8)", "lines")]),
}
# Plan video-shotcraft d'origine de chaque scène signature (affiché dans l'éditeur et la bibliothèque)
SIGNATURE = {"brand": "brand-ink-open", "prompt": "glass-pill-dictation-typing", "bars": "value-stagger-gradient",
             "compare": "before-after-slider-scrub", "cards": "deck-deal-flyin", "hub": "integration-hub-map"}
MAX_LINES = {"list": 5, "bars": 8, "cards": 6, "hub": 8}
MIN_LINES = {"bars": 2, "cards": 2, "hub": 2}
BAR_RE = re.compile(r"^(.{1,40}?)\s*:\s*([-+]?\d[\d\s.,]*\s*[%€$hkKmM]?[\w%€$]{0,6})$")
CHOICES = {
    "tone": {"light": "Clair", "dark": "Sombre", "brand": "Dégradé FLUGIA"},
    "move": {"push": "Poussée lente", "rise": "Redressement", "pan": "Défilement de page"},
    "frame": {"browser": "Navigateur", "phone": "Téléphone", "none": "Image seule"},
    "tone2": {"light": "Clair", "dark": "Sombre"},
}
MAX_SCENES = 12


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : la table existe déjà)
        db.conn.rollback()
    try:
        present = _columns(db)
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return
    for col, ddl in COLONNES_AJOUTEES.items():
        if col in present:
            continue
        try:
            db.execute(f"ALTER TABLE ui_videos ADD COLUMN {col} {ddl}")
            db.commit()
        except Exception:  # noqa: BLE001  (pas le droit d'altérer : la migration Supabase s'en charge)
            db.conn.rollback()


def _columns(db) -> set[str]:
    if getattr(db, "kind", "") == "sqlite":
        return {r["name"] for r in db.query("PRAGMA table_info(ui_videos)")}
    return {r["column_name"] for r in db.query(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'ui_videos'")}


# ------------------------------------------------------------------ storyboard : validation
def _num(v, default: float, lo: float, hi: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = default
    return max(lo, min(hi, x))


def _txt(v, limit: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:limit]


def validate(sb: dict) -> dict:
    """Storyboard propre et sûr pour le moteur : types connus, champs bornés, durées réalistes."""
    fmt = sb.get("format") if sb.get("format") in FORMATS else "16:9"
    music = sb.get("music") if sb.get("music") in MUSIQUES else "none"
    scenes = []
    for raw in (sb.get("scenes") or [])[:MAX_SCENES]:
        kind = raw.get("type")
        if kind not in SCENES:
            continue
        s: dict = {"type": kind, "duration": round(_num(raw.get("duration"), 3.5, 1.5, 10), 2),
                   "transition": raw.get("transition") if raw.get("transition") in TRANSITIONS else "fade"}
        for key, _label, kind_f in SCENES[kind][1]:
            v = raw.get(key)
            if kind_f == "lines":
                items = v if isinstance(v, list) else str(v or "").splitlines()
                s[key] = [_txt(x, 80) for x in items if _txt(x, 80)][:MAX_LINES.get(kind, 5)]
            elif kind_f in CHOICES:
                if v in CHOICES[kind_f]:
                    s[key] = v
            elif kind_f == "image":
                if v:
                    s[key] = str(v)[:500]
            elif v not in (None, ""):
                s[key] = _txt(v, 220)
        if kind == "stat":
            s["value"] = re.sub(r"[^0-9.,]", "", str(s.get("value", ""))) or "0"
            s.setdefault("label", "")
        if kind == "title":
            s.setdefault("text", "FLUGIA")
        if kind == "list":
            s.setdefault("title", "")
            s.setdefault("items", [])
        if kind == "quote":
            s.setdefault("text", "")
        if kind == "screenshot" and not s.get("image"):
            continue  # une capture sans image n'est pas rendable
        if kind == "compare" and not (s.get("before") and s.get("after")):
            continue
        if kind == "bars":
            s["items"] = [x for x in s.get("items", []) if BAR_RE.match(x)]
        if kind == "prompt":
            s["text"] = _txt(s.get("text"), 90) or "Que puis-je faire pour vous ?"
        if kind == "cards":
            s.setdefault("tone", "dark")
        if kind in MIN_LINES and len(s.get("items") or []) < MIN_LINES[kind]:
            continue  # pas assez d'éléments pour animer la scène
        scenes.append(s)
    return {"title": _txt(sb.get("title"), 120), "format": fmt, "fps": 30, "music": music,
            "musicVolume": round(_num(sb.get("musicVolume"), 0.55, 0, 1), 2), "scenes": scenes}


def total_seconds(sb: dict) -> float:
    scenes = sb.get("scenes") or []
    tr = {"cut": 0, "flash": 0.33, "fade": 0.5, "slide": 0.5}
    return round(sum(s.get("duration", 3) for s in scenes) - sum(tr.get(s.get("transition", "fade"), 0.5) for s in scenes[:-1]), 1)


# ------------------------------------------------------------------ storyboard : génération par Claude
SYSTEM = """Tu es réalisateur de vidéos produit pour FLUGIA, une entreprise belge (Bruxelles) qui propose des « AI Co-Workers » : \
des collaborateurs IA pour PME, commerces et indépendants (marketing, service client, ventes, RH, finance, juridique), \
sous contrôle humain, conformes au RGPD et à l'AI Act, avec un essai gratuit de 15 jours. Écris toujours FLUGIA en capitales.

Tu composes le storyboard d'une courte vidéo animée à partir de scènes prédéfinies (le moteur les anime aux couleurs de \
FLUGIA) :
- title : sur-titre court + titre (6 à 9 mots, *mots* entre astérisques = mis en couleur, un seul groupe par titre) + sous-titre ;
- screenshot : une capture du produit fournie par l'équipe, animée dans un cadre (navigateur ou téléphone), avec un titre \
court et une légende ; n'utilise que les captures listées dans le brief, par leur identifiant exact ;
- stat : un chiffre clé qui se déroule (valeur en chiffres uniquement, unité à part) + libellé ; n'invente jamais de chiffre : \
utilise seulement ceux du brief ;
- list : un titre + 3 à 4 éléments très courts (3 à 6 mots) ;
- quote : une citation client fournie dans le brief (jamais inventée) ;
- outro : clôture avec le logo, une signature et un appel à l'action.

Scènes « signature », plus spectaculaires (animations de la bibliothèque video-shotcraft) — 1 à 3 par vidéo, aux moments \
forts, jamais deux d'affilée :
- brand : ouverture de marque (réticule tracé, FLUGIA lettre par lettre, accroche courte tapée à la machine) ; idéale en \
première scène d'une vidéo de lancement, 3 à 3,5 s ; name vide = FLUGIA ;
- prompt : une demande tapée dans une barre de saisie en verre (« text » : phrase à l'impératif, ≤ 60 caractères, ce qu'un \
client demanderait à son AI Co-Worker) + label (nom du Co-Worker) ; 3 à 4 s ;
- bars : 2 à 8 barres « Libellé : valeur » qui montent en cascade ; uniquement avec les chiffres du brief ;
- compare : avant / après sur deux captures du brief (before, after) avec étiquettes ; 4 à 5 s ;
- cards : 2 à 6 cartes « Titre — texte court » distribuées comme un jeu de cartes (fonctions, offres, étapes) ; 4 à 5 s ;
- hub : la pièce FLUGIA au centre reliée à 3 à 8 outils ou partenaires cités dans le brief (jamais inventés) ; 4 à 5 s.

Règles de mise en scène (méthode video-shotcraft) :
1. Courbe d'énergie : ouverture calme et claire → scènes de démonstration alternées avec des respirations → clôture forte. \
Termine toujours par une scène outro.
2. Une idée par scène, un seul mouvement principal par scène ; ne répète pas deux fois le même type de scène d'affilée \
(sauf deux captures d'écran distinctes) et ne répète jamais le même message.
3. Laisse respirer : 2,5 à 4 s par scène de texte, 3,5 à 5 s par capture, 3 s minimum pour l'outro (le logo doit rester \
immobile au moins 1 s).
4. Textes à l'écran très courts et concrets (bénéfice client, pas de jargon), dans la langue demandée.
5. Transitions sobres : « fade » par défaut ; « flash » au plus deux fois pour un moment fort ; « slide » pour enchaîner \
des démonstrations ; « cut » seulement si le rythme est rapide.
6. Respecte la durée totale visée (à ±10 %) : la durée d'une transition se chevauche avec la scène suivante (0,5 s).
7. Le format vertical (9:16) demande des titres plus courts et des captures en cadre téléphone ou navigateur."""

TOOL = {
    "name": "storyboard",
    "description": "Storyboard complet de la vidéo.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Titre interne de la vidéo"},
            "music": {"type": "string", "enum": list(MUSIQUES)},
            "scenes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": list(SCENES)},
                        "duration": {"type": "number", "description": "secondes"},
                        "transition": {"type": "string", "enum": list(TRANSITIONS)},
                        "kicker": {"type": "string"}, "text": {"type": "string"}, "sub": {"type": "string"},
                        "tone": {"type": "string", "enum": list(CHOICES["tone"])},
                        "image": {"type": "string", "description": "identifiant exact d'une capture du brief"},
                        "title": {"type": "string"}, "caption": {"type": "string"},
                        "move": {"type": "string", "enum": list(CHOICES["move"])},
                        "frame": {"type": "string", "enum": list(CHOICES["frame"])},
                        "value": {"type": "string"}, "prefix": {"type": "string"}, "suffix": {"type": "string"},
                        "label": {"type": "string"},
                        "items": {"type": "array", "items": {"type": "string"}},
                        "author": {"type": "string"}, "role": {"type": "string"},
                        "tagline": {"type": "string"}, "cta": {"type": "string"},
                        "name": {"type": "string"}, "center": {"type": "string"},
                        "before": {"type": "string", "description": "identifiant exact d'une capture du brief (état avant)"},
                        "after": {"type": "string", "description": "identifiant exact d'une capture du brief (état après)"},
                        "beforeLabel": {"type": "string"}, "afterLabel": {"type": "string"},
                    },
                    "required": ["type", "duration"],
                },
            },
            "notes": {"type": "string", "description": "2 ou 3 phrases : intention et choix de mise en scène"},
        },
        "required": ["title", "scenes"],
    },
}


def image_fields(kind: str | None) -> list[str]:
    """Champs « capture » d'un type de scène (screenshot : image ; compare : before, after)."""
    return [k for k, _l, f in SCENES.get(kind or "", ("", []))[1] if f == "image"]


def brief_prompt(brief: dict) -> str:
    caps = brief.get("captures") or []
    lines = [
        f"Objectif de la vidéo : {brief.get('objectif') or '—'}",
        f"Public visé : {brief.get('public') or '—'}",
        f"Message principal : {brief.get('message') or '—'}",
        f"Points à montrer : {brief.get('points') or '—'}",
        f"Chiffres utilisables (seuls autorisés) : {brief.get('chiffres') or 'aucun'}",
        f"Citation client (seule autorisée) : {brief.get('citation') or 'aucune'}",
        f"Appel à l'action : {brief.get('cta') or 'Essai gratuit 15 jours · flugia.com'}",
        f"Format : {brief.get('format', '16:9')} ({FORMATS.get(brief.get('format', '16:9'), '')})",
        f"Durée totale visée : {brief.get('duree', 30)} secondes",
        f"Ton : {brief.get('ton') or 'professionnel et chaleureux'}",
        f"Langue des textes à l'écran : {brief.get('langue') or 'français'}",
        f"Musique souhaitée : {brief.get('musique') or 'au choix parmi la liste'}",
        "Captures du produit disponibles :" + ("" if caps else " aucune (n'utilise pas de scène screenshot)"),
    ]
    for c in caps:
        lines.append(f"- identifiant « {c['ref']} » : {c.get('description') or c.get('nom') or 'capture du produit'}")
    return "\n".join(lines)


def generate_storyboard(brief: dict, api_key: str | None = None, log: Callable[[str], None] = print) -> dict:
    from .presse import _client, _tool_call

    log("Composition du storyboard…")
    data = _tool_call(_client(api_key), SYSTEM, brief_prompt(brief), TOOL, max_tokens=8000)
    allowed = {c["ref"] for c in brief.get("captures") or []}
    data["scenes"] = [s for s in data.get("scenes") or [] if all(s.get(k) in allowed for k in image_fields(s.get("type")))]
    data["format"] = brief.get("format", "16:9")
    if brief.get("musique") in MUSIQUES:
        data["music"] = brief["musique"]
    sb = validate(data)
    sb["notes"] = _txt(data.get("notes"), 600)
    log(f"Storyboard prêt : {len(sb['scenes'])} scènes, {total_seconds(sb)} s")
    return sb


# ------------------------------------------------------------------ stockage (Supabase Storage ou dossier local)
class Storage:
    """Fichiers de la vidéo : captures d'entrée (inputs/<id>/…) et vidéo rendue (outputs/<id>.mp4)."""

    def __init__(self, url: str | None = None, key: str | None = None, bucket: str = BUCKET):
        self.url = (url or "").rstrip("/")
        self.key = key or ""
        self.bucket = bucket
        self.remote = bool(self.url and self.key)

    @classmethod
    def from_secrets(cls, get: Callable[[str], str | None]) -> "Storage":
        return cls(get("SUPABASE_URL"), get("SUPABASE_SERVICE_ROLE_KEY"))

    def _h(self, extra: dict | None = None) -> dict:
        return {"Authorization": f"Bearer {self.key}", "apikey": self.key, **(extra or {})}

    def upload(self, path: str, data: bytes, content_type: str | None = None) -> str:
        ctype = content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
        if not self.remote:
            dest = LOCAL_STORE / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return path
        r = requests.post(f"{self.url}/storage/v1/object/{self.bucket}/{path}", data=data,
                          headers=self._h({"Content-Type": ctype, "x-upsert": "true"}), timeout=300)
        if r.status_code >= 300:
            raise RuntimeError(f"Envoi vers Supabase Storage impossible ({r.status_code}) : {r.text[:200]}")
        return path

    def download(self, path: str) -> bytes:
        if not self.remote:
            return (LOCAL_STORE / path).read_bytes()
        r = requests.get(f"{self.url}/storage/v1/object/{self.bucket}/{path}", headers=self._h(), timeout=300)
        r.raise_for_status()
        return r.content

    def signed_url(self, path: str, seconds: int = 3600) -> str | None:
        if not self.remote:
            p = LOCAL_STORE / path
            return str(p) if p.exists() else None
        r = requests.post(f"{self.url}/storage/v1/object/sign/{self.bucket}/{path}", json={"expiresIn": seconds},
                          headers=self._h(), timeout=30)
        if r.status_code >= 300:
            return None
        signed = r.json().get("signedURL") or r.json().get("signedUrl")
        return f"{self.url}/storage/v1{signed}" if signed and signed.startswith("/") else signed

    def remove(self, paths: list[str]) -> None:
        if not paths:
            return
        if not self.remote:
            for p in paths:
                (LOCAL_STORE / p).unlink(missing_ok=True)
            return
        requests.delete(f"{self.url}/storage/v1/object/{self.bucket}", json={"prefixes": paths}, headers=self._h(), timeout=60)


# ------------------------------------------------------------------ base : vidéos
def create(db, titre: str, brief: dict, storyboard: dict | None, owner: str | None, mode: str = "studio",
           agent: dict | None = None) -> str:
    vid = uuid.uuid4().hex[:12]
    t = now()
    db.execute("INSERT INTO ui_videos (id, cree_le, maj_le, cree_par, titre, format, brief, storyboard, statut, mode, agent) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'brouillon', ?, ?)",
               (vid, t, t, owner, titre[:120] or "Nouvelle vidéo", brief.get("format", "16:9"),
                json.dumps(brief, ensure_ascii=False), json.dumps(storyboard, ensure_ascii=False) if storyboard else None,
                mode if mode in MODES else "studio", json.dumps(agent, ensure_ascii=False) if agent else None))
    db.commit()
    return vid


def save(db, vid: str, **fields) -> None:
    if not fields:
        return
    for k in ("brief", "storyboard", "agent"):
        if k in fields and not isinstance(fields[k], (str, type(None))):
            fields[k] = json.dumps(fields[k], ensure_ascii=False)
    fields["maj_le"] = now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    db.execute(f"UPDATE ui_videos SET {cols} WHERE id = ?", (*fields.values(), vid))
    db.commit()


def get(db, vid: str) -> dict | None:
    rows = db.query("SELECT * FROM ui_videos WHERE id = ?", (vid,))
    return _decode(rows[0]) if rows else None


def listing(db) -> list[dict]:
    return [_decode(r) for r in db.query("SELECT * FROM ui_videos ORDER BY cree_le DESC")]


def _decode(r: dict) -> dict:
    for k in ("brief", "storyboard", "agent"):
        try:
            r[k] = json.loads(r[k]) if r.get(k) else ({} if k in ("brief", "agent") else None)
        except ValueError:
            r[k] = {} if k in ("brief", "agent") else None
    r["mode"] = r.get("mode") or "studio"
    return r


def delete(db, storage: Storage, vid: str) -> None:
    v = get(db, vid)
    if v:
        paths = [c["path"] for c in (v["brief"] or {}).get("captures", []) if c.get("path")]
        if v.get("fichier"):
            paths.append(v["fichier"])
        if (v.get("agent") or {}).get("projet"):
            paths.append(v["agent"]["projet"])
        try:
            storage.remove(paths)
        except Exception:  # noqa: BLE001  (fichiers déjà absents)
            pass
    db.execute("DELETE FROM ui_videos WHERE id = ?", (vid,))
    db.commit()


def queue(db, vid: str) -> None:
    save(db, vid, statut="en_file", erreur=None, demande_le=now())


# ------------------------------------------------------------------ déclenchement du rendu (GitHub Actions)
def dispatch(token: str | None, repo: str | None, ref: str | None, vid: str, workflow: str = "video.yml",
             extra: dict | None = None) -> bool:
    """Lance un workflow GitHub (video.yml : rendu studio ; video-agent.yml : réalisateur IA). Sans jeton : False."""
    if not (token and repo):
        return False
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches",
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                      json={"ref": ref or "main", "inputs": {"video_id": vid, **(extra or {})}}, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f"Lancement du rendu sur GitHub impossible ({r.status_code}) : {r.text[:200]}")
    return True


# ------------------------------------------------------------------ rendu (exécuté par GitHub Actions ou en local)
def _props_for_render(sb: dict, captures: dict[str, str], storage: Storage, workdir: Path) -> dict:
    """Remplace les identifiants de captures par des URL lisibles par le moteur (lien signé ou fichier copié)."""
    props = json.loads(json.dumps(sb))
    inputs = VIDEO_DIR / "public" / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    for s in props["scenes"]:
        for field in image_fields(s["type"]):
            path = captures.get(s[field], s[field])
            if storage.remote:
                url = storage.signed_url(path, 3 * 3600)
                if not url:
                    raise RuntimeError(f"Capture introuvable dans le stockage : {path}")
                s[field] = url
            else:
                src = LOCAL_STORE / path
                dest = inputs / f"{workdir.name}-{src.name}"
                shutil.copyfile(src, dest)
                s[field] = f"inputs/{dest.name}"
    return props


def _ensure_music(music: str, log) -> None:
    if not music or music == "none":
        return
    dest = VIDEO_DIR / "public" / "music" / f"{music}.mp3"
    if dest.exists():
        return
    url = MUSIQUES.get(music, (None, None))[1]
    if not url:
        raise RuntimeError(f"Musique inconnue : {music}")
    log(f"Téléchargement de la musique « {music} »…")
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = requests.get(url, timeout=120, headers={"User-Agent": "Mozilla/5.0 (FLUGIA video renderer)"})
    r.raise_for_status()
    dest.write_bytes(r.content)


def render_one(db, storage: Storage, vid: str, log: Callable[[str], None] = print, browser: str | None = None) -> str:
    """Rend une vidéo et la dépose dans le stockage. Retourne le chemin du fichier rendu."""
    v = get(db, vid)
    if not v or not v.get("storyboard"):
        raise RuntimeError("Vidéo ou storyboard introuvable")
    save(db, vid, statut="rendu", erreur=None)
    work = VIDEO_DIR / "out" / vid
    work.mkdir(parents=True, exist_ok=True)
    try:
        sb = validate(v["storyboard"])
        if not sb["scenes"]:
            raise RuntimeError("Le storyboard ne contient aucune scène rendable")
        captures = {c["ref"]: c["path"] for c in (v["brief"] or {}).get("captures", []) if c.get("ref") and c.get("path")}
        props = _props_for_render(sb, captures, storage, work)
        _ensure_music(props.get("music"), log)
        (work / "props.json").write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
        out = work / f"{vid}.mp4"
        cmd = ["npx", "remotion", "render", "src/index.ts", "FlugiaVideo", str(out), f"--props={work / 'props.json'}",
               "--log=error"]
        if browser or os.environ.get("REMOTION_BROWSER"):
            cmd.append(f"--browser-executable={browser or os.environ['REMOTION_BROWSER']}")
        log(f"Rendu de « {v['titre']} » ({len(sb['scenes'])} scènes, {total_seconds(sb)} s, {sb['format']})…")
        proc = subprocess.run(cmd, cwd=VIDEO_DIR, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0 or not out.exists():
            raise RuntimeError("Rendu Remotion en échec : " + (proc.stderr or proc.stdout or "")[-800:])
        dest = storage.upload(f"outputs/{vid}.mp4", out.read_bytes(), "video/mp4")
        save(db, vid, statut="pret", fichier=dest, duree=total_seconds(sb), rendu_le=now())
        log(f"Vidéo prête : {dest} ({out.stat().st_size // 1024} Ko)")
        return dest
    except Exception as exc:
        save(db, vid, statut="erreur", erreur=str(exc)[:1500])
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for f in (VIDEO_DIR / "public" / "inputs").glob(f"{work.name}-*"):
            f.unlink(missing_ok=True)


def render_pending(db, storage: Storage, only: str | None = None, log: Callable[[str], None] = print) -> int:
    """Rend toutes les vidéos en attente (ou seulement `only`). Retourne le nombre de vidéos rendues."""
    init(db)
    if only:
        if not re.fullmatch(r"[0-9a-f]{12}", only):
            raise ValueError("Identifiant de vidéo invalide")
        ids = [only]
    else:
        ids = [r["id"] for r in db.query("SELECT id FROM ui_videos WHERE statut = 'en_file' ORDER BY demande_le")]
    done = 0
    for vid in ids:
        try:
            render_one(db, storage, vid, log)
            done += 1
        except Exception as exc:  # noqa: BLE001  (une vidéo en échec ne bloque pas les suivantes)
            log(f"Échec du rendu {vid} : {exc}")
    return done
