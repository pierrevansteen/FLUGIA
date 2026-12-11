"""Publicité : socle commun aux plateformes (Meta, Google Ads, puis TikTok…).

Méthode reprise de claude-ads (AgriciDaniel/claude-ads, licence MIT, © 2026 Daniel Agrici ; voir NOTICE-publicite) :
une analyse par plateforme (pubs_meta.py, pubs_google.py) produit des décisions, des contrôles d'audit et des
propositions d'actions ; une proposition n'est faite que si cinq garde-fous passent (délai de conversion, volume
suffisant, hypothèse contraire, conditions limites, retour arrière exact). Jamais de suppression d'objet existant,
hausse de budget plafonnée à 20 %. Rien n'est appliqué sans validation dans l'interface.

Chaque plateforme fournit :
  KEY, LABEL, ACTIONS, DECISIONS, DEFAULTS, thresholds(p), client_from_env(get), fetch(client, log),
  analyze(raw, p), demo_raw(), DEMO_SETTINGS, REPORT_TOOL, SYSTEM, compact(analysis),
  current_state(client, a), apply(client, a) -> résultat, inverse(a) -> action, enrich(analysis, api_key) (facultatif).

Commandes : `python -m flugia_tracking pubs rapport|appliquer|les deux --plateforme meta|google|toutes`.
"""
from __future__ import annotations

import importlib
import json
import re
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Callable

import requests

