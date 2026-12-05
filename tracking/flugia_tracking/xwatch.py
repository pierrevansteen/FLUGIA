"""Veille X : les posts des grands comptes de l'IA (OpenAI, Anthropic, Google DeepMind…), pour voir quels contenus fonctionnent.

  1. comptes : liste dans config/x.yaml, profils (abonnés) lus une fois puis chaque lundi ;
  2. posts   : chaque jour, seuls les nouveaux posts de chaque compte (sans réponses ni reposts), au plus N par compte ;
  3. chiffres: le lundi, vues / j'aime / reposts des posts des 7 derniers jours relus une fois (chiffres plus stables) ;
  4. analyse : formats qui marchent, sujets, et idées de posts pour FLUGIA (Claude, à la demande depuis l'interface).

API X v2 payante à l'usage : on limite les lectures (since_id, plafond par compte, relecture hebdomadaire seulement).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

API = "https://api.x.com/2"
CONFIG = Path(__file__).resolve().parent.parent / "config" / "x.yaml"
FORMATS = {"video": "Vidéo", "image": "Image", "lien": "Lien", "fil": "Fil", "citation": "Citation", "texte": "Texte seul"}

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ui_x_comptes (
        compte TEXT PRIMARY KEY,
        user_id TEXT,
        nom TEXT,
        categorie TEXT,
        abonnes INTEGER,
        statut TEXT,
        maj_le TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_x_posts (
        id TEXT PRIMARY KEY,
        compte TEXT NOT NULL,
        texte TEXT,
        date TEXT,
        url TEXT,
        format TEXT,
        lang TEXT,
        likes INTEGER DEFAULT 0,
        reposts INTEGER DEFAULT 0,
        replies INTEGER DEFAULT 0,
        quotes INTEGER DEFAULT 0,
        bookmarks INTEGER DEFAULT 0,
        impressions INTEGER DEFAULT 0,
        maj_le TEXT
    )""",
]


def config() -> dict:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : les tables existent déjà)
        db.conn.rollback()


# ------------------------------------------------------------------ lecture de l'API
class XError(RuntimeError):
    pass


def _get(session, token: str, path: str, params: dict) -> dict:
    r = session.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if r.status_code == 402:
        raise XError("Crédits X épuisés : rechargez-les sur console.x.com.")
    if r.status_code in (401, 403):
        raise XError("Jeton X refusé (X_BEARER_TOKEN) : vérifiez-le sur console.x.com.")
    if r.status_code == 429:
        raise XError("Limite de lecture X atteinte : nouvel essai au prochain passage.")
    r.raise_for_status()
    return r.json()


def classify(tweet: dict, media: dict[str, str]) -> str:
    """Format d'un post : vidéo, image, fil, citation, lien ou texte seul."""
    types = {media.get(k) for k in (tweet.get("attachments") or {}).get("media_keys", [])}
    if types & {"video", "animated_gif"}:
        return "video"
    if "photo" in types:
        return "image"
    refs = {r.get("type") for r in tweet.get("referenced_tweets") or []}
    if "replied_to" in refs:
        return "fil"  # suite d'un fil du même compte (les réponses à d'autres sont exclues)
    if "quoted" in refs:
        return "citation"
    urls = [u for u in (tweet.get("entities") or {}).get("urls", [])
            if not str(u.get("expanded_url", "")).startswith(("https://x.com/", "https://twitter.com/"))]
    return "lien" if urls else "texte"


def _row(t: dict, compte: str, media: dict[str, str], now: str) -> tuple:
    m = t.get("public_metrics") or {}
    texte = ((t.get("note_tweet") or {}).get("text") or t.get("text") or "").strip()
    return (t["id"], compte, texte, t.get("created_at", ""), f"https://x.com/{compte}/status/{t['id']}",
            classify(t, media), t.get("lang", ""), m.get("like_count", 0), m.get("retweet_count", 0),
            m.get("reply_count", 0), m.get("quote_count", 0), m.get("bookmark_count", 0),
            m.get("impression_count", 0), now)


TWEET_FIELDS = "created_at,public_metrics,attachments,entities,lang,referenced_tweets,note_tweet"


def _save_posts(db, rows: list[tuple]) -> None:
    db.executemany(
        "INSERT INTO ui_x_posts (id, compte, texte, date, url, format, lang, likes, reposts, replies, quotes, bookmarks, "
        "impressions, maj_le) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
        "likes = excluded.likes, reposts = excluded.reposts, replies = excluded.replies, quotes = excluded.quotes, "
        "bookmarks = excluded.bookmarks, impressions = excluded.impressions, maj_le = excluded.maj_le", rows)


