"""Pubs Meta : rapport du matin, pubs à couper ou à pousser, nouvelle série de pubs.

Méthode reprise de claude-ads (AgriciDaniel/claude-ads, licence MIT, © 2026 Daniel Agrici) :
  - détection de la fatigue des visuels, 7 jours comparés à 28 jours (fonction analyze_meta_creative_fatigue,
    mêmes seuils) et alerte de concentration des dépenses sur deux visuels ;
  - contrôles d'audit calculables depuis l'API (M13 phase d'apprentissage, M25/M26 diversité des visuels,
    M37 fréquence) et contrat « démarrage à froid » : sans historique de conversions, aucune décision sur le coût ;
  - règles d'optimisation de la compétence ads-optimize : une proposition n'est faite que si cinq garde-fous passent
    (délai de conversion, volume suffisant, hypothèse contraire, conditions limites, retour arrière exact) ;
    jamais de suppression (pause uniquement), hausse de budget plafonnée à 20 %, pas de budget modifié
    pendant l'apprentissage, jamais un multiple de coût fixe comme seule justification (7 j ET 28 j).

Déroulé :
  1. `python -m flugia_tracking pubs-meta rapport` (GitHub Actions, chaque matin) : lecture des pubs, ensembles
     et statistiques par pub (API Marketing de Meta, jeton META_ACCESS_TOKEN), analyse, rapport rédigé par Claude,
     propositions d'actions enregistrées (statut « proposee ») ;
  2. l'équipe valide ou refuse chaque proposition dans l'interface (page « Pubs Meta ») ;
  3. `python -m flugia_tracking pubs-meta appliquer` applique les actions validées, après avoir vérifié que l'état
     du compte n'a pas changé depuis la proposition, et garde l'état d'avant pour pouvoir revenir en arrière.
"""
from __future__ import annotations

import json
import os
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Callable

import requests

