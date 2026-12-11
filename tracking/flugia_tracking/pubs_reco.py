"""Recommandation validée → modifications appliquées dans Google Ads ou Meta.

Quand on valide une recommandation (contrôle en échec, point de synthèse, ligne d'audit), cette tâche :
1. lit l'état actuel du compte (inventaire des objets modifiables : conversions, campagnes, mots-clés, annonces, ensembles…) ;
2. demande à Claude de traduire la recommandation en opérations, uniquement parmi un catalogue fermé et sur des objets
   réellement présents (identifiants exacts) ; ce qui ne rentre pas dans le catalogue est listé « à faire à la main » ;
3. vérifie chaque opération (type connu, objet existant, garde-fous de budget) puis la fait tester à blanc par la plateforme :
   si un seul essai à blanc échoue, rien n'est appliqué ;
4. applique, relit sur la plateforme et enregistre chaque modification dans l'historique (retour arrière en un clic).

L'état de la recommandation est gardé dans ui_parametres (clé « pubs.reco.<clé> »).
"""
from __future__ import annotations

import hashlib
import json
from typing import Callable

from . import pubs as P

MAX_OPS = 10

# Catalogue : type → (objet visé, valeur attendue, explication pour Claude)
CATALOG = {
    "google": {
        "set_conversion_primary": ("conversion", "booléen : true = principale, false = secondaire",
                                   "rôle d'une action de conversion dans les enchères et la colonne Conversions"),
        "set_conversion_counting": ("conversion", "« ONE_PER_CLICK » (une seule) ou « MANY_PER_CLICK » (toutes)",
                                    "nombre de conversions comptées par clic"),
        "pause_campaign": ("campagne", "aucune", "mettre une campagne en pause"),
        "enable_campaign": ("campagne", "aucune", "réactiver une campagne en pause"),
        "set_campaign_budget": ("campagne", "nombre : nouveau budget quotidien dans la devise du compte",
                                "budget quotidien (hausse limitée par les garde-fous)"),
        "set_display_network": ("campagne", "booléen", "diffusion sur le Réseau Display pour une campagne Search"),
        "set_search_partners": ("campagne", "booléen", "diffusion sur les partenaires du Réseau de Recherche"),
        "pause_keyword": ("mot_cle", "aucune", "mettre un mot-clé en pause"),
        "enable_keyword": ("mot_cle", "aucune", "réactiver un mot-clé"),
        "add_negative": ("campagne", "texte du mot-clé négatif (+ correspondance exact / phrase / broad)",
                         "ajouter un mot-clé négatif à une campagne"),
        "pause_ad": ("annonce", "aucune", "mettre une annonce en pause"),
        "enable_ad": ("annonce", "aucune", "réactiver une annonce"),
    },
    "meta": {
        "pause_ad": ("pub", "aucune", "mettre une pub en pause"),
        "activate_ad": ("pub", "aucune", "réactiver une pub"),
        "pause_adset": ("ensemble", "aucune", "mettre un ensemble de pubs en pause"),
        "activate_adset": ("ensemble", "aucune", "réactiver un ensemble de pubs"),
        "pause_campaign": ("campagne", "aucune", "mettre une campagne en pause"),
        "activate_campaign": ("campagne", "aucune", "réactiver une campagne"),
        "set_budget": ("ensemble ou campagne", "nombre : nouveau budget quotidien dans la devise du compte",
                       "budget quotidien d'un ensemble (ou d'une campagne à budget de campagne)"),
    },
}
STATUS_VALUE = {"pause_campaign": "PAUSED", "enable_campaign": "ENABLED", "pause_keyword": "PAUSED", "enable_keyword": "ENABLED",
                "pause_ad": "PAUSED", "enable_ad": "ENABLED"}
META_STATUS = {"pause_ad": "PAUSED", "activate_ad": "ACTIVE", "pause_adset": "PAUSED", "activate_adset": "ACTIVE",
               "pause_campaign": "PAUSED", "activate_campaign": "ACTIVE"}