def run(db, token: str | None, cfg: dict | None = None, session=None, now: datetime | None = None, log=print) -> dict:
    """Passage quotidien. Sans jeton : rien n'est lu (la page de l'interface explique comment l'obtenir)."""
    if not token:
        log("Veille X : pas de jeton X_BEARER_TOKEN, étape ignorée.")
        return {"ignore": "jeton manquant"}
    cfg = cfg if cfg is not None else config()
    session = session or requests.Session()
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    monday = now.weekday() == 0
    init(db)
    comptes = [c for c in cfg.get("comptes") or [] if c.get("compte")]
    known = {r["compte"].lower(): r for r in db.query("SELECT * FROM ui_x_comptes")}
    stats = {"comptes": 0, "nouveaux": 0, "relus": 0, "introuvables": [], "erreur": ""}
    try:
        # 1. profils : ceux qu'on ne connaît pas encore, et tous le lundi (nombre d'abonnés)
        todo = [c for c in comptes if monday or not (known.get(c["compte"].lower()) or {}).get("user_id")]
        for i in range(0, len(todo), 100):
            batch = todo[i:i + 100]
            data = _get(session, token, "/users/by", {"usernames": ",".join(c["compte"] for c in batch),
                                                      "user.fields": "public_metrics,name"})
            found = {u["username"].lower(): u for u in data.get("data") or []}
            for c in batch:
                u = found.get(c["compte"].lower())
                if u:
                    db.execute("INSERT INTO ui_x_comptes (compte, user_id, nom, categorie, abonnes, statut, maj_le) "
                               "VALUES (?, ?, ?, ?, ?, 'ok', ?) ON CONFLICT (compte) DO UPDATE SET user_id = excluded.user_id, "
                               "nom = excluded.nom, categorie = excluded.categorie, abonnes = excluded.abonnes, "
                               "statut = 'ok', maj_le = excluded.maj_le",
                               (u["username"], u["id"], u.get("name", ""), c.get("categorie", ""),
                                (u.get("public_metrics") or {}).get("followers_count", 0), stamp))
                else:
                    stats["introuvables"].append(c["compte"])
                    db.execute("INSERT INTO ui_x_comptes (compte, categorie, statut, maj_le) VALUES (?, ?, 'introuvable', ?) "
                               "ON CONFLICT (compte) DO UPDATE SET statut = 'introuvable', maj_le = excluded.maj_le",
                               (c["compte"], c.get("categorie", ""), stamp))
            db.commit()
        known = {r["compte"].lower(): r for r in db.query("SELECT * FROM ui_x_comptes")}

        # 2. nouveaux posts de chaque compte
        cap = max(5, min(100, int(cfg.get("max_posts_par_compte") or 10)))
        for c in comptes:
            k = known.get(c["compte"].lower()) or {}
            if not k.get("user_id"):
                continue
            last = db.query("SELECT id FROM ui_x_posts WHERE compte = ? ORDER BY date DESC LIMIT 1", (k["compte"],))
            params = {"max_results": cap, "exclude": "retweets", "tweet.fields": TWEET_FIELDS,
                      "expansions": "attachments.media_keys", "media.fields": "type"}
            if last:
                params["since_id"] = last[0]["id"]
            else:
                params["start_time"] = (now - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
            data = _get(session, token, f"/users/{k['user_id']}/tweets", params)
            media = {m["media_key"]: m.get("type", "") for m in (data.get("includes") or {}).get("media", [])}
            # réponses à d'autres comptes exclues ; les suites de fil (réponse à soi-même) sont gardées
            tweets = [t for t in data.get("data") or []
                      if not t.get("in_reply_to_user_id") or t.get("in_reply_to_user_id") == k["user_id"]]
            _save_posts(db, [_row(t, k["compte"], media, stamp) for t in tweets])
            db.commit()
            stats["comptes"] += 1
            stats["nouveaux"] += len(tweets)

        # 3. le lundi : chiffres à jour des posts de la semaine
        if monday and cfg.get("relecture_hebdomadaire", True):
            since = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
            posts = db.query("SELECT id, compte FROM ui_x_posts WHERE date >= ? AND maj_le < ?", (since, stamp[:10]))
            owner = {p["id"]: p["compte"] for p in posts}
            ids = list(owner)
            for i in range(0, len(ids), 100):
                data = _get(session, token, "/tweets", {"ids": ",".join(ids[i:i + 100]), "tweet.fields": TWEET_FIELDS,
                                                        "expansions": "attachments.media_keys", "media.fields": "type"})
                media = {m["media_key"]: m.get("type", "") for m in (data.get("includes") or {}).get("media", [])}
                rows = [_row(t, owner.get(t["id"], ""), media, stamp) for t in data.get("data") or [] if t["id"] in owner]
                _save_posts(db, rows)
                db.commit()
                stats["relus"] += len(rows)
    except (XError, requests.RequestException) as exc:
        db.conn.rollback()
        stats["erreur"] = str(exc)
        log(f"Veille X : {exc}")
    log(f"Veille X : {stats['nouveaux']} nouveaux posts sur {stats['comptes']} comptes, {stats['relus']} relus"
        + (f", introuvables : {', '.join(stats['introuvables'])}" if stats["introuvables"] else ""))
    return stats


# ------------------------------------------------------------------ lecture pour l'interface
def load_posts(db, days: int = 30) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        rows = db.query("SELECT * FROM ui_x_posts WHERE date >= ? ORDER BY date DESC", (since,))
    except Exception:  # noqa: BLE001  (table pas encore créée)
        db.conn.rollback()
        return []
    for r in rows:
        r["engagement"] = sum(int(r.get(k) or 0) for k in ("likes", "reposts", "replies", "quotes"))
        imp = int(r.get("impressions") or 0)
        r["taux"] = round(100 * r["engagement"] / imp, 2) if imp else None
    return rows


def load_comptes(db) -> list[dict]:
    try:
        return db.query("SELECT * FROM ui_x_comptes ORDER BY abonnes DESC")
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return []


def by_format(posts: list[dict]) -> list[dict]:
    """Engagement médian et nombre de posts par format (la médiane évite qu'un post viral fausse tout)."""
    groups: dict[str, list[dict]] = {}
    for p in posts:
        groups.setdefault(p.get("format") or "texte", []).append(p)
    out = []
    for f, ps in groups.items():
        eng = sorted(p["engagement"] for p in ps)
        taux = sorted(p["taux"] for p in ps if p["taux"] is not None)
        out.append({"format": FORMATS.get(f, f), "posts": len(ps), "engagement_median": eng[len(eng) // 2],
                    "taux_median": taux[len(taux) // 2] if taux else None})
    return sorted(out, key=lambda r: -r["engagement_median"])


def by_account(posts: list[dict], comptes: list[dict]) -> list[dict]:
    info = {c["compte"].lower(): c for c in comptes}
    groups: dict[str, list[dict]] = {}
    for p in posts:
        groups.setdefault(p["compte"], []).append(p)
    out = []
    for compte, ps in groups.items():
        eng = sorted(p["engagement"] for p in ps)
        fmts: dict[str, int] = {}
        for p in ps:
            fmts[p.get("format") or "texte"] = fmts.get(p.get("format") or "texte", 0) + 1
        c = info.get(compte.lower()) or {}
        out.append({"compte": compte, "categorie": c.get("categorie", ""), "abonnes": c.get("abonnes") or 0,
                    "posts": len(ps), "engagement_median": eng[len(eng) // 2],
                    "format_principal": FORMATS.get(max(fmts, key=fmts.get), "")})
    return sorted(out, key=lambda r: -r["engagement_median"])


# ------------------------------------------------------------------ analyse (Claude)
ANALYSE_TOOL = {
    "name": "analyse_veille_x",
    "description": "Enseignements de la veille X et idées de posts pour FLUGIA.",
    "input_schema": {
        "type": "object",
        "properties": {
            "constats": {"type": "array", "items": {"type": "string"},
                         "description": "4 à 6 constats concrets sur ce qui marche (formats, sujets, accroches, longueur, visuels), chiffres à l'appui"},
            "a_eviter": {"type": "array", "items": {"type": "string"}, "description": "2 à 3 choses qui marchent mal"},
            "idees": {"type": "array", "items": {
                "type": "object",
                "properties": {"format": {"type": "string"}, "accroche": {"type": "string"},
                               "texte": {"type": "string", "description": "post prêt à publier, en français"},
                               "inspiration": {"type": "string", "description": "post(s) de la veille qui l'inspirent"}},
                "required": ["format", "accroche", "texte", "inspiration"]},
                "description": "5 idées de posts pour FLUGIA"},
        },
        "required": ["constats", "a_eviter", "idees"],
    },
}


def analyse(posts: list[dict], client=None, api_key: str | None = None) -> dict:
    from . import presse

    client = client or presse._client(api_key)
    top = sorted(posts, key=lambda p: -p["engagement"])
    sample = top[:40] + [p for p in top[-15:] if p not in top[:40]]
    lines = [f"- @{p['compte']} | {FORMATS.get(p.get('format'), p.get('format'))} | engagement {p['engagement']} "
             f"(vues {p.get('impressions') or 0}) | {(p.get('texte') or '').replace(chr(10), ' ')[:280]}" for p in sample]
    prompt = ("Voici les posts récents des grands comptes X de l'IA, du plus au moins engageant "
              "(les derniers sont les moins performants).\n\n" + "\n".join(lines) + "\n\nTableau par format :\n"
              + json.dumps(by_format(posts), ensure_ascii=False) +
              "\n\nFLUGIA est une entreprise technologique européenne (Bruxelles) qui propose des collaborateurs IA prêts "
              "à l'emploi pour tous les services de l'entreprise, sous supervision humaine et conformes au RGPD et à l'AI Act. "
              "Écris toujours FLUGIA en capitales. Dégage ce qui fonctionne et propose 5 posts X pour FLUGIA inspirés "
              "de ces mécaniques (sans copier), en français.")
    return presse._tool_call(client, "Tu es responsable des réseaux sociaux d'une scale-up IA européenne. "
                                     "Tu réponds uniquement via l'outil.", prompt, ANALYSE_TOOL, max_tokens=8000)