API_VERSION = os.environ.get("META_ADS_API_VERSION", "v26.0")
TIMEOUT = 60

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ui_pubs_rapports (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'meta',
        analyse TEXT,
        synthese TEXT,
        erreur TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ui_pubs_actions (
        id TEXT PRIMARY KEY,
        cree_le TEXT NOT NULL,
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
        annule_action TEXT
    )""",
]

ACTIONS = {"pause_ad": "Mettre la pub en pause", "activate_ad": "Réactiver la pub", "set_budget": "Changer le budget quotidien"}
STATUTS = {"proposee": "À valider", "validee": "Validée, en cours d'application", "appliquee": "Appliquée", "refusee": "Refusée",
           "erreur": "Erreur", "annulee": "Annulée (retour arrière)"}
DECISIONS = {
    "couper": ("À couper", "#C62F30"),
    "pousser": ("À pousser", "#0A7D1E"),
    "renouveler": ("Visuel fatigué", "#B87700"),
    "surveiller": ("À surveiller", "#008CFC"),
    "attendre": ("Volume insuffisant", "#6B7280"),
    "garder": ("Stable", "#4361EE"),
}
# Paramètres réglables dans la page (table ui_parametres)
DEFAULTS = {
    "pubs.cpa_cible": "",             # coût par conversion cible, fixé par le dirigeant (vide = pas de décision sur le coût)
    "pubs.evenement": "",             # action Meta comptée comme conversion (vide = détection automatique)
    "pubs.hausse_pct": "15",          # hausse de budget proposée (plafond 20 %)
    "pubs.min_depense": "50",         # dépense minimale sur 7 jours pour juger une pub (seuil claude-ads)
    "pubs.min_impressions": "1000",   # impressions minimales sur 7 jours (seuil claude-ads)
    "pubs.min_conversions": "10",     # conversions minimales sur 7 jours avant de pousser un ensemble
}
MAX_HAUSSE = 20.0
# Ordre de détection automatique de la conversion (prospects, inscriptions, puis achats)
EVENTS = ["lead", "offsite_conversion.fb_pixel_lead", "onsite_conversion.lead_grouped", "complete_registration",
          "offsite_conversion.fb_pixel_complete_registration", "purchase", "offsite_conversion.fb_pixel_purchase"]
EVENT_LABELS = {"lead": "Prospects", "offsite_conversion.fb_pixel_lead": "Prospects (pixel)",
                "onsite_conversion.lead_grouped": "Prospects (formulaire Meta)", "complete_registration": "Inscriptions",
                "offsite_conversion.fb_pixel_complete_registration": "Inscriptions (pixel)", "purchase": "Achats",
                "offsite_conversion.fb_pixel_purchase": "Achats (pixel)"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init(db) -> None:
    try:
        for sql in SCHEMA:
            db.execute(sql)
        db.commit()
    except Exception:  # noqa: BLE001  (utilisateur sans droit de création : la migration Supabase s'en charge)
        db.conn.rollback()


# ------------------------------------------------------------------ paramètres
def settings(db) -> dict[str, str]:
    out = dict(DEFAULTS)
    try:
        for r in db.query("SELECT cle, valeur FROM ui_parametres WHERE cle LIKE 'pubs.%'"):
            if r["cle"] in out and r["valeur"] is not None:
                out[r["cle"]] = str(r["valeur"])
    except Exception:  # noqa: BLE001
        db.conn.rollback()
    return out


def save_settings(db, values: dict[str, str]) -> None:
    for k, v in values.items():
        if k not in DEFAULTS:
            continue
        db.execute("DELETE FROM ui_parametres WHERE cle = ?", (k,))
        if v not in (None, ""):
            db.execute("INSERT INTO ui_parametres (cle, valeur, updated_at) VALUES (?, ?, ?)", (k, str(v), now()))
    db.commit()


def _f(v, default: float | None = None) -> float | None:
    try:
        return float(str(v).replace(",", ".")) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def thresholds(p: dict[str, str]) -> dict:
    return {
        "cpa_cible": _f(p.get("pubs.cpa_cible")),
        "evenement": (p.get("pubs.evenement") or "").strip() or None,
        "hausse_pct": max(1.0, min(MAX_HAUSSE, _f(p.get("pubs.hausse_pct"), 15.0))),
        "min_depense": _f(p.get("pubs.min_depense"), 50.0),
        "min_impressions": _f(p.get("pubs.min_impressions"), 1000.0),
        "min_conversions": _f(p.get("pubs.min_conversions"), 10.0),
    }


# ------------------------------------------------------------------ lecture du compte (API Marketing)
class MetaAds:
    def __init__(self, token: str, account: str, version: str = API_VERSION):
        self.token = token
        self.account = "act_" + str(account).removeprefix("act_")
        self.base = f"https://graph.facebook.com/{version}"

    def _req(self, method: str, path: str, params: dict | None = None, data: dict | None = None) -> dict:
        url = path if path.startswith("http") else f"{self.base}/{path}"
        if method == "GET":
            r = requests.get(url, params={**(params or {}), "access_token": self.token}, timeout=TIMEOUT)
        else:
            r = requests.post(url, data={**(data or {}), "access_token": self.token}, timeout=TIMEOUT)
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message", r.text)
            except ValueError:
                msg = r.text
            raise RuntimeError(f"Meta {r.status_code} sur {url.split('?')[0].replace(self.base, '')} : {str(msg)[:300]}")
        return r.json() if r.content else {}

    def _all(self, path: str, params: dict) -> list[dict]:
        out, data = [], self._req("GET", path, {**params, "limit": 200})
        for _ in range(50):
            out += data.get("data", [])
            nxt = data.get("paging", {}).get("next")
            if not nxt:
                break
            data = requests.get(nxt, timeout=TIMEOUT).json()
        return out

    def account_info(self) -> dict:
        return self._req("GET", self.account, {"fields": "name,currency,timezone_name,account_status"})

    def campaigns(self) -> list[dict]:
        return self._all(f"{self.account}/campaigns", {"fields": "id,name,objective,effective_status,daily_budget"})

    def adsets(self) -> list[dict]:
        return self._all(f"{self.account}/adsets", {"fields": "id,name,campaign_id,effective_status,daily_budget,lifetime_budget,"
                                                              "learning_stage_info"})

    def ads(self) -> list[dict]:
        return self._all(f"{self.account}/ads", {"fields": "id,name,adset_id,campaign_id,effective_status,"
                                                          "creative{id,name,title,body,thumbnail_url,object_type}"})

    def insights(self, preset: str) -> list[dict]:
        return self._all(f"{self.account}/insights", {"level": "ad", "date_preset": preset,
                                                      "fields": "ad_id,spend,impressions,clicks,reach,frequency,actions"})

    def get(self, object_id: str, fields: str) -> dict:
        return self._req("GET", object_id, {"fields": fields})

    def post(self, object_id: str, data: dict) -> dict:
        return self._req("POST", object_id, data=data)


def fetch(client: MetaAds, log: Callable[[str], None] = print) -> dict:
    info = client.account_info()
    log(f"Compte {info.get('name')} ({info.get('currency')}) : lecture des campagnes, ensembles et pubs")
    raw = {"compte": info, "campagnes": client.campaigns(), "ensembles": client.adsets(), "pubs": client.ads(),
           "stats_7j": client.insights("last_7d"), "stats_28j": client.insights("last_28d")}
    log(f"{len(raw['pubs'])} pubs, {len(raw['ensembles'])} ensembles, statistiques de {len(raw['stats_28j'])} pubs sur 28 jours")
    return raw


# ------------------------------------------------------------------ analyse (sans réseau : testable)
def _conversions(actions: list | None, event: str | None) -> tuple[float | None, str | None]:
    found = {a.get("action_type"): _f(a.get("value"), 0.0) for a in (actions or [])}
    if event:
        return found.get(event, 0.0), event
    for e in EVENTS:
        if e in found:
            return found[e], e
    return None, None


def _window(row: dict | None, event: str | None) -> dict:
    row = row or {}
    spend = _f(row.get("spend"), 0.0)
    impr = _f(row.get("impressions"), 0.0)
    clicks = _f(row.get("clicks"), 0.0)
    conv, ev = _conversions(row.get("actions"), event)
    return {"depense": spend, "impressions": impr, "clics": clicks, "portee": _f(row.get("reach"), 0.0),
            "frequence": _f(row.get("frequency")), "ctr": (clicks / impr * 100) if impr else None,
            "conversions": conv, "cpa": (spend / conv) if conv else None, "evenement": ev}


def _pct(a: float | None, b: float | None) -> float | None:
    return None if a is None or b in (None, 0) else (a - b) / b * 100


def creative_fatigue(rows: list[dict], min_spend_7d: float = 50, min_impressions_7d: float = 1000, ctr_decay_pct: float = 20,
                     cpa_spike_pct: float = 25, concentration_pct: float = 70) -> dict:
    """Portage de claude_ads_core.diagnostics.analyze_meta_creative_fatigue (claude-ads, MIT) : fatigue quand le volume
    suffit, que la fréquence 7 j dépasse la fréquence 28 j, et que le CTR baisse d'au moins 20 % ou le coût par conversion
    monte d'au moins 25 %. Concentration : plus de 70 % des dépenses sur les deux premiers visuels."""
    out, ent_spend, ent_ads = [], defaultdict(float), defaultdict(list)
    for r in rows:
        w7, w28 = r["7j"], r["28j"]
        ent = r.get("visuel_id") or r["id"]
        basis = w28["depense"] if w28["depense"] else w7["depense"]
        ent_spend[ent] += basis
        ent_ads[ent].append(r["id"])
        volume = w7["depense"] >= min_spend_7d and w7["impressions"] >= min_impressions_7d
        rising = w7["frequence"] is not None and w28["frequence"] is not None and w7["frequence"] > w28["frequence"]
        ctr_drop = None if not w28["ctr"] or w7["ctr"] is None else (w28["ctr"] - w7["ctr"]) / w28["ctr"] * 100
        cpa_up = _pct(w7["cpa"], w28["cpa"])
        fatigued = bool(volume and rising and ((ctr_drop is not None and ctr_drop >= ctr_decay_pct)
                                                or (cpa_up is not None and cpa_up >= cpa_spike_pct)))
        out.append({"id": r["id"], "volume_suffisant": volume, "frequence_en_hausse": rising, "baisse_ctr_pct": ctr_drop,
                    "hausse_cpa_pct": cpa_up, "fatigue": fatigued})
    total = sum(ent_spend.values())
    ranked = sorted(ent_spend.items(), key=lambda kv: (-kv[1], kv[0]))
    top2 = sum(v for _, v in ranked[:2])
    share = top2 / total * 100 if total else None
    return {"pubs": {x["id"]: x for x in out},
            "concentration": {"visuels": len(ent_spend), "part_top2_pct": share,
                              "alerte": bool(share is not None and share > concentration_pct and len(ent_spend) > 2),
                              "classement": [{"visuel_id": k, "pubs": ent_ads[k], "depense": v} for k, v in ranked]}}


def _gate(nom: str, ok: bool, detail: str) -> dict:
    return {"nom": nom, "ok": bool(ok), "detail": detail}


def _n1(v: float | None) -> str:
    return "—" if v is None else f"{v:.1f}".replace(".", ",")


def _money(v: float | None, cur: str) -> str:
    sym = {"EUR": "€", "USD": "$", "GBP": "£"}.get(cur, cur)
    return "—" if v is None else f"{v:,.2f} {sym}".replace(",", " ").replace(".", ",")


def analyze(raw: dict, p: dict[str, str]) -> dict:
    """Analyse complète : une ligne par pub, décisions, propositions d'actions (avec garde-fous) et contrôles du compte."""
    t = thresholds(p)
    cur = (raw.get("compte") or {}).get("currency") or "EUR"
    s7 = {r.get("ad_id"): r for r in raw.get("stats_7j", [])}
    s28 = {r.get("ad_id"): r for r in raw.get("stats_28j", [])}
    camps = {c["id"]: c for c in raw.get("campagnes", [])}
    sets = {a["id"]: a for a in raw.get("ensembles", [])}

    # Événement compté : réglage, sinon le premier trouvé dans les statistiques 28 jours (le même pour toutes les pubs)
    event = t["evenement"]
    if not event:
        seen = {a.get("action_type") for r in raw.get("stats_28j", []) for a in (r.get("actions") or [])}
        event = next((e for e in EVENTS if e in seen), None)

    rows = []
    for ad in raw.get("pubs", []):
        if ad.get("effective_status") in ("DELETED", "ARCHIVED"):
            continue
        st = sets.get(ad.get("adset_id"), {})
        cr = ad.get("creative") or {}
        rows.append({"id": ad["id"], "nom": ad.get("name") or ad["id"], "statut": ad.get("effective_status"),
                     "ensemble_id": ad.get("adset_id"), "ensemble": st.get("name"), "campagne_id": ad.get("campaign_id"),
                     "campagne": camps.get(ad.get("campaign_id"), {}).get("name"),
                     "objectif": camps.get(ad.get("campaign_id"), {}).get("objective"),
                     "visuel_id": cr.get("id"), "miniature": cr.get("thumbnail_url"), "titre": cr.get("title"), "texte": cr.get("body"),
                     "7j": _window(s7.get(ad["id"]), event), "28j": _window(s28.get(ad["id"]), event)})

    fat = creative_fatigue(rows, t["min_depense"], t["min_impressions"])
    conv_28 = sum(r["28j"]["conversions"] or 0 for r in rows)
    cold = event is None or conv_28 == 0  # contrat « démarrage à froid » de claude-ads : pas de décision sur le coût
    target = t["cpa_cible"]
    active_by_set = defaultdict(list)
    for r in rows:
        if r["statut"] == "ACTIVE":
            active_by_set[r["ensemble_id"]].append(r)

    proposals = []
    lag = _gate("Délai de conversion", True, "Fenêtres « 7 derniers jours » et « 28 derniers jours » arrêtées à hier : la journée en "
                "cours, incomplète, est exclue. Les conversions des 1 à 2 derniers jours peuvent encore arriver.")
    for r in rows:
        w7, w28, f_ = r["7j"], r["28j"], fat["pubs"][r["id"]]
        decision, why = "garder", "Résultats dans la cible."
        if not f_["volume_suffisant"]:
            decision = "attendre"
            why = (f"Pas assez de données pour juger : {_money(w7['depense'], cur)} et {int(w7['impressions'])} impressions sur 7 jours "
                   f"(seuils : {_money(t['min_depense'], cur)} et {int(t['min_impressions'])}).")
        elif f_["fatigue"]:
            decision = "renouveler"
            bits = []
            if f_["baisse_ctr_pct"] is not None and f_["baisse_ctr_pct"] >= 20:
                bits.append(f"taux de clic en baisse de {f_['baisse_ctr_pct']:.0f} %")
            if f_["hausse_cpa_pct"] is not None and f_["hausse_cpa_pct"] >= 25:
                bits.append(f"coût par conversion en hausse de {f_['hausse_cpa_pct']:.0f} %")
            why = (f"Fréquence en hausse ({_n1(w28['frequence'])} → {_n1(w7['frequence'])}) et " + " et ".join(bits)
                   + " (7 jours comparés à 28 jours) : le public a trop vu ce visuel. Préparez une nouvelle variante.")
        if r["statut"] == "ACTIVE" and f_["volume_suffisant"] and target and not cold:
            no_conv = (w7["conversions"] or 0) == 0 and w7["depense"] >= 2 * target and (w28["cpa"] is None or w28["cpa"] > target)
            too_dear = (w7["cpa"] is not None and w28["cpa"] is not None and w7["cpa"] > 1.5 * target and w28["cpa"] > 1.25 * target)
            if no_conv or too_dear:
                decision = "couper"
                why = (f"Aucune conversion pour {_money(w7['depense'], cur)} dépensés en 7 jours (plus de deux fois la cible de "
                       f"{_money(target, cur)})" if no_conv else
                       f"Coût par conversion de {_money(w7['cpa'], cur)} sur 7 jours et {_money(w28['cpa'], cur)} sur 28 jours, "
                       f"au-dessus de la cible de {_money(target, cur)} sur les deux périodes")
                why += "."
                siblings = [x for x in active_by_set[r["ensemble_id"]] if x["id"] != r["id"]]
                gates = [
                    lag,
                    _gate("Volume suffisant", True, f"{_money(w7['depense'], cur)} et {int(w7['impressions'])} impressions sur 7 jours."),
                    _gate("Hypothèse contraire", True, "La baisse pourrait venir d'un changement récent (ciblage, page d'arrivée, suivi des "
                          "conversions) plutôt que de la pub : vérifiez qu'aucune modification n'a eu lieu cette semaine."),
                    _gate("Conditions limites", True, "Pause seulement, jamais de suppression." + (
                        " Attention : c'est la dernière pub active de l'ensemble, sa diffusion s'arrêtera." if not siblings else "")),
                    _gate("Retour arrière", True, "Réactiver la pub (statut ACTIVE) en un clic depuis l'historique."),
                ]
                proposals.append({"type": "pause_ad", "cible_id": r["id"], "cible_nom": r["nom"], "avant": {"status": "ACTIVE"},
                                  "apres": {"status": "PAUSED"}, "raison": why, "garde_fous": gates})
        r["decision"], r["pourquoi"] = decision, why
        r["fatigue"] = f_

    # Montée en budget : jugée au niveau de l'ensemble (le budget quotidien est porté par l'ensemble)
    sets_out = []
    for sid, st in sets.items():
        ads_ = [r for r in rows if r["ensemble_id"] == sid]
        if not ads_:
            continue
        agg = {k: sum(r[w][k] or 0 for r in ads_) for w in ("7j",) for k in ("depense", "conversions", "impressions")}
        agg28 = {k: sum(r["28j"][k] or 0 for r in ads_) for k in ("depense", "conversions")}
        cpa7 = agg["depense"] / agg["conversions"] if agg["conversions"] else None
        cpa28 = agg28["depense"] / agg28["conversions"] if agg28["conversions"] else None
        freq = max((r["7j"]["frequence"] or 0 for r in ads_), default=0)
        learning = ((st.get("learning_stage_info") or {}).get("status") or "").upper() or None
        budget = _f(st.get("daily_budget"))
        row = {"id": sid, "nom": st.get("name"), "statut": st.get("effective_status"), "budget_jour": budget / 100 if budget else None,
               "apprentissage": learning, "depense_7j": agg["depense"], "conversions_7j": agg["conversions"], "cpa_7j": cpa7,
               "cpa_28j": cpa28, "pubs_actives": len(active_by_set[sid]), "frequence_max_7j": freq}
        sets_out.append(row)
        if not (target and not cold and st.get("effective_status") == "ACTIVE"):
            continue
        good = cpa7 is not None and cpa28 is not None and cpa7 <= 0.8 * target and cpa28 <= target
        if not good:
            continue
        volume_ok = agg["conversions"] >= t["min_conversions"]
        bounds_ok = budget is not None and learning != "LEARNING" and freq <= 3.5
        pct = t["hausse_pct"]
        gates = [
            lag,
            _gate("Volume suffisant", volume_ok, f"{agg['conversions']:.0f} conversions sur 7 jours (minimum {t['min_conversions']:.0f})."),
            _gate("Hypothèse contraire", True, "Un bon coût sur 7 jours peut venir d'un pic ponctuel : il est confirmé sur 28 jours "
                  f"({_money(cpa28, cur)} pour une cible de {_money(target, cur)})."),
            _gate("Conditions limites", bounds_ok,
                  "Budget au niveau de la campagne : à ajuster dans le gestionnaire de publicités." if budget is None else
                  "Ensemble en phase d'apprentissage : ne pas toucher au budget." if learning == "LEARNING" else
                  f"Fréquence de {_n1(freq)} sur 7 jours : public proche de la saturation." if freq > 3.5 else
                  f"Hausse de {pct:.0f} % (plafond {MAX_HAUSSE:.0f} %), hors apprentissage, fréquence {_n1(freq)}."),
            _gate("Retour arrière", budget is not None, f"Revenir à {_money((budget or 0) / 100, cur)} par jour en un clic."),
        ]
        why = (f"Coût par conversion de {_money(cpa7, cur)} sur 7 jours et {_money(cpa28, cur)} sur 28 jours, sous la cible de "
               f"{_money(target, cur)}, avec {agg['conversions']:.0f} conversions cette semaine.")
        if all(g["ok"] for g in gates):
            new = int(round(budget * (1 + pct / 100)))
            proposals.append({"type": "set_budget", "cible_id": sid, "cible_nom": st.get("name"), "avant": {"daily_budget": int(budget)},
                              "apres": {"daily_budget": new}, "raison": why + f" Budget de {_money(budget / 100, cur)} à "
                              f"{_money(new / 100, cur)} par jour (+{pct:.0f} %).", "garde_fous": gates})
            for r in ads_:
                if r["decision"] != "garder":
                    continue
                if r["7j"]["cpa"] is not None and r["7j"]["cpa"] <= target:
                    r["decision"], r["pourquoi"] = "pousser", "Pub sous la cible dans un ensemble rentable : une hausse du budget de l'ensemble est proposée."
                else:
                    r["decision"] = "surveiller"
                    r["pourquoi"] = (f"L'ensemble est rentable et son budget va monter, mais cette pub coûte {_money(r['7j']['cpa'], cur)} "
                                     "par conversion : surveillez qu'elle ne capte pas la hausse.")
        else:
            for r in ads_:
                if r["decision"] == "garder":
                    r["decision"] = "surveiller"
                    r["pourquoi"] = why + " Pas de hausse pour l'instant : " + "; ".join(g["detail"] for g in gates if not g["ok"])

    # Contrôles du compte (catalogue d'audit claude-ads)
    total7 = sum(r["7j"]["depense"] for r in rows)
    limited = sum(s["depense_7j"] for s in sets_out if s["apprentissage"] == "FAIL")
    checks = []
    if total7:
        share = limited / total7 * 100
        checks.append({"id": "M13", "titre": "Phase d'apprentissage", "ok": share <= 30,
                       "detail": f"{share:.0f} % des dépenses dans des ensembles à apprentissage limité (conversions insuffisantes)."})
    conc = fat["concentration"]
    if conc["part_top2_pct"] is not None:
        checks.append({"id": "M25", "titre": "Diversité des visuels", "ok": not conc["alerte"],
                       "detail": f"{conc['part_top2_pct']:.0f} % des dépenses sur les deux premiers visuels ({conc['visuels']} visuels au total)."})
    thin = [s["nom"] for s in sets_out if s["statut"] == "ACTIVE" and 0 < s["pubs_actives"] < 3]
    checks.append({"id": "M26", "titre": "Visuels par ensemble", "ok": not thin,
                   "detail": ("Moins de 3 pubs actives dans : " + ", ".join(thin[:5])) if thin else "Au moins 3 pubs actives par ensemble."})
    high = [r["nom"] for r in rows if r["statut"] == "ACTIVE" and (r["7j"]["frequence"] or 0) > 4]
    checks.append({"id": "M37", "titre": "Fréquence", "ok": not high,
                   "detail": ("Fréquence supérieure à 4 sur 7 jours : " + ", ".join(high[:5])) if high else "Fréquence sous 4 pour toutes les pubs."})
    if cold:
        checks.append({"id": "FROID", "titre": "Démarrage à froid", "ok": False,
                       "detail": "Aucune conversion mesurée sur 28 jours" + ("" if event else " (aucun événement de conversion trouvé)")
                       + " : pas de décision sur le coût. Vérifiez le pixel, l'API Conversions et l'événement suivi."})
    if not target:
        checks.append({"id": "CIBLE", "titre": "Coût cible", "ok": False,
                       "detail": "Aucun coût par conversion cible : fixez-le dans les réglages pour obtenir des propositions de coupe et de hausse."})

    totals = {w: {k: sum(r[w][k] or 0 for r in rows) for k in ("depense", "impressions", "clics", "conversions")} for w in ("7j", "28j")}
    for w in totals:
        tw = totals[w]
        tw["cpa"] = tw["depense"] / tw["conversions"] if tw["conversions"] else None
        tw["ctr"] = tw["clics"] / tw["impressions"] * 100 if tw["impressions"] else None
    return {"genere_le": now(), "compte": raw.get("compte") or {}, "devise": cur, "evenement": event,
            "evenement_libelle": EVENT_LABELS.get(event or "", event or "aucun"), "seuils": t, "demarrage_froid": cold,
            "totaux": totals, "pubs": rows, "ensembles": sets_out, "propositions": proposals, "controles": checks,
            "concentration": conc}


# ------------------------------------------------------------------ rapport du matin (Claude)
REPORT_TOOL = {
    "name": "rapport_pubs",
    "description": "Rapport du matin sur les publicités Meta de FLUGIA et nouvelle série de pubs.",
    "input_schema": {
        "type": "object",
        "properties": {
            "resume": {"type": "string", "description": "3 à 5 phrases : ce qui a bougé, ce qu'il faut faire aujourd'hui. Chiffres repris tels quels."},
            "points": {"type": "array", "maxItems": 6, "items": {"type": "object", "properties": {
                "titre": {"type": "string"}, "detail": {"type": "string"},
                "priorite": {"type": "string", "enum": ["haute", "moyenne", "basse"]}}, "required": ["titre", "detail", "priorite"]}},
            "serie": {"type": "array", "minItems": 3, "maxItems": 5, "description": "Nouvelle série de pubs à tester",
                      "items": {"type": "object", "properties": {
                          "angle": {"type": "string", "description": "Angle ou levier (douleur, preuve, démonstration…)"},
                          "accroche": {"type": "string", "description": "Les 3 premières secondes ou la première ligne"},
                          "texte": {"type": "string", "description": "Texte principal, 125 caractères visibles avant « Voir plus »"},
                          "titre": {"type": "string", "description": "Titre, 40 caractères max."},
                          "cta": {"type": "string"},
                          "format": {"type": "string", "description": "Vidéo 9:16, image 1:1, carrousel…"},
                          "visuel": {"type": "string", "description": "Ce qu'on voit à l'écran"},
                          "pourquoi": {"type": "string", "description": "Ce que les données actuelles suggèrent"}},
                          "required": ["angle", "accroche", "texte", "titre", "cta", "format", "visuel", "pourquoi"]}},
        },
        "required": ["resume", "points", "serie"],
    },
}

SYSTEM = ("Tu es le media buyer de FLUGIA. Tu rédiges le rapport du matin des publicités Meta (Facebook, Instagram) en français, "
          "pour le dirigeant : phrases courtes, concrètes, sans jargon inutile. Règles : n'invente aucun chiffre, reprends ceux de "
          "l'analyse fournie ; les propositions d'actions sont déjà calculées par des règles avec garde-fous : explique-les, ne les "
          "change pas ; si les données sont minces (démarrage à froid, peu de volume), dis-le et oriente vers la mesure et les "
          "nouveaux visuels plutôt que vers des coupes. Pour la nouvelle série : des angles distincts (pas des variantes de couleur), "
          "formats adaptés à Reels/Stories et au fil, ton FLUGIA (clair, humain, sous contrôle humain, RGPD), pas de promesse chiffrée "
          "non prouvée.")


def _compact(analysis: dict) -> dict:
    keep = ("id", "nom", "statut", "ensemble", "campagne", "objectif", "titre", "texte", "decision", "pourquoi")
    pubs = [{**{k: r.get(k) for k in keep}, "7j": {k: r["7j"][k] for k in ("depense", "impressions", "ctr", "frequence", "conversions", "cpa")},
             "28j": {k: r["28j"][k] for k in ("depense", "impressions", "ctr", "frequence", "conversions", "cpa")}}
            for r in sorted(analysis["pubs"], key=lambda r: -r["28j"]["depense"])[:40]]
    return {"compte": analysis["compte"].get("name"), "devise": analysis["devise"], "conversion": analysis["evenement_libelle"],
            "demarrage_froid": analysis["demarrage_froid"], "seuils": analysis["seuils"], "totaux": analysis["totaux"],
            "propositions": [{k: p[k] for k in ("type", "cible_nom", "raison")} for p in analysis["propositions"]],
            "controles": analysis["controles"], "pubs": pubs}


def write_report(analysis: dict, api_key: str | None = None) -> dict:
    from . import presse

    prompt = (f"{presse.FLUGIA}\n\nAnalyse du compte publicitaire (JSON, montants en {analysis['devise']}) :\n"
              + json.dumps(_compact(analysis), ensure_ascii=False, default=lambda x: round(x, 2) if isinstance(x, float) else str(x)))
    return presse._tool_call(presse._client(api_key), SYSTEM, prompt, REPORT_TOOL, max_tokens=6000)


# ------------------------------------------------------------------ base : rapports et actions
def save_report(db, analysis: dict, synthese: dict | None, erreur: str | None = None) -> str:
    rid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO ui_pubs_rapports (id, cree_le, source, analyse, synthese, erreur) VALUES (?, ?, 'meta', ?, ?, ?)",
               (rid, now(), json.dumps(analysis, ensure_ascii=False, default=str),
                json.dumps(synthese, ensure_ascii=False) if synthese else None, erreur))
    # Nouvelles propositions : les anciennes encore « à valider » sont remplacées par celles du jour
    db.execute("UPDATE ui_pubs_actions SET statut = 'refusee', decide_par = 'remplacée par le rapport du jour', decide_le = ? "
               "WHERE statut = 'proposee'", (now(),))
    for p in analysis.get("propositions", []):
        add_action(db, p, rid, commit=False)
    db.commit()
    return rid