PLATFORMS = {"meta": "pubs_meta", "google": "pubs_google"}  # ordre d'affichage ; ajouter "tiktok": "pubs_tiktok" plus tard
MAX_HAUSSE = 20.0
VERIFY_PAUSE = 2.0  # secondes entre deux relectures après une écriture

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ui_pubs_rapports (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'meta',
        donnees TEXT,
        synthese TEXT,
        erreur TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_pubs_actions (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'meta',
        rapport_id TEXT,
        type TEXT NOT NULL,
        cible_id TEXT NOT NULL,
        cible_nom TEXT,
        avant TEXT,
        apres TEXT,
        raison TEXT,
        statut TEXT NOT NULL DEFAULT 'proposee',
        decide_par TEXT,
        decide_le TEXT,
        applique_le TEXT,
        erreur TEXT,
        annule_action TEXT,
        resultat TEXT
    )""",
    # Atelier (création, stratégie, pages d'arrivée, mesure) et audits complets : un travail = une entrée
    """CREATE TABLE IF NOT EXISTS ui_pubs_atelier (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
        outil TEXT NOT NULL,
        source TEXT,
        titre TEXT,
        entree TEXT,
        resultat TEXT,
        fichiers TEXT,
        auteur TEXT,
        erreur TEXT
    )""",
]
STATUTS = {"proposee": "À valider", "validee": "En cours de modification", "appliquee": "Modifié", "refusee": "Refusée",
           "erreur": "Échec de la modification", "annulee": "Annulée (retour arrière)"}


def platform(key: str):
    return importlib.import_module(f".{PLATFORMS[key]}", __package__)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : la migration Supabase s'en charge)
        db.conn.rollback()


# ------------------------------------------------------------------ petits utilitaires
def f(v, default: float | None = None) -> float | None:
    try:
        return float(str(v).replace(",", ".")) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def n1(v: float | None) -> str:
    return "—" if v is None else f"{v:.1f}".replace(".", ",")


def money(v: float | None, cur: str) -> str:
    sym = {"EUR": "€", "USD": "$", "GBP": "£"}.get(cur, cur)
    return "—" if v is None else f"{v:,.2f} {sym}".replace(",", " ").replace(".", ",")


def gate(nom: str, ok: bool, detail: str) -> dict:
    return {"nom": nom, "ok": bool(ok), "detail": detail}


def pct(a: float | None, b: float | None) -> float | None:
    return None if a is None or b in (None, 0) else (a - b) / b * 100


# ------------------------------------------------------------------ paramètres (table ui_parametres, clés « pubs.<plateforme>.* »)
def settings(db, key: str) -> dict[str, str]:
    out = dict(platform(key).DEFAULTS)
    try:
        for r in db.query("SELECT cle, valeur FROM ui_parametres WHERE cle LIKE ?", (f"pubs.{key}.%",)):
            if r["cle"] in out and r["valeur"] is not None:
                out[r["cle"]] = str(r["valeur"])
    except Exception:  # noqa: BLE001
        db.conn.rollback()
    return out


def save_settings(db, key: str, values: dict[str, str]) -> None:
    allowed = platform(key).DEFAULTS
    for k, v in values.items():
        if k not in allowed:
            continue
        db.execute("DELETE FROM ui_parametres WHERE cle = ?", (k,))
        if v not in (None, ""):
            db.execute("INSERT INTO ui_parametres (cle, valeur, updated_at) VALUES (?, ?, ?)", (k, str(v), now()))
    db.commit()


def param(db, key: str, default: str = "") -> str:
    """Paramètre libre de la publicité (profil de marque, fournisseur d'images…), table ui_parametres."""
    try:
        rows = db.query("SELECT valeur FROM ui_parametres WHERE cle = ?", (key,))
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return default
    return str(rows[0]["valeur"]) if rows and rows[0]["valeur"] is not None else default


def set_param(db, key: str, value: str | None) -> None:
    if not key.startswith("pubs."):
        raise ValueError("clé de publicité attendue")
    db.execute("DELETE FROM ui_parametres WHERE cle = ?", (key,))
    if value not in (None, ""):
        db.execute("INSERT INTO ui_parametres (cle, valeur, updated_at) VALUES (?, ?, ?)", (key, str(value), now()))
    db.commit()


# ------------------------------------------------------------------ atelier et audits complets (table ui_pubs_atelier)
def save_work(db, outil: str, titre: str, entree: dict | None, resultat: dict | None, source: str | None = None,
              fichiers: list | None = None, auteur: str | None = None, erreur: str | None = None) -> str:
    wid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO ui_pubs_atelier (id, cree_le, outil, source, titre, entree, resultat, fichiers, auteur, erreur) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (wid, now(), outil, source, titre, json.dumps(entree or {}, ensure_ascii=False, default=str),
                json.dumps(resultat, ensure_ascii=False, default=str) if resultat is not None else None,
                json.dumps(fichiers or [], ensure_ascii=False), auteur, erreur))
    db.commit()
    return wid


def works(db, outil: str | None = None, source: str | None = None, limit: int = 50) -> list[dict]:
    sql, args = "SELECT * FROM ui_pubs_atelier WHERE 1 = 1", []
    if outil:
        sql, args = sql + " AND outil = ?", args + [outil]
    if source:
        sql, args = sql + " AND source = ?", args + [source]
    rows = db.query(sql + " ORDER BY cree_le DESC LIMIT ?", tuple(args + [limit]))
    out = []
    for r in rows:
        r = dict(r)
        for k, empty in (("entree", {}), ("resultat", None), ("fichiers", [])):
            try:
                r[k] = json.loads(r[k]) if r.get(k) else empty
            except ValueError:
                r[k] = empty
        out.append(r)
    return out


def delete_work(db, wid: str) -> None:
    db.execute("DELETE FROM ui_pubs_atelier WHERE id = ?", (wid,))
    db.commit()


AUDIT_EVERY_DAYS = 7


def audit_due(db, key: str) -> bool:
    last = works(db, "audit", key, limit=1)
    if not last:
        return True
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(str(last[0]["cree_le"]))
    except ValueError:
        return True
    return age.days >= AUDIT_EVERY_DAYS


# ------------------------------------------------------------------ rapport rédigé par Claude
def coerce_items(v):
    """Liste rendue par Claude sous forme de texte (JSON, parfois mal formé) : la reconstruit en liste d'objets.
    Laisse intact ce qui n'en a pas l'air."""
    if not isinstance(v, str) or v.strip()[:1] not in "[{":
        return v
    txt = v.strip()
    try:
        out = json.loads(txt)
        return out if isinstance(out, list) else [out]
    except ValueError:
        pass
    objs = []
    for chunk in re.split(r"\{(?=\s*\")", txt):
        pairs = re.findall(r'"(\w+)"\s*:\s*"((?:[^"\\]|\\.)*)"', chunk)
        if pairs:
            d = {}
            for k, val in pairs:
                try:
                    d[k] = json.loads(f'"{val}"')
                except ValueError:
                    d[k] = val
            objs.append(d)
    # Un objet coupé par une accolade mal placée (« ..."}, "priorite": "haute"} ») : on rattache les champs orphelins
    merged = []
    for d in objs:
        if merged and not (set(d) & set(merged[-1])) and len(d) < len(merged[-1]):
            merged[-1].update(d)
        else:
            merged.append(d)
    return merged or v


def clean_report(res: dict | None) -> dict | None:
    """Répare les listes que Claude renvoie parfois en texte au lieu de vraies listes."""
    if isinstance(res, dict):
        for k, val in list(res.items()):
            res[k] = coerce_items(val)
    return res


def write_report(mod, analysis: dict, api_key: str | None = None) -> dict:
    from . import presse

    prompt = (f"{presse.FLUGIA}\n\nPlateforme : {mod.LABEL}. Analyse du compte publicitaire (JSON, montants en {analysis['devise']}) :\n"
              + json.dumps(mod.compact(analysis), ensure_ascii=False,
                           default=lambda x: round(x, 2) if isinstance(x, float) else str(x)))
    return clean_report(presse._tool_call(presse._client(api_key), mod.SYSTEM, prompt, mod.REPORT_TOOL, max_tokens=6000))


COMMON_RULES = ("Règles : n'invente aucun chiffre, reprends ceux de l'analyse fournie ; les propositions d'actions sont déjà "
                "calculées par des règles avec garde-fous : explique-les, ne les change pas ; si les données sont minces "
                "(démarrage à froid, peu de volume), dis-le et oriente vers la mesure plutôt que vers des coupes. Ton FLUGIA : "
                "clair, humain, sous contrôle humain, RGPD ; pas de promesse chiffrée non prouvée.")


# ------------------------------------------------------------------ base : rapports et actions
def save_report(db, key: str, analysis: dict, synthese: dict | None, erreur: str | None = None) -> str:
    rid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO ui_pubs_rapports (id, cree_le, source, donnees, synthese, erreur) VALUES (?, ?, ?, ?, ?, ?)",
               (rid, now(), key, json.dumps(analysis, ensure_ascii=False, default=str),
                json.dumps(synthese, ensure_ascii=False) if synthese else None, erreur))
    # Les propositions encore « à valider » de cette plateforme sont remplacées par celles du jour
    db.execute("UPDATE ui_pubs_actions SET statut = 'refusee', decide_par = 'remplacée par le rapport du jour', decide_le = ? "
               "WHERE statut = 'proposee' AND source = ?", (now(), key))
    for p in analysis.get("propositions", []):
        add_action(db, key, p, rid, commit=False)
    db.commit()
    return rid


