"""Relations presse : veille de l'actualité IA dans le monde, sujets notés pour la presse belge,
deux prises de position opposées par sujet, puis communiqué de presse d'une page A4.

Étapes :
  1. collecte   : GDELT, Google Actualités et flux RSS de médias (config/presse.yaml) -> ui_presse_articles ;
  2. notation   : Claude regroupe les articles récents en sujets et les note sur 100 -> ui_presse_sujets ;
  3. positions  : à la demande, deux positions tranchées et opposées pour le CEO ;
  4. communiqué : à la demande, communiqué de presse (FR, NL ou EN) qui respecte les codes du genre.

Les tables portent le préfixe « ui_ » : l'interface peut ainsi les mettre à jour (bouton « Lancer la veille »,
sélection des sujets, positions, communiqués) avec le même utilisateur de base que pour les autres réglages.
Le porte-parole et le contact presse se renseignent dans Paramétrages > Relations presse.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus, urlsplit, urlunsplit

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "presse.yaml"
MODEL = os.environ.get("PRESSE_MODEL", "claude-opus-5-5")
UA = {"User-Agent": "Mozilla/5.0 (compatible; FLUGIA-veille-presse/1.0)"}
TIMEOUT = 25
GDELT_PAUSE = 6  # secondes entre deux requêtes GDELT

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ui_presse_articles (
        id TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        titre TEXT NOT NULL,
        source TEXT,
        langue TEXT,
        pays TEXT,
        publie_le TEXT,
        extrait TEXT,
        origine TEXT,
        collecte_le TEXT NOT NULL,
        sujet_id TEXT,
        mots_cles TEXT,
        auteur TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_presse_sujets (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
        maj_le TEXT NOT NULL,
        titre TEXT NOT NULL,
        resume TEXT,
        score DOUBLE PRECISION,
        details TEXT,
        statut TEXT NOT NULL DEFAULT 'nouveau',
        positions TEXT,
        position_choisie INTEGER,
        communiques TEXT,
        decide_par TEXT,
        decide_le TEXT
    )""",
]

# Grille de notation (4 critères sur 25 = note sur 100)
CRITERES = {
    "actualite": ("Actualité", "Fraîcheur et fenêtre médiatique : le sujet est-il en train de monter, va-t-il être repris dans les 72 h ?"),
    "interet_belge": ("Intérêt pour la Belgique", "Impact ou résonance pour les lecteurs belges (emploi, entreprises, PME, régulation européenne, langues, institutions à Bruxelles)."),
    "potentiel_debat": ("Potentiel de débat", "Le sujet divise-t-il ? Peut-on y défendre une position tranchée qui fera réagir ?"),
    "legitimite": ("Légitimité de FLUGIA", "Le CEO d'une entreprise belge de collaborateurs IA pour PME est-il crédible pour en parler ?"),
}
STATUTS = {"nouveau": "Nouveau", "selectionne": "Sélectionné", "ecarte": "Écarté", "position": "Position choisie", "communique": "Communiqué rédigé",
           "envoye": "Envoyé", "archive": "Archivé"}
CLOS = ("envoye", "archive")  # communiqués terminés : retirés des listes de travail, restaurables
LANGUES = {"fr": "Français", "nl": "Néerlandais", "en": "Anglais"}

# Valeurs par défaut ; le nom du porte-parole et le contact presse se saisissent dans Paramétrages.
DEFAULT_PARAMS = {
    "presse.porte_parole": "Pierre van Steenberghe",
    "presse.fonction": "CEO FLUGIA",
    "presse.contact_nom": "Pierre van Steenberghe",
    "presse.contact_fonction": "CEO FLUGIA",
    "presse.contact_email": os.environ.get("PRESSE_CONTACT_EMAIL", ""),
    "presse.contact_tel": os.environ.get("PRESSE_CONTACT_TEL", ""),
    "presse.ville": "Bruxelles",
    # Bas de communiqué par défaut : biographie du porte-parole (FLUGIA n'est pas mise en avant)
    "presse.bio": (
        "Passionné par les nouvelles technologies et expert de l'intelligence artificielle, Pierre van Steenberghe a pour "
        "objectif de redynamiser l'économie européenne en rendant chaque entreprise plus efficiente, plus performante et plus "
        "compétitive. Il dirige FLUGIA, entreprise technologique européenne basée à Bruxelles. flugia.com"
    ),
    "presse.bio_nl": (
        "Pierre van Steenberghe is gepassioneerd door nieuwe technologieën en expert in artificiële intelligentie. Zijn doel: "
        "de Europese economie nieuw leven inblazen door elk bedrijf efficiënter, performanter en competitiever te maken. Hij is "
        "Hij leidt FLUGIA, een Europees technologiebedrijf gevestigd in Brussel. flugia.com"
    ),
    "presse.bio_en": (
        "Passionate about new technologies and an expert in artificial intelligence, Pierre van Steenberghe aims to re-energise "
        "the European economy by making every business more efficient, more productive and more competitive. He leads "
        "FLUGIA, a European technology company based in Brussels. flugia.com"
    ),
    # Quand l'option « Mettre en avant FLUGIA » est activée
    "presse.a_propos": (
        "FLUGIA est une entreprise technologique européenne (Bruxelles) qui réinvente la façon dont les entreprises travaillent "
        "avec l'intelligence artificielle. Sa plateforme unique permet à chaque organisation, quelle que soit sa taille, "
        "d'activer l'IA dans tous ses départements grâce à des collaborateurs IA prêts à l'emploi, sous contrôle humain et "
        "conformes au RGPD et à l'AI Act. flugia.com"
    ),
    "presse.a_propos_nl": (
        "FLUGIA is een Europees technologiebedrijf (Brussel) dat de manier waarop bedrijven met artificiële intelligentie werken "
        "opnieuw uitvindt. Met zijn uniek platform kan elke organisatie, ongeacht haar omvang, AI inzetten in al haar afdelingen "
        "dankzij kant-en-klare AI-medewerkers, onder menselijk toezicht en conform de AVG en de AI Act. flugia.com"
    ),
    "presse.a_propos_en": (
        "FLUGIA is a European technology company (Brussels) reinventing the way businesses work with artificial intelligence. "
        "Its unique platform enables every organisation, whatever its size, to activate AI across all its departments with "
        "ready-to-use AI co-workers, under human oversight and compliant with the GDPR and the EU AI Act. flugia.com"
    ),
}


# ------------------------------------------------------------------ outils
def config() -> dict:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : les tables existent déjà)
        db.conn.rollback()
    try:  # colonne ajoutée après la première version (signature de l'article)
        cols = {r.get("column_name") or r.get("name") for r in (
            db.query("SELECT column_name FROM information_schema.columns WHERE table_name = 'ui_presse_articles'")
            if db.kind == "postgres" else db.query("PRAGMA table_info(ui_presse_articles)"))}
        if "auteur" not in cols:
            db.execute("ALTER TABLE ui_presse_articles ADD COLUMN auteur TEXT")
            db.commit()
    except Exception:  # noqa: BLE001
        db.conn.rollback()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_url(url: str) -> str:
    """URL sans paramètres de suivi (utm_*, fbclid…) ni fragment, pour dédoublonner."""
    parts = urlsplit(url.strip())
    query = "&".join(p for p in parts.query.split("&") if p and not re.match(r"(utm_|fbclid|gclid|ocid|cmp|xtor)", p, re.I))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower().removeprefix("www."), parts.path.rstrip("/"), query, ""))


def title_key(title: str) -> str:
    t = re.sub(r"\s+[-–|]\s+[^-–|]{2,60}$", "", title.lower())  # « Titre - Nom du média »
    return re.sub(r"[^a-z0-9à-ÿ]+", " ", t).strip()


def strip_tags(text: str | None) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def _date(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", value):  # GDELT
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).isoformat()
        if re.match(r"\d{4}-\d{2}-\d{2}", value):
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
        return parsedate_to_datetime(value).astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, IndexError):
        return None


def article(url, titre, source, langue=None, pays=None, publie_le=None, extrait=None, origine="", auteur=None) -> dict | None:
    titre = strip_tags(titre)
    if not url or not titre:
        return None
    return {"id": hashlib.sha1(clean_url(url).encode()).hexdigest()[:16], "url": url.strip(), "titre": titre[:400],
            "source": (source or urlsplit(url).netloc.removeprefix("www."))[:120], "langue": (langue or "")[:8],
            "pays": (pays or "")[:40], "publie_le": _date(publie_le), "extrait": strip_tags(extrait)[:600], "origine": origine,
            "auteur": clean_author(auteur)}


def clean_author(value: str | None) -> str | None:
    """« rtbf.info@rtbf.be (Marc Sirlereau) » -> « Marc Sirlereau » ; « Par Jean Dupont » -> « Jean Dupont »."""
    if not value:
        return None
    v = strip_tags(value)
    m = re.search(r"\(([^)]+)\)", v)
    if m and "@" in v:
        v = m.group(1)
    v = re.sub(r"^(par|door|by)\s+", "", v.strip(), flags=re.I)
    v = re.sub(r"\s+", " ", v).strip(" ,;-")
    return v[:160] or None


# ------------------------------------------------------------------ 1. collecte
def fetch_gdelt(query: str, periode: str = "2d", maxrecords: int = 75) -> list[dict]:
    url = ("https://api.gdeltproject.org/api/v2/doc/doc?format=json&mode=artlist&sort=datedesc"
           f"&maxrecords={maxrecords}&timespan={periode}&query={quote_plus(query)}")
    resp = requests.get(url, headers=UA, timeout=TIMEOUT)
    if resp.status_code == 429:  # GDELT : une requête toutes les 5 secondes maximum
        time.sleep(GDELT_PAUSE * 2)
        resp = requests.get(url, headers=UA, timeout=TIMEOUT)
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError:  # GDELT répond en texte quand la requête est invalide ou trop fréquente
        return []
    out = []
    for a in data.get("articles", []):
        art = article(a.get("url"), a.get("title"), a.get("domain"), (a.get("language") or "")[:2].lower(),
                      a.get("sourcecountry"), a.get("seendate"), None, "gdelt")
        if art:
            out.append(art)
    return out


