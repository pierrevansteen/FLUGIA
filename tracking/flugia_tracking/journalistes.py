"""Fichier presse automatique et gratuit : journalistes belges et français qui écrivent sur l'IA.

  1. repérage  : signatures des articles collectés par la veille (flux des médias) et, pour quelques articles
                 récents, lecture de la signature sur la page de l'article (données structurées de la page) ;
  2. fichier   : ui_presse_journalistes (nom, média, articles récents sur l'IA, coordonnées complétées à la main) ;
  3. ciblage   : pour un communiqué validé, les journalistes les plus pertinents (sujets traités, langue, média visé) ;
  4. e-mails   : un e-mail personnalisé par journaliste (Claude), à ouvrir dans Gmail ou la messagerie, puis suivi.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import requests

from . import presse

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ui_presse_journalistes (
        id TEXT PRIMARY KEY,
        nom TEXT NOT NULL,
        media TEXT,
        pays TEXT,
        langue TEXT,
        email TEXT,
        telephone TEXT,
        page_auteur TEXT,
        linkedin TEXT,
        notes TEXT,
        source TEXT NOT NULL DEFAULT 'auto',
        articles TEXT,
        nb_ia INTEGER DEFAULT 0,
        derniere_parution TEXT,
        actif INTEGER DEFAULT 1,
        cree_le TEXT NOT NULL,
        maj_le TEXT NOT NULL,
        email_source TEXT,
        supprime INTEGER DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS ui_presse_contacts (
        id TEXT PRIMARY KEY,
        journaliste_id TEXT NOT NULL,
        sujet_id TEXT,
        langue TEXT,
        objet TEXT,
        message TEXT,
        statut TEXT NOT NULL DEFAULT 'brouillon',
        cree_le TEXT NOT NULL,
        maj_le TEXT NOT NULL,
        envoye_le TEXT
    )""",
]
NEW_COLUMNS = {"email_source": "TEXT", "supprime": "INTEGER DEFAULT 0"}  # ajoutées après la première version
EMAIL_SOURCES = {"publie": "E-mail publié", "format": "Format du média (à vérifier)", "redaction": "Adresse de la rédaction",
                 "manuel": "Saisi à la main"}
STATUTS = {"brouillon": "À envoyer", "envoye": "Envoyé", "repondu": "A répondu", "article": "Article publié", "sans_suite": "Sans suite"}
UA_PAGE = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/124 Safari/537.36"}


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : les tables existent déjà)
        db.conn.rollback()
    try:
        cols = {r.get("column_name") or r.get("name") for r in (
            db.query("SELECT column_name FROM information_schema.columns WHERE table_name = 'ui_presse_journalistes'")
            if db.kind == "postgres" else db.query("PRAGMA table_info(ui_presse_journalistes)"))}
        for col, typ in NEW_COLUMNS.items():
            if cols and col not in cols:
                db.execute(f"ALTER TABLE ui_presse_journalistes ADD COLUMN {col} {typ}")
        db.commit()
    except Exception:  # noqa: BLE001
        db.conn.rollback()


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def jid(nom: str, media: str) -> str:
    return hashlib.sha1(f"{norm(nom)}|{norm(media)}".encode()).hexdigest()[:16]


def split_authors(value: str | None, generic: set[str]) -> list[str]:
    """« Jean Dupont et Marie Martin » -> deux noms ; ignore rédactions, agences et noms de médias."""
    if not value:
        return []
    out = []
    for part in re.split(r"\s*(?:,|;|&|\bet\b|\ben\b|\band\b|/)\s*", value):
        name = presse.clean_author(part)
        if not name or norm(name) in generic or len(name) < 4 or len(name) > 60:
            continue
        words = norm(name).split()
        if "@" in name or any(ch.isdigit() for ch in name) or len(words) < 2 or len(set(words)) < len(words):  # prénom + nom
            continue
        if all(w in generic or any(w in g.split() for g in generic) for w in words):  # « Belga Belga », « Le Vif »…
            continue
        out.append(name)
    return out