def add_action(db, key: str, p: dict, rapport_id: str | None = None, statut: str = "proposee", by: str | None = None,
               commit: bool = True, annule: str | None = None) -> str:
    aid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO ui_pubs_actions (id, cree_le, source, rapport_id, type, cible_id, cible_nom, avant, apres, raison, statut, "
               "decide_par, decide_le, annule_action) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (aid, now(), key, rapport_id, p["type"], p["cible_id"], p.get("cible_nom"), json.dumps(p.get("avant") or {}),
                json.dumps(p.get("apres") or {}), json.dumps({"raison": p.get("raison"), "garde_fous": p.get("garde_fous", []),
                                                              **(p.get("meta") or {})}, ensure_ascii=False), statut, by, now() if by else None, annule))
    if commit:
        db.commit()
    return aid


def _decode(r: dict, keys=("avant", "apres", "raison", "resultat")) -> dict:
    r = dict(r)
    for k in keys:
        try:
            r[k] = json.loads(r[k]) if r.get(k) else {}
        except (TypeError, ValueError):
            r[k] = {}
    return r


def latest_report(db, key: str) -> dict | None:
    rows = db.query("SELECT * FROM ui_pubs_rapports WHERE source = ? ORDER BY cree_le DESC LIMIT 1", (key,))
    if not rows:
        return None
    r = dict(rows[0])
    r["analyse"] = r.pop("donnees", None)  # colonne « donnees » : « analyse » est un mot réservé de PostgreSQL
    for k in ("analyse", "synthese"):
        try:
            r[k] = json.loads(r[k]) if r.get(k) else None
        except ValueError:
            r[k] = None
    return r