def parse_feed(xml_text, source: str = "", langue: str = "", pays: str = "", origine: str = "rss") -> list[dict]:
    """Flux RSS 2.0 ou Atom."""
    try:
        root = ET.fromstring(xml_text.encode() if isinstance(xml_text, str) else xml_text)
    except ET.ParseError:
        return []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for it in root.iter("item"):
        src_el = it.find("source")
        src = (src_el.text if src_el is not None and src_el.text else source)
        title = it.findtext("title") or ""
        if origine == "google_news" and src and title.endswith(f" - {src}"):
            title = title[: -len(src) - 3]
        art = article(it.findtext("link"), title, src, langue, pays, it.findtext("pubDate"), it.findtext("description"), origine,
                      it.findtext("{http://purl.org/dc/elements/1.1/}creator") or it.findtext("author"))
        if art:
            out.append(art)
    for it in root.iter("{http://www.w3.org/2005/Atom}entry"):
        link = it.find("a:link[@rel='alternate']", ns)
        if link is None:
            link = it.find("a:link", ns)
        art = article(link.get("href") if link is not None else None, it.findtext("a:title", "", ns), source, langue, pays,
                      it.findtext("a:published", None, ns) or it.findtext("a:updated", None, ns),
                      it.findtext("a:summary", None, ns) or it.findtext("a:content", None, ns), origine,
                      it.findtext("a:author/a:name", None, ns))
        if art:
            out.append(art)
    return out


def fetch_feed(url: str, **kw) -> list[dict]:
    resp = requests.get(url, headers=UA, timeout=TIMEOUT)
    resp.raise_for_status()
    return parse_feed(resp.content, **kw)


def google_news_url(q: str, hl: str = "fr", gl: str = "BE", periode: str = "2d") -> str:
    return f"https://news.google.com/rss/search?q={quote_plus(q + ' when:' + periode)}&hl={hl}&gl={gl}&ceid={gl}:{hl}"


def watched_terms_from(p: dict, cfg: dict) -> list[str]:
    custom = p.get("presse.mots_cles")
    terms = [t.strip() for t in custom.split(",")] if custom else cfg.get("mots_cles", [])
    return [t for t in terms if t]


def watched_terms(db, cfg: dict) -> list[str]:
    from .crunchbase import params

    return watched_terms_from(params(db), cfg)


def match_terms(art: dict, terms: list[str]) -> list[str]:
    text = f" {art['titre']} {art.get('extrait') or ''} ".lower()
    return [t for t in terms if re.search(rf"(?<![\w]){re.escape(t.lower())}(?![\w])", text)]


def collect(db, cfg: dict | None = None, log=print) -> dict:
    """Lit toutes les sources, dédoublonne et enregistre les nouveaux articles. Renvoie un bilan."""
    cfg = cfg or config()
    init(db)
    found, errors = [], []
    g = cfg.get("gdelt", {})
    for i, q in enumerate(g.get("requetes", [])):
        if i:
            time.sleep(GDELT_PAUSE)
        try:
            found += fetch_gdelt(q, g.get("periode", "2d"), g.get("max_par_requete", 75))
        except Exception as e:  # noqa: BLE001  (une source en panne ne bloque pas les autres)
            errors.append(f"GDELT : {type(e).__name__}")
    for s in cfg.get("google_news", []):
        try:
            found += fetch_feed(google_news_url(s["q"], s.get("hl", "fr"), s.get("gl", "BE")), langue=s.get("hl", ""),
                                pays=s.get("gl", ""), origine="google_news")
        except Exception as e:  # noqa: BLE001
            errors.append(f"Google Actualités « {s['q']} » : {type(e).__name__}")
    for s in cfg.get("rss", []):
        try:
            found += fetch_feed(s["url"], source=s["nom"], langue=s.get("langue", ""), pays=s.get("pays", ""))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{s['nom']} : {type(e).__name__}")
    for s in cfg.get("medias", []):  # médias belges et français qui signent leurs articles (fichier presse)
        try:
            found += fetch_feed(s["url"], source=s["nom"], langue=s.get("langue", ""), pays=s.get("pays", ""), origine="media")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{s['nom']} : {type(e).__name__}")

    known_ids = {r["id"] for r in db.query("SELECT id FROM ui_presse_articles")}
    since = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    known_titles = {title_key(r["titre"]) for r in db.query("SELECT titre FROM ui_presse_articles WHERE collecte_le >= ?", (since,))}
    terms = watched_terms(db, cfg)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
    new, stamp = [], now_iso()
    for a in found:
        tk = title_key(a["titre"])
        if a["id"] in known_ids or tk in known_titles or (a["publie_le"] and a["publie_le"] < cutoff):
            continue
        known_ids.add(a["id"])
        known_titles.add(tk)
        a["mots_cles"] = ", ".join(match_terms(a, terms))
        new.append(a)
    db.executemany(
        "INSERT INTO ui_presse_articles (id, url, titre, source, langue, pays, publie_le, extrait, origine, collecte_le, mots_cles, auteur) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(a["id"], a["url"], a["titre"], a["source"], a["langue"], a["pays"], a["publie_le"], a["extrait"], a["origine"], stamp,
          a["mots_cles"], a.get("auteur")) for a in new])
    db.commit()
    log(f"Veille presse : {len(found)} articles lus, {len(new)} nouveaux" + (f" ({len(errors)} source(s) en erreur)" if errors else ""))
    return {"lus": len(found), "nouveaux": len(new), "erreurs": errors}


# ------------------------------------------------------------------ appels à Claude
def _client(api_key: str | None = None):
    import anthropic

    return anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()


def _tool_call(client, system: str, prompt: str, tool: dict, max_tokens: int = 16000) -> dict:
    """Réponse structurée : Claude remplit l'outil `tool` (schéma JSON).

    Les modèles récents n'acceptent pas toujours un outil imposé (tool_choice « tool »/« any ») : on laisse le choix
    automatique avec une consigne explicite, on relance une fois si besoin, puis on lit un éventuel JSON dans le texte."""
    system = f"{system}\nTu dois répondre en appelant l'outil « {tool['name']} » (et rien d'autre)."
    messages = [{"role": "user", "content": prompt}]
    for attempt in range(2):
        resp = client.messages.create(model=MODEL, max_tokens=max_tokens, system=system, tools=[tool],
                                      tool_choice={"type": "auto"}, messages=messages)
        text = ""
        for block in resp.content:
            if getattr(block, "type", "") == "tool_use" and getattr(block, "name", tool["name"]) == tool["name"]:
                return block.input
            if getattr(block, "type", "") == "text":
                text += block.text
        found = _json_in(text)
        if found is not None:
            return found
        if attempt == 0:  # relance : on rappelle d'utiliser l'outil
            messages = messages + [{"role": "assistant", "content": text or "…"},
                                   {"role": "user", "content": f"Appelle maintenant l'outil « {tool['name']} » avec ta réponse complète."}]
    raise RuntimeError("Réponse de l'IA inattendue (aucune donnée structurée).")


def _json_in(text: str) -> dict | None:
    """Objet JSON contenu dans une réponse texte (bloc ```json``` ou accolades), sinon None."""
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


FLUGIA = ("FLUGIA est une entreprise belge (Bruxelles) qui développe des « AI Co-Workers » : des collaborateurs IA connectés aux "
          "outils des PME, commerces et indépendants (marketing, service client, ventes, RH, finance, juridique), sous contrôle humain, "
          "conformes au RGPD et à l'AI Act. Son CEO veut devenir une voix experte de l'IA dans la presse belge et européenne.")


def speaker_context(p: dict) -> str:
    return (f"Porte-parole : {p['presse.porte_parole']}, {p['presse.fonction']}. FLUGIA est une entreprise belge (Bruxelles) "
            "de collaborateurs IA pour les PME. Il intervient dans les médias en son nom, comme expert de l'IA en Belgique et en "
            "Europe ; l'objectif est d'être repris par les journalistes, pas de vendre FLUGIA.")


# ------------------------------------------------------------------ 2. notation des sujets
SCORE_TOOL = {
    "name": "enregistrer_sujets",
    "description": "Enregistre les sujets d'actualité identifiés, notés pour une prise de parole du CEO de FLUGIA dans la presse belge.",
    "input_schema": {
        "type": "object",
        "properties": {"sujets": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "sujet_existant_id": {"type": "string", "description": "id d'un sujet déjà connu si les articles s'y rattachent, sinon vide"},
                "titre": {"type": "string", "description": "Titre du sujet en français, factuel, 15 mots maximum"},
                "resume": {"type": "string", "description": "Ce qui s'est passé, en 2 ou 3 phrases factuelles (qui, quoi, où, quand)"},
                "pourquoi_maintenant": {"type": "string", "description": "Pourquoi intervenir maintenant (1 phrase)"},
                "angle_belge": {"type": "string", "description": "Angle pour la presse belge : ce que cela change pour la Belgique / ses entreprises (1-2 phrases)"},
                "question_debat": {"type": "string", "description": "La question qui divise, formulée pour un débat (1 phrase se terminant par ?)"},
                "notes": {"type": "object", "properties": {k: {"type": "integer", "minimum": 0, "maximum": 25} for k in CRITERES},
                          "required": list(CRITERES)},
                "format": {"type": "string", "enum": ["communiqué de réaction", "carte blanche / opinion", "interview / expert", "commentaire court"]},
                "urgence": {"type": "string", "enum": ["24 h", "72 h", "cette semaine"]},
                "medias_cibles": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                "themes": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "article_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["titre", "resume", "pourquoi_maintenant", "angle_belge", "question_debat", "notes", "format", "urgence",
                         "medias_cibles", "article_ids"],
        }}},
        "required": ["sujets"],
    },
}


AI_TERMS = re.compile(r"\b(ia|ai|a\.i\.|intelligence artificielle|artificial intelligence|kunstmatige intelligentie|artificiële intelligentie|"
                      r"künstliche intelligenz|ki|genai|chatgpt|openai|anthropic|claude|gemini|mistral|copilot|llm|agents?|agent ia|"
                      r"ai act|machine learning|automatisation|automation|robot)\b", re.I)


def prefilter(a: dict) -> float:
    """Pré-tri avant l'IA : lien avec l'IA, mots-clés suivis, Belgique/Europe, fraîcheur."""
    text = f"{a['titre']} {a.get('extrait') or ''}"
    pts = 3.0 * bool(AI_TERMS.search(text)) + 2.5 * bool(a.get("mots_cles")) + 1.5 * (a.get("pays") in ("BE", "EU")) \
        + 0.5 * (a.get("pays") in ("FR", "NL", "DE", "LU")) + 0.5 * (a.get("origine") == "rss")
    try:
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(a["publie_le"])).total_seconds() / 3600
        pts += max(0.0, 1.5 - age_h / 32)
    except (TypeError, ValueError, KeyError):
        pass
    return pts