GOOGLE_FIELD = {"set_conversion_primary": "primary_for_goal", "set_conversion_counting": "counting_type",
                "set_display_network": "target_content_network", "set_search_partners": "target_partner_search_network"}
BOOL_FIELDS = {"primary_for_goal", "target_content_network", "target_partner_search_network"}

STEPS = {"lecture": (5, "Lecture du compte"), "plan": (20, "Claude prépare les modifications"),
         "essai": (45, "Essai à blanc sur la plateforme"), "fin": (100, "Terminé")}

SYSTEM = (
    "Tu es un expert Google Ads et Meta Ads. On te donne une recommandation validée par l'équipe et l'inventaire du compte. "
    "Traduis-la en opérations concrètes, uniquement parmi le catalogue fourni, sur des objets de l'inventaire désignés par "
    "leur identifiant exact. N'invente aucun identifiant. Ne propose que ce que la recommandation demande, sans rien ajouter. "
    "Si un choix n'est pas tranché par la recommandation (par exemple quelle action de conversion garder en principale), "
    "choisis l'option la plus prudente et explique-le dans « explication ». Tout ce qui ne peut pas se faire avec le catalogue "
    "va dans « a_faire_a_la_main », en une phrase claire par point. Écris en français simple.")

PLAN_TOOL = {
    "name": "plan_modifications",
    "description": "Opérations à appliquer pour mettre en œuvre la recommandation.",
    "input_schema": {"type": "object", "properties": {
        "resume": {"type": "string", "description": "Une phrase : ce qui va être modifié."},
        "operations": {"type": "array", "maxItems": MAX_OPS, "items": {"type": "object", "properties": {
            "type": {"type": "string"}, "cible_id": {"type": "string"},
            "valeur": {"description": "Selon le type : booléen, texte ou nombre ; absent pour une mise en pause ou une réactivation."},
            "correspondance": {"type": "string", "enum": ["exact", "phrase", "broad"]},
            "explication": {"type": "string"}}, "required": ["type", "cible_id", "explication"]}},
        "a_faire_a_la_main": {"type": "array", "items": {"type": "string"}}},
        "required": ["resume", "operations", "a_faire_a_la_main"]},
}


def reco_key(platform: str, reco: dict) -> str:
    base = f"{platform}|{reco.get('id') or ''}|{reco.get('titre') or ''}|{(reco.get('detail') or '')[:300]}"
    return hashlib.sha1(base.encode()).hexdigest()[:12]


def state(db, rk: str) -> dict | None:
    raw = P.param(db, f"pubs.reco.{rk}")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def save_state(db, rk: str, st: dict) -> None:
    P.set_param(db, f"pubs.reco.{rk}", json.dumps({**st, "maj": P.now()}, ensure_ascii=False))


# ------------------------------------------------------------------ inventaire des objets modifiables
def _try(fn, errs: list, name: str) -> list:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        errs.append(f"{name} : {str(e)[:200]}")
        return []