def actions(db, key: str | None = None, limit: int = 300) -> list[dict]:
    if key:
        rows = db.query("SELECT * FROM ui_pubs_actions WHERE source = ? ORDER BY cree_le DESC LIMIT ?", (key, limit))
    else:
        rows = db.query("SELECT * FROM ui_pubs_actions ORDER BY cree_le DESC LIMIT ?", (limit,))
    return [_decode(r) for r in rows]


def decide(db, action_id: str, ok: bool, by: str | None) -> None:
    db.execute("UPDATE ui_pubs_actions SET statut = ?, decide_par = ?, decide_le = ? WHERE id = ? AND statut = 'proposee'",
               ("validee" if ok else "refusee", by, now(), action_id))
    db.commit()


def retry(db, action_id: str) -> None:
    db.execute("UPDATE ui_pubs_actions SET statut = 'validee', erreur = NULL WHERE id = ? AND statut IN ('erreur', 'validee')",
               (action_id,))
    db.commit()


def request_rollback(db, action: dict, by: str | None) -> str:
    """Crée l'action inverse (état d'avant), déjà validée par la personne qui demande le retour arrière."""
    inv = platform(action["source"]).inverse(action)
    inv["raison"] = f"Retour arrière de l'action du {str(action['cree_le'])[:10]}."
    return add_action(db, action["source"], inv, action.get("rapport_id"), statut="validee", by=by, annule=action["id"])


# ------------------------------------------------------------------ application des actions validées
def check_bounds(a: dict) -> None:
    """Garde-fou indépendant de la plateforme : budget positif, hausse plafonnée (sauf retour arrière)."""
    for k in ("daily_budget", "amount_micros"):
        if k in a["apres"]:
            before, after = a["avant"].get(k), a["apres"].get(k)
            if not before or not after or after <= 0:
                raise RuntimeError("budget invalide")
            if after > before * (1 + MAX_HAUSSE / 100) + 1 and not a.get("annule_action"):
                raise RuntimeError(f"hausse supérieure à {MAX_HAUSSE:.0f} % refusée")


def apply_one(db, mod, client, a: dict, log: Callable[[str], None] = print) -> bool:
    """Applique une action validée : garde-fous, état inchangé, essai à blanc, écriture, relecture. True si confirmée."""
    label = f"{mod.ACTIONS.get(a['type'], a['type'])} · {a.get('cible_nom') or a['cible_id']}"
    try:
        check_bounds(a)
        state = mod.current_state(client, a)
        if state != a["avant"]:
            raise RuntimeError(f"l'état a changé depuis la proposition ({state} au lieu de {a['avant']}) : rien n'a été modifié")
        if hasattr(mod, "validate"):  # essai à blanc : refus (droits, valeur) détecté avant toute écriture
            mod.validate(client, a)
        res = mod.apply(client, a) or {}
        after = None
        for _ in range(3):  # relecture : la modification doit être visible sur la plateforme
            after = mod.current_state(client, a)
            if after == a["apres"]:
                break
            time.sleep(VERIFY_PAUSE)
        res["verifie"] = after == a["apres"]
        res["etat_relu"] = after
        if not res["verifie"]:
            db.execute("UPDATE ui_pubs_actions SET statut = 'erreur', applique_le = ?, erreur = ?, resultat = ? WHERE id = ?",
                       (now(), f"modification envoyée, mais l'état relu sur la plateforme est {after} au lieu de {a['apres']} : "
                        "à vérifier dans la plateforme", json.dumps(res), a["id"]))
            db.commit()
            log(f"Non confirmée : {label}")
            return False
        db.execute("UPDATE ui_pubs_actions SET statut = 'appliquee', applique_le = ?, erreur = NULL, resultat = ? WHERE id = ?",
                   (now(), json.dumps(res), a["id"]))
        if a.get("annule_action"):
            db.execute("UPDATE ui_pubs_actions SET statut = 'annulee' WHERE id = ?", (a["annule_action"],))
        db.commit()
        log(f"Appliquée : {label}")
        return True
    except Exception as e:  # noqa: BLE001  (une action en échec n'empêche pas les suivantes)
        db.conn.rollback()
        db.execute("UPDATE ui_pubs_actions SET statut = 'erreur', erreur = ? WHERE id = ?", (str(e)[:500], a["id"]))
        db.commit()
        log(f"Échec : {label} : {e}")
        return False