def add_action(db, p: dict, rapport_id: str | None = None, statut: str = "proposee", by: str | None = None, commit: bool = True,
               annule: str | None = None) -> str:
    aid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO ui_pubs_actions (id, cree_le, rapport_id, type, cible_id, cible_nom, avant, apres, raison, statut, decide_par, "
               "decide_le, annule_action) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (aid, now(), rapport_id, p["type"], p["cible_id"], p.get("cible_nom"), json.dumps(p.get("avant") or {}),
                json.dumps(p.get("apres") or {}), json.dumps({"raison": p.get("raison"), "garde_fous": p.get("garde_fous", [])},
                                                             ensure_ascii=False), statut, by, now() if by else None, annule))
    if commit:
        db.commit()
    return aid


def latest_report(db) -> dict | None:
    rows = db.query("SELECT * FROM ui_pubs_rapports ORDER BY cree_le DESC LIMIT 1")
    if not rows:
        return None
    r = dict(rows[0])
    for k in ("analyse", "synthese"):
        try:
            r[k] = json.loads(r[k]) if r.get(k) else None
        except ValueError:
            r[k] = None
    return r


def actions(db, limit: int = 200) -> list[dict]:
    out = []
    for r in db.query("SELECT * FROM ui_pubs_actions ORDER BY cree_le DESC LIMIT ?", (limit,)):
        r = dict(r)
        for k in ("avant", "apres", "raison"):
            try:
                r[k] = json.loads(r[k]) if r.get(k) else {}
            except ValueError:
                r[k] = {}
        out.append(r)
    return out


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
    inverse = {"pause_ad": "activate_ad", "activate_ad": "pause_ad", "set_budget": "set_budget"}[action["type"]]
    return add_action(db, {"type": inverse, "cible_id": action["cible_id"], "cible_nom": action.get("cible_nom"),
                           "avant": action["apres"], "apres": action["avant"],
                           "raison": f"Retour arrière de l'action du {str(action['cree_le'])[:10]}."},
                      action.get("rapport_id"), statut="validee", by=by, annule=action["id"])


