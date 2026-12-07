"""Automatisations DM (façon ManyChat) : un commentaire avec un mot-clé déclenche un message privé avec un lien suivi.

Fonctionnement :
  - Instagram et Facebook : entièrement automatique. Meta envoie chaque nouveau commentaire à la fonction Supabase
    `meta-webhook` (dossier supabase/functions), qui lit les automatisations ci-dessous, répond en public si demandé,
    envoie le DM (réponse privée au commentaire) et, sur Instagram, vérifie l'abonnement au compte avant d'envoyer le lien.
  - LinkedIn : mode assisté (LinkedIn n'autorise pas les messages automatiques). On saisit les personnes qui ont commenté,
    le Pilotage prépare le message avec son lien suivi, on l'envoie soi-même depuis LinkedIn.
  - Chaque lien envoyé est unique à la personne : la fonction Supabase `r` enregistre le clic puis redirige vers la page
    (avec les UTM pour GA4). Les aperçus de lien générés par les réseaux (robots) ne comptent pas comme des clics.

Ce module sert l'interface Streamlit (création, LinkedIn assisté, rapport) et les tests. La logique de déclenchement
(normalisation, mots-clés, publication) est la même que dans supabase/functions/meta-webhook/index.ts.
"""
from __future__ import annotations

import random
import re
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

RESEAUX = {"instagram": "Instagram", "facebook": "Facebook", "linkedin": "LinkedIn (assisté)"}
STATUTS = {
    "a_envoyer": "À envoyer (LinkedIn)",
    "attente_abonnement": "En attente d'abonnement",
    "lien_envoye": "Lien envoyé",
    "erreur": "Erreur d'envoi",
}
ROBOTS = ("facebookexternalhit", "facebot", "instagram", "linkedinbot", "twitterbot", "whatsapp", "telegrambot", "slackbot",
          "discordbot", "googlebot", "bingbot", "applebot", "skypeuripreview", "embedly", "preview", "crawler", "spider", "bot/")

SCHEMA = [
    # Pages Facebook (et comptes Instagram reliés) connectées à l'app Meta. Le jeton n'est lu que par les fonctions Supabase.
    """CREATE TABLE IF NOT EXISTS ui_dm_comptes (
        id TEXT PRIMARY KEY,
        reseau TEXT DEFAULT 'meta',
        nom TEXT,
        org_urn TEXT,
        token_expire TEXT,
        refresh_token TEXT,
        page_id TEXT,
        ig_id TEXT,
        ig_username TEXT,
        page_token TEXT,
        statut TEXT,
        actif INTEGER DEFAULT 1,
        connecte_le TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_dm_automations (
        id TEXT PRIMARY KEY,
        nom TEXT NOT NULL,
        reseau TEXT NOT NULL,
        compte_id TEXT,
        publication TEXT,
        mots_cles TEXT,
        exiger_abonnement INTEGER DEFAULT 0,
        reponse_publique TEXT,
        message TEXT,
        bouton TEXT,
        lien TEXT,
        lien_suivi INTEGER DEFAULT 1,
        bouton2 TEXT,
        lien2 TEXT,
        lien2_suivi INTEGER DEFAULT 1,
        message_abonnement TEXT,
        bouton_abonnement TEXT,
        bouton_suivre TEXT,
        message_non_abonne TEXT,
        actif INTEGER DEFAULT 1,
        cree_le TEXT,
        maj_le TEXT
    )""",
    # Une personne touchée par une automatisation (une seule fois par automatisation, même si elle recommente).
    """CREATE TABLE IF NOT EXISTS ui_dm_contacts (
        id TEXT PRIMARY KEY,
        automation_id TEXT NOT NULL,
        reseau TEXT NOT NULL,
        user_id TEXT,
        username TEXT,
        nom TEXT,
        profil_url TEXT,
        commentaire TEXT,
        comment_id TEXT,
        statut TEXT,
        lien_code TEXT,
        message TEXT,
        relances INTEGER DEFAULT 0,
        erreur TEXT,
        cree_le TEXT,
        maj_le TEXT,
        envoye_le TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_dm_liens (
        code TEXT PRIMARY KEY,
        automation_id TEXT,
        contact_id TEXT,
        url TEXT NOT NULL,
        no INTEGER DEFAULT 1,
        cree_le TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_dm_clics (
        id TEXT PRIMARY KEY,
        code TEXT NOT NULL,
        automation_id TEXT,
        contact_id TEXT,
        clique_le TEXT NOT NULL,
        robot INTEGER DEFAULT 0,
        no INTEGER DEFAULT 1,
        agent TEXT,
        referent TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_dm_evenements (
        id TEXT PRIMARY KEY,
        le TEXT NOT NULL,
        automation_id TEXT,
        contact_id TEXT,
        type TEXT NOT NULL,
        detail TEXT
    )""",
]
# Colonnes ajoutées après la première version (bases déjà créées) : ajoutées si absentes.
UPGRADES = [
    ("ui_dm_automations", "bouton_suivre", "TEXT"), ("ui_dm_automations", "message_non_abonne", "TEXT"),
    ("ui_dm_comptes", "reseau", "TEXT DEFAULT 'meta'"), ("ui_dm_comptes", "org_urn", "TEXT"),
    ("ui_dm_comptes", "token_expire", "TEXT"), ("ui_dm_comptes", "refresh_token", "TEXT"),
    ("ui_dm_automations", "compte_id", "TEXT"),
    ("ui_dm_automations", "lien_suivi", "INTEGER DEFAULT 1"), ("ui_dm_automations", "bouton2", "TEXT"),
    ("ui_dm_automations", "lien2", "TEXT"), ("ui_dm_automations", "lien2_suivi", "INTEGER DEFAULT 1"),
    ("ui_dm_liens", "no", "INTEGER DEFAULT 1"), ("ui_dm_clics", "no", "INTEGER DEFAULT 1"),
]

