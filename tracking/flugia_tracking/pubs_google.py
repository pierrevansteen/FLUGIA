"""Publicité · Google Ads : campagnes, mots-clés et termes de recherche ; budget, pause de mots-clés, mots-clés négatifs.

Méthode reprise de claude-ads (AgriciDaniel/claude-ads, licence MIT, © 2026 Daniel Agrici), catalogue d'audit Google
(skills/ads/references/google-audit.md) et seuils de claude_ads_core/diagnostics.py :
  - G39 campagne limitée par le budget : part d'impressions perdue faute de budget ≥ 20 % (perte au classement ≥ 20 %
    signalée à part) ;
  - G37 cible de CPA trop lâche (> 1,25 × CPA réel sur une campagne limitée par le budget, perte ≥ 10 %) ou trop serrée
    (< 0,5 × CPA réel), évaluée à partir de 15 conversions ;
  - G16 dépense des termes de recherche sans conversion ≥ 30 % ; abstention en démarrage à froid ou sous 30 clics ;
  - G-KW1 plus de 30 % des mots-clés actifs sans impression ; G42 action de conversion principale ; G14 négatif qui bloque
    un mot-clé positif ; G21 mots-clés au niveau de qualité critique ;
  - garde-fous d'ads-optimize : aucun mot-clé négatif sans rapport des termes de recherche, preuve de non-pertinence
    pour l'activité (tri par Claude) et contrôle du sur-blocage ; jamais de suppression d'un objet existant ;
    jamais un multiple de coût fixe comme seule justification (28 j ET 7 j).
Socle commun (rapports, actions, validation, application) : pubs.py.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Callable

import requests

from .pubs import COMMON_RULES, MAX_HAUSSE, f as _f, gate as _gate, money as _money, n1 as _n1, now

KEY, LABEL = "google", "Google Ads"
API_VERSION = os.environ.get("GOOGLE_ADS_API_VERSION", "v25")
TIMEOUT = 60
MICROS = 1_000_000
IS_LIMIT = 0.20            # IS_CONSTRAINT_THRESHOLD (claude-ads)
LOOSE_BUDGET_IS = 0.10     # LOOSE_TARGET_BUDGET_IS_MIN
LOOSE_TCPA, TIGHT_TCPA = 1.25, 0.50
WASTE_FAIL_PCT = 30.0      # ZERO_CONV_WASTE_FAIL_PCT
ZERO_IMPR_FAIL_PCT = 30.0  # ZERO_IMPR_KW_FAIL_PCT

ACTIONS = {"pause_keyword": "Mettre le mot-clé en pause", "enable_keyword": "Réactiver le mot-clé",
           "set_campaign_budget": "Changer le budget quotidien", "add_negative": "Ajouter un mot-clé négatif (exact)",
           "remove_negative": "Retirer le mot-clé négatif ajouté"}
DECISIONS = {
    "couper": ("À couper", "#C62F30"),
    "pousser": ("À pousser", "#0A7D1E"),
    "exclure": ("Terme à exclure", "#B87700"),
    "surveiller": ("À surveiller", "#008CFC"),
    "attendre": ("Volume insuffisant", "#6B7280"),
    "garder": ("Stable", "#4361EE"),
}
DEFAULTS = {
    "pubs.google.cpa_cible": "",          # coût par conversion cible (vide = pas de décision sur le coût)
    "pubs.google.hausse_pct": "15",       # hausse de budget proposée (plafond 20 %)
    "pubs.google.min_clics": "30",        # clics minimum (28 j) pour juger un mot-clé ou un terme (seuil claude-ads)
    "pubs.google.min_conversions": "15",  # conversions minimum (28 j) avant de monter un budget (seuil claude-ads)
    "pubs.google.min_depense_terme": "",  # dépense (28 j) à partir de laquelle un terme sans conversion est examiné (vide = coût cible)
}


def thresholds(p: dict[str, str]) -> dict:
    target = _f(p.get("pubs.google.cpa_cible"))
    return {
        "cpa_cible": target,
        "hausse_pct": max(1.0, min(MAX_HAUSSE, _f(p.get("pubs.google.hausse_pct"), 15.0))),
        "min_clics": _f(p.get("pubs.google.min_clics"), 30.0),
        "min_conversions": _f(p.get("pubs.google.min_conversions"), 15.0),
        "min_depense_terme": _f(p.get("pubs.google.min_depense_terme"), target or 20.0),
    }


# ------------------------------------------------------------------ lecture du compte (API Google Ads, GAQL)
def _q(text: str) -> str:
    return "'" + str(text).replace("\\", "\\\\").replace("'", "\\'") + "'"


class GoogleAds:
    def __init__(self, customer: str, token_fn: Callable[[], str], login_customer: str | None = None,
                 developer_token: str | None = None, version: str = API_VERSION):
        self.customer = str(customer).replace("-", "")
        self.base = f"https://googleads.googleapis.com/{version}/customers/{self.customer}"
        self._token_fn, self._token = token_fn, None
        self.login, self.dev = (login_customer or "").replace("-", "") or None, developer_token

    def _headers(self) -> dict:
        self._token = self._token or self._token_fn()
        h = {"Authorization": f"Bearer {self._token}"}
        if self.dev:
            h["developer-token"] = self.dev
        if self.login:
            h["login-customer-id"] = self.login
        return h

    def _post(self, path: str, body: dict) -> dict | list:
        r = requests.post(f"{self.base}/{path}", headers=self._headers(), json=body, timeout=TIMEOUT)
        if r.status_code >= 400:
            try:
                err = r.json()
                err = err[0] if isinstance(err, list) else err
                msg = err.get("error", {}).get("message", r.text)
                details = str(err.get("error", {}).get("details", ""))[:300]
            except ValueError:
                msg, details = r.text, ""
            raise RuntimeError(f"Google Ads {r.status_code} sur {path} : {str(msg)[:300]} {details}".strip())
        return r.json() if r.content else {}

    def search(self, query: str) -> list[dict]:
        chunks = self._post("googleAds:searchStream", {"query": query})
        return [row for c in (chunks if isinstance(chunks, list) else [chunks]) for row in c.get("results", [])]

    def mutate(self, service: str, operations: list[dict]) -> dict:
        return self._post(f"{service}:mutate", {"operations": operations})


def _windows(today: date | None = None) -> dict[str, tuple[str, str]]:
    end = (today or date.today()) - timedelta(days=1)  # journée en cours exclue
    return {"7j": (str(end - timedelta(days=6)), str(end)), "28j": (str(end - timedelta(days=27)), str(end))}


CAMPAIGN_FIELDS = ("campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, campaign.bidding_strategy_type, "
                   "campaign.primary_status_reasons, campaign.target_cpa.target_cpa_micros, campaign.maximize_conversions.target_cpa_micros, "
                   "campaign_budget.resource_name, campaign_budget.amount_micros, campaign_budget.explicitly_shared, "
                   "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions, metrics.search_impression_share, "
                   "metrics.search_budget_lost_impression_share, metrics.search_rank_lost_impression_share")
KW_FIELDS = ("campaign.id, campaign.name, ad_group.id, ad_group.name, ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, "
             "ad_group_criterion.keyword.match_type, ad_group_criterion.status, ad_group_criterion.negative, "
             "ad_group_criterion.quality_info.quality_score")


def fetch(client: GoogleAds, log: Callable[[str], None] = print, today: date | None = None) -> dict:
    w = _windows(today)
    info = client.search("SELECT customer.descriptive_name, customer.currency_code FROM customer")
    cust = (info[0] if info else {}).get("customer", {})
    log(f"Compte {cust.get('descriptiveName')} ({cust.get('currencyCode')}) : campagnes, mots-clés et termes de recherche")
    raw = {"compte": {"name": cust.get("descriptiveName"), "currency": cust.get("currencyCode")}, "fenetres": w}
    for k, (a, b) in w.items():
        raw[f"campagnes_{k}"] = client.search(f"SELECT {CAMPAIGN_FIELDS} FROM campaign WHERE segments.date BETWEEN '{a}' AND '{b}' "
                                              "AND campaign.status != 'REMOVED'")
        raw[f"mots_cles_{k}"] = client.search(f"SELECT {KW_FIELDS}, metrics.cost_micros, metrics.clicks, metrics.impressions, "
                                              f"metrics.conversions FROM keyword_view WHERE segments.date BETWEEN '{a}' AND '{b}' "
                                              "AND ad_group_criterion.status != 'REMOVED' AND campaign.status != 'REMOVED'")
    a, b = w["28j"]
    raw["termes_28j"] = client.search("SELECT search_term_view.search_term, search_term_view.status, campaign.id, campaign.name, "
                                      "ad_group.id, ad_group.name, metrics.cost_micros, metrics.clicks, metrics.impressions, "
                                      f"metrics.conversions FROM search_term_view WHERE segments.date BETWEEN '{a}' AND '{b}'")
    raw["mots_cles"] = client.search(f"SELECT {KW_FIELDS} FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' "
                                     "AND ad_group_criterion.status != 'REMOVED' AND ad_group.status != 'REMOVED' "
                                     "AND campaign.status != 'REMOVED'")
    raw["negatifs_campagne"] = client.search("SELECT campaign.id, campaign_criterion.criterion_id, campaign_criterion.keyword.text, "
                                             "campaign_criterion.keyword.match_type FROM campaign_criterion "
                                             "WHERE campaign_criterion.type = 'KEYWORD' AND campaign_criterion.negative = TRUE")
    raw["conversions"] = client.search("SELECT conversion_action.id, conversion_action.name, conversion_action.status, "
                                       "conversion_action.primary_for_goal, conversion_action.category FROM conversion_action "
                                       "WHERE conversion_action.status = 'ENABLED'")
    log(f"{len(raw['campagnes_28j'])} campagnes, {len(raw['mots_cles'])} mots-clés, {len(raw['termes_28j'])} lignes de termes de recherche")
    return raw


# ------------------------------------------------------------------ analyse (sans réseau : testable)
def _m(row: dict) -> dict:
    m = row.get("metrics") or {}
    spend = int(m.get("costMicros") or 0) / MICROS
    impr, clicks, conv = _f(m.get("impressions"), 0.0), _f(m.get("clicks"), 0.0), _f(m.get("conversions"), 0.0)
    return {"depense": spend, "impressions": impr, "clics": clicks, "conversions": conv, "cpa": spend / conv if conv else None,
            "ctr": clicks / impr * 100 if impr else None, "part_impr": _f(m.get("searchImpressionShare")),
            "perte_budget": _f(m.get("searchBudgetLostImpressionShare")), "perte_rang": _f(m.get("searchRankLostImpressionShare"))}


EMPTY = {"depense": 0.0, "impressions": 0.0, "clics": 0.0, "conversions": 0.0, "cpa": None, "ctr": None, "part_impr": None,
         "perte_budget": None, "perte_rang": None}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _pc(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.0f} %"


def analyze(raw: dict, p: dict[str, str]) -> dict:
    t = thresholds(p)
    cur = (raw.get("compte") or {}).get("currency") or "EUR"
    target = t["cpa_cible"]

    # --- campagnes
    camps: dict[str, dict] = {}
    for k in ("28j", "7j"):
        for row in raw.get(f"campagnes_{k}", []):
            c, b = row.get("campaign", {}), row.get("campaignBudget", {})
            cid = str(c.get("id"))
            item = camps.setdefault(cid, {
                "type_ligne": "campagne", "id": cid, "nom": c.get("name"), "statut": c.get("status"),
                "canal": c.get("advertisingChannelType"), "enchere": c.get("biddingStrategyType"),
                "apprentissage": "BIDDING_STRATEGY_LEARNING" in (c.get("primaryStatusReasons") or []),
                "cpa_cible_enchere": (_f((c.get("targetCpa") or {}).get("targetCpaMicros"))
                                      or _f((c.get("maximizeConversions") or {}).get("targetCpaMicros")) or 0) / MICROS or None,
                "budget_id": str(b.get("resourceName", "")).rsplit("/", 1)[-1] or None,
                "budget": (_f(b.get("amountMicros")) or 0) / MICROS or None, "budget_micros": int(_f(b.get("amountMicros"), 0)),
                "budget_partage": bool(b.get("explicitlyShared")), "7j": dict(EMPTY), "28j": dict(EMPTY)})
            item[k] = _m(row)
    conv_28 = sum(c["28j"]["conversions"] for c in camps.values())
    cold = conv_28 == 0
    proposals: list[dict] = []
    lag = _gate("Délai de conversion", True, "Périodes arrêtées à hier (journée en cours exclue). Google attribue les conversions au "
                "jour du clic : les 1 à 3 derniers jours peuvent encore progresser.")

    for c in camps.values():
        w7, w28 = c["7j"], c["28j"]
        c["decision"], c["pourquoi"] = "garder", "Résultats dans la cible."
        if c["statut"] != "ENABLED":
            c["decision"], c["pourquoi"] = "garder", "Campagne en pause."
            continue
        if w28["clics"] < t["min_clics"] and not w28["conversions"]:
            c["decision"] = "attendre"
            c["pourquoi"] = f"{w28['clics']:.0f} clics en 28 jours : pas assez pour juger (minimum {t['min_clics']:.0f})."
            continue
        # G37 : cible d'enchère lâche ou serrée
        actual, tc = w28["cpa"], c["cpa_cible_enchere"]
        c["cible_lache"] = bool(tc and actual and w28["conversions"] >= 15 and (w7["perte_budget"] or 0) >= LOOSE_BUDGET_IS
                                and tc > LOOSE_TCPA * actual)
        c["cible_serree"] = bool(tc and actual and w28["conversions"] >= 15 and tc < TIGHT_TCPA * actual)
        limited = (w7["perte_budget"] or 0) >= IS_LIMIT
        if not (target and not cold):
            if limited:
                c["decision"] = "surveiller"
                c["pourquoi"] = f"Limitée par le budget ({_pc(w7['perte_budget'])} d'impressions perdues) : fixez un coût cible pour décider."
            continue
        good = w7["cpa"] is not None and w28["cpa"] is not None and w7["cpa"] <= 0.8 * target and w28["cpa"] <= target
        dear = w28["cpa"] is not None and w28["cpa"] > 1.5 * target and (w7["cpa"] is None or w7["cpa"] > 1.25 * target)
        if dear or (not w28["conversions"] and w28["depense"] >= 3 * target):
            c["decision"] = "surveiller"
            c["pourquoi"] = (f"Coût par conversion de {_money(w28['cpa'], cur)} sur 28 jours pour une cible de {_money(target, cur)}"
                             if w28["cpa"] else f"Aucune conversion pour {_money(w28['depense'], cur)} en 28 jours") + \
                " : voir les mots-clés et termes de recherche à couper ci-dessous."
            continue
        if limited and good:
            pct = t["hausse_pct"]
            vol_ok = w28["conversions"] >= t["min_conversions"]
            bounds = (not c["budget_partage"] and c["budget_micros"] > 0 and not c["apprentissage"])
            gates = [
                lag,
                _gate("Volume suffisant", vol_ok, f"{w28['conversions']:.0f} conversions sur 28 jours (minimum {t['min_conversions']:.0f})."),
                _gate("Hypothèse contraire", not c["cible_lache"],
                      "Cible d'enchère plus de 1,25 fois au-dessus du coût réel : plus de budget ferait surtout monter le prix du clic "
                      "(G37). Resserrez d'abord la cible." if c["cible_lache"] else
                      f"Le bon coût est confirmé sur 28 jours ({_money(w28['cpa'], cur)}) et la campagne perd "
                      f"{_pc(w7['perte_budget'])} des impressions faute de budget : c'est bien le budget qui limite."),
                _gate("Conditions limites", bounds,
                      "Budget partagé entre plusieurs campagnes : à ajuster dans Google Ads." if c["budget_partage"] else
                      "Stratégie d'enchères en apprentissage : ne pas toucher au budget." if c["apprentissage"] else
                      f"Hausse de {pct:.0f} % (plafond {MAX_HAUSSE:.0f} %), budget propre à la campagne, hors apprentissage."),
                _gate("Retour arrière", c["budget_micros"] > 0, f"Revenir à {_money(c['budget'], cur)} par jour en un clic."),
            ]
            why = (f"Coût par conversion de {_money(w7['cpa'], cur)} sur 7 jours et {_money(w28['cpa'], cur)} sur 28 jours, sous la "
                   f"cible de {_money(target, cur)}, et {_pc(w7['perte_budget'])} des impressions perdues faute de budget.")
            if all(g["ok"] for g in gates):
                new = int(round(c["budget_micros"] * (1 + pct / 100) / 10_000) * 10_000)  # au centime
                proposals.append({"type": "set_campaign_budget", "cible_id": c["budget_id"], "cible_nom": c["nom"],
                                  "avant": {"amount_micros": c["budget_micros"]}, "apres": {"amount_micros": new},
                                  "raison": why + f" Budget de {_money(c['budget'], cur)} à {_money(new / MICROS, cur)} par jour "
                                  f"(+{pct:.0f} %).", "garde_fous": gates})
                c["decision"], c["pourquoi"] = "pousser", why
            else:
                c["decision"] = "surveiller"
                c["pourquoi"] = why + " Pas de hausse pour l'instant : " + "; ".join(g["detail"] for g in gates if not g["ok"])
        elif limited:
            c["decision"] = "surveiller"
            c["pourquoi"] = (f"Limitée par le budget ({_pc(w7['perte_budget'])} d'impressions perdues) mais coût de "
                             f"{_money(w7['cpa'], cur)} : améliorer le coût avant d'augmenter le budget.")

    # --- mots-clés (inventaire + statistiques)
    kws: dict[str, dict] = {}
    for row in raw.get("mots_cles", []):
        crit, ag, c = row.get("adGroupCriterion", {}), row.get("adGroup", {}), row.get("campaign", {})
        kid = f"{ag.get('id')}~{crit.get('criterionId')}"
        kws[kid] = {"type_ligne": "mot_cle", "id": kid, "nom": (crit.get("keyword") or {}).get("text"),
                    "correspondance": (crit.get("keyword") or {}).get("matchType"), "statut": crit.get("status"),
                    "negatif": bool(crit.get("negative")), "qs": _f((crit.get("qualityInfo") or {}).get("qualityScore")),
                    "groupe_id": str(ag.get("id")), "groupe": ag.get("name"), "campagne_id": str(c.get("id")), "campagne": c.get("name"),
                    "7j": dict(EMPTY), "28j": dict(EMPTY)}
    for k in ("7j", "28j"):
        for row in raw.get(f"mots_cles_{k}", []):
            crit, ag = row.get("adGroupCriterion", {}), row.get("adGroup", {})
            kid = f"{ag.get('id')}~{crit.get('criterionId')}"
            if kid in kws:
                kws[kid][k] = _m(row)
    positives = [k for k in kws.values() if not k["negatif"]]
    active_by_group = defaultdict(list)
    for k in positives:
        if k["statut"] == "ENABLED" and camps.get(k["campagne_id"], {}).get("statut") == "ENABLED":
            active_by_group[k["groupe_id"]].append(k)
    for k in positives:
        w7, w28 = k["7j"], k["28j"]
        k["decision"], k["pourquoi"] = "garder", "Rien à signaler."
        if k["statut"] != "ENABLED":
            k["pourquoi"] = "Mot-clé en pause."
            continue
        if w28["clics"] < t["min_clics"] and not w28["conversions"]:
            k["decision"] = "attendre"
            k["pourquoi"] = f"{w28['clics']:.0f} clics en 28 jours (minimum {t['min_clics']:.0f} pour juger)."
            continue
        if not (target and not cold):
            continue
        no_conv = not w28["conversions"] and w28["depense"] >= 2 * target and w7["depense"] > 0
        dear = (w28["cpa"] is not None and w28["cpa"] > 1.5 * target and
                ((w7["cpa"] is not None and w7["cpa"] > 1.25 * target) or (not w7["conversions"] and w7["depense"] >= target)))
        if not (no_conv or dear):
            if w28["cpa"] is not None and w28["cpa"] <= target:
                k["pourquoi"] = f"Rentable : coût par conversion de {_money(w28['cpa'], cur)} sur 28 jours, sous la cible."
            continue
        why = (f"Aucune conversion pour {_money(w28['depense'], cur)} et {w28['clics']:.0f} clics en 28 jours (plus de deux fois "
               f"la cible de {_money(target, cur)}), et il dépense encore cette semaine ({_money(w7['depense'], cur)})." if no_conv else
               f"Coût par conversion de {_money(w28['cpa'], cur)} sur 28 jours, plus de 1,5 fois la cible de {_money(target, cur)}, "
               + (f"et {_money(w7['cpa'], cur)} sur 7 jours." if w7["cpa"] is not None else
                  f"et aucune conversion cette semaine pour {_money(w7['depense'], cur)}."))
        k["decision"], k["pourquoi"] = "couper", why
        siblings = [x for x in active_by_group[k["groupe_id"]] if x["id"] != k["id"]]
        gates = [
            lag,
            _gate("Volume suffisant", True, f"{w28['clics']:.0f} clics sur 28 jours (minimum {t['min_clics']:.0f})."),
            _gate("Hypothèse contraire", True, "Le mot-clé peut aider d'autres conversions (recherches de marque plus tard, appels) : "
                  "vérifiez qu'il n'est pas stratégique. " + (f"Niveau de qualité {k['qs']:.0f}/10 : une meilleure annonce ou page "
                                                                  "d'arrivée pourrait suffire." if k["qs"] and k["qs"] <= 4 else "")),
            _gate("Conditions limites", True, "Pause seulement, jamais de suppression." + (
                "" if siblings else " Attention : dernier mot-clé actif du groupe d'annonces, sa diffusion s'arrêtera.")),
            _gate("Retour arrière", True, "Réactiver le mot-clé en un clic depuis l'historique."),
        ]
        proposals.append({"type": "pause_keyword", "cible_id": k["id"], "cible_nom": f"{k['nom']} · {k['groupe']}",
                          "avant": {"status": "ENABLED"}, "apres": {"status": "PAUSED"}, "raison": why, "garde_fous": gates})

    # --- termes de recherche (G16) : candidats aux mots-clés négatifs, triés ensuite par Claude (enrich)
    terms: dict[tuple, dict] = {}
    for row in raw.get("termes_28j", []):
        st, c, ag = row.get("searchTermView", {}), row.get("campaign", {}), row.get("adGroup", {})
        key = (_norm(st.get("searchTerm")), str(c.get("id")), str(ag.get("id")))
        if not key[0]:
            continue
        e = terms.setdefault(key, {"terme": st.get("searchTerm"), "statut": st.get("status"), "campagne_id": key[1],
                                   "campagne": c.get("name"), "groupe": ag.get("name"),
                                   "depense": 0.0, "clics": 0.0, "impressions": 0.0, "conversions": 0.0})
        m = _m(row)
        for f_ in ("depense", "clics", "impressions", "conversions"):
            e[f_] += m[f_]
    term_spend = sum(x["depense"] for x in terms.values())
    term_clicks = sum(x["clics"] for x in terms.values())
    term_conv = sum(x["conversions"] for x in terms.values())
    waste = sum(x["depense"] for x in terms.values() if not x["conversions"])
    pos_texts = defaultdict(set)
    for k in positives:
        pos_texts[k["campagne_id"]].add(_norm(k["nom"]))
    neg_texts = defaultdict(set)
    for row in raw.get("negatifs_campagne", []):
        neg_texts[str(row.get("campaign", {}).get("id"))].add(_norm((row.get("campaignCriterion", {}).get("keyword") or {}).get("text")))
    for k in kws.values():
        if k["negatif"]:
            neg_texts[k["campagne_id"]].add(_norm(k["nom"]))
    candidates = []
    if not cold and term_clicks >= 30:
        for (norm, cid, _ag), x in sorted(terms.items(), key=lambda kv: -kv[1]["depense"]):
            if x["conversions"] or x["depense"] < t["min_depense_terme"] or x["clics"] < 3:
                continue
            if x["statut"] in ("EXCLUDED", "ADDED_EXCLUDED") or norm in neg_texts[cid]:
                continue
            if norm in pos_texts[cid]:  # contrôle du sur-blocage : ce terme est aussi un mot-clé positif
                continue
            candidates.append({**x, "id": f"{cid}|{norm}"})
            if len(candidates) >= 40:
                break

    # --- contrôles du compte
    checks = []
    convs = raw.get("conversions", [])
    primary = [c for c in convs if (c.get("conversionAction") or {}).get("primaryForGoal")]
    checks.append({"id": "G42", "titre": "Actions de conversion", "ok": bool(primary),
                   "detail": (f"{len(primary)} action(s) de conversion principale(s) active(s) : "
                              + ", ".join((c["conversionAction"].get("name") or "") for c in primary[:4])) if primary else
                   "Aucune action de conversion principale active : les enchères automatiques n'ont rien à optimiser."})
    if term_spend:
        share = waste / term_spend * 100
        if cold or (term_conv == 0 and term_clicks < 30):
            checks.append({"id": "G16", "titre": "Termes de recherche sans conversion", "ok": True,
                           "detail": "Volume trop faible pour juger (démarrage à froid ou moins de 30 clics)."})
        else:
            checks.append({"id": "G16", "titre": "Termes de recherche sans conversion", "ok": share < WASTE_FAIL_PCT,
                           "detail": f"{share:.0f} % de la dépense des termes de recherche ({_money(waste, cur)}) sans conversion en 28 jours."})
    limited_names = [c["nom"] for c in camps.values() if c["statut"] == "ENABLED" and (c["7j"]["perte_budget"] or 0) >= IS_LIMIT]
    rank_names = [c["nom"] for c in camps.values() if c["statut"] == "ENABLED" and (c["7j"]["perte_rang"] or 0) >= IS_LIMIT]
    checks.append({"id": "G39", "titre": "Campagnes limitées par le budget", "ok": not limited_names,
                   "detail": ("Plus de 20 % d'impressions perdues faute de budget : " + ", ".join(limited_names[:5])) if limited_names else
                   "Aucune campagne ne perd plus de 20 % de ses impressions faute de budget."
                   + (f" Perte au classement ≥ 20 % (annonces, enchères, qualité) : {', '.join(rank_names[:5])}." if rank_names else "")})
    loose = [c["nom"] for c in camps.values() if c.get("cible_lache")]
    tight = [c["nom"] for c in camps.values() if c.get("cible_serree")]
    if any(c["cpa_cible_enchere"] for c in camps.values()):
        checks.append({"id": "G37", "titre": "Cible d'enchère", "ok": not (loose or tight),
                       "detail": "; ".join(filter(None, [("Cible trop lâche (> 1,25 × coût réel, campagne limitée par le budget) : "
                                                          + ", ".join(loose)) if loose else "",
                                                         ("Cible trop serrée (< 0,5 × coût réel, diffusion freinée) : "
                                                          + ", ".join(tight)) if tight else ""])) or
                       "Cibles d'enchère cohérentes avec le coût réel."})
    active_kw = [k for k in positives if k["statut"] == "ENABLED" and camps.get(k["campagne_id"], {}).get("statut") == "ENABLED"]
    if active_kw:
        zero = [k for k in active_kw if not k["28j"]["impressions"]]
        share = len(zero) / len(active_kw) * 100
        checks.append({"id": "G-KW1", "titre": "Mots-clés sans impression", "ok": share <= ZERO_IMPR_FAIL_PCT,
                       "detail": f"{len(zero)} mot(s)-clé(s) actif(s) sur {len(active_kw)} sans impression en 28 jours ({share:.0f} %)."})
    critical = [k["nom"] for k in active_kw if k["qs"] and k["qs"] <= 3 and k["28j"]["depense"] > 0]
    checks.append({"id": "G21", "titre": "Niveau de qualité critique", "ok": not critical,
                   "detail": ("Niveau de qualité 3/10 ou moins : " + ", ".join(critical[:6])) if critical else
                   "Aucun mot-clé qui dépense avec un niveau de qualité critique."})
    blocked = [k["nom"] for k in active_kw if _norm(k["nom"]) in neg_texts[k["campagne_id"]]]
    checks.append({"id": "G14", "titre": "Négatifs qui bloquent des mots-clés", "ok": not blocked,
                   "detail": ("Un mot-clé négatif bloque : " + ", ".join(blocked[:5])) if blocked else
                   "Aucun mot-clé négatif identique à un mot-clé actif de la même campagne."})
    if cold:
        checks.append({"id": "FROID", "titre": "Démarrage à froid", "ok": False,
                       "detail": "Aucune conversion mesurée sur 28 jours : pas de décision sur le coût. Vérifiez le suivi des conversions."})
    if not target:
        checks.append({"id": "CIBLE", "titre": "Coût cible", "ok": False,
                       "detail": "Aucun coût par conversion cible : fixez-le dans les réglages pour obtenir des propositions."})

    totals = {}
    for w in ("7j", "28j"):
        tw = {k: sum(c[w][k] for c in camps.values()) for k in ("depense", "impressions", "clics", "conversions")}
        tw["cpa"] = tw["depense"] / tw["conversions"] if tw["conversions"] else None
        tw["ctr"] = tw["clics"] / tw["impressions"] * 100 if tw["impressions"] else None
        totals[w] = tw
    lignes = sorted(camps.values(), key=lambda c: -c["28j"]["depense"]) + sorted(positives, key=lambda k: -k["28j"]["depense"])
    return {"genere_le": now(), "plateforme": KEY, "compte": raw.get("compte") or {}, "devise": cur, "evenement_libelle": "Conversions",
            "seuils": t, "demarrage_froid": cold, "totaux": totals, "lignes": lignes, "propositions": proposals, "controles": checks,
            "termes": {"depense": term_spend, "sans_conversion": waste, "candidats": candidates, "tri": "a_faire" if candidates else "rien"}}


# ------------------------------------------------------------------ tri des termes de recherche (Claude) → mots-clés négatifs
TRI_TOOL = {
    "name": "tri_termes",
    "description": "Pertinence de termes de recherche Google pour l'activité de FLUGIA.",
    "input_schema": {"type": "object", "properties": {"termes": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"}, "pertinent": {"type": "boolean"},
        "raison": {"type": "string", "description": "Une phrase : pourquoi ce terme correspond ou non à quelqu'un qui pourrait acheter FLUGIA"}},
        "required": ["id", "pertinent", "raison"]}}}, "required": ["termes"]},
}
TRI_SYSTEM = ("Tu tries des termes de recherche Google pour FLUGIA. Un terme est non pertinent seulement si la personne ne peut "
              "manifestement pas devenir cliente (chercheur d'emploi, demande gratuite ou grand public sans lien, autre métier, "
              "autre produit, navigation vers un concurrent précis). Dans le doute, pertinent : un mot-clé négatif bloque aussi des "
              "recherches utiles.")


def _claude_relevance(candidates: list[dict], api_key: str | None) -> dict[str, dict]:
    from . import presse

    lines = "\n".join(f"- id={c['id']} · « {c['terme']} » (campagne {c['campagne']})" for c in candidates)
    out = presse._tool_call(presse._client(api_key), TRI_SYSTEM, f"{presse.FLUGIA}\n\nTermes à trier :\n{lines}", TRI_TOOL, max_tokens=4000)
    return {x["id"]: x for x in out.get("termes", []) if isinstance(x, dict) and "id" in x}


def enrich(analysis: dict, api_key: str | None = None, classifier: Callable[[list[dict]], dict] | None = None) -> None:
    """Fait trier les termes candidats ; ceux jugés non pertinents deviennent des propositions de mot-clé négatif exact."""
    cands = analysis["termes"]["candidats"]
    if not cands:
        return
    verdicts = (classifier or (lambda c: _claude_relevance(c, api_key)))(cands)
    cur, target = analysis["devise"], analysis["seuils"]["cpa_cible"]
    for c in cands:
        v = verdicts.get(c["id"])
        c["pertinent"], c["raison_tri"] = (None, None) if v is None else (bool(v["pertinent"]), v.get("raison"))
        if v is None or v["pertinent"]:
            continue
        cid = c["campagne_id"]
        why = (f"« {c['terme']} » : {_money(c['depense'], cur)} et {c['clics']:.0f} clics en 28 jours sans conversion. "
               f"{v.get('raison') or ''}").strip()
        gates = [
            _gate("Délai de conversion", True, "28 jours arrêtés à hier : délai suffisant pour un terme sans aucune conversion."),
            _gate("Volume suffisant", True, f"{_money(c['depense'], cur)} dépensés (seuil {_money(analysis['seuils']['min_depense_terme'], cur)})"
                  + (f", cible {_money(target, cur)}." if target else ".")),
            _gate("Hypothèse contraire", True, "Tri de pertinence par Claude : " + (v.get("raison") or "non pertinent pour l'activité.")),
            _gate("Conditions limites", True, "Correspondance exacte, au niveau de la campagne : seule cette recherche précise est "
                  "exclue. Aucun mot-clé positif de la campagne n'est identique (contrôle du sur-blocage)."),
            _gate("Retour arrière", True, "Retirer ce mot-clé négatif en un clic depuis l'historique."),
        ]
        analysis["propositions"].append({"type": "add_negative", "cible_id": f"{cid}|{c['terme']}",
                                         "cible_nom": f"« {c['terme']} » · {c['campagne']}", "avant": {"negatif": False},
                                         "apres": {"negatif": True}, "raison": why, "garde_fous": gates})
    analysis["termes"]["tri"] = "fait"


# ------------------------------------------------------------------ rapport du matin (Claude)
REPORT_TOOL = {
    "name": "rapport_pubs",
    "description": "Rapport du matin sur les campagnes Google Ads de FLUGIA et nouvelles annonces à tester.",
    "input_schema": {
        "type": "object",
        "properties": {
            "resume": {"type": "string", "description": "3 à 5 phrases : ce qui a bougé, ce qu'il faut faire aujourd'hui. Chiffres repris tels quels."},
            "points": {"type": "array", "maxItems": 6, "items": {"type": "object", "properties": {
                "titre": {"type": "string"}, "detail": {"type": "string"},
                "priorite": {"type": "string", "enum": ["haute", "moyenne", "basse"]}}, "required": ["titre", "detail", "priorite"]}},
            "serie": {"type": "array", "minItems": 2, "maxItems": 4, "description": "Annonces responsives (RSA) à tester",
                      "items": {"type": "object", "properties": {
                          "angle": {"type": "string"},
                          "campagne": {"type": "string", "description": "Campagne ou groupe d'annonces visé"},
                          "titres": {"type": "array", "minItems": 8, "maxItems": 15, "items": {"type": "string"},
                                     "description": "Titres de 30 caractères maximum"},
                          "descriptions": {"type": "array", "minItems": 2, "maxItems": 4, "items": {"type": "string"},
                                           "description": "Descriptions de 90 caractères maximum"},
                          "mots_cles": {"type": "array", "maxItems": 10, "items": {"type": "string"},
                                        "description": "Mots-clés à ajouter, tirés des termes de recherche qui convertissent"},
                          "pourquoi": {"type": "string"}},
                          "required": ["angle", "titres", "descriptions", "pourquoi"]}},
        },
        "required": ["resume", "points", "serie"],
    },
}
SYSTEM = ("Tu es le spécialiste Google Ads de FLUGIA. Tu rédiges le rapport du matin en français pour le dirigeant : phrases courtes "
          "et concrètes. " + COMMON_RULES + " Pour les nouvelles annonces : titres de 30 caractères maximum, descriptions de "
          "90 caractères maximum, des angles distincts, les mots des recherches qui convertissent.")


def compact(analysis: dict) -> dict:
    keep = ("type_ligne", "nom", "statut", "campagne", "groupe", "correspondance", "qs", "decision", "pourquoi", "enchere", "budget")
    rows = [{**{k: r.get(k) for k in keep if r.get(k) is not None},
             "7j": {k: r["7j"][k] for k in ("depense", "clics", "conversions", "cpa", "perte_budget")},
             "28j": {k: r["28j"][k] for k in ("depense", "clics", "conversions", "cpa")}} for r in analysis["lignes"][:50]]
    tm = analysis["termes"]
    return {"compte": analysis["compte"].get("name"), "devise": analysis["devise"], "demarrage_froid": analysis["demarrage_froid"],
            "seuils": analysis["seuils"], "totaux": analysis["totaux"],
            "propositions": [{k: p[k] for k in ("type", "cible_nom", "raison")} for p in analysis["propositions"]],
            "controles": analysis["controles"], "lignes": rows,
            "termes_sans_conversion": [{k: c.get(k) for k in ("terme", "depense", "clics", "pertinent")} for c in tm["candidats"][:20]]}


# ------------------------------------------------------------------ actions sur le compte
def _token_fn(get) -> Callable[[], str]:
    def token() -> str:
        if all(get(k) for k in ("GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN")):
            r = requests.post("https://oauth2.googleapis.com/token", data={
                "client_id": get("GOOGLE_ADS_CLIENT_ID"), "client_secret": get("GOOGLE_ADS_CLIENT_SECRET"),
                "refresh_token": get("GOOGLE_ADS_REFRESH_TOKEN"), "grant_type": "refresh_token"}, timeout=30)
            if r.status_code != 200:
                raise RuntimeError(f"Google Ads : rafraîchissement du jeton impossible ({r.text[:300]})")
            return r.json()["access_token"]
        from .collectors.base import google_access_token

        return google_access_token(["https://www.googleapis.com/auth/adwords"])
    return token


def client_from_env(get=os.environ.get) -> GoogleAds | None:
    customer = get("GOOGLE_ADS_CUSTOMER_ID")
    oauth = all(get(k) for k in ("GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN"))
    if not customer or not (oauth or get("GOOGLE_SERVICE_ACCOUNT_JSON")):
        return None
    return GoogleAds(customer, _token_fn(get), get("GOOGLE_ADS_LOGIN_CUSTOMER_ID"), get("GOOGLE_ADS_DEVELOPER_TOKEN"),
                     get("GOOGLE_ADS_API_VERSION") or API_VERSION)


def _neg_parts(a: dict) -> tuple[str, str]:
    cid, _, text = a["cible_id"].partition("|")
    return cid, text


def current_state(client: GoogleAds, a: dict) -> dict:
    if a["type"] in ("pause_keyword", "enable_keyword"):
        ag, crit = a["cible_id"].split("~")
        rows = client.search(f"SELECT ad_group_criterion.status FROM ad_group_criterion WHERE ad_group.id = {int(ag)} "
                             f"AND ad_group_criterion.criterion_id = {int(crit)}")
        return {"status": (rows[0].get("adGroupCriterion") or {}).get("status") if rows else None}
    if a["type"] == "set_campaign_budget":
        rows = client.search(f"SELECT campaign_budget.amount_micros FROM campaign_budget WHERE campaign_budget.id = {int(a['cible_id'])}")
        return {"amount_micros": int(_f((rows[0].get("campaignBudget") or {}).get("amountMicros"), 0)) if rows else None}
    cid, text = _neg_parts(a)
    rows = client.search("SELECT campaign_criterion.resource_name FROM campaign_criterion WHERE campaign_criterion.type = 'KEYWORD' "
                         f"AND campaign_criterion.negative = TRUE AND campaign.id = {int(cid)} "
                         f"AND campaign_criterion.keyword.text = {_q(text)} AND campaign_criterion.keyword.match_type = 'EXACT'")
    return {"negatif": bool(rows)}


def apply(client: GoogleAds, a: dict) -> dict | None:
    cust = client.customer
    if a["type"] in ("pause_keyword", "enable_keyword"):
        client.mutate("adGroupCriteria", [{"update": {"resourceName": f"customers/{cust}/adGroupCriteria/{a['cible_id']}",
                                                      "status": a["apres"]["status"]}, "updateMask": "status"}])
        return None
    if a["type"] == "set_campaign_budget":
        client.mutate("campaignBudgets", [{"update": {"resourceName": f"customers/{cust}/campaignBudgets/{a['cible_id']}",
                                                      "amountMicros": str(a["apres"]["amount_micros"])}, "updateMask": "amountMicros"}])
        return None
    cid, text = _neg_parts(a)
    if a["type"] == "add_negative":
        res = client.mutate("campaignCriteria", [{"create": {"campaign": f"customers/{cust}/campaigns/{cid}", "negative": True,
                                                             "keyword": {"text": text, "matchType": "EXACT"}}}])
        return {"resource_name": (res.get("results") or [{}])[0].get("resourceName")}
    # remove_negative : retour arrière d'un négatif ajouté depuis l'interface (jamais un objet préexistant)
    rows = client.search("SELECT campaign_criterion.resource_name FROM campaign_criterion WHERE campaign_criterion.type = 'KEYWORD' "
                         f"AND campaign_criterion.negative = TRUE AND campaign.id = {int(cid)} "
                         f"AND campaign_criterion.keyword.text = {_q(text)} AND campaign_criterion.keyword.match_type = 'EXACT'")
    rn = (a.get("resultat") or {}).get("resource_name") or ((rows[0].get("campaignCriterion") or {}).get("resourceName") if rows else None)
    if not rn:
        raise RuntimeError("mot-clé négatif introuvable")
    client.mutate("campaignCriteria", [{"remove": rn}])
    return None


def inverse(a: dict) -> dict:
    kind = {"pause_keyword": "enable_keyword", "enable_keyword": "pause_keyword", "set_campaign_budget": "set_campaign_budget",
            "add_negative": "remove_negative", "remove_negative": "add_negative"}[a["type"]]
    return {"type": kind, "cible_id": a["cible_id"], "cible_nom": a.get("cible_nom"), "avant": a["apres"], "apres": a["avant"]}


# ------------------------------------------------------------------ données d'exemple (page sans accès Google Ads)
DEMO_SETTINGS = {"pubs.google.cpa_cible": "40"}


def demo_classifier(cands: list[dict]) -> dict:
    off = ("gratuit", "emploi", "stage", "définition")
    return {c["id"]: {"id": c["id"], "pertinent": not any(w in c["terme"] for w in off),
                      "raison": "Recherche d'un service gratuit ou d'information, sans intention d'achat." if any(w in c["terme"] for w in off)
                      else "Besoin proche de l'offre FLUGIA."} for c in cands}


def demo_raw() -> dict:
    def m(cost, impr, clicks, conv, lost_b=None, lost_r=None, share=None):
        out = {"costMicros": str(int(cost * MICROS)), "impressions": str(impr), "clicks": str(clicks), "conversions": conv}
        if lost_b is not None:
            out |= {"searchBudgetLostImpressionShare": lost_b, "searchRankLostImpressionShare": lost_r, "searchImpressionShare": share}
        return out

    def camp(cid, name, budget, metrics, strategy="MAXIMIZE_CONVERSIONS", tcpa=None, status="ENABLED"):
        c = {"id": cid, "name": name, "status": status, "advertisingChannelType": "SEARCH", "biddingStrategyType": strategy}
        if tcpa:
            c["maximizeConversions"] = {"targetCpaMicros": str(int(tcpa * MICROS))}
        return {"campaign": c, "campaignBudget": {"resourceName": f"customers/1/campaignBudgets/900{cid}",
                                                  "amountMicros": str(int(budget * MICROS)), "explicitlyShared": False}, "metrics": metrics}

    def kw(ag, cid, crit, text, cname, gname, qs=7, metrics=None, negative=False):
        r = {"campaign": {"id": cid, "name": cname}, "adGroup": {"id": ag, "name": gname},
             "adGroupCriterion": {"criterionId": crit, "keyword": {"text": text, "matchType": "PHRASE"}, "status": "ENABLED",
                                  "negative": negative, "qualityInfo": {"qualityScore": qs}}}
        return r | ({"metrics": metrics} if metrics else {})

    def term(text, cid, cname, ag, cost, clicks, conv):
        return {"searchTermView": {"searchTerm": text, "status": "NONE"}, "campaign": {"id": cid, "name": cname},
                "adGroup": {"id": ag, "name": "Groupe"}, "metrics": m(cost, clicks * 12, clicks, conv)}

    c1, c2, c3 = "Search · IA pour PME", "Search · Marque FLUGIA", "Search · Automatisation comptable"
    inv = [kw("101", "1", "1001", "assistant ia pme", c1, "Assistant IA"), kw("101", "1", "1002", "agent ia entreprise", c1, "Assistant IA"),
           kw("101", "1", "1003", "chatbot entreprise", c1, "Assistant IA", qs=3), kw("102", "2", "1004", "flugia", c2, "Marque", qs=10),
           kw("103", "3", "1005", "automatisation factures", c3, "Factures", qs=5), kw("103", "3", "1006", "logiciel comptable ia", c3, "Factures"),
           kw("103", "3", "1007", "robot comptable", c3, "Factures", qs=4)]
    k28 = [kw("101", "1", "1001", "assistant ia pme", c1, "Assistant IA", metrics=m(520, 6100, 210, 17)),
           kw("101", "1", "1002", "agent ia entreprise", c1, "Assistant IA", metrics=m(310, 4200, 120, 9)),
           kw("101", "1", "1003", "chatbot entreprise", c1, "Assistant IA", qs=3, metrics=m(190, 5200, 95, 0)),
           kw("102", "2", "1004", "flugia", c2, "Marque", qs=10, metrics=m(60, 900, 140, 12)),
           kw("103", "3", "1005", "automatisation factures", c3, "Factures", qs=5, metrics=m(260, 3100, 80, 3)),
           kw("103", "3", "1006", "logiciel comptable ia", c3, "Factures", metrics=m(140, 2600, 52, 2))]
    k7 = [kw("101", "1", "1001", "assistant ia pme", c1, "Assistant IA", metrics=m(140, 1600, 55, 5)),
          kw("101", "1", "1002", "agent ia entreprise", c1, "Assistant IA", metrics=m(80, 1100, 31, 3)),
          kw("101", "1", "1003", "chatbot entreprise", c1, "Assistant IA", qs=3, metrics=m(45, 1300, 22, 0)),
          kw("102", "2", "1004", "flugia", c2, "Marque", qs=10, metrics=m(15, 230, 36, 3)),
          kw("103", "3", "1005", "automatisation factures", c3, "Factures", qs=5, metrics=m(70, 800, 21, 0)),
          kw("103", "3", "1006", "logiciel comptable ia", c3, "Factures", metrics=m(35, 640, 13, 1))]
    return {
        "compte": {"name": "FLUGIA Google Ads (exemple)", "currency": "EUR"},
        "campagnes_28j": [camp("1", c1, 40, m(1020, 15500, 425, 26, 0.31, 0.12, 0.52), tcpa=35),
                          camp("2", c2, 10, m(60, 900, 140, 12, 0.02, 0.05, 0.91)),
                          camp("3", c3, 20, m(400, 5700, 132, 5, 0.04, 0.33, 0.41))],
        "campagnes_7j": [camp("1", c1, 40, m(265, 4000, 108, 9, 0.34, 0.10, 0.50), tcpa=35),
                         camp("2", c2, 10, m(15, 230, 36, 3, 0.0, 0.04, 0.93)),
                         camp("3", c3, 20, m(105, 1440, 34, 1, 0.03, 0.35, 0.40))],
        "mots_cles": inv, "mots_cles_28j": k28, "mots_cles_7j": k7,
        "termes_28j": [term("assistant ia pour pme", "1", c1, "101", 210, 80, 9), term("chatgpt gratuit", "1", c1, "101", 64, 31, 0),
                       term("chatbot gratuit site web", "1", c1, "101", 48, 22, 0), term("agent ia service client", "1", c1, "101", 52, 18, 0),
                       term("emploi comptable bruxelles", "3", c3, "103", 41, 15, 0), term("automatiser factures pme", "3", c3, "103", 90, 30, 3)],
        "negatifs_campagne": [],
        "conversions": [{"conversionAction": {"id": "c1", "name": "Inscription essai", "status": "ENABLED", "primaryForGoal": True}}],
    }