def score_prompt(articles: list[dict], existing: list[dict], cfg: dict, terms: list[str]) -> str:
    lines = [f"{a['id']} | {(a['publie_le'] or '')[:10]} | {a['source']} | {a['pays'] or '?'} | {a['langue'] or '?'} | {a['titre']}"
             + (f" — {a['extrait'][:200]}" if a.get("extrait") and not a["extrait"].startswith(a["titre"][:40]) else "") for a in articles]
    known = "\n".join(f"{s['id']} | {s['titre']}" for s in existing) or "(aucun)"
    grid = "\n".join(f"- {k} (0-25) : {lbl}. {h}" for k, (lbl, h) in CRITERES.items())
    return (
        f"Aujourd'hui : {date.today().isoformat()}.\n\n{FLUGIA}\n\n"
        f"Domaines où FLUGIA est légitime : {'; '.join(cfg.get('expertise', []))}.\n"
        f"Médias belges possibles : {', '.join(cfg.get('medias_belges', []))}.\n"
        f"Mots-clés suivis (bonus si présents) : {', '.join(terms) or '(aucun)'}.\n\n"
        "Mission : à partir des articles ci-dessous (monde entier), identifie les SUJETS sur lesquels le CEO de FLUGIA pourrait "
        "prendre la parole dans la presse belge. Regroupe les articles qui parlent du même fait. Ignore les sujets sans lien avec "
        "l'IA ou le numérique, les simples annonces produit sans enjeu, les faits divers et les sujets où une prise de parole "
        "serait déplacée (drame humain, procès en cours visant des personnes). Garde au maximum 12 sujets, les plus prometteurs.\n"
        "Si des articles se rattachent à un sujet déjà connu, renvoie ce sujet avec son sujet_existant_id (et une note mise à jour).\n\n"
        f"Grille de notation (note totale sur 100) :\n{grid}\n"
        "Sois exigeant : 20+ sur un critère seulement si c'est vraiment le cas. Reste strictement factuel : n'invente rien qui "
        "ne figure pas dans les articles.\n\n"
        f"Sujets déjà connus (7 derniers jours) :\n{known}\n\n"
        f"Articles (id | date | source | pays | langue | titre — extrait) :\n" + "\n".join(lines)
    )


def score(db, client=None, api_key: str | None = None, hours: int = 48, max_articles: int = 250, cfg: dict | None = None, log=print) -> list[dict]:
    """Regroupe les articles récents non rattachés en sujets notés. Renvoie les sujets créés ou mis à jour."""
    cfg = cfg or config()
    init(db)
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    rows = sorted(db.query("SELECT * FROM ui_presse_articles WHERE sujet_id IS NULL AND collecte_le >= ?", (since,)),
                  key=prefilter, reverse=True)[:max_articles]
    if not rows:
        log("Veille presse : aucun nouvel article à analyser")
        return []
    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    existing = db.query("SELECT id, titre FROM ui_presse_sujets WHERE maj_le >= ? ORDER BY maj_le DESC", (week,))[:60]
    terms = watched_terms(db, cfg)
    client = client or _client(api_key)
    out = _tool_call(client, "Tu es directeur des relations presse d'une scale-up tech belge. Tu réponds uniquement via l'outil.",
                     score_prompt(rows, existing, cfg, terms), SCORE_TOOL)
    by_id = {r["id"]: r for r in rows}
    known = {s["id"] for s in existing}
    saved, stamp = [], now_iso()
    for s in out.get("sujets", []):
        ids = [i for i in s.get("article_ids", []) if i in by_id]
        if not ids:
            continue
        notes = {k: max(0, min(25, int((s.get("notes") or {}).get(k, 0)))) for k in CRITERES}
        kw = sorted({t.strip() for i in ids for t in (by_id[i].get("mots_cles") or "").split(",") if t.strip()})
        total = min(100, sum(notes.values()) + (5 if kw else 0))
        details = {k: s.get(k) for k in ("pourquoi_maintenant", "angle_belge", "question_debat", "format", "urgence", "medias_cibles", "themes")}
        details.update(notes=notes, mots_cles=kw, bonus_mots_cles=5 if kw else 0)
        sid = s.get("sujet_existant_id") if s.get("sujet_existant_id") in known else None
        if sid:
            prev = db.query("SELECT details FROM ui_presse_sujets WHERE id = ?", (sid,))[0]
            old_kw = json.loads(prev["details"] or "{}").get("mots_cles", [])
            details["mots_cles"] = sorted(set(old_kw) | set(kw))
            db.execute("UPDATE ui_presse_sujets SET maj_le = ?, titre = ?, resume = ?, score = ?, details = ? WHERE id = ?",
                       (stamp, s["titre"], s["resume"], total, json.dumps(details, ensure_ascii=False), sid))
        else:
            sid = uuid.uuid4().hex[:12]
            db.execute("INSERT INTO ui_presse_sujets (id, cree_le, maj_le, titre, resume, score, details, statut) VALUES (?, ?, ?, ?, ?, ?, ?, 'nouveau')",
                       (sid, stamp, stamp, s["titre"], s["resume"], total, json.dumps(details, ensure_ascii=False)))
        db.executemany("UPDATE ui_presse_articles SET sujet_id = ? WHERE id = ?", [(sid, i) for i in ids])
        saved.append({"id": sid, "titre": s["titre"], "score": total, "nouveau": sid not in known, **details})
    # Articles non retenus : marqués pour ne pas être renvoyés à l'IA
    db.executemany("UPDATE ui_presse_articles SET sujet_id = '-' WHERE id = ? AND sujet_id IS NULL", [(r["id"],) for r in rows])
    db.commit()
    log(f"Veille presse : {len(saved)} sujet(s) notés ({sum(1 for s in saved if s['nouveau'])} nouveaux)")
    return saved


def run(db, api_key: str | None = None, log=print) -> dict:
    """Collecte + notation (veille de 18h et bouton de l'interface)."""
    cfg = config()
    bilan = collect(db, cfg, log=log)
    key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    bilan["sujets"] = score(db, api_key=key, cfg=cfg, log=log) if key else []
    bilan["seuil"] = cfg.get("seuil_alerte", 70)
    return bilan


def alert_text(sujets: list[dict], seuil: int) -> str | None:
    hot = sorted([s for s in sujets if s["nouveau"] and s["score"] >= seuil], key=lambda s: -s["score"])
    if not hot:
        return None
    lines = [f"• *{s['titre']}* — {s['score']:.0f}/100 · à traiter sous {s.get('urgence') or '72 h'}\n   _{s.get('angle_belge') or ''}_" for s in hot[:8]]
    return "\n".join(lines) + "\n\nSélectionnez les sujets dans le Pilotage FLUGIA › Relations presse."


# ------------------------------------------------------------------ 3. deux positions opposées
POSITIONS_TOOL = {
    "name": "proposer_positions",
    "description": "Propose deux prises de position tranchées et opposées pour le CEO de FLUGIA sur le sujet.",
    "input_schema": {"type": "object", "properties": {"positions": {"type": "array", "minItems": 2, "maxItems": 2, "items": {
        "type": "object",
        "properties": {
            "etiquette": {"type": "string", "description": "Nom court de la position (3 à 5 mots), ex. « L'alarme », « Le contre-pied »"},
            "these": {"type": "string", "description": "La position en une phrase tranchée, à la première personne"},
            "arguments": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3},
            "citation": {"type": "string", "description": "Citation percutante du CEO, 2 phrases maximum, reprenable telle quelle par un journaliste"},
            "titre_presse": {"type": "string", "description": "Titre qu'un média belge pourrait mettre en une"},
            "contre_arguments": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2,
                                 "description": "Objections qu'un journaliste opposera, avec la réponse en quelques mots"},
            "risque": {"type": "string", "enum": ["faible", "modéré", "élevé"]},
            "risque_note": {"type": "string", "description": "Risque d'image pour FLUGIA et comment le limiter (1 phrase)"},
            "medias_cibles": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        },
        "required": ["etiquette", "these", "arguments", "citation", "titre_presse", "contre_arguments", "risque", "risque_note", "medias_cibles"],
    }}}, "required": ["positions"]},
}


def sources_block(articles: list[dict], limit: int = 12) -> str:
    return "\n".join(f"- {a['source']} ({(a.get('publie_le') or '')[:10]}) : {a['titre']}" + (f" — {a['extrait'][:300]}" if a.get("extrait") else "")
                     + f" [{a['url']}]" for a in articles[:limit])


def positions(sujet: dict, articles: list[dict], p: dict, client=None, api_key: str | None = None) -> list[dict]:
    d = sujet.get("details") or {}
    prompt = (
        f"{speaker_context(p)}\n\n"
        f"SUJET : {sujet['titre']}\nRésumé : {sujet.get('resume')}\nAngle belge : {d.get('angle_belge')}\n"
        f"Question qui divise : {d.get('question_debat')}\n\nSources :\n{sources_block(articles)}\n\n"
        f"Propose DEUX positions que {p['presse.porte_parole']} pourrait défendre publiquement, en son nom, comme expert de l'IA. Règles :\n"
        "- ce sont des avis d'expert sur un enjeu de société ou d'économie, pas de la promotion : ne pas parler des produits, "
        "de l'offre ni des clients de FLUGIA (un journaliste ne reprend pas un discours commercial) ;\n"
        "- elles doivent être nettement opposées (si l'une dit oui, l'autre dit non ou « oui, mais pas comme ça ») : les contenus "
        "polarisants sont ceux que la presse reprend ;\n"
        "- toutes deux crédibles pour un dirigeant belge du secteur de l'IA, et cohérentes avec ses valeurs (supervision "
        "humaine, RGPD, AI Act, souveraineté européenne) ;\n"
        "- un avis tranché, sans langue de bois, mais sans attaque personnelle, sans diffamation, sans dénigrer de concurrent nommé ;\n"
        "- appuyées uniquement sur des faits présents dans les sources ; aucun chiffre inventé ;\n"
        "- toute référence précise (étude, rapport, sondage, article, expert…) est accompagnée de sa source nommée "
        "(média, institution, auteur) ; jamais de « une étude montre » sans dire laquelle ;\n"
        "- ramener chaque fois l'enjeu à la Belgique (entreprises, emploi, PME, régulation européenne).\n"
        "Rédige en français."
    )
    client = client or _client(api_key)
    out = _tool_call(client, "Tu es conseiller en relations presse et en prise de parole de dirigeants. Tu réponds uniquement via l'outil.",
                     prompt, POSITIONS_TOOL, max_tokens=8000)
    return out["positions"][:2]


# ------------------------------------------------------------------ 4. communiqué de presse
MAX_MOTS = 350  # page A4 : mots comptés après le titre (sous-titre, lieu et date, chapô, paragraphes, citation), hors footer