DEFAULTS = {
    "nom": "", "reseau": "instagram", "compte_id": "", "publication": "", "mots_cles": "", "exiger_abonnement": 0, "reponse_publique": "",
    "message": "Hello {prenom} 👋 Merci pour ton commentaire ! Voici le lien promis :",
    "bouton": "Recevoir le lien",
    "lien": "https://flugia.com",
    "lien_suivi": 1,
    "bouton2": "",
    "lien2": "",
    "lien2_suivi": 1,
    "message_abonnement": "Hello {prenom} 👋 Merci pour ton commentaire ! Pour recevoir le lien, abonne-toi à notre compte "
                          "(bouton « S'abonner »), puis appuie sur « C'est fait ».",
    "bouton_suivre": "S'abonner",
    "bouton_abonnement": "C'est fait ✅",
    "message_non_abonne": "Je ne vois pas encore ton abonnement 🙈 Abonne-toi avec le bouton ci-dessous, puis appuie à nouveau "
                          "sur « C'est fait » pour recevoir le lien.",
    "actif": 1,
}
COLS = ["id", "nom", "reseau", "compte_id", "publication", "mots_cles", "exiger_abonnement", "reponse_publique", "message", "bouton", "lien",
        "lien_suivi", "bouton2", "lien2", "lien2_suivi", "message_abonnement", "bouton_abonnement", "bouton_suivre", "message_non_abonne", "actif", "cree_le", "maj_le"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : les tables existent déjà)
        db.conn.rollback()
    for table, col, typ in UPGRADES:
        try:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            db.commit()
        except Exception:  # noqa: BLE001  (colonne déjà présente ou pas de droit)
            db.conn.rollback()