def apply_validated(db, key: str, client, log: Callable[[str], None] = print) -> int:
    """Applique les actions validées d'une plateforme. Refuse si l'état a changé depuis la proposition (pas d'écrasement)."""
    mod = platform(key)
    return sum(apply_one(db, mod, client, a, log) for a in [x for x in actions(db, key, 500) if x["statut"] == "validee"]
               if not (a.get("raison") or {}).get("reco"))  # celles d'une recommandation sont appliquées par sa propre tâche


def check_access(db, key: str, client, log: Callable[[str], None] = print) -> dict:
    """Test de l'accès en écriture, sans rien modifier (essai à blanc sur un objet réel), puis essai à blanc des actions validées."""
    mod = platform(key)
    try:
        res = mod.check_write(client)
    except Exception as e:  # noqa: BLE001
        res = {"lecture": False, "ecriture": None, "details": [{"objet": "Connexion", "ok": False, "detail": str(e)[:300]}]}
    pending = [x for x in actions(db, key, 500) if x["statut"] in ("validee", "proposee")]
    for a in pending[:20]:
        label = f"{mod.ACTIONS.get(a['type'], a['type'])} · {a.get('cible_nom') or a['cible_id']}"
        try:
            check_bounds(a)
            state = mod.current_state(client, a)
            if state != a["avant"]:
                raise RuntimeError(f"l'état a changé depuis la proposition ({state})")
            mod.validate(client, a)
            res["details"].append({"objet": label, "ok": True, "detail": "action acceptée par la plateforme (essai à blanc)"})
        except Exception as e:  # noqa: BLE001
            res["details"].append({"objet": label, "ok": False, "detail": str(e)[:300]})
    if res["details"]:
        res["ecriture"] = all(d["ok"] for d in res["details"])
    res["genere_le"] = now()
    init(db)
    save_work(db, "verification", f"Test d'écriture {mod.LABEL}", {}, res, source=key)
    for d in res["details"]:
        log(f"{'OK' if d['ok'] else 'ÉCHEC'} · {d['objet']} · {d['detail']}")
    return res