CP_TOOL = {
    "name": "rediger_communique",
    "description": "Rédige un communiqué de presse d'une page A4 qui respecte strictement les codes du genre.",
    "input_schema": {"type": "object", "properties": {
        "titre": {"type": "string", "description": "Titre informatif et accrocheur, au présent, 14 mots maximum, sans point final"},
        "sous_titre": {"type": "string", "description": "Sous-titre qui complète le titre (une phrase, 25 mots maximum)"},
        "chapo": {"type": "string", "description": "Chapô : 2 ou 3 phrases (50 à 70 mots) : le fait d'actualité en une phrase, puis l'avis "
                                                   "tranché du porte-parole (qui, quoi, quand, où, pourquoi). "
                                                   "Ne pas y répéter la ville et la date (ajoutées automatiquement devant)."},
        "paragraphes": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 3,
                        "description": "Corps qui développe le point de vue du porte-parole : 1) pourquoi il pense cela (son raisonnement, appuyé "
                                       "si besoin par UN chiffre d'une référence reconnue), 2) ce que cela change concrètement pour les "
                                       "entreprises belges et européennes, ce qu'il recommande, 3) ouverture (interview, échéance). 50 à 90 mots chacun. "
                                       "Jamais un résumé de ce que disent les articles ou les autres acteurs."},
        "citation": {"type": "string", "description": "Citation du porte-parole (sans guillemets), 2 à 3 phrases, qui porte la position choisie"},
        "intertitre_citation": {"type": "integer", "description": "Index du paragraphe après lequel placer la citation (0, 1 ou 2)"},
        "sources_citees": {"type": "array", "maxItems": 2, "items": {"type": "object", "properties": {
            "source": {"type": "string", "description": "Nom de la source tel qu'il apparaît dans le texte"},
            "role": {"type": "string", "enum": ["actualite", "chiffre"],
                     "description": "actualite : fait l'accroche avec l'actualité publique ; chiffre : valide la position par un chiffre"}},
            "required": ["source", "role"]},
            "description": "Les sources nommées dans le texte : 2 au maximum, une de chaque rôle"},
        "a_verifier": {"type": "array", "items": {"type": "string"},
                       "description": "Faits, chiffres ou formulations à vérifier avant envoi (vide si rien)"},
    }, "required": ["titre", "sous_titre", "chapo", "paragraphes", "citation", "intertitre_citation", "sources_citees", "a_verifier"]},
}

CP_RULES = """Règles strictes du communiqué de presse :
1. Une page A4 maximum : {max_mots} mots MAXIMUM, comptés après le titre : sous-titre + lieu et date + chapô + paragraphes + citation
   et son attribution. Ne comptent pas : le titre et tout ce qui le précède (en-tête, date), ni le footer (contact presse,
   « À propos »), ajoutés automatiquement. Viser 300 à 340 mots pour garder une marge.
2. Titre informatif, au présent de l'indicatif, qui contient l'information principale ; pas de point d'exclamation, pas de question rhétorique.
3. Chapô : l'essentiel en 2-3 phrases (règle des 5W : qui, quoi, quand, où, pourquoi). Un journaliste pressé ne lit que lui.
4. C'est une PRISE DE POSITION, pas une revue de presse : le texte expose et défend le point de vue de {nom}. Chaque paragraphe
   fait avancer son raisonnement (« Pour {nom}, … », « {nom} estime que … », ce qu'il propose). Ne jamais résumer ce que disent
   les articles, ne jamais énumérer les acteurs, entreprises, médias ou experts qui se sont exprimés sur le sujet.
   Du plus important au moins important. Phrases courtes (20 mots en moyenne), voix active, 3e personne.
5. Une seule citation entre guillemets, attribuée au porte-parole, qui résume l'opinion tranchée de façon reprenable telle quelle.
6. Aucun superlatif non justifié, aucun jargon marketing, aucun anglicisme évitable, aucun emoji.
7. SOURCES : DEUX AU MAXIMUM dans tout le texte, jamais citées l'une à la suite de l'autre, et listées dans sources_citees :
   - au plus une source d'ACTUALITÉ, seulement si c'est nécessaire, pour faire le lien avec un fait public récent (l'accroche) ;
   - au plus une source CHIFFRÉE : au moins un chiffre d'une référence connue et reconnue (institution publique, organisme
     statistique, OCDE, Commission européenne, grand cabinet d'études…) qui valide la position défendue.
   Aucun autre chiffre ni aucune autre source nommée. Le reste du texte, c'est l'analyse et l'avis de {nom}.
   Uniquement des faits présents dans les sources ; rien d'inventé : si une information manque, ne pas la créer et la signaler dans a_verifier.
   Toute référence précise (une étude, un rapport, un sondage, un article de presse, un expert, un chercheur…) mentionne
   TOUJOURS sa source nommée : institution ou cabinet, média, auteur (« une étude de l'OCDE », « selon un article du Financial
   Times », « d'après l'économiste X »). Si la source exacte n'apparaît pas dans les sources fournies, nommer le média qui la
   rapporte (« une étude relayée par Reuters ») et l'ajouter à a_verifier. Jamais de « une étude montre » ou « des experts estiment » sans source.
8. Ancrer le sujet en Belgique et en Europe (impact pour les entreprises, les PME, l'emploi, la régulation).
9. Terminer le dernier paragraphe par une ouverture concrète (disponibilité de {nom} pour une interview, prochaine échéance), sans formule creuse.
10. Le porte-parole s'exprime EN SON NOM, comme expert : à la première mention, « {nom}, {fonction} », puis simplement « {nom} ».
    Le sujet du communiqué est l'actualité et son avis, pas l'entreprise : le titre, le sous-titre et le chapô portent sur le fond.
11. {flugia}
12. Langue : {langue}. Respecter la typographie de la langue (en français : guillemets « », espace avant « : ; ? ! »)."""

FLUGIA_OFF = ("Ne pas faire la promotion de FLUGIA : l'entreprise n'apparaît qu'une seule fois, dans la présentation du porte-parole "
              "(« {nom}, {fonction} »). Aucune mention de produit, d'offre, de client, d'avantage commercial ni d'appel à l'action "
              "commercial : un journaliste ne reprend pas un texte publicitaire.")
FLUGIA_ON = ("FLUGIA peut être évoquée, avec sobriété : au plus une ou deux phrases, de préférence dans le dernier paragraphe, sur la "
             "manière dont FLUGIA aborde concrètement le sujet (principe, approche, retour de terrain), jamais dans le titre, sans ton "
             "publicitaire, sans superlatif ni appel à l'achat. Le texte doit rester d'abord une prise de position d'expert.")


def communique(sujet: dict, position: dict, articles: list[dict], p: dict, langue: str = "fr", client=None, api_key: str | None = None,
               mettre_en_avant: bool = False) -> dict:
    """mettre_en_avant=False (par défaut) : FLUGIA n'apparaît que dans la présentation du porte-parole et dans « À propos »."""
    d = sujet.get("details") or {}
    names = {"nom": p["presse.porte_parole"], "fonction": p["presse.fonction"]}
    prompt = (
        f"{speaker_context(p)}\n\n"
        f"SUJET : {sujet['titre']}\nRésumé : {sujet.get('resume')}\nAngle belge : {d.get('angle_belge')}\n\n"
        f"POSITION CHOISIE PAR {names['nom'].upper()} : {position['these']}\nArguments : {'; '.join(position.get('arguments', []))}\n"
        f"Citation de départ (à retravailler si besoin) : {position.get('citation')}\n\n"
        f"Sources :\n{sources_block(articles)}\n\n"
        + CP_RULES.format(max_mots=MAX_MOTS, langue=LANGUES.get(langue, "Français"),
                          flugia=(FLUGIA_ON if mettre_en_avant else FLUGIA_OFF).format(**names), **names)
    )
    client = client or _client(api_key)
    system = "Tu es attaché de presse senior en Belgique. Tu réponds uniquement via l'outil."
    cp = _tool_call(client, system, prompt, CP_TOOL, max_tokens=8000)
    cp["langue"] = langue
    cp = _fit_page(client, system, cp, p)
    cp["position"] = position.get("etiquette")
    cp["flugia"] = mettre_en_avant
    cp["cree_le"] = now_iso()
    return cp


def _fit_page(client, system: str, cp: dict, p: dict, tries: int = 2) -> dict:
    """Raccourcit le texte tant qu'il dépasse MAX_MOTS (mots comptés après le titre, hors footer)."""
    lang = cp.get("langue", "fr")
    for _ in range(tries):
        n = word_count(cp, p)
        if n <= MAX_MOTS:
            break
        fields = {k: cp.get(k) for k in CP_TOOL["input_schema"]["required"]}
        short = _tool_call(client, system,
                           f"Ce communiqué compte {n} mots après le titre (sous-titre, lieu et date, chapô, paragraphes, citation). "
                           f"Raccourcis-le à {MAX_MOTS - 30} mots au plus sans perdre l'avis du porte-parole ni ses deux sources au plus, "
                           f"en gardant le titre, la structure, le ton et la langue ({LANGUES.get(lang, 'Français')}).\n\n"
                           + json.dumps(fields, ensure_ascii=False), CP_TOOL, max_tokens=8000)
        cp = {**cp, **{k: short[k] for k in CP_TOOL["input_schema"]["required"] if k in short}}
    return cp


def translate(cp: dict, langue: str, p: dict, client=None, api_key: str | None = None) -> dict:
    """Traduit un communiqué validé dans une autre langue (néerlandais ou anglais) pour les journalistes de cette langue.
    Même contenu, même structure ; titre traduit (il donne aussi son nom au document envoyé)."""
    if cp.get("langue", "fr") == langue:
        return cp
    fields = {k: cp.get(k) for k in CP_TOOL["input_schema"]["required"]}
    names = {"nom": p["presse.porte_parole"], "fonction": localized(p["presse.fonction"], langue)}
    prompt = (f"Traduis fidèlement ce communiqué de presse du {LANGUES.get(cp.get('langue', 'fr'), 'français').lower()} vers le "
              f"{LANGUES.get(langue, 'Anglais').lower()}, pour des journalistes belges et européens.\n"
              "Règles : même contenu, même structure (mêmes champs, même nombre de paragraphes, même place de la citation) ; "
              "rien d'ajouté ni de retiré ; chiffres, dates et sources identiques ; style journalistique naturel dans la langue "
              "cible (pas de calque) ; typographie de la langue cible ; noms propres et noms d'institutions inchangés sauf "
              f"traduction officielle ; le porte-parole reste « {names['nom']}, {names['fonction']} » ; "
              f"{MAX_MOTS} mots maximum après le titre (titre et footer non comptés). Traduis aussi a_verifier.\n\n"
              + json.dumps(fields, ensure_ascii=False))
    client = client or _client(api_key)
    system = "Tu es traducteur de presse professionnel (français, néerlandais, anglais). Tu réponds uniquement via l'outil."
    out = _tool_call(client, system, prompt, CP_TOOL, max_tokens=8000)
    tr = {**cp, **{k: out[k] for k in CP_TOOL["input_schema"]["required"] if k in out}, "langue": langue,
          "traduit_de": cp.get("langue", "fr"), "cree_le": now_iso()}
    return _fit_page(client, system, tr, p)