def inventory(key: str, client) -> dict:
    """Objets modifiables, avec leur identifiant et leur état actuel (lu en direct sur la plateforme)."""
    errs: list[str] = []
    if key == "google":
        s = client.search
        conv = _try(lambda: s("SELECT conversion_action.id, conversion_action.name, conversion_action.status, "
                              "conversion_action.primary_for_goal, conversion_action.counting_type, conversion_action.category "
                              "FROM conversion_action WHERE conversion_action.status != 'REMOVED'"), errs, "conversions")
        camps = _try(lambda: s("SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
                               "campaign.network_settings.target_content_network, "
                               "campaign.network_settings.target_partner_search_network, campaign_budget.id, "
                               "campaign_budget.amount_micros FROM campaign WHERE campaign.status != 'REMOVED'"), errs, "campagnes")
        kws = _try(lambda: s("SELECT campaign.name, ad_group.id, ad_group.name, ad_group_criterion.criterion_id, "
                             "ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type, ad_group_criterion.status "
                             "FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.negative = FALSE "
                             "AND ad_group_criterion.status != 'REMOVED' AND campaign.status != 'REMOVED' LIMIT 300"), errs, "mots-clés")
        ads = _try(lambda: s("SELECT campaign.name, ad_group.id, ad_group.name, ad_group_ad.ad.id, ad_group_ad.status, "
                             "ad_group_ad.ad.responsive_search_ad.headlines FROM ad_group_ad WHERE ad_group_ad.status != 'REMOVED' "
                             "AND campaign.status != 'REMOVED' LIMIT 200"), errs, "annonces")
        out = {"conversion": [], "campagne": [], "mot_cle": [], "annonce": [], "lectures_impossibles": errs}
        for r in conv:
            c = r.get("conversionAction") or {}
            out["conversion"].append({"id": str(c.get("id")), "nom": c.get("name"), "statut": c.get("status"),
                                      "principale": bool(c.get("primaryForGoal")), "comptage": c.get("countingType"),
                                      "categorie": c.get("category")})
        for r in camps:
            c, b = r.get("campaign") or {}, r.get("campaignBudget") or {}
            ns = c.get("networkSettings") or {}
            out["campagne"].append({"id": str(c.get("id")), "nom": c.get("name"), "statut": c.get("status"),
                                    "type": c.get("advertisingChannelType"), "display": bool(ns.get("targetContentNetwork")),
                                    "partenaires": bool(ns.get("targetPartnerSearchNetwork")), "budget_id": str(b.get("id") or ""),
                                    "budget_jour": round(int(b.get("amountMicros") or 0) / 1e6, 2) if b.get("amountMicros") else None})
        for r in kws:
            g, k = r.get("adGroup") or {}, r.get("adGroupCriterion") or {}
            out["mot_cle"].append({"id": f"{g.get('id')}~{k.get('criterionId')}", "nom": (k.get("keyword") or {}).get("text"),
                                   "correspondance": (k.get("keyword") or {}).get("matchType"), "statut": k.get("status"),
                                   "groupe": g.get("name"), "campagne": (r.get("campaign") or {}).get("name")})
        for r in ads:
            g, a = r.get("adGroup") or {}, r.get("adGroupAd") or {}
            heads = ((a.get("ad") or {}).get("responsiveSearchAd") or {}).get("headlines") or []
            out["annonce"].append({"id": f"{g.get('id')}~{(a.get('ad') or {}).get('id')}", "statut": a.get("status"),
                                   "nom": " | ".join(h.get("text", "") for h in heads[:2]) or f"Annonce {(a.get('ad') or {}).get('id')}",
                                   "groupe": g.get("name"), "campagne": (r.get("campaign") or {}).get("name")})
        return out
    acct = client.account
    camps = _try(lambda: client._all(f"{acct}/campaigns", {"fields": "id,name,status,daily_budget"}), errs, "campagnes")
    sets = _try(lambda: client._all(f"{acct}/adsets", {"fields": "id,name,status,daily_budget,campaign_id"}), errs, "ensembles")
    ads = _try(lambda: client._all(f"{acct}/ads", {"fields": "id,name,status,adset_id"}), errs, "pubs")
    money = lambda v: round(float(v) / 100, 2) if v not in (None, "") else None
    return {"campagne": [{"id": str(c["id"]), "nom": c.get("name"), "statut": c.get("status"), "budget_jour": money(c.get("daily_budget"))}
                         for c in camps],
            "ensemble": [{"id": str(c["id"]), "nom": c.get("name"), "statut": c.get("status"), "budget_jour": money(c.get("daily_budget")),
                          "campagne_id": str(c.get("campaign_id") or "")} for c in sets],
            "pub": [{"id": str(c["id"]), "nom": c.get("name"), "statut": c.get("status"), "ensemble_id": str(c.get("adset_id") or "")}
                    for c in ads],
            "lectures_impossibles": errs}