# ------------------------------------------------------------------ 1. repérage des signatures
def authors_from_html(page: str) -> list[tuple[str, str | None]]:
    """(nom, page auteur) depuis les données structurées (JSON-LD) ou les balises meta de la page."""  # noqa: D401
    out: list[tuple[str, str | None]] = []
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack += d
                continue
            if not isinstance(d, dict):
                continue
            stack += d.get("@graph", []) if isinstance(d.get("@graph"), list) else []
            a = d.get("author")
            for x in (a if isinstance(a, list) else [a] if a else []):
                name = x.get("name") if isinstance(x, dict) else x
                if isinstance(name, str) and name.strip():
                    out.append((html.unescape(name.strip()), x.get("url") if isinstance(x, dict) else None))
    if not out:
        for m in re.finditer(r'<meta[^>]+(?:name|property)=["\'](?:author|article:author|parsely-author)["\'][^>]+content=["\']([^"\']+)',
                             page, re.I):
            if not m.group(1).startswith("http"):
                out.append((html.unescape(m.group(1)), None))
    return out


def enrich_authors(db, limit: int = 60, log=print) -> int:
    """Lit la signature sur la page des articles récents belges / français liés à l'IA qui n'en ont pas."""
    since = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
    rows = db.query("SELECT id, url, titre, extrait FROM ui_presse_articles WHERE auteur IS NULL AND collecte_le >= ? "
                    "AND pays IN ('BE', 'FR') AND origine IN ('gdelt', 'rss', 'media')", (since,))
    rows = [r for r in rows if presse.AI_TERMS.search(f"{r['titre']} {r.get('extrait') or ''}")][:limit]
    found = 0
    for r in rows:
        try:
            resp = requests.get(r["url"], headers=UA_PAGE, timeout=12)
            names = authors_from_html(resp.text) if resp.ok else []
        except Exception:  # noqa: BLE001  (page bloquée ou lente : on passe)
            names = []
        value = ", ".join(n for n, _u in names[:3]) if names else "-"
        db.execute("UPDATE ui_presse_articles SET auteur = ? WHERE id = ?", (value, r["id"]))
        found += bool(names)
    db.commit()
    log(f"Fichier presse : signature trouvée sur {found} page(s) d'article sur {len(rows)}")
    return found


# ------------------------------------------------------------------ 2. fichier presse
def update(db, cfg: dict | None = None, log=print) -> dict:
    """Met à jour ui_presse_journalistes depuis les articles signés et liés à l'IA (90 derniers jours)."""
    cfg = cfg or presse.config()
    init(db)
    generic = {norm(g) for g in cfg.get("signatures_generiques", [])} | {norm(m["nom"]) for m in cfg.get("medias", [])}
    since = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    rows = db.query("SELECT url, titre, extrait, source, pays, langue, publie_le, collecte_le, auteur FROM ui_presse_articles "
                    "WHERE auteur IS NOT NULL AND auteur <> '-' AND collecte_le >= ? AND pays IN ('BE', 'FR')", (since,))
    people: dict[str, dict] = {}
    for r in rows:
        if not presse.AI_TERMS.search(f"{r['titre']} {r.get('extrait') or ''}"):
            continue
        for name in split_authors(r["auteur"], generic):
            key = jid(name, r["source"])
            p = people.setdefault(key, {"nom": name, "media": r["source"], "pays": r["pays"], "langue": r["langue"], "articles": []})
            p["articles"].append({"titre": r["titre"], "url": r["url"], "date": (r["publie_le"] or r["collecte_le"] or "")[:10]})
    known = {r["id"]: r for r in db.query("SELECT id, articles, page_auteur FROM ui_presse_journalistes")}
    stamp, new = presse.now_iso(), 0
    for key, p in people.items():
        arts = {a["url"]: a for a in json.loads((known.get(key) or {}).get("articles") or "[]")}
        arts.update({a["url"]: a for a in p["articles"]})
        lst = sorted(arts.values(), key=lambda a: a.get("date") or "", reverse=True)[:15]
        last = lst[0]["date"] if lst else None
        if key in known:
            db.execute("UPDATE ui_presse_journalistes SET articles = ?, nb_ia = ?, derniere_parution = ?, maj_le = ? WHERE id = ?",
                       (json.dumps(lst, ensure_ascii=False), len(arts), last, stamp, key))
        else:
            new += 1
            db.execute("INSERT INTO ui_presse_journalistes (id, nom, media, pays, langue, source, articles, nb_ia, "
                       "derniere_parution, actif, cree_le, maj_le) VALUES (?, ?, ?, ?, ?, 'auto', ?, ?, ?, 1, ?, ?)",
                       (key, p["nom"], p["media"], p["pays"], p["langue"], json.dumps(lst, ensure_ascii=False),
                        len(arts), last, stamp, stamp))
    db.commit()
    log(f"Fichier presse : {len(people)} journaliste(s) qui écrivent sur l'IA, dont {new} nouveau(x)")
    return {"journalistes": len(people), "nouveaux": new}