# ------------------------------------------------------------------ application des actions validées
def _current(client: MetaAds, a: dict) -> dict:
    if a["type"] in ("pause_ad", "activate_ad"):
        return {"status": client.get(a["cible_id"], "status").get("status")}
    return {"daily_budget": int(_f(client.get(a["cible_id"], "daily_budget").get("daily_budget"), 0))}


def _check_bounds(a: dict) -> None:
    if a["type"] == "set_budget":
        before, after = a["avant"].get("daily_budget"), a["apres"].get("daily_budget")
        if not before or not after or after <= 0:
            raise RuntimeError("budget invalide")
        if after > before * (1 + MAX_HAUSSE / 100) + 1 and not a.get("annule_action"):
            raise RuntimeError(f"hausse supérieure à {MAX_HAUSSE:.0f} % refusée")


def apply_validated(db, client: MetaAds, log: Callable[[str], None] = print) -> int:
    """Applique les actions validées. Refuse si l'état du compte a changé depuis la proposition (pas d'écrasement)."""
    done = 0
    for a in [x for x in actions(db, 500) if x["statut"] == "validee"]:
        try:
            _check_bounds(a)
            now_state = _current(client, a)
            if now_state != a["avant"]:
                raise RuntimeError(f"l'état a changé depuis la proposition ({now_state} au lieu de {a['avant']}) : rien n'a été modifié")
            payload = {"status": a["apres"]["status"]} if "status" in a["apres"] else {"daily_budget": str(a["apres"]["daily_budget"])}
            client.post(a["cible_id"], payload)
            db.execute("UPDATE ui_pubs_actions SET statut = 'appliquee', applique_le = ?, erreur = NULL WHERE id = ?", (now(), a["id"]))
            if a.get("annule_action"):
                db.execute("UPDATE ui_pubs_actions SET statut = 'annulee' WHERE id = ?", (a["annule_action"],))
            db.commit()
            done += 1
            log(f"Appliquée : {ACTIONS[a['type']]} · {a.get('cible_nom') or a['cible_id']}")
        except Exception as e:  # noqa: BLE001  (une action en échec n'empêche pas les suivantes)
            db.conn.rollback()
            db.execute("UPDATE ui_pubs_actions SET statut = 'erreur', erreur = ? WHERE id = ?", (str(e)[:500], a["id"]))
            db.commit()
            log(f"Échec : {ACTIONS.get(a['type'], a['type'])} · {a.get('cible_nom') or a['cible_id']} : {e}")
    return done