# ------------------------------------------------------------------ déclenchement (identique à la fonction meta-webhook)
def normalize(text: str) -> str:
    """Minuscules, sans accents ni ponctuation, espaces simples."""
    t = unicodedata.normalize("NFD", (text or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def keywords(raw: str) -> list[str]:
    """Mots-clés séparés par des virgules ; « * » = n'importe quel commentaire."""
    out = []
    for x in re.split(r"[,;\n]", raw or ""):
        k = "*" if x.strip() == "*" else normalize(x)
        if k and k not in out:
            out.append(k)
    return out


def keyword_hit(comment: str, raw_keywords: str) -> str | None:
    """Le mot-clé trouvé dans le commentaire (mot entier, sans tenir compte des accents ni de la casse), sinon None."""
    kws = keywords(raw_keywords)
    if "*" in kws:
        return "*"
    text = f" {normalize(comment)} "
    return next((k for k in kws if f" {k} " in text), None)


def post_matches(publication: str, post_id: str | None, permalink: str | None = None) -> bool:
    """publication vide = toutes ; sinon identifiant de la publication ou son adresse (Instagram : /p/ ou /reel/)."""
    pub = (publication or "").strip()
    if not pub:
        return True
    pid = post_id or ""
    if pub == pid or (pid and pid.endswith("_" + pub)) or (pid and "_" in pid and pub == pid.split("_", 1)[1]):
        return True
    m = re.search(r"instagram\.com/(?:[^/]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", pub)
    if m and permalink:
        m2 = re.search(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", permalink)
        return bool(m2 and m2.group(1) == m.group(1))
    if "facebook.com" in pub and pid:
        return pid.split("_")[-1] in pub
    return False


def first_name(nom: str | None, username: str | None) -> str:
    n = (nom or "").strip().split()
    return n[0] if n else (username or "").lstrip("@") or ""


def render(template: str, nom: str | None = None, username: str | None = None) -> str:
    out = (template or "").replace("{prenom}", first_name(nom, username)).replace("{username}", (username or "").lstrip("@"))
    return re.sub(r"[ \t]+([,.])", r"\1", re.sub(r"[ \t]{2,}", " ", out)).strip()


def public_reply(variants: str, rnd: random.Random | None = None) -> str | None:
    opts = [v.strip() for v in (variants or "").split("\n") if v.strip()]
    return (rnd or random).choice(opts) if opts else None


def is_robot(agent: str | None) -> bool:
    a = (agent or "").lower()
    return not a or any(r in a for r in ROBOTS)


def with_utm(url: str, reseau: str, campagne: str) -> str:
    """Ajoute utm_source / utm_medium / utm_campaign (sans écraser ceux déjà présents) pour retrouver les visites dans GA4."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return url
        q = dict(parse_qsl(parts.query, keep_blank_values=True))
        for k, v in (("utm_source", reseau), ("utm_medium", "dm"), ("utm_campaign", campagne)):
            q.setdefault(k, v)
        return urlunsplit(parts._replace(query=urlencode(q)))
    except ValueError:
        return url


def slug(text: str) -> str:
    return normalize(text).replace(" ", "-")[:60] or "automatisation"


# ------------------------------------------------------------------ liens suivis
SUPABASE_PROJECT = "fklqbarlyxyzxvlsnaeu"  # projet « FLUGIA - Data Marketing », où tournent les fonctions meta-webhook et r


def link_base(database_url: str = "", override: str | None = None) -> str:
    """Adresse des liens suivis : fonction Supabase `r` du projet (déduite de DATABASE_URL), ou réglage manuel."""
    if override:
        return override.rstrip("/") + "/"
    ref = None
    try:
        u = urlsplit(database_url or "")
        host, user = (u.hostname or ""), unquote(u.username or "")
        m = re.fullmatch(r"(?:db\.)?([a-z0-9]{20})\.supabase\.co", host)
        if m:
            ref = m.group(1)  # connexion directe : db.<projet>.supabase.co
        elif "." in user and re.fullmatch(r"[a-z0-9]{20}", user.rsplit(".", 1)[1]):
            ref = user.rsplit(".", 1)[1]  # pooler Supabase : utilisateur <nom>.<projet>
    except ValueError:
        pass
    return f"https://{ref or SUPABASE_PROJECT}.supabase.co/functions/v1/r/"


def new_code() -> str:
    return secrets.token_urlsafe(6).replace("-", "a").replace("_", "b")[:8]


def links(auto: dict) -> list[dict]:
    """Les liens du message (1 ou 2) : numéro, texte du bouton, adresse, suivi ou non."""
    out = []
    for no, b, u, t in ((1, "bouton", "lien", "lien_suivi"), (2, "bouton2", "lien2", "lien2_suivi")):
        url = (auto.get(u) or "").strip()
        if url:
            out.append({"no": no, "bouton": (auto.get(b) or "").strip() or "Ouvrir le lien", "url": url,
                        "suivi": int(auto.get(t) if auto.get(t) is not None else 1)})
    return out


def create_link(db, auto: dict, contact_id: str, base: str, no: int = 1, url: str | None = None) -> str:
    code = new_code()
    db.execute("INSERT INTO ui_dm_liens (code, automation_id, contact_id, url, no, cree_le) VALUES (?, ?, ?, ?, ?, ?)",
               (code, auto["id"], contact_id, url if url is not None else (auto.get("lien") or ""), no, _now()))
    return base + code


def person_links(db, auto: dict, contact_id: str, base: str) -> list[dict]:
    """Adresses à envoyer à une personne : lien suivi unique pour les liens suivis, adresse d'origine sinon."""
    return [{**l, "envoye": create_link(db, auto, contact_id, base, l["no"], l["url"]) if l["suivi"] else l["url"]}
            for l in links(auto)]


# ------------------------------------------------------------------ automatisations
def list_automations(db) -> list[dict]:
    try:
        return db.query("SELECT * FROM ui_dm_automations ORDER BY cree_le DESC")
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return []


def save_automation(db, a: dict) -> str:
    row = {**DEFAULTS, **{k: v for k, v in a.items() if v is not None}}
    row["id"] = row.get("id") or uuid.uuid4().hex[:10]
    row["exiger_abonnement"] = int(bool(row["exiger_abonnement"])) if row["reseau"] == "instagram" else 0
    row["lien_suivi"], row["lien2_suivi"] = int(bool(row["lien_suivi"])), int(bool(row["lien2_suivi"]))
    row["actif"] = int(bool(row["actif"]))
    now = _now()
    row["cree_le"] = row.get("cree_le") or now
    row["maj_le"] = now
    vals = [row.get(c) for c in COLS]
    upd = ", ".join(f"{c} = excluded.{c}" for c in COLS if c not in ("id", "cree_le"))
    db.execute(f"INSERT INTO ui_dm_automations ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))}) "
               f"ON CONFLICT (id) DO UPDATE SET {upd}", vals)
    db.commit()
    return row["id"]


def set_active(db, auto_id: str, actif: bool) -> None:
    db.execute("UPDATE ui_dm_automations SET actif = ?, maj_le = ? WHERE id = ?", (int(actif), _now(), auto_id))
    db.commit()


def delete_automation(db, auto_id: str) -> None:
    """Supprime l'automatisation ; l'historique (personnes, clics) reste dans le rapport."""
    db.execute("DELETE FROM ui_dm_automations WHERE id = ?", (auto_id,))
    db.commit()


def log(db, type_: str, auto_id: str | None = None, contact_id: str | None = None, detail: str = "") -> None:
    db.execute("INSERT INTO ui_dm_evenements (id, le, automation_id, contact_id, type, detail) VALUES (?, ?, ?, ?, ?, ?)",
               (uuid.uuid4().hex, _now(), auto_id, contact_id, type_, detail))


# ------------------------------------------------------------------ comptes connectés (Pages Facebook / Instagram)
def list_comptes(db) -> list[dict]:
    """Comptes connectés, sans le jeton."""
    try:
        return db.query("SELECT id, COALESCE(reseau, 'meta') AS reseau, nom, page_id, ig_id, ig_username, org_urn, statut, actif, "
                        "connecte_le, token_expire FROM ui_dm_comptes ORDER BY nom")
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return []


def set_compte_active(db, compte_id: str, actif: bool) -> None:
    db.execute("UPDATE ui_dm_comptes SET actif = ? WHERE id = ?", (int(actif), compte_id))
    db.commit()


def compte_label(c: dict) -> str:
    return c.get("nom") or c.get("page_id") or "?"


def comptes_for(comptes: list[dict], reseau: str) -> list[dict]:
    """Comptes utilisables pour un réseau : Pages Meta (Instagram exige un compte Instagram relié) ou pages entreprise LinkedIn."""
    fam = "linkedin" if reseau == "linkedin" else "meta"
    return [c for c in comptes if int(c.get("actif") or 0) and (c.get("reseau") or "meta") == fam
            and (reseau != "instagram" or c.get("ig_id"))]


def linkedin_post_urn(publication: str) -> str | None:
    """URN d'un post LinkedIn à partir de son adresse (…/feed/update/urn:li:activity:123, …-activity-123-…) ou de l'URN."""
    p = (publication or "").strip()
    m = re.search(r"urn:li:(activity|share|ugcPost):(\d+)", p) or re.search(r"(activity|share|ugcPost)[-:](\d{10,})", p)
    return f"urn:li:{m.group(1)}:{m.group(2)}" if m else None


# ------------------------------------------------------------------ LinkedIn assisté
def parse_people(raw: str) -> list[dict]:
    """Une personne par ligne : « Nom | adresse du profil | commentaire » (adresse et commentaire facultatifs)."""
    people = []
    for line in (raw or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if not parts or not parts[0]:
            continue
        url = next((p for p in parts[1:] if "linkedin.com" in p or p.startswith("http")), "")
        rest = [p for p in parts[1:] if p and p != url]
        people.append({"nom": parts[0], "profil_url": url, "commentaire": rest[0] if rest else ""})
    return people


def add_linkedin_person(db, auto: dict, nom: str, profil_url: str, commentaire: str, base: str) -> dict | None:
    """Ajoute une personne à contacter et prépare son message (lien suivi unique). None si elle est déjà dans la liste."""
    key = (profil_url or normalize(nom)).strip().rstrip("/").lower()
    cid = f"{auto['id']}:{key}"
    if db.query("SELECT id FROM ui_dm_contacts WHERE id = ?", (cid,)):
        return None
    sent = person_links(db, auto, cid, base)
    msg = render(auto.get("message") or "", nom=nom) + "".join(f"\n{l['envoye']}" for l in sent)
    code = next((l["envoye"].rsplit("/", 1)[-1] for l in sent if l["suivi"]), None)
    now = _now()
    db.execute("INSERT INTO ui_dm_contacts (id, automation_id, reseau, user_id, username, nom, profil_url, commentaire, statut, "
               "lien_code, message, cree_le, maj_le) VALUES (?, ?, 'linkedin', ?, ?, ?, ?, ?, 'a_envoyer', ?, ?, ?, ?)",
               (cid, auto["id"], key, None, nom, profil_url, commentaire, code, msg, now, now))
    log(db, "a_envoyer", auto["id"], cid, nom)
    db.commit()
    return {"id": cid, "message": msg}


def mark_sent(db, contact_id: str, sent: bool = True) -> None:
    now = _now()
    db.execute("UPDATE ui_dm_contacts SET statut = ?, envoye_le = ?, maj_le = ? WHERE id = ?",
               ("lien_envoye" if sent else "a_envoyer", now if sent else None, now, contact_id))
    if sent:
        auto = db.query("SELECT automation_id FROM ui_dm_contacts WHERE id = ?", (contact_id,))
        log(db, "lien_envoye", auto[0]["automation_id"] if auto else None, contact_id, "envoyé à la main sur LinkedIn")
    db.commit()


def delete_contact(db, contact_id: str) -> None:
    db.execute("DELETE FROM ui_dm_contacts WHERE id = ?", (contact_id,))
    db.commit()


# ------------------------------------------------------------------ rapport
def load(db, since: str | None = None) -> dict:
    """Automatisations, personnes, clics (robots compris, colonne robot) et derniers événements."""
    out = {"automations": [], "contacts": [], "clics": [], "evenements": []}
    try:
        out["automations"] = db.query("SELECT * FROM ui_dm_automations ORDER BY cree_le DESC")
        w, p = (" WHERE cree_le >= ?", (since,)) if since else ("", ())
        out["contacts"] = db.query("SELECT * FROM ui_dm_contacts" + w + " ORDER BY cree_le DESC", p)
        w, p = (" WHERE clique_le >= ?", (since,)) if since else ("", ())
        out["clics"] = db.query("SELECT * FROM ui_dm_clics" + w + " ORDER BY clique_le", p)
        out["evenements"] = db.query("SELECT * FROM ui_dm_evenements ORDER BY le DESC LIMIT 300")
    except Exception:  # noqa: BLE001  (tables pas encore créées)
        db.conn.rollback()
    return out


def summary(automations: list[dict], contacts: list[dict], clics: list[dict]) -> list[dict]:
    """Une ligne par automatisation : personnes, DM, abonnements, liens envoyés, clics, cliqueurs, taux de clic."""
    human = [c for c in clics if not int(c.get("robot") or 0)]
    names = {a["id"]: a for a in automations}
    ids = list(names) + sorted({c["automation_id"] for c in contacts if c["automation_id"] not in names})
    rows = []
    for aid in ids:
        a = names.get(aid, {"nom": "(supprimée)", "reseau": next((c["reseau"] for c in contacts if c["automation_id"] == aid), "")})
        cs = [c for c in contacts if c["automation_id"] == aid]
        sent = [c for c in cs if c.get("statut") == "lien_envoye"]
        ck = [c for c in human if c.get("automation_id") == aid]
        clickers = {c.get("contact_id") for c in ck}
        rows.append({
            "id": aid, "nom": a["nom"], "reseau": a.get("reseau", ""), "actif": int(a.get("actif") or 0),
            "personnes": len(cs),
            "attente_abonnement": sum(1 for c in cs if c.get("statut") == "attente_abonnement"),
            "a_envoyer": sum(1 for c in cs if c.get("statut") == "a_envoyer"),
            "erreurs": sum(1 for c in cs if c.get("statut") == "erreur"),
            "liens_envoyes": len(sent), "clics": len(ck), "cliqueurs": len(clickers),
            "taux_clic": round(100 * len(clickers) / len(sent), 1) if sent else None,
        })
    return rows


def per_link(automations: list[dict], contacts: list[dict], clics: list[dict]) -> list[dict]:
    """Une ligne par lien de chaque automatisation : suivi ou non, clics et personnes qui ont cliqué."""
    human = [c for c in clics if not int(c.get("robot") or 0)]
    rows = []
    for a in automations:
        sent = sum(1 for c in contacts if c["automation_id"] == a["id"] and c.get("statut") == "lien_envoye")
        for l in links(a):
            ck = [c for c in human if c.get("automation_id") == a["id"] and int(c.get("no") or 1) == l["no"]]
            who = {c.get("contact_id") for c in ck}
            rows.append({"automation_id": a["id"], "automatisation": a["nom"], "reseau": a.get("reseau"), "no": l["no"],
                         "bouton": l["bouton"], "url": l["url"], "suivi": l["suivi"], "liens_envoyes": sent,
                         "clics": len(ck) if l["suivi"] else None, "cliqueurs": len(who) if l["suivi"] else None,
                         "taux_clic": round(100 * len(who) / sent, 1) if l["suivi"] and sent else None})
    return rows


def per_person(contacts: list[dict], clics: list[dict]) -> list[dict]:
    human = [c for c in clics if not int(c.get("robot") or 0)]
    by: dict[str, list] = {}
    for c in human:
        by.setdefault(c.get("contact_id"), []).append(c["clique_le"])
    rows = []
    for c in contacts:
        ts = sorted(by.get(c["id"], []))
        rows.append({**c, "clics": len(ts), "premier_clic": ts[0] if ts else None, "dernier_clic": ts[-1] if ts else None})
    return rows


# ------------------------------------------------------------------ démonstration
def seed_demo(db) -> None:
    """Automatisations et résultats fictifs pour visualiser la section."""
    init(db)
    for t in ("ui_dm_comptes", "ui_dm_automations", "ui_dm_contacts", "ui_dm_liens", "ui_dm_clics", "ui_dm_evenements"):
        db.execute(f"DELETE FROM {t}")
    rnd = random.Random(11)
    now = datetime.now(timezone.utc)
    for cid_, nom_, ig_, user_ in (("111", "FLUGIA", "1781", "flugia.ai"), ("222", "Elavi Agency", None, None)):
        db.execute("INSERT INTO ui_dm_comptes (id, reseau, nom, page_id, ig_id, ig_username, page_token, statut, actif, connecte_le) "
                   "VALUES (?, 'meta', ?, ?, ?, ?, NULL, 'ok', 1, ?)", (cid_, nom_, cid_, ig_, user_, now.isoformat(timespec="seconds")))
    db.execute("INSERT INTO ui_dm_comptes (id, reseau, nom, org_urn, statut, actif, connecte_le, token_expire) "
               "VALUES ('li:333', 'linkedin', 'FLUGIA', 'urn:li:organization:333', 'ok', 1, ?, ?)",
               (now.isoformat(timespec="seconds"), (now + timedelta(days=55)).isoformat(timespec="seconds")))
    autos = [
        {"id": "demo-ig", "nom": "Guide IA pour PME (Reel)", "reseau": "instagram", "compte_id": "111", "mots_cles": "GUIDE, guide ia",
         "exiger_abonnement": 1, "reponse_publique": "Envoyé en DM 📩\nC'est dans tes messages ✨\nRegarde tes DM 👀",
         "message": "Hello {prenom} 👋 Merci ! Voici le guide « 10 tâches à confier à l'IA dès lundi » :",
         "bouton": "Télécharger le guide", "lien": "https://flugia.com/guide-ia",
         "bouton2": "Réserver une démo", "lien2": "https://flugia.com/demo"},
        {"id": "demo-fb", "nom": "Démo gratuite (post Facebook)", "reseau": "facebook", "compte_id": "111", "mots_cles": "DEMO",
         "reponse_publique": "Je t'ai envoyé le lien en message privé 😉", "message": "Bonjour {prenom}, voici le lien pour réserver votre démo :",
         "bouton": "Réserver ma démo", "lien": "https://flugia.com/demo",
         "bouton2": "Voir le site", "lien2": "https://flugia.com", "lien2_suivi": 0},
        {"id": "demo-li", "nom": "Livre blanc AI Act (LinkedIn)", "reseau": "linkedin", "compte_id": "li:333", "mots_cles": "AIACT",
         "message": "Bonjour {prenom}, merci pour votre commentaire ! Comme promis, le livre blanc sur l'AI Act :",
         "lien": "https://flugia.com/livre-blanc-ai-act"},
    ]
    for a in autos:
        save_automation(db, a)
        db.execute("UPDATE ui_dm_automations SET cree_le = ? WHERE id = ?", ((now - timedelta(days=40)).isoformat(timespec="seconds"), a["id"]))
    prenoms = ["Sophie", "Thomas", "Julie", "Maxime", "Laura", "Nicolas", "Emma", "Lucas", "Camille", "Hugo", "Sarah", "Antoine",
               "Manon", "Pieter", "Lien", "Wout", "Inès", "Karim", "Elise", "Bram"]
    volumes = {"demo-ig": 140, "demo-fb": 45, "demo-li": 18}
    for a in autos:
        for i in range(volumes[a["id"]]):
            t = now - timedelta(days=rnd.random() ** 1.4 * 35, minutes=rnd.randint(0, 600))
            pn = rnd.choice(prenoms)
            uname = f"{pn.lower()}.{rnd.choice(['be', 'pro', 'biz', 'conseil', 'immo', 'coach'])}{rnd.randint(1, 99)}"
            cid = f"{a['id']}:{i}"
            r = rnd.random()
            if a["reseau"] == "linkedin":
                statut = "a_envoyer" if i < 4 else "lien_envoye"
            elif a["reseau"] == "instagram":
                statut = "attente_abonnement" if r < 0.18 else ("erreur" if r < 0.21 else "lien_envoye")
            else:
                statut = "erreur" if r < 0.04 else "lien_envoye"
            code = f"d{a['id'][-2:]}{i:04d}"
            iso = t.isoformat(timespec="seconds")
            db.execute("INSERT INTO ui_dm_contacts (id, automation_id, reseau, user_id, username, nom, profil_url, commentaire, comment_id, "
                       "statut, lien_code, message, relances, erreur, cree_le, maj_le, envoye_le) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (cid, a["id"], a["reseau"], str(1000 + i), None if a["reseau"] == "linkedin" else uname,
                        f"{pn} {rnd.choice(['Dubois', 'Peeters', 'Janssens', 'Lambert', 'Maes', 'Martin', 'Claes'])}",
                        f"https://www.linkedin.com/in/{uname.replace('.', '-')}" if a["reseau"] == "linkedin" else None,
                        rnd.choice(a["mots_cles"].split(",")).strip() + rnd.choice(["", " 🙏", " svp", " !"]), None, statut, code,
                        render(a["message"], nom=pn) + "\n" + link_base() + code if a["reseau"] == "linkedin" else None, 0, "Message refusé par Meta (la personne n'accepte pas les messages)" if statut == "erreur" else None,
                        iso, iso, iso if statut == "lien_envoye" else None))
            db.execute("INSERT INTO ui_dm_liens (code, automation_id, contact_id, url, no, cree_le) VALUES (?, ?, ?, ?, 1, ?)",
                       (code, a["id"], cid, a["lien"], iso))
            if a["id"] == "demo-ig":
                db.execute("INSERT INTO ui_dm_liens (code, automation_id, contact_id, url, no, cree_le) VALUES (?, ?, ?, ?, 2, ?)",
                           (code + "b", a["id"], cid, a["lien2"], iso))
            if statut == "lien_envoye":
                db.execute("INSERT INTO ui_dm_clics (id, code, automation_id, contact_id, clique_le, robot, agent, referent) "
                           "VALUES (?, ?, ?, ?, ?, 1, 'facebookexternalhit/1.1', NULL)",
                           (uuid.uuid4().hex, code, a["id"], cid, (t + timedelta(seconds=3)).isoformat(timespec="seconds")))
                p_click = {"instagram": 0.62, "facebook": 0.48, "linkedin": 0.55}[a["reseau"]]
                if rnd.random() < p_click:
                    for k in range(1 + (rnd.random() < 0.25)):
                        db.execute("INSERT INTO ui_dm_clics (id, code, automation_id, contact_id, clique_le, robot, no, agent, referent) "
                                   "VALUES (?, ?, ?, ?, ?, 0, 1, 'Mozilla/5.0 (iPhone)', NULL)",
                                   (uuid.uuid4().hex, code, a["id"], cid,
                                    (t + timedelta(minutes=rnd.randint(1, 180) + 1440 * k)).isoformat(timespec="seconds")))
                if a["id"] == "demo-ig" and rnd.random() < 0.22:
                    db.execute("INSERT INTO ui_dm_clics (id, code, automation_id, contact_id, clique_le, robot, no, agent, referent) "
                               "VALUES (?, ?, ?, ?, ?, 0, 2, 'Mozilla/5.0 (iPhone)', NULL)",
                               (uuid.uuid4().hex, code + "b", a["id"], cid, (t + timedelta(hours=rnd.randint(1, 48))).isoformat(timespec="seconds")))
    db.commit()