def run(db, log=print) -> dict:
    cfg = presse.config()
    init(db)
    enrich_authors(db, log=log)
    return update(db, cfg, log=log)


def load(db) -> list[dict]:
    try:
        rows = db.query("SELECT * FROM ui_presse_journalistes ORDER BY actif DESC, nb_ia DESC, nom")
        rows = [r for r in rows if not r.get("supprime")]
    except Exception:  # noqa: BLE001  (table pas encore créée)
        db.conn.rollback()
        return []
    for r in rows:
        try:
            r["articles"] = json.loads(r.get("articles") or "[]")
        except ValueError:
            r["articles"] = []
    return rows


def load_contacts(db) -> list[dict]:
    try:
        return db.query("SELECT * FROM ui_presse_contacts ORDER BY maj_le DESC")
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return []


def save_journalist(db, j: dict) -> str:
    """Ajout manuel ou modification de la fiche (identité, coordonnées, notes, actif)."""
    init(db)
    key = j.get("id") or jid(j["nom"], j.get("media") or "")
    stamp = presse.now_iso()
    exists = db.query("SELECT id, email, email_source FROM ui_presse_journalistes WHERE id = ?", (key,))
    fields = {k: (str(j.get(k)).strip() if j.get(k) not in (None, "") else None)
              for k in ("nom", "media", "pays", "langue", "email", "telephone", "page_auteur", "linkedin", "notes", "email_source")}
    if fields["email"] and not fields["email_source"]:
        old = exists[0] if exists else {}
        fields["email_source"] = old.get("email_source") if old.get("email") == fields["email"] else "manuel"
    if not fields["email"]:
        fields["email_source"] = None
    fields["actif"] = 1 if j.get("actif", True) else 0
    if exists:
        cols = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE ui_presse_journalistes SET {cols}, supprime = 0, maj_le = ? WHERE id = ?", (*fields.values(), stamp, key))
    else:
        db.execute("INSERT INTO ui_presse_journalistes (id, nom, media, pays, langue, email, telephone, page_auteur, linkedin, notes, "
                   "email_source, actif, source, articles, nb_ia, supprime, cree_le, maj_le) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manuel', '[]', 0, 0, ?, ?)",
                   (key, *fields.values(), stamp, stamp))
    db.commit()
    return key


def delete_journalist(db, key: str) -> None:
    """Retire la fiche du fichier presse. Elle reste marquée supprimée pour que la veille de 18h ne la recrée pas ;
    les e-mails pas encore envoyés sont effacés, l'historique des envois est gardé."""
    init(db)
    db.execute("UPDATE ui_presse_journalistes SET supprime = 1, actif = 0, maj_le = ? WHERE id = ?", (presse.now_iso(), key))
    db.execute("DELETE FROM ui_presse_contacts WHERE journaliste_id = ? AND statut = 'brouillon'", (key,))
    db.commit()


# ------------------------------------------------------------------ 3. ciblage
STOP = set(norm("""le la les un une des du de d l et ou en au aux pour par sur dans avec sans qui que quoi est sont a ont plus
moins ce cette ces son sa ses leur leurs nos vos the a an of to in on for and or with by is are be de het een van en op te voor
met dat die is zijn niet ook als bij over naar ai ia intelligence artificielle artificial kunstmatige""").split())


def tokens(text: str) -> set[str]:
    return {w for w in norm(text).split() if len(w) > 3 and w not in STOP}