# ------------------------------------------------------------------ plan (Claude) puis actions vérifiées
def plan(key: str, reco: dict, inv: dict, api_key: str | None, devise: str = "EUR") -> dict:
    from . import presse

    cat = "\n".join(f"- {t} : objet « {o} » ; valeur : {v} ; {d}" for t, (o, v, d) in CATALOG[key].items())
    prompt = (f"Plateforme : {P.platform(key).LABEL} (montants en {devise}).\n\nRecommandation validée :\n"
              f"{json.dumps(reco, ensure_ascii=False)}\n\nCatalogue des opérations possibles :\n{cat}\n\n"
              f"Inventaire du compte (identifiants exacts à reprendre) :\n{json.dumps(inv, ensure_ascii=False)}")
    out = presse._tool_call(presse._client(api_key), SYSTEM, prompt, PLAN_TOOL, max_tokens=4000)
    out = P.clean_report(out) or {}
    return {"resume": out.get("resume") or "", "operations": [o for o in out.get("operations") or [] if isinstance(o, dict)],
            "a_faire_a_la_main": [str(x) for x in out.get("a_faire_a_la_main") or [] if x]}


def _bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "oui", "principale", "yes")
    return bool(v)


def build_actions(key: str, ops: list[dict], inv: dict) -> tuple[list[dict], list[str]]:
    """Opérations de Claude → actions (type, cible, avant, après) ; refuse tout ce qui sort du catalogue ou de l'inventaire."""
    actions, rejected = [], []
    index = {kind: {str(o["id"]): o for o in inv.get(kind) or []} for kind in ("conversion", "campagne", "mot_cle", "annonce",
                                                                                "ensemble", "pub")}
    for op in ops[:MAX_OPS]:
        t, cid = op.get("type"), str(op.get("cible_id") or "").strip()
        why = op.get("explication") or ""
        if t not in CATALOG[key]:
            rejected.append(f"Opération non prise en charge : {t}")
            continue
        kinds = CATALOG[key][t][0].replace(" ou ", "|").split("|")
        obj = next((index[k][cid] for k in kinds if cid in index.get(k, {})), None)
        if obj is None:
            rejected.append(f"Objet introuvable dans le compte ({cid}) pour « {P.platform(key).ACTIONS.get(t, t)} »")
            continue
        name = obj.get("nom") or cid
        a = {"type": t, "cible_id": cid, "cible_nom": name, "raison": why}
        try:
            if key == "google":
                if t in GOOGLE_FIELD:
                    f = GOOGLE_FIELD[t]
                    val = _bool(op.get("valeur")) if f in BOOL_FIELDS else str(op.get("valeur") or "").upper()
                    if f == "counting_type" and val not in ("ONE_PER_CLICK", "MANY_PER_CLICK"):
                        raise ValueError("comptage attendu : ONE_PER_CLICK ou MANY_PER_CLICK")
                    a["apres"] = {f: val}
                elif t in ("pause_campaign", "enable_campaign", "pause_ad", "enable_ad", "pause_keyword", "enable_keyword"):
                    a["apres"] = {"status": STATUS_VALUE[t]}
                elif t == "set_campaign_budget":
                    if not obj.get("budget_id"):
                        raise ValueError("budget de campagne introuvable")
                    a.update(cible_id=obj["budget_id"], cible_nom=f"{name} (budget)")
                    a["apres"] = {"amount_micros": int(round(float(op.get("valeur")) * 1e6))}
                elif t == "add_negative":
                    text = str(op.get("valeur") or "").strip().lower()
                    match = op.get("correspondance") or "phrase"
                    if not text or match not in ("exact", "phrase", "broad"):
                        raise ValueError("mot-clé négatif ou correspondance manquant")
                    a.update(cible_id=f"c:{cid}|{match}|{text}", cible_nom=f"« {text} » · {name}", apres={"negatif": True})
            else:
                if t in META_STATUS:
                    a["apres"] = {"status": META_STATUS[t]}
                elif t == "set_budget":
                    a["apres"] = {"daily_budget": int(round(float(op.get("valeur")) * 100))}
        except (TypeError, ValueError) as e:
            rejected.append(f"{P.platform(key).ACTIONS.get(t, t)} · {name} : {e}")
            continue
        actions.append(a)
    return actions, rejected