# ------------------------------------------------------------------ 5. publication LinkedIn
LI_MAX = 3000          # limite de LinkedIn
LI_FOLD = 210          # caractères visibles avant « … voir plus » (environ 3 lignes sur ordinateur)
LI_IDEAL = (900, 2000)

LI_TOOL = {
    "name": "rediger_post_linkedin",
    "description": "Rédige un post LinkedIn personnel à partir du communiqué de presse validé.",
    "input_schema": {"type": "object", "properties": {
        "accroches": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3,
                      "description": "3 accroches différentes (constat choc, opinion tranchée, question/chiffre), 1 à 2 lignes, 150 caractères maximum chacune"},
        "corps": {"type": "string", "description": "Suite du post après l'accroche (sans l'accroche ni les hashtags), paragraphes de 1 à 3 lignes séparés par une ligne vide"},
        "question_finale": {"type": "string", "description": "Question ouverte qui invite à commenter (dernière ligne avant les hashtags)"},
        "hashtags": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5, "description": "Hashtags sans le #, pertinents et suivis"},
        "premier_commentaire": {"type": "string", "description": "Premier commentaire à publier soi-même : source ou lien vers l'article / le communiqué (les liens dans le post réduisent sa portée)"},
        "visuel": {"type": "string", "description": "Idée de visuel simple (citation en grand, carrousel de 3 à 5 pages, graphique…) avec le texte à mettre dessus"},
    }, "required": ["accroches", "corps", "question_finale", "hashtags", "premier_commentaire", "visuel"]},
}

LI_RULES = """Codes de LinkedIn à respecter :
1. Post personnel, à la première personne (« je »), au nom de {nom} : un avis d'expert assumé, pas un communiqué recopié.
2. L'accroche (1re ligne) décide de tout : seuls ~{fold} caractères sont visibles avant « … voir plus ». Elle doit surprendre ou prendre position.
3. Paragraphes très courts (1 à 3 lignes), une ligne vide entre chaque, rythme rapide ; listes à puces sobres (→ ou •) autorisées.
4. Structure : accroche → fait d'actualité (avec sa source) → mon avis tranché et pourquoi → ce que cela change pour la Belgique / les entreprises → question ouverte.
5. Longueur totale (accroche + corps + question + hashtags) : {ideal_min} à {ideal_max} caractères, jamais plus de {max}.
6. Aucun lien dans le post (ils réduisent la portée) : le lien va dans le premier commentaire.
7. 3 à 5 hashtags à la fin ; 0 à 3 émojis maximum, uniquement s'ils structurent ; pas de « 🚀 » ni de jargon creux.
8. {flugia}
9. Uniquement des faits présents dans le communiqué et les sources ; aucun chiffre inventé. Toute référence précise (étude,
   rapport, sondage, article, expert) cite sa source nommée (« une étude relayée par Reuters », « selon l'OCDE »).
10. Langue : {langue}."""
LI_FLUGIA_OFF = ("Ne pas vendre FLUGIA : le post parle du sujet et de mon avis. FLUGIA n'est pas citée dans le texte (mon titre de CEO "
                 "s'affiche déjà sous mon nom).")
LI_FLUGIA_ON = ("Je peux évoquer FLUGIA une fois, naturellement, comme expérience de terrain (« chez FLUGIA, on voit que… »), "
                "sans ton publicitaire ni appel à l'achat.")


def linkedin(sujet: dict, cp: dict, p: dict, langue: str = "fr", mettre_en_avant: bool = False, client=None, api_key: str | None = None) -> dict:
    names = {"nom": p["presse.porte_parole"], "fonction": p["presse.fonction"]}
    prompt = (
        f"{speaker_context(p)}\n\nSUJET : {sujet['titre']}\n\nCOMMUNIQUÉ VALIDÉ :\n{to_text(cp, p)}\n\n"
        + LI_RULES.format(fold=LI_FOLD, ideal_min=LI_IDEAL[0], ideal_max=LI_IDEAL[1], max=LI_MAX, langue=LANGUES.get(langue, "Français"),
                          flugia=LI_FLUGIA_ON if mettre_en_avant else LI_FLUGIA_OFF, **names)
    )
    client = client or _client(api_key)
    li = _tool_call(client, "Tu es ghostwriter LinkedIn de dirigeants tech en Belgique. Tu réponds uniquement via l'outil.",
                    prompt, LI_TOOL, max_tokens=6000)
    li.update(accroche=li["accroches"][0], langue=langue, flugia=mettre_en_avant, cree_le=now_iso())
    li["texte"] = li_compose(li)
    return li


def li_compose(li: dict) -> str:
    tags = " ".join("#" + h.lstrip("#").replace(" ", "") for h in li.get("hashtags", []))
    parts = [li.get("accroche", "").strip(), li.get("corps", "").strip(), li.get("question_finale", "").strip(), tags]
    return "\n\n".join(x for x in parts if x)


def li_checks(text: str) -> list[tuple[bool, str]]:
    first = text.split("\n\n", 1)[0]
    paras = [x for x in text.split("\n\n") if x.strip()]
    tags = re.findall(r"(?<!\w)#\w+", text)
    long_paras = [x for x in paras if len(x) > 320 and not x.lstrip().startswith(("→", "•", "-"))]
    n = len(text)
    return [
        (n <= LI_MAX, f"{n} caractères (limite LinkedIn : {LI_MAX})"),
        (LI_IDEAL[0] <= n <= LI_IDEAL[1], f"Longueur idéale : {LI_IDEAL[0]} à {LI_IDEAL[1]} caractères"),
        (len(first) <= LI_FOLD, f"Accroche visible avant « voir plus » : {len(first)} caractères ({LI_FOLD} maximum)"),
        (not re.search(r"https?://|www\.", text), "Aucun lien dans le post (à mettre en premier commentaire)"),
        (3 <= len(tags) <= 5, f"{len(tags)} hashtags (3 à 5 conseillés)"),
        (not long_paras, "Paragraphes courts (3 lignes maximum)"),
        ("?" in (paras[-2] if len(paras) > 1 else text), "Question finale pour susciter les commentaires"),
    ]


def li_share_url(text: str) -> str:
    """Ouvre la fenêtre de publication LinkedIn avec le texte prérempli."""
    return "https://www.linkedin.com/feed/?shareActive=true&text=" + quote_plus(text)


# Références vagues : « une étude », « un article », « des experts »… sans source nommée dans la même phrase
_VAGUE = re.compile(
    r"\b(?:une?|des|plusieurs|certains|certaines|de nombreux|de nombreuses|nombre d'|a|an|some|several|many|een|enkele|verschillende|veel)\s+"
    r"(?:nouvel(?:le)?s?\s+|récente?s?\s+|recent\s+|new\s+|nieuwe?\s+)?"
    r"(?:études?|enquêtes?|sondages?|rapports?|articles?|analyses?|recherches?|experts?|spécialistes?|chercheurs?|économistes?|observateurs?|"
    r"stud(?:y|ies)|reports?|surveys?|research(?:ers)?|analysts?|economists?|studies|studie|onderzoek(?:en|ers)?|enquête|artikel(?:s|en)?|deskundigen)\b",
    re.I)
_SOURCED = re.compile(
    r"(?:selon|d'après|d’après|publiée?s? par|relayée?s? par|réalisée?s? par|menée?s? par|commandée?s? par|signée?s? par|"
    r"according to|published by|by|from|volgens|van|door|\bpar|"
    r"\bd[eu']?\s?(?:l'|la |le )?)\s*(?:l'|la |le |les |the |de |het )?[A-ZÀ-Ý][\w&'’.-]+")


def unsourced_refs(text: str) -> list[str]:
    """Phrases qui citent une étude, un article, un expert… sans en nommer la source."""
    out = []
    for sent in re.split(r"(?<=[.!?»”])\s+", text or ""):
        for m in _VAGUE.finditer(sent):
            if not _SOURCED.search(sent[m.end():m.end() + 90]) and not _SOURCED.search(sent[max(0, m.start() - 60):m.start()]):
                out.append(sent.strip())
                break
    return out


def cp_unsourced(cp: dict) -> list[str]:
    return unsourced_refs(" ".join([cp.get("titre", ""), cp.get("sous_titre", ""), cp.get("chapo", ""), cp.get("citation", ""),
                                     *cp.get("paragraphes", [])]))


_ATTRIB = re.compile(r"\b(?:selon|d['’]après|according to|volgens|aldus)\b", re.I)


def cp_sources(cp: dict) -> int:
    """Nombre de sources nommées : celles déclarées par la rédaction, ou à défaut les attributions (« selon », « d'après »…)."""
    declared = {(x.get("source") or "").strip().lower() for x in cp.get("sources_citees") or [] if x.get("source")}
    text = " ".join([cp.get("chapo", ""), cp.get("citation", ""), *cp.get("paragraphes", [])])
    return max(len(declared), len(_ATTRIB.findall(text)))


def flugia_mentions(cp: dict) -> int:
    """Nombre de mentions de FLUGIA dans le contenu (hors en-tête, « À propos » et contact)."""
    text = " ".join([cp.get("titre", ""), cp.get("sous_titre", ""), cp.get("chapo", ""), cp.get("citation", ""), *cp.get("paragraphes", [])])
    return len(re.findall(r"flugia", text, re.I))


WORD_RE = re.compile(r"\w+(?:[-'’]\w+)*")


def word_count(cp: dict, p: dict | None = None, d: date | None = None) -> int:
    """Mots de la page A4 comptés pour la limite MAX_MOTS : tout ce qui suit le titre (sous-titre, lieu et date, chapô,
    paragraphes, citation et son attribution), sans le titre ni ce qui le précède, ni le footer (contact, « À propos »)."""
    if p:
        lang = cp.get("langue", "fr")
        parts = [cp.get("sous_titre", ""), dateline(lang, p.get("presse.ville", "Bruxelles"), d), cp.get("chapo", ""),
                 *cp.get("paragraphes", []), quote_sentence(cp, p)]
    else:  # sans paramètres : lieu et date (« Bruxelles, le 5 décembre 2026 ») et attribution estimés
        parts = [cp.get("sous_titre", ""), cp.get("chapo", ""), *cp.get("paragraphes", []), cp.get("citation", ""), "x " * 11]
    return sum(len(WORD_RE.findall(t or "")) for t in parts)