def recommend(sujet: dict, cp: dict, journalists: list[dict], top: int = 10) -> list[dict]:
    """Journalistes classés pour ce communiqué : proximité des sujets traités, langue, média visé, régularité."""
    d = sujet.get("details") or {}
    topic = tokens(" ".join([sujet.get("titre", ""), sujet.get("resume", "") or "", d.get("angle_belge") or "",
                             " ".join(d.get("themes") or []), cp.get("titre", ""), cp.get("chapo", "")]))
    medias = {norm(m) for m in d.get("medias_cibles") or []}
    lang = cp.get("langue", "fr")
    out = []
    for j in journalists:
        if not j.get("actif", 1):
            continue
        overlap, best = 0, None
        for a in j.get("articles") or []:
            n = len(topic & tokens(a.get("titre", "")))
            if n > overlap:
                overlap, best = n, a
        score = 3 * overlap + min(j.get("nb_ia") or 0, 8) * 0.6
        score += 4 if norm(j.get("media") or "") and any(norm(j["media"]) in m or m in norm(j["media"]) for m in medias) else 0
        score += 1 if (j.get("langue") or "") == lang else 0  # communiqué traduit automatiquement pour les autres langues
        score += 1.5 if j.get("pays") == "BE" else 0
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat((j.get("derniere_parution") or "")[:10]).replace(tzinfo=timezone.utc)).days
            score += max(0.0, 2 - age / 20)
        except ValueError:
            pass
        reasons = []
        if best and overlap:
            reasons.append(f"a écrit « {best['titre'][:90]} »")
        if j.get("nb_ia"):
            reasons.append(f"{j['nb_ia']} article(s) sur l'IA en 90 jours")
        if medias and any(norm(j.get("media") or "") in m or m in norm(j.get("media") or "x") for m in medias):
            reasons.append("média visé pour ce sujet")
        if target_lang(j) != lang:
            reasons.append(f"recevra le communiqué traduit en {LANG_NAMES.get(target_lang(j), 'anglais')}")
        out.append({**j, "score": round(score, 1), "raisons": reasons, "article_proche": best})
    return sorted(out, key=lambda x: -x["score"])[:top]


def target_lang(j: dict) -> str:
    """Langue dans laquelle envoyer le communiqué à ce journaliste (fr, nl ou en ; anglais par défaut pour les autres)."""
    lang = (j.get("langue") or "fr").lower()
    return lang if lang in ("fr", "nl", "en") else "en"


# ------------------------------------------------------------------ 4. e-mails personnalisés
PITCH_TOOL = {
    "name": "rediger_emails",
    "description": "Rédige un e-mail personnalisé par journaliste pour lui proposer le sujet et une interview.",
    "input_schema": {"type": "object", "properties": {"emails": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "journaliste_id": {"type": "string"},
            "objet": {"type": "string", "description": "Objet de l'e-mail : informatif, 9 mots maximum, sans majuscules ni « ! »"},
            "message": {"type": "string", "description": "Corps de l'e-mail, 90 à 140 mots, signature comprise"},
        },
        "required": ["journaliste_id", "objet", "message"],
    }}}, "required": ["emails"]},
}

PITCH_RULES = """Règles des e-mails aux journalistes :
1. Un e-mail court et personnel (90 à 140 mots), vouvoiement, écrit par {nom} lui-même, en {langue_nom}.
2. Première phrase : un lien concret avec le travail du journaliste (un de ses articles récents, cité par son titre). Pas de flatterie.
3. Ensuite : l'actualité en une phrase, puis l'avis tranché de {nom} en une ou deux phrases (pas tout le communiqué).
4. Proposer une interview ou une réaction rapide (téléphone, visio), et préciser que le communiqué est joint.
5. {flugia}
6. Uniquement des faits du communiqué ; toute étude ou article cité est accompagné de sa source.
7. Signature : {nom}, {fonction}{contacts}.
8. Objet : informatif, 9 mots maximum, pas de majuscules partout, pas de « ! », pas de « URGENT »."""
LANG_NAMES = {"fr": "français", "nl": "néerlandais", "en": "anglais"}