# ------------------------------------------------------------------ lancement depuis l'interface (GitHub Actions)
def dispatch(token: str | None, repo: str | None, ref: str | None, mode: str) -> bool:
    if not (token and repo):
        return False
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/pubs-meta.yml/dispatches",
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                      json={"ref": ref or "main", "inputs": {"mode": mode}}, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f"Lancement sur GitHub impossible ({r.status_code}) : {r.text[:200]}")
    return True


def client_from_env(get=os.environ.get) -> MetaAds | None:
    token, account = get("META_ACCESS_TOKEN"), get("META_AD_ACCOUNT_ID")
    return MetaAds(token, account, get("META_ADS_API_VERSION") or API_VERSION) if token and account else None


def slack_text(analysis: dict, synthese: dict | None, url: str | None = None) -> str:
    cur = analysis["devise"]
    t7 = analysis["totaux"]["7j"]
    counts = defaultdict(int)
    for r in analysis["pubs"]:
        counts[r["decision"]] += 1
    lines = [f"Dépense 7 jours : {_money(t7['depense'], cur)} · {analysis['evenement_libelle']} : {t7['conversions']:.0f}"
             + (f" · coût par conversion {_money(t7['cpa'], cur)}" if t7["cpa"] else "")]
    if synthese and synthese.get("resume"):
        lines.append(synthese["resume"])
    tags = [f"{n} {DECISIONS[k][0].lower()}" for k, n in counts.items() if k in ("couper", "pousser", "renouveler") and n]
    if tags:
        lines.append("Pubs : " + ", ".join(tags))
    if analysis["propositions"]:
        lines.append(f"{len(analysis['propositions'])} action(s) à valider dans la page Pubs Meta" + (f" : {url}" if url else "."))
    return "\n".join(lines)