def _normalize_state(st: dict | None) -> dict | None:
    if isinstance(st, dict):
        return {k: (bool(v) if k in BOOL_FIELDS else v) for k, v in st.items()}
    return st


def run(db, key: str, client, reco: dict, api_key: str | None, by: str | None = None,
        progress: Callable[[int, str], None] = lambda *_: None, log: Callable[[str], None] = print, devise: str = "EUR") -> dict:
    """Tâche complète : inventaire → plan → vérifications et essai à blanc → application → relecture."""
    mod = P.platform(key)
    rk = reco_key(key, reco)
    st = {"statut": "en_cours", "titre": reco.get("titre"), "actions": [], "manuel": [], "rejets": []}
    save_state(db, rk, st)
    try:
        progress(*STEPS["lecture"])
        inv = inventory(key, client)
        progress(*STEPS["plan"])
        pl = plan(key, reco, inv, api_key, devise)
        st.update(resume=pl["resume"], manuel=pl["a_faire_a_la_main"])
        acts, rejected = build_actions(key, pl["operations"], inv)
        st["rejets"] = rejected
        progress(*STEPS["essai"])
        ready = []
        for a in acts:
            a["avant"] = _normalize_state(mod.current_state(client, a))
            if a["avant"] == a["apres"]:
                st.setdefault("deja_fait", []).append(f"{mod.ACTIONS.get(a['type'], a['type'])} · {a['cible_nom']}")
                continue
            P.check_bounds(a)
            if hasattr(mod, "validate"):
                mod.validate(client, a)  # un refus ici arrête tout : rien n'est appliqué
            ready.append(a)
        n = len(ready)
        for i, a in enumerate(ready):
            progress(50 + int(45 * i / max(n, 1)), f"Modification {i + 1} sur {n} : {mod.ACTIONS.get(a['type'], a['type'])}")
            aid = P.add_action(db, key, {**a, "meta": {"reco": rk, "reco_titre": reco.get("titre")}}, statut="validee", by=by)
            st["actions"].append(aid)
            P.apply_one(db, mod, client, next(x for x in P.actions(db, key, 500) if x["id"] == aid), log)
        rows = {x["id"]: x for x in P.actions(db, key, 500)}
        ok = [i for i in st["actions"] if rows.get(i, {}).get("statut") == "appliquee"]
        failed = [i for i in st["actions"] if rows.get(i, {}).get("statut") == "erreur"]
        st["statut"] = ("erreur" if failed and not ok else "partiel" if failed else
                        "fait" if ok or st.get("deja_fait") else "manuel")
        if failed:
            st["erreur"] = "; ".join(str(rows[i].get("erreur") or "")[:200] for i in failed)
        progress(*STEPS["fin"])
    except Exception as e:  # noqa: BLE001
        st.update(statut="erreur", erreur=f"{type(e).__name__} : {str(e)[:400]}")
    save_state(db, rk, st)
    log(f"Recommandation « {reco.get('titre')} » : {st['statut']}")
    return st


def all_states(db) -> dict:
    """{clé de recommandation: état} pour l'affichage des boutons."""
    try:
        rows = db.query("SELECT cle, valeur FROM ui_parametres WHERE cle LIKE 'pubs.reco.%'")
    except Exception:  # noqa: BLE001
        db.conn.rollback()
        return {}
    out = {}
    for r in rows:
        try:
            out[r["cle"][len("pubs.reco."):]] = json.loads(r["valeur"])
        except (TypeError, ValueError):
            pass
    return out