def pitches(sujet: dict, cp: dict, journalists: list[dict], p: dict, api_key: str | None = None, client=None) -> list[dict]:
    lang = cp.get("langue", "fr")
    contacts = " · ".join(x for x in (p.get("presse.contact_email"), p.get("presse.contact_tel")) if x)
    rules = PITCH_RULES.format(nom=p["presse.porte_parole"], fonction=p["presse.fonction"], langue_nom=LANG_NAMES.get(lang, "français"),
                               contacts=f" — {contacts}" if contacts else "",
                               flugia=("FLUGIA peut être évoquée sobrement une fois." if cp.get("flugia") else
                                       "Ne pas vendre FLUGIA : l'entreprise n'apparaît que dans la signature."))
    people = "\n".join(
        f"- id={j['id']} | {j['nom']} ({j.get('media') or '?'}, {j.get('langue') or '?'}) | articles récents : "
        + " ; ".join(f"« {a['titre']} » ({a.get('date', '')})" for a in (j.get("articles") or [])[:3]) for j in journalists)
    prompt = (f"{presse.speaker_context(p)}\n\nCOMMUNIQUÉ VALIDÉ :\n{presse.to_text(cp, p)}\n\nJOURNALISTES :\n{people}\n\n{rules}\n"
              "Rédige exactement un e-mail par journaliste listé (même id).")
    client = client or presse._client(api_key)
    out = presse._tool_call(client, "Tu es attaché de presse senior en Belgique. Tu réponds uniquement via l'outil.", prompt,
                            PITCH_TOOL, max_tokens=8000)
    ids = {j["id"] for j in journalists}
    return [e for e in out.get("emails", []) if e.get("journaliste_id") in ids]


def save_contacts(db, sujet_id: str, lang: str, emails: list[dict]) -> int:
    init(db)
    stamp = presse.now_iso()
    for e in emails:
        prev = db.query("SELECT id FROM ui_presse_contacts WHERE journaliste_id = ? AND sujet_id = ? AND langue = ? AND statut = 'brouillon'",
                        (e["journaliste_id"], sujet_id, lang))
        if prev:
            db.execute("UPDATE ui_presse_contacts SET objet = ?, message = ?, maj_le = ? WHERE id = ?",
                       (e["objet"], e["message"], stamp, prev[0]["id"]))
        else:
            db.execute("INSERT INTO ui_presse_contacts (id, journaliste_id, sujet_id, langue, objet, message, statut, cree_le, maj_le) "
                       "VALUES (?, ?, ?, ?, ?, ?, 'brouillon', ?, ?)",
                       (uuid.uuid4().hex[:12], e["journaliste_id"], sujet_id, lang, e["objet"], e["message"], stamp, stamp))
    db.commit()
    return len(emails)


def update_contact(db, contact_id: str, **fields) -> None:
    fields["maj_le"] = presse.now_iso()
    if fields.get("statut") == "envoye":
        fields.setdefault("envoye_le", fields["maj_le"])
    cols = ", ".join(f"{k} = ?" for k in fields)
    db.execute(f"UPDATE ui_presse_contacts SET {cols} WHERE id = ?", (*fields.values(), contact_id))
    db.commit()


def delete_draft(db, contact_id: str) -> bool:
    """Supprime un e-mail pré-rédigé (jamais un e-mail déjà envoyé, qui reste dans le suivi)."""
    cur = db.execute("DELETE FROM ui_presse_contacts WHERE id = ? AND statut = 'brouillon'", (contact_id,))
    db.commit()
    return (getattr(cur, "rowcount", 1) or 0) > 0


SMTP_KEYS = ("SMTP_USER", "SMTP_PASSWORD", "SMTP_HOST", "SMTP_PORT", "SMTP_FROM_NAME")


def smtp_config(get) -> dict | None:
    """Envoi direct depuis la plateforme (pièce jointe réelle). get(nom) lit un secret ou une variable d'environnement.
    Par défaut : Gmail / Google Workspace (smtp.gmail.com, port 465) avec un mot de passe d'application."""
    user, pwd = (get("SMTP_USER") or "").strip(), (get("SMTP_PASSWORD") or "").replace(" ", "")
    if not (user and pwd):
        return None
    return {"user": user, "password": pwd, "host": (get("SMTP_HOST") or "smtp.gmail.com").strip(),
            "port": int(get("SMTP_PORT") or 465), "from_name": (get("SMTP_FROM_NAME") or "").strip()}