def export_name(cp: dict, ext: str, d: date | None = None) -> str:
    """Nom du document envoyé : date du jour + titre du communiqué dans sa langue (« 2026-12-05 - Titre.pdf »).
    Uniquement lettres, chiffres, espaces et . _ - pour que le nom reste lisible partout."""
    d = d or date.today()
    title = re.sub(r"[’']", " ", cp.get("titre") or "Communiqué de presse")
    title = re.sub(r"[^\w .\-]+", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .-")[:120].rstrip(" .-")
    return f"{d.isoformat()} - {title}.{ext.lstrip('.')}"


MOIS = {"fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"],
        "nl": ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september", "oktober", "november", "december"],
        "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]}
LABELS = {
    "fr": {"cp": "Communiqué de presse", "diff": "Pour diffusion immédiate", "about": "À propos de FLUGIA", "contact": "Contact presse",
           "says": "déclare", "city": {"Bruxelles": "Bruxelles"}},
    "nl": {"cp": "Persbericht", "diff": "Voor onmiddellijke publicatie", "about": "Over FLUGIA", "contact": "Perscontact",
           "says": "zegt", "city": {"Bruxelles": "Brussel"}},
    "en": {"cp": "Press release", "diff": "For immediate release", "about": "About FLUGIA", "contact": "Media contact",
           "says": "said", "city": {"Bruxelles": "Brussels"}},
}


def dateline(langue: str, ville: str, d: date | None = None) -> str:
    d = d or date.today()
    lb = LABELS.get(langue, LABELS["fr"])
    city = lb["city"].get(ville, ville)
    if langue == "en":
        return f"{city}, {MOIS['en'][d.month - 1]} {d.day}, {d.year}"
    if langue == "nl":
        return f"{city}, {d.day} {MOIS['nl'][d.month - 1]} {d.year}"
    return f"{city}, le {d.day}{'er' if d.day == 1 else ''} {MOIS['fr'][d.month - 1]} {d.year}"


def date_only(langue: str, d: date | None = None) -> str:
    d = d or date.today()
    if langue == "en":
        return f"{MOIS['en'][d.month - 1]} {d.day}, {d.year}"
    return f"{d.day}{'er' if d.day == 1 and langue == 'fr' else ''} {MOIS.get(langue, MOIS['fr'])[d.month - 1]} {d.year}"


def quote_marks(langue: str) -> tuple[str, str]:
    return ("« ", " »") if langue == "fr" else ("“", "”")


def _quote(cp: dict) -> str:
    return (cp.get("citation") or "").strip().strip("«»“”\"").strip()


def _split(cp: dict) -> tuple[list[str], list[str]]:
    paras = list(cp.get("paragraphes", []))
    try:
        at = int(cp.get("intertitre_citation", 1)) + 1
    except (TypeError, ValueError):
        at = 1
    at = max(0, min(len(paras), at))
    return paras[:at], paras[at:]


def quote_sentence(cp: dict, p: dict) -> str:
    """Citation intégrée au texte, à la manière des communiqués des grandes entreprises :
    « … », déclare Prénom Nom, fonction."""
    lang = cp.get("langue", "fr")
    o, c = quote_marks(lang)
    q = _quote(cp)
    if q.endswith("."):  # « … contrôle humain », déclare … / “… control,” said …
        q = q[:-1] + ("," if lang == "en" else "")
    if lang == "en":
        return f"{o}{q}{c} {LABELS['en']['says']} {p['presse.porte_parole']}, {localized(p['presse.fonction'], lang)}."
    return f"{o}{q}{c}, {LABELS.get(lang, LABELS['fr'])['says']} {p['presse.porte_parole']}, {localized(p['presse.fonction'], lang)}."


FONCTION_TR = {"nl": (("CEO de FLUGIA", "CEO FLUGIA"),), "en": (("CEO de FLUGIA", "CEO FLUGIA"),)}


def localized(text: str | None, lang: str) -> str:
    """Ancienne forme « CEO de FLUGIA » (réglage déjà enregistré) -> « CEO FLUGIA » dans les communiqués NL et EN."""
    for fr, other in FONCTION_TR.get(lang, ()):
        if text == fr:
            return other
    return text or ""


def contact_lines(p: dict, lang: str = "fr") -> list[str]:
    lines = [p.get("presse.contact_nom"), localized(p.get("presse.contact_fonction"), lang), p.get("presse.contact_email"), p.get("presse.contact_tel")]
    lines = [x for x in lines if x]
    return lines or ["[Contact presse à renseigner dans Paramétrages › Relations presse]"]


def contact_line(p: dict) -> str:
    return " · ".join(contact_lines(p))


def about_text(p: dict, lang: str) -> str:
    return (p.get(f"presse.a_propos_{lang}") if lang != "fr" else None) or p.get("presse.a_propos", "")


def bio_text(p: dict, lang: str) -> str:
    return (p.get(f"presse.bio_{lang}") if lang != "fr" else None) or p.get("presse.bio", "")


ABOUT_PERSON = {"fr": "À propos de {nom}", "nl": "Over {nom}", "en": "About {nom}"}


def about_block(cp: dict, p: dict) -> tuple[str, str]:
    """Bas de communiqué : biographie du porte-parole par défaut ; présentation de FLUGIA si l'option
    « Mettre en avant FLUGIA » est activée pour ce communiqué."""
    lang = cp.get("langue", "fr")
    if cp.get("flugia"):
        return LABELS.get(lang, LABELS["fr"])["about"], about_text(p, lang)
    return ABOUT_PERSON.get(lang, ABOUT_PERSON["fr"]).format(nom=p["presse.porte_parole"]), bio_text(p, lang)


def contact_items(p: dict, lang: str = "fr") -> list[tuple[str, str | None]]:
    """Coordonnées (texte, lien) : e-mail et téléphone cliquables."""
    out = []
    for key in ("presse.contact_nom", "presse.contact_fonction", "presse.contact_email", "presse.contact_tel"):
        v = p.get(key)
        if not v:
            continue
        v = localized(v, lang) if key == "presse.contact_fonction" else v
        link = f"mailto:{v}" if key.endswith("email") else ("tel:" + re.sub(r"[^\d+]", "", v) if key.endswith("tel") else None)
        out.append((v, link))
    return out or [("[Contact presse à renseigner dans Paramétrages › Relations presse]", None)]


SITE_RE = re.compile(r"\b((?:https?://)?(?:www\.)?flugia\.com)\b")


def linkify_html(text: str) -> str:
    """Texte échappé avec flugia.com cliquable."""
    return SITE_RE.sub(lambda m: f'<a href="https://flugia.com">{m.group(1)}</a>', html.escape(text))


def logo_svg() -> str:
    try:
        return (ROOT / "assets" / "logo-flugia.svg").read_text(encoding="utf-8")
    except OSError:
        return "<b>FLUGIA</b>"


def to_html(cp: dict, p: dict, d: date | None = None) -> str:
    """Communiqué sur une feuille A4, mise en page sobre et corporate (imprimable / « Enregistrer en PDF »)."""
    lang = cp.get("langue", "fr")
    lb = LABELS.get(lang, LABELS["fr"])
    e = html.escape
    before, after = _split(cp)
    city_date = dateline(lang, p.get("presse.ville", "Bruxelles"), d)
    first = f'<p><span class="dl">{e(city_date)} —</span> {e(cp.get("chapo", ""))}</p>'
    o, c = quote_marks(lang)
    quote = (f'<div class="quote"><p>{o}{e(_quote(cp))}{c}</p>'
             f'<cite><b>{e(p["presse.porte_parole"])}</b>, {e(localized(p["presse.fonction"], lang))}</cite></div>')
    body = first + "".join(f"<p>{e(x)}</p>" for x in before) + quote + "".join(f"<p>{e(x)}</p>" for x in after)
    contact = '<span class="sep">·</span>'.join(f'<a href="{e(l)}">{e(t)}</a>' if l else e(t) for t, l in contact_items(p, lang))
    about_h, about_t = about_block(cp, p)
    svg = re.sub(r"<svg", '<svg class="logo"', logo_svg(), count=1)
    return f"""<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"><title>{e(export_name(cp, 'pdf')[:-4])}</title>
<style>
@page {{ size: A4; margin: 0; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: #f5f5f7; color: #1d1d1f;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased; }}
.page {{ width: 210mm; min-height: 297mm; margin: 0 auto; background: #fff; padding: 13mm 20mm 11mm; position: relative; }}
header {{ display: flex; justify-content: space-between; align-items: flex-end; padding-bottom: 5mm; border-bottom: 0.6pt solid #d2d2d7; }}
.logo {{ height: 20px; width: auto; display: block; }}
.kind {{ text-align: right; font-size: 7.5pt; line-height: 1.5; color: #6e6e73; letter-spacing: .06em; text-transform: uppercase; }}
.date {{ margin: 6mm 0 2.5mm; font-size: 8.5pt; color: #6e6e73; }}
h1 {{ font-size: 21pt; line-height: 1.17; letter-spacing: -0.012em; font-weight: 700; margin: 0 0 3mm; }}
h2 {{ font-size: 11.5pt; line-height: 1.42; font-weight: 400; color: #6e6e73; margin: 0 0 5mm; }}
p {{ font-size: 10pt; line-height: 1.58; margin: 0 0 3.4mm; text-align: left; }}
.dl {{ font-weight: 700; }}
.quote {{ background: #f5f5f7; border-radius: 2.5mm; padding: 4.5mm 6mm; margin: 1.5mm 0 4.5mm; }}
.quote p {{ font-size: 10.5pt; line-height: 1.55; margin: 0 0 1.8mm; color: #1d1d1f; }}
.quote cite {{ display: block; font-style: normal; font-size: 8.5pt; color: #6e6e73; }}
.quote cite b {{ color: #1d1d1f; font-weight: 600; }}
footer {{ margin-top: 6mm; }}
footer {{ border-top: 0.6pt solid #d2d2d7; padding-top: 3.5mm; }}
footer h3 {{ display: inline; font-size: 7.5pt; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: #1d1d1f; margin: 0 2.5mm 0 0; }}
footer p, footer .contact {{ font-size: 8.2pt; line-height: 1.5; color: #424245; margin: 0; }}
footer .contact {{ margin-bottom: 2.6mm; white-space: nowrap; }}
footer .about h3 {{ display: block; margin: 0 0 1mm; }}
footer .sep {{ color: #c7c7cc; margin: 0 2mm; }}
footer a {{ color: #0066cc; text-decoration: none; }}
@media print {{ body {{ background: #fff; }} .page {{ margin: 0; }} }}
</style></head><body><div class="page">
<header>{svg}<div class="kind">{lb['cp']}<br>{lb['diff']}</div></header>
<div class="date">{e(date_only(lang, d))}</div>
<h1>{e(cp.get('titre', ''))}</h1>
<h2>{e(cp.get('sous_titre', ''))}</h2>
{body}
<footer><div class="contact"><h3>{lb['contact']}</h3><span>{contact}</span></div>
<div class="about"><h3>{e(about_h)}</h3><p>{linkify_html(about_t)}</p></div></footer>
</div></body></html>"""


def to_text(cp: dict, p: dict, d: date | None = None) -> str:
    """Version texte (corps d'e-mail aux journalistes)."""
    lang = cp.get("langue", "fr")
    lb = LABELS.get(lang, LABELS["fr"])
    before, after = _split(cp)
    parts = [f"{lb['cp'].upper()} — {lb['diff']}", "", cp.get("titre", ""), cp.get("sous_titre", ""), "",
             f"{dateline(lang, p.get('presse.ville', 'Bruxelles'), d)} — {cp.get('chapo', '')}", "",
             *[x + "\n" for x in before], quote_sentence(cp, p) + "\n", *[x + "\n" for x in after], "—", "",
             f"{lb['contact'].upper()} : " + " · ".join(t for t, _l in contact_items(p, lang)), "",
             about_block(cp, p)[0].upper(), about_block(cp, p)[1]]
    return "\n".join(parts).strip() + "\n"


def to_docx(cp: dict, p: dict, d: date | None = None) -> bytes:
    """Version Word (A4), même mise en page sobre, pour retouches ou envoi en pièce jointe."""
    from io import BytesIO

    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    lang = cp.get("langue", "fr")
    lb = LABELS.get(lang, LABELS["fr"])
    ink, grey, grey2 = RGBColor(0x1D, 0x1D, 0x1F), RGBColor(0x6E, 0x6E, 0x73), RGBColor(0x42, 0x42, 0x45)
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.left_margin = sec.right_margin = Mm(20)
    sec.top_margin, sec.bottom_margin = Mm(18), Mm(16)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size, normal.font.color.rgb = "Helvetica Neue", Pt(10), ink
    normal.element.rPr.rFonts.set(qn("w:ascii"), "Helvetica Neue")
    normal.element.rPr.rFonts.set(qn("w:hAnsi"), "Helvetica Neue")

    def rule(par):
        p_pr = par._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        b = OxmlElement("w:bottom")
        b.set(qn("w:val"), "single"), b.set(qn("w:sz"), "4"), b.set(qn("w:space"), "6"), b.set(qn("w:color"), "D2D2D7")
        bdr.append(b)
        p_pr.append(bdr)

    def para(text="", size=10.0, bold=False, color=None, after=5, line=1.25, caps=False, target=None):
        par = (target or doc).add_paragraph()
        run = par.add_run(text.upper() if caps else text)
        run.font.size, run.bold = Pt(size), bold
        run.font.color.rgb = color or ink
        par.paragraph_format.space_after = Pt(after)
        par.paragraph_format.line_spacing = line
        return par

    head = doc.add_paragraph()
    r = head.add_run("FLUGIA")
    r.bold, r.font.size, r.font.color.rgb = True, Pt(15), ink
    r2 = head.add_run(f"\t{lb['cp'].upper()} · {lb['diff'].upper()}")
    r2.font.size, r2.font.color.rgb = Pt(7.5), grey
    head.paragraph_format.tab_stops.add_tab_stop(Mm(170), 2)  # 2 = alignement à droite
    rule(head)
    head.paragraph_format.space_after = Pt(22)
    para(date_only(lang, d), 8.5, color=grey, after=6)
    para(cp.get("titre", ""), 20, True, after=6, line=1.1)
    para(cp.get("sous_titre", ""), 11.5, color=grey, after=16, line=1.2)
    ch = doc.add_paragraph()
    a = ch.add_run(dateline(lang, p.get("presse.ville", "Bruxelles"), d) + " — ")
    a.bold = True
    ch.add_run(cp.get("chapo", ""))
    ch.paragraph_format.space_after, ch.paragraph_format.line_spacing = Pt(7), 1.3
    before, after = _split(cp)
    o, c = quote_marks(lang)

    def shade(par):
        p_pr = par._p.get_or_add_pPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear"), shd.set(qn("w:color"), "auto"), shd.set(qn("w:fill"), "F5F5F7")
        p_pr.append(shd)
        par.paragraph_format.left_indent = par.paragraph_format.right_indent = Mm(2)

    for x in before:
        para(x, after=7, line=1.3)
    q = para(f"{o}{_quote(cp)}{c}", 10.5, after=0, line=1.3)
    shade(q)
    q.paragraph_format.space_before = Pt(2)
    who = doc.add_paragraph()
    r_ = who.add_run(p["presse.porte_parole"])
    r_.bold, r_.font.size = True, Pt(8.5)
    r_ = who.add_run(", " + localized(p["presse.fonction"], lang))
    r_.font.size, r_.font.color.rgb = Pt(8.5), grey
    shade(who)
    who.paragraph_format.space_after = Pt(9)
    for x in after:
        para(x, after=7, line=1.3)
    end = para("", 4, after=10)
    rule(end)
    blue = "0066CC"

    def link(par, url, text, size):
        r_id = par.part.relate_to(url, RT.HYPERLINK, is_external=True)
        hl = OxmlElement("w:hyperlink")
        hl.set(qn("r:id"), r_id)
        run = OxmlElement("w:r")
        rpr = OxmlElement("w:rPr")
        for tag, val in (("w:color", blue), ("w:sz", str(int(size * 2)))):
            el = OxmlElement(tag)
            el.set(qn("w:val"), val)
            rpr.append(el)
        run.append(rpr)
        t = OxmlElement("w:t")
        t.text = text
        t.set(qn("xml:space"), "preserve")
        run.append(t)
        hl.append(run)
        par._p.append(hl)

    def plain(par, text, size, bold=False, color=grey2):
        r_ = par.add_run(text)
        r_.font.size, r_.bold, r_.font.color.rgb = Pt(size), bold, color
        return r_

    cl = doc.add_paragraph()
    cl.paragraph_format.space_after = Pt(6)
    plain(cl, lb["contact"].upper() + "   ", 7.5, True, ink)
    for i_, (t_, l_) in enumerate(contact_items(p, lang)):
        if i_:
            plain(cl, "  ·  ", 8.2, color=RGBColor(0xC7, 0xC7, 0xCC))
        link(cl, l_, t_, 8.2) if l_ else plain(cl, t_, 8.2)
    about_h, about_t = about_block(cp, p)
    para(about_h, 7.5, True, after=2, caps=True)
    ab = doc.add_paragraph()
    ab.paragraph_format.line_spacing = 1.2
    pos_ = 0
    for m in SITE_RE.finditer(about_t):
        plain(ab, about_t[pos_:m.start()], 8.2)
        link(ab, "https://flugia.com", m.group(1), 8.2)
        pos_ = m.end()
    plain(ab, about_t[pos_:], 8.2)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def to_pdf(cp: dict, p: dict) -> bytes | None:
    """PDF A4 via Chromium (disponible en local et sur GitHub Actions) ; None si Chromium est absent."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except Exception:  # noqa: BLE001  (Streamlit Cloud : Chromium du système, installé via packages.txt)
                import shutil

                exe = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
                if not exe:
                    raise
                browser = pw.chromium.launch(executable_path=exe, args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = browser.new_page()
            page.set_content(to_html(cp, p), wait_until="networkidle")
            data = page.pdf(format="A4", print_background=True, margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
            browser.close()
            return data
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ lecture / écriture pour l'interface
def _decode(r: dict) -> dict:
    r = dict(r)
    for k, empty in (("details", {}), ("positions", []), ("communiques", {})):
        try:
            r[k] = json.loads(r[k]) if r.get(k) else empty
        except (TypeError, ValueError):
            r[k] = empty
    return r


def load_subjects(db, days: int = 21) -> list[dict]:
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = db.query("SELECT * FROM ui_presse_sujets WHERE maj_le >= ? OR statut IN ('selectionne', 'position', 'communique', 'envoye', 'archive') "
                        "ORDER BY score DESC", (since,))
    except Exception:  # noqa: BLE001  (table pas encore créée)
        return []
    return [_decode(r) for r in rows]


def load_articles(db, sujet_id: str) -> list[dict]:
    return db.query("SELECT * FROM ui_presse_articles WHERE sujet_id = ? ORDER BY publie_le DESC", (sujet_id,))


def update_subject(db, sujet_id: str, who: str | None = None, **fields) -> None:
    for k in ("positions", "communiques", "details"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k], ensure_ascii=False)
    fields.update(decide_le=now_iso(), decide_par=who)
    cols = ", ".join(f"{k} = ?" for k in fields)
    db.execute(f"UPDATE ui_presse_sujets SET {cols} WHERE id = ?", (*fields.values(), sujet_id))
    db.commit()


def press_params(db) -> dict:
    from .crunchbase import params

    return {**DEFAULT_PARAMS, **{k: v for k, v in params(db).items() if k.startswith("presse.") and v}}


# ------------------------------------------------------------------ démonstration
DEMO = [
    ("La Commission européenne envisage de reporter d'un an une partie de l'AI Act", 86,
     {"actualite": 23, "interet_belge": 22, "potentiel_debat": 23, "legitimite": 18},
     "Bruxelles envisage de décaler l'entrée en application des obligations pour les systèmes d'IA « à haut risque », sous la pression d'industriels et de plusieurs États membres.",
     "Les PME belges qui se préparaient à l'AI Act ne savent plus sur quel calendrier s'aligner.",
     "Faut-il ralentir la régulation de l'IA pour laisser l'Europe rattraper son retard ?", "72 h", ["L'Echo", "De Tijd", "Le Soir"], ["AI Act"],
     [("Euractiv", "Commission weighs one-year delay for high-risk AI rules", "EU", "en"),
      ("Le Monde", "AI Act : Bruxelles prête à lever le pied", "FR", "fr"), ("De Tijd", "Europa overweegt uitstel AI-regels", "BE", "nl")]),
    ("Une étude estime qu'un emploi de bureau sur quatre sera transformé par les agents IA d'ici 2028", 78,
     {"actualite": 19, "interet_belge": 20, "potentiel_debat": 22, "legitimite": 22},
     "Un rapport d'un cabinet de conseil publié cette semaine chiffre l'impact des agents IA sur les fonctions administratives en Europe.",
     "En Belgique, les fonctions administratives représentent une part importante de l'emploi des PME.",
     "Les agents IA vont-ils détruire des emplois ou sauver les PME du manque de personnel ?", "cette semaine", ["Le Soir", "VRT NWS", "Trends-Tendances"], [],
     [("Reuters", "AI agents set to reshape a quarter of office jobs, study says", "GB", "en"),
      ("Les Echos", "Les agents IA vont bouleverser les métiers de bureau", "FR", "fr")]),
    ("Un géant américain lance un agent qui gère seul la comptabilité des petites entreprises", 71,
     {"actualite": 22, "interet_belge": 14, "potentiel_debat": 17, "legitimite": 23},
     "Le nouvel agent annoncé aux États-Unis automatise la saisie, le rapprochement bancaire et les relances clients.",
     "Les comptables et fiduciaires belges s'interrogent sur leur rôle et sur la conformité RGPD de ces outils américains.",
     "Peut-on confier sa comptabilité à un agent IA américain ?", "24 h", ["Data News", "L'Echo"], ["PME"],
     [("TechCrunch", "New autonomous bookkeeping agent targets small businesses", "US", "en"),
      ("The Verge", "This AI agent wants to do your books", "US", "en")]),
    ("Des éditeurs de presse européens attaquent des éditeurs d'IA pour utilisation de leurs articles", 58,
     {"actualite": 16, "interet_belge": 13, "potentiel_debat": 19, "legitimite": 10},
     "Une coalition d'éditeurs de presse a déposé plainte pour violation du droit d'auteur.",
     "Plusieurs groupes de presse belges suivent la procédure de près.", "L'IA doit-elle payer pour les contenus de presse ?", "cette semaine",
     ["La Libre Belgique", "RTBF"], [], [("Politico Europe", "European publishers sue AI firms over copyright", "EU", "en")]),
]


DEMO_POSITIONS = [
    {"etiquette": "Le contre-pied optimiste",
     "these": "Les agents IA ne vont pas vider les bureaux des PME belges : ils vont sauver celles qui n'arrivent plus à recruter.",
     "arguments": ["Les PME peinent déjà à recruter des profils administratifs : l'IA comble un manque avant de remplacer qui que ce soit.",
                   "Les tâches transformées sont les plus répétitives ; le temps libéré va à la relation client.",
                   "Interdire ou freiner l'adoption laisserait l'avantage aux grands groupes et aux acteurs non européens."],
     "citation": "Le vrai risque pour une PME belge, ce n'est pas l'IA qui prend des emplois, c'est de ne plus trouver personne pour faire le travail. Les agents IA sont une réponse à la pénurie, pas une menace.",
     "titre_presse": "« L'IA ne vole pas les emplois des PME, elle comble ceux que personne ne veut plus »",
     "contre_arguments": ["« Facile à dire pour un vendeur d'IA » : citer des cas clients mesurés et la supervision humaine imposée.",
                          "« Les métiers administratifs vont disparaître » : distinguer tâches automatisées et emplois, et parler de formation."],
     "risque": "modéré", "risque_note": "Peut paraître minimiser les inquiétudes : toujours associer le message à la formation et au contrôle humain.",
     "medias_cibles": ["Le Soir", "Trends-Tendances", "VRT NWS"]},
    {"etiquette": "L'alerte responsable",
     "these": "Oui, des emplois de bureau vont disparaître, et la Belgique doit préparer cette transition maintenant au lieu de la nier.",
     "arguments": ["Un emploi sur quatre transformé, c'est un choc comparable à l'informatisation des années 1990.",
                   "Les PME n'ont ni les moyens ni le temps de former leurs équipes seules.",
                   "Les acteurs de l'IA ont la responsabilité de dire la vérité sur l'impact de leurs outils."],
     "citation": "Dire que l'IA ne supprimera aucun emploi est un mensonge. Notre responsabilité, à nous qui la construisons, est d'aider les PME à requalifier leurs équipes avant que le choc n'arrive.",
     "titre_presse": "Un patron belge de l'IA met en garde : « Des emplois de bureau vont disparaître, préparons-nous »",
     "contre_arguments": ["« Vous vendez l'outil qui supprime ces emplois » : assumer et mettre en avant la supervision humaine.",
                          "« Discours alarmiste » : s'appuyer sur l'étude citée et proposer des mesures concrètes."],
     "risque": "élevé", "risque_note": "Message fort mais exposant : préparer des propositions concrètes (formation, accompagnement des PME).",
     "medias_cibles": ["De Standaard", "RTBF", "L'Echo"]},
]
DEMO_CP = {
    "titre": "Agents IA : la pénurie de personnel menace davantage les PME belges que l'IA",
    "sous_titre": "Pour Pierre van Steenberghe, l'étude relayée par Reuters, qui annonce la transformation d'un emploi de bureau sur quatre, doit être lue à la lumière du manque de bras dans les petites entreprises.",
    "chapo": "Une étude relayée cette semaine par Reuters estime qu'un emploi de bureau sur quatre sera transformé par les agents IA d'ici 2028 en Europe. Pierre van Steenberghe, CEO FLUGIA, y voit d'abord une réponse au manque de personnel qui freine les PME belges, à condition que l'humain garde le contrôle.",
    "paragraphes": [
        "Selon le rapport, les fonctions administratives, la comptabilité et le service client seront les plus concernées. Les agents IA prendraient en charge des tâches répétitives comme la saisie, les relances ou les réponses aux demandes simples, plutôt que des métiers entiers.",
        "En Belgique, de nombreuses PME peinent à pourvoir leurs postes administratifs. Pour Pierre van Steenberghe, l'enjeu n'est donc pas de remplacer des salariés, mais de permettre à des équipes réduites de faire face à la charge de travail, à condition que chaque action de l'IA reste validée par une personne.",
        "Il plaide pour un accompagnement des PME dans la formation de leurs équipes à ces outils, plutôt que pour un frein à leur adoption. Pierre van Steenberghe se tient à la disposition des médias pour commenter l'étude et ses conséquences pour l'emploi en Belgique.",
    ],
    "citation": "Le vrai risque pour une PME belge, ce n'est pas l'IA qui prend des emplois, c'est de ne plus trouver personne pour faire le travail. Les agents IA sont une réponse à la pénurie, à condition de rester sous contrôle humain.",
    "intertitre_citation": 1,
    "a_verifier": ["Nom exact du cabinet et titre de l'étude citée", "Chiffre sur les postes administratifs vacants en Belgique (non cité faute de source)"],
    "langue": "fr", "position": "Le contre-pied optimiste", "flugia": False,
}
DEMO_LI = {
    "accroches": ["Un emploi de bureau sur quatre va être transformé par l'IA d'ici 2028. Et pourtant, ce n'est pas ce qui m'inquiète pour nos PME.",
                  "On nous répète que l'IA va vider les bureaux. Dans les PME belges, le problème est exactement l'inverse.",
                  "Combien de postes administratifs sont vacants dans votre entreprise en ce moment ?"],
    "corps": "Une étude relayée cette semaine par Reuters chiffre l'impact des agents IA sur les métiers de bureau en Europe : saisie, relances, service client.\n\nLa réaction habituelle, c'est la peur.\nJe comprends. Mais je vois autre chose sur le terrain.\n\nLes PME que je rencontre ne cherchent pas à remplacer qui que ce soit.\nElles n'arrivent plus à recruter.\n\n→ Des dossiers qui s'accumulent\n→ Des clients qui attendent une réponse\n→ Des équipes réduites qui s'épuisent\n\nPour elles, l'IA n'est pas une menace. C'est une bouffée d'oxygène.\n\nÀ une condition, non négociable : chaque action de l'IA doit rester validée par une personne.\n\nLe vrai débat n'est donc pas « IA ou emplois ».\nC'est « comment former nos équipes à travailler avec elle ».",
    "question_finale": "Et vous, dans votre entreprise : l'IA vous fait plus peur qu'elle ne vous manque ?",
    "hashtags": ["IA", "PME", "Emploi", "Belgique", "FuturDuTravail"],
    "premier_commentaire": "L'étude dont je parle et mon communiqué complet : [lien à ajouter]",
    "visuel": "Citation en grand sur fond blanc : « Le vrai risque pour une PME belge, ce n'est pas l'IA qui prend des emplois, c'est de ne plus trouver personne pour faire le travail. » — avec votre photo et votre nom.",
    "langue": "fr", "flugia": False,
}


def seed_demo(db) -> None:
    """Sujets et articles fictifs pour visualiser la section Relations presse."""
    init(db)
    db.execute("DELETE FROM ui_presse_articles")
    db.execute("DELETE FROM ui_presse_sujets")
    now = datetime.now(timezone.utc)
    formats = ["communiqué de réaction", "carte blanche / opinion", "interview / expert", "commentaire court"]
    for i, (titre, sc, notes, resume, angle, question, urg, medias, kw, arts) in enumerate(DEMO):
        sid = f"demo{i}"
        stamp = (now - timedelta(hours=3 + 9 * i)).isoformat(timespec="seconds")
        details = {"pourquoi_maintenant": "Le sujet fait la une de la presse européenne depuis 24 heures.", "angle_belge": angle,
                   "question_debat": question, "format": formats[i], "urgence": urg, "medias_cibles": medias, "themes": [],
                   "notes": notes, "mots_cles": kw, "bonus_mots_cles": 5 if kw else 0}
        db.execute("INSERT INTO ui_presse_sujets (id, cree_le, maj_le, titre, resume, score, details, statut) VALUES (?, ?, ?, ?, ?, ?, ?, 'nouveau')",
                   (sid, stamp, stamp, titre, resume, sc, json.dumps(details, ensure_ascii=False)))
        if i == 1:  # un sujet déjà traité de bout en bout : 2 positions, une choisie, un communiqué
            li = {**DEMO_LI, "accroche": DEMO_LI["accroches"][0], "cree_le": stamp}
            li["texte"] = li_compose(li)
            cps = {"fr": {**DEMO_CP, "cree_le": stamp, "valide_le": stamp}, "linkedin": {"fr": li}}
            db.execute("UPDATE ui_presse_sujets SET statut = 'communique', positions = ?, position_choisie = 0, communiques = ?, decide_le = ? WHERE id = ?",
                       (json.dumps(DEMO_POSITIONS, ensure_ascii=False), json.dumps(cps, ensure_ascii=False), stamp, sid))
        elif i == 0:
            db.execute("UPDATE ui_presse_sujets SET statut = 'selectionne', decide_le = ? WHERE id = ?", (stamp, sid))
        for j, (src, t, pays, lang) in enumerate(arts):
            url = f"https://exemple.org/{sid}/{j}"
            db.execute("INSERT INTO ui_presse_articles (id, url, titre, source, langue, pays, publie_le, extrait, origine, collecte_le, sujet_id, mots_cles) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (hashlib.sha1(url.encode()).hexdigest()[:16], url, t, src, lang, pays, stamp, "", "demo", stamp, sid, ", ".join(kw)))
    db.commit()