def run_report(db, client: MetaAds, api_key: str | None = None, log: Callable[[str], None] = print, ai: bool = True) -> tuple[str, dict, dict | None]:
    init(db)
    analysis = analyze(fetch(client, log), settings(db))
    synthese, err = None, None
    if ai:
        try:
            synthese = write_report(analysis, api_key)
        except Exception as e:  # noqa: BLE001  (sans rapport rédigé, l'analyse et les propositions restent utiles)
            err = f"Rapport rédigé indisponible : {type(e).__name__}: {str(e)[:200]}"
            log(err)
    rid = save_report(db, analysis, synthese, err)
    log(f"Rapport {rid} : {len(analysis['pubs'])} pubs analysées, {len(analysis['propositions'])} proposition(s)")
    return rid, analysis, synthese


# ------------------------------------------------------------------ données d'exemple (page sans jeton Meta)
DEMO_SETTINGS = {"pubs.cpa_cible": "25"}


def demo_raw() -> dict:
    def ins(ad, spend, impr, clicks, freq, conv):
        return {"ad_id": ad, "spend": str(spend), "impressions": str(impr), "clicks": str(clicks), "reach": str(int(impr / max(freq, 1))),
                "frequency": str(freq), "actions": [{"action_type": "lead", "value": str(conv)}] if conv else []}

    ads = [("a1", "Démo agenda · vidéo 9:16", "s1", "v1"), ("a2", "Témoignage boulangerie", "s1", "v2"),
           ("a3", "Carrousel 6 collaborateurs IA", "s1", "v3"), ("a4", "Offre essai 14 jours", "s2", "v4"),
           ("a5", "Avant / après factures", "s2", "v5"), ("a6", "Nouvelle accroche RGPD", "s2", "v6")]
    return {
        "compte": {"name": "FLUGIA (exemple)", "currency": "EUR"},
        "campagnes": [{"id": "c1", "name": "Prospects PME Belgique", "objective": "OUTCOME_LEADS", "effective_status": "ACTIVE"}],
        "ensembles": [{"id": "s1", "name": "Belgique · dirigeants PME", "campaign_id": "c1", "effective_status": "ACTIVE",
                       "daily_budget": "4000", "learning_stage_info": {"status": "SUCCESS"}},
                      {"id": "s2", "name": "Bruxelles · commerçants", "campaign_id": "c1", "effective_status": "ACTIVE",
                       "daily_budget": "2500", "learning_stage_info": {"status": "FAIL"}}],
        "pubs": [{"id": i, "name": n, "adset_id": s, "campaign_id": "c1", "effective_status": "ACTIVE",
                  "creative": {"id": v, "title": n}} for i, n, s, v in ads],
        "stats_7j": [ins("a1", 120, 9800, 210, 1.6, 9), ins("a2", 85, 6100, 95, 2.9, 3), ins("a3", 64, 5200, 70, 1.4, 2),
                     ins("a4", 140, 12000, 150, 2.2, 0), ins("a5", 30, 2400, 30, 1.2, 1), ins("a6", 12, 700, 9, 1.0, 0)],
        "stats_28j": [ins("a1", 470, 41000, 860, 1.5, 34), ins("a2", 300, 24000, 520, 2.1, 14), ins("a3", 210, 18000, 230, 1.3, 8),
                      ins("a4", 520, 47000, 610, 2.0, 4), ins("a5", 90, 7600, 95, 1.1, 3), ins("a6", 12, 700, 9, 1.0, 0)],
    }