def build_message(cfg: dict, to: str, subject: str, body: str, attachment: bytes | None = None, filename: str | None = None,
                  mime: str = "application/pdf"):
    from email.message import EmailMessage
    from email.utils import formataddr, make_msgid

    msg = EmailMessage()
    msg["From"] = formataddr((cfg.get("from_name") or "", cfg["user"])) if cfg.get("from_name") else cfg["user"]
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=cfg["user"].split("@")[-1])
    msg.set_content(body)
    if attachment:
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(attachment, maintype=maintype, subtype=subtype, filename=filename or "communique.pdf")
    return msg


def send_email(cfg: dict, to: str, subject: str, body: str, attachment: bytes | None = None, filename: str | None = None,
               mime: str = "application/pdf", smtp_factory=None) -> None:
    """Envoie l'e-mail avec la pièce jointe. Gmail le range aussi dans « Messages envoyés »."""
    import smtplib
    import ssl

    if not re.match(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", to or "", re.I):
        raise ValueError("adresse e-mail du destinataire invalide")
    msg = build_message(cfg, to, subject, body, attachment, filename, mime)
    if smtp_factory:
        server = smtp_factory(cfg)
    elif int(cfg["port"]) == 465:
        server = smtplib.SMTP_SSL(cfg["host"], 465, context=ssl.create_default_context(), timeout=30)
    else:
        server = smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=30)
        server.starttls(context=ssl.create_default_context())
    with server:
        server.login(cfg["user"], cfg["password"])
        server.send_message(msg)


def gmail_url(to: str | None, subject: str, body: str) -> str:
    """Fenêtre de rédaction Gmail préremplie (le communiqué PDF est à joindre)."""
    return ("https://mail.google.com/mail/?view=cm&fs=1" + (f"&to={quote(to)}" if to else "")
            + f"&su={quote(subject)}&body={quote(body)}")


def mailto_url(to: str | None, subject: str, body: str) -> str:
    return f"mailto:{quote(to or '')}?subject={quote(subject)}&body={quote(body)}"


def linkedin_search_url(name: str, media: str | None) -> str:
    return "https://www.linkedin.com/search/results/people/?keywords=" + quote(f"{name} {media or ''}".strip())


def media_domain(url: str | None) -> str:
    return urlsplit(url or "").netloc.removeprefix("www.")


# ------------------------------------------------------------------ démonstration
def seed_demo(db) -> None:
    init(db)
    db.execute("DELETE FROM ui_presse_journalistes")
    db.execute("DELETE FROM ui_presse_contacts")
    now = datetime.now(timezone.utc)
    demo = [
        ("Camille Lambert", "Le Vif", "BE", "fr", ["Les agents IA arrivent dans les PME wallonnes", "IA et emploi : ce que disent les études"], "camille.lambert@exemple.be"),
        ("Pieter Janssens", "Data News (NL)", "BE", "nl", ["AI-agenten veroveren de kmo", "Europa twijfelt over de AI Act"], None),
        ("Sophie Renard", "Trends-Tendances", "BE", "fr", ["Pénurie de personnel : les PME misent sur l'automatisation"], None),
        ("Julien Marchal", "Numerama", "FR", "fr", ["AI Act : Bruxelles recule-t-elle ?", "Les métiers de bureau face aux agents IA"], None),
        ("Ellen De Smet", "VRT NWS", "BE", "nl", ["Hoe AI ons werk verandert"], None),
        ("Thomas Leclercq", "RTBF", "BE", "fr", ["L'intelligence artificielle va-t-elle supprimer des emplois en Belgique ?"], None),
    ]
    stamp = now.isoformat(timespec="seconds")
    for i, (nom, media, pays, lang, titres, email) in enumerate(demo):
        arts = [{"titre": t, "url": f"https://exemple.org/{i}/{k}", "date": (now - timedelta(days=3 + 7 * k + i)).date().isoformat()}
                for k, t in enumerate(titres)]
        db.execute("INSERT INTO ui_presse_journalistes (id, nom, media, pays, langue, email, source, articles, nb_ia, derniere_parution, "
                   "actif, cree_le, maj_le) VALUES (?, ?, ?, ?, ?, ?, 'auto', ?, ?, ?, 1, ?, ?)",
                   (jid(nom, media), nom, media, pays, lang, email, json.dumps(arts, ensure_ascii=False), len(arts) + i % 3,
                    arts[0]["date"], stamp, stamp))
    db.commit()