# ------------------------------------------------------------------ rapport du matin d'une plateforme
def run_report(db, key: str, client, api_key: str | None = None, log: Callable[[str], None] = print,
               ai: bool = True, audit: bool | None = None,
               progress: Callable[[int, str], None] | None = None) -> tuple[str, dict, dict | None]:
    """Rapport du matin ; audit complet (catalogue claude-ads, Claude) si demandé, ou une fois par semaine (audit=None).
    progress(pourcentage, étape) suit l'avancement réel : lecture du compte (0-60 %), analyse, rédaction, enregistrement."""
    init(db)
    mod = platform(key)
    do_audit = ai and hasattr(mod, "full_audit") and (audit or (audit is None and audit_due(db, key)))
    # Bornes de chaque phase (en %) selon ce qui sera réellement fait
    phases = [("analyse", 3)] + ([("tri", 10)] if ai and hasattr(mod, "enrich") else []) + ([("redaction", 17)] if ai else []) \
        + ([("audit", 15)] if do_audit else []) + [("enregistrement", 2)]
    rest = sum(w for _, w in phases)
    start, bounds = 100 - rest, {}
    for name, w in phases:
        bounds[name] = start
        start += w
    report = progress or (lambda _p, _s: None)
    done = [0]

    def step(label: str) -> None:  # lecture du compte : de 0 à bounds["analyse"] %
        n = max(getattr(mod, "FETCH_STEPS", 10), 1)
        report(min(int(bounds["analyse"] * done[0] / n), bounds["analyse"] - 1), label)
        done[0] += 1

    analysis_raw = mod.fetch(client, log, step=step) if progress else mod.fetch(client, log)
    report(bounds["analyse"], "Analyse selon les règles claude-ads")
    analysis = mod.analyze(analysis_raw, settings(db, key))
    synthese, errs = None, []
    if ai and hasattr(mod, "enrich"):
        report(bounds["tri"], "Tri des termes de recherche par Claude")
        try:  # ex. Google : pertinence des termes de recherche, avant de proposer des mots-clés négatifs
            mod.enrich(analysis, api_key)
        except Exception as e:  # noqa: BLE001
            errs.append(f"Tri des termes de recherche indisponible : {type(e).__name__}: {str(e)[:200]}")
    if ai:
        report(bounds["redaction"], "Rédaction du rapport par Claude")
        try:
            synthese = write_report(mod, analysis, api_key)
        except Exception as e:  # noqa: BLE001  (sans rapport rédigé, l'analyse et les propositions restent utiles)
            errs.append(f"Rapport rédigé indisponible : {type(e).__name__}: {str(e)[:200]}")
    if do_audit:
        report(bounds["audit"], "Audit complet du compte (catalogue claude-ads)")
        try:
            log(f"{mod.LABEL} : audit complet du compte (catalogue claude-ads)")
            res = mod.full_audit(analysis, api_key)
            save_work(db, "audit", f"Audit complet {mod.LABEL}", {"score": analysis.get("score")}, res, source=key)
        except Exception as e:  # noqa: BLE001
            errs.append(f"Audit complet indisponible : {type(e).__name__}: {str(e)[:200]}")
    for e in errs:
        log(e)
    report(bounds["enregistrement"], "Enregistrement du rapport et des actions à valider")
    rid = save_report(db, key, analysis, synthese, "\n".join(errs) or None)
    report(100, "Terminé")
    log(f"{mod.LABEL} · rapport {rid} : {len(analysis['propositions'])} proposition(s)")
    return rid, analysis, synthese


def slack_text(key: str, analysis: dict, synthese: dict | None) -> str:
    mod = platform(key)
    cur, t7 = analysis["devise"], analysis["totaux"]["7j"]
    lines = [f"*{mod.LABEL}* · dépense 7 jours {money(t7['depense'], cur)} · conversions {t7['conversions']:.0f}"
             + (f" · coût par conversion {money(t7['cpa'], cur)}" if t7.get("cpa") else "")]
    if synthese and synthese.get("resume"):
        lines.append(synthese["resume"])
    counts = defaultdict(int)
    for r in analysis.get("lignes", []):
        counts[r["decision"]] += 1
    tags = [f"{n} {mod.DECISIONS[k][0].lower()}" for k, n in counts.items() if k in ("couper", "pousser", "renouveler") and n]
    if tags:
        lines.append(", ".join(tags))
    if analysis["propositions"]:
        lines.append(f"{len(analysis['propositions'])} action(s) à valider.")
    return "\n".join(lines)


# ------------------------------------------------------------------ lancement depuis l'interface (GitHub Actions)
def dispatch(token: str | None, repo: str | None, ref: str | None, mode: str, plateforme: str) -> bool:
    if not (token and repo):
        return False
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/publicite.yml/dispatches",
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                      json={"ref": ref or "main", "inputs": {"mode": mode, "plateforme": plateforme}}, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f"Lancement sur GitHub impossible ({r.status_code}) : {r.text[:200]}")
    return True
