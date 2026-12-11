"""Publicité · Google Ads : campagnes, mots-clés, termes de recherche, Performance Max et Shopping ; budget, pause de
mots-clés, mots-clés négatifs.

Le diagnostic et le score de santé viennent du moteur claude-ads intégré tel quel (pubs_engine, vendor/claude_ads_core,
licence MIT, © 2026 Daniel Agrici) :
  - contrôles notés G42, G43, G45, G-CT1, G14, G16, G-KW1, G37, G39, G54 et score de santé pondéré par catégorie ;
  - analyse des termes de recherche par n-grammes (mots qui gaspillent sur plusieurs requêtes) ;
  - détection complète des négatifs qui bloquent des mots-clés (groupe, campagne, listes partagées) ;
  - générateur de négatifs de claude-ads (seuils de clics et de coût moyen, garde-fou #75 contre l'auto-blocage) ;
  - Performance Max par canal (fuite vers Display, YouTube, partenaires) et produits Shopping (gaspilleurs, zombies) ;
  - les quelque 90 contrôles du catalogue google-audit.md sont évalués par Claude (audit complet), affichés à part.
Décisions par campagne et mot-clé et garde-fous d'ads-optimize : aucun mot-clé négatif sans rapport des termes de recherche,
preuve de non-pertinence (tri par Claude) et contrôle du sur-blocage ; jamais de suppression d'une campagne, d'un groupe ou
d'une annonce ; jamais un multiple de coût fixe comme seule justification (28 j ET 7 j).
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
           "set_campaign_budget": "Changer le budget quotidien", "add_negative": "Ajouter un mot-clé négatif",
           "remove_negative": "Retirer un mot-clé négatif",
           # modifications issues d'une recommandation validée (voir pubs_reco)
           "set_conversion_primary": "Changer le rôle d'une conversion (principale ou secondaire)",
           "set_conversion_counting": "Changer le comptage d'une conversion", "pause_campaign": "Mettre la campagne en pause",
           "enable_campaign": "Réactiver la campagne", "pause_ad": "Mettre l'annonce en pause", "enable_ad": "Réactiver l'annonce",
           "set_display_network": "Réseau Display de la campagne", "set_search_partners": "Partenaires du Réseau de Recherche"}
# Champ modifié par chaque type « simple » : (service, ressource, requête de lecture, champ API (camelCase), masque, champ d'état)
SIMPLE_OPS = {
    "set_conversion_primary": ("conversionActions", "conversionActions/{id}",
                               "SELECT conversion_action.primary_for_goal FROM conversion_action WHERE conversion_action.id = {id}",
                               ("conversionAction", "primaryForGoal"), "primaryForGoal", "primary_for_goal"),
    "set_conversion_counting": ("conversionActions", "conversionActions/{id}",
                                "SELECT conversion_action.counting_type FROM conversion_action WHERE conversion_action.id = {id}",
                                ("conversionAction", "countingType"), "countingType", "counting_type"),
    "pause_campaign": ("campaigns", "campaigns/{id}", "SELECT campaign.status FROM campaign WHERE campaign.id = {id}",
                       ("campaign", "status"), "status", "status"),
    "enable_campaign": ("campaigns", "campaigns/{id}", "SELECT campaign.status FROM campaign WHERE campaign.id = {id}",
                        ("campaign", "status"), "status", "status"),
    "set_display_network": ("campaigns", "campaigns/{id}",
                            "SELECT campaign.network_settings.target_content_network FROM campaign WHERE campaign.id = {id}",
                            ("campaign", "networkSettings", "targetContentNetwork"), "networkSettings.targetContentNetwork",
                            "target_content_network"),
    "set_search_partners": ("campaigns", "campaigns/{id}",
                            "SELECT campaign.network_settings.target_partner_search_network FROM campaign WHERE campaign.id = {id}",
                            ("campaign", "networkSettings", "targetPartnerSearchNetwork"), "networkSettings.targetPartnerSearchNetwork",
                            "target_partner_search_network"),
    "pause_ad": ("adGroupAds", "adGroupAds/{id}",
                 "SELECT ad_group_ad.status FROM ad_group_ad WHERE ad_group.id = {ag} AND ad_group_ad.ad.id = {ad}",
                 ("adGroupAd", "status"), "status", "status"),
    "enable_ad": ("adGroupAds", "adGroupAds/{id}",
                  "SELECT ad_group_ad.status FROM ad_group_ad WHERE ad_group.id = {ag} AND ad_group_ad.ad.id = {ad}",
                  ("adGroupAd", "status"), "status", "status"),
}


def _dig(d: dict, path: tuple):
    for k in path:
        d = (d or {}).get(k)
    return d


def _simple_query(a: dict) -> str:
    q = SIMPLE_OPS[a["type"]][2]
    if "~" in str(a["cible_id"]):
        ag, ad = str(a["cible_id"]).split("~")
        return q.format(ag=int(ag), ad=int(ad))
    return q.format(id=int(a["cible_id"]))
MATCH = {"exact": "exact", "phrase": "expression", "broad": "large"}
SIGNALS = {  # signaux que l'API ne donne pas (ou pas toujours) : déclarés dans les réglages
    "consent_mode": "Mode consentement Google v2 configuré sur le site",
    "enhanced_conversions": "Conversions avancées (enhanced conversions) activées",
    "call_assets": "Extensions d'appel utiles (les prospects appellent)",
}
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
    "pubs.google.min_depense_terme": "",  # dépense (28 j) à partir de laquelle un terme ou n-gramme est examiné (vide = coût moyen)
    "pubs.google.min_clics_negatif": "10",  # clics minimum avant de proposer un négatif (DEFAULT_NEGATIVE_MIN_CLICKS de claude-ads)
    "pubs.google.signal.consent_mode": "inconnu",
    "pubs.google.signal.enhanced_conversions": "inconnu",
    "pubs.google.signal.call_assets": "inconnu",
}


def thresholds(p: dict[str, str]) -> dict:
    target = _f(p.get("pubs.google.cpa_cible"))
    return {
        "cpa_cible": target,
        "hausse_pct": max(1.0, min(MAX_HAUSSE, _f(p.get("pubs.google.hausse_pct"), 15.0))),
        "min_clics": _f(p.get("pubs.google.min_clics"), 30.0),
        "min_conversions": _f(p.get("pubs.google.min_conversions"), 15.0),
        "min_depense_terme": _f(p.get("pubs.google.min_depense_terme")),
        "min_clics_negatif": int(_f(p.get("pubs.google.min_clics_negatif"), 10.0)),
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
                details = _failure_summary(err.get("error", {}).get("details"))
            except ValueError:
                msg, details = r.text, ""
            raise RuntimeError(f"Google Ads {r.status_code} : {details or str(msg)[:300]}".strip())
        return r.json() if r.content else {}

    def search(self, query: str) -> list[dict]:
        chunks = self._post("googleAds:searchStream", {"query": query})
        return [row for c in (chunks if isinstance(chunks, list) else [chunks]) for row in c.get("results", [])]

    def mutate(self, service: str, operations: list[dict], validate_only: bool = False) -> dict:
        body = {"operations": operations}
        if validate_only:  # contrôle par Google (droits, valeurs) sans rien modifier
            body["validateOnly"] = True
        return self._post(f"{service}:mutate", body)


def _windows(today: date | None = None) -> dict[str, tuple[str, str]]:
    end = (today or date.today()) - timedelta(days=1)  # journée en cours exclue
    return {"7j": (str(end - timedelta(days=6)), str(end)), "28j": (str(end - timedelta(days=27)), str(end))}


CAMPAIGN_FIELDS = ("campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, campaign.bidding_strategy_type, "
                   "campaign.primary_status_reasons, campaign.target_cpa.target_cpa_micros, campaign.maximize_conversions.target_cpa_micros, "
                   "campaign.target_roas.target_roas, campaign.maximize_conversion_value.target_roas, "
                   "campaign_budget.resource_name, campaign_budget.amount_micros, campaign_budget.explicitly_shared, "
                   "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions, metrics.conversions_value, "
                   "metrics.search_impression_share, metrics.search_budget_lost_impression_share, metrics.search_rank_lost_impression_share")
KW_FIELDS = ("campaign.id, campaign.name, ad_group.id, ad_group.name, ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, "
             "ad_group_criterion.keyword.match_type, ad_group_criterion.status, ad_group_criterion.negative, "
             "ad_group_criterion.quality_info.quality_score")
METRICS = "metrics.cost_micros, metrics.clicks, metrics.impressions, metrics.conversions, metrics.conversions_value"
# Requêtes complémentaires : une erreur (fonction absente du compte, champ refusé) ne bloque pas le reste.
EXTRA = {
    "negatifs_campagne": ("SELECT campaign.id, campaign.name, campaign_criterion.criterion_id, campaign_criterion.resource_name, "
                          "campaign_criterion.keyword.text, campaign_criterion.keyword.match_type FROM campaign_criterion "
                          "WHERE campaign_criterion.type = 'KEYWORD' AND campaign_criterion.negative = TRUE "
                          "AND campaign.status != 'REMOVED'"),
    "listes_negatives": ("SELECT shared_set.id, shared_set.name, shared_criterion.keyword.text, shared_criterion.keyword.match_type "
                         "FROM shared_criterion WHERE shared_set.type = 'NEGATIVE_KEYWORDS' AND shared_set.status = 'ENABLED'"),
    "listes_campagnes": ("SELECT campaign.id, shared_set.id FROM campaign_shared_set WHERE shared_set.type = 'NEGATIVE_KEYWORDS' "
                         "AND campaign_shared_set.status = 'ENABLED' AND campaign.status != 'REMOVED'"),
    "conversions": ("SELECT conversion_action.id, conversion_action.name, conversion_action.status, conversion_action.primary_for_goal, "
                    "conversion_action.category, conversion_action.type, conversion_action.origin, conversion_action.counting_type, "
                    "conversion_action.include_in_conversions_metric FROM conversion_action WHERE conversion_action.status != 'REMOVED'"),
    "conversions_volume": ("SELECT segments.conversion_action, metrics.all_conversions, metrics.all_conversions_value FROM customer "
                           "WHERE segments.date BETWEEN '{a}' AND '{b}'"),
    "suivi_conversions": ("SELECT customer.conversion_tracking_setting.enhanced_conversions_for_leads_enabled, "
                          "customer.conversion_tracking_setting.accepted_customer_data_terms, "
                          "customer.conversion_tracking_setting.google_ads_conversion_customer FROM customer"),
    "elements_campagne": ("SELECT campaign.id, asset.type, campaign_asset.field_type FROM campaign_asset "
                          "WHERE campaign_asset.status = 'ENABLED' AND campaign.status != 'REMOVED'"),
    "elements_compte": "SELECT asset.type, customer_asset.field_type FROM customer_asset WHERE customer_asset.status = 'ENABLED'",
    "parametres_campagnes": ("SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
                             "campaign.bidding_strategy_type, campaign.network_settings.target_search_network, "
                             "campaign.network_settings.target_content_network, campaign.network_settings.target_partner_search_network, "
                             "campaign.geo_target_type_setting.positive_geo_target_type, campaign.start_date, "
                             "campaign.url_expansion_opt_out FROM campaign WHERE campaign.status != 'REMOVED'"),
    "ciblages": ("SELECT campaign.id, campaign_criterion.type, campaign_criterion.negative FROM campaign_criterion "
                 "WHERE campaign_criterion.type IN ('LOCATION', 'AD_SCHEDULE', 'USER_LIST', 'AUDIENCE', 'LANGUAGE', 'DEVICE') "
                 "AND campaign.status != 'REMOVED'"),
    "annonces": ("SELECT campaign.id, ad_group.id, ad_group.name, ad_group_ad.ad.id, ad_group_ad.ad.type, ad_group_ad.status, "
                 "ad_group_ad.ad_strength, ad_group_ad.policy_summary.approval_status, ad_group_ad.ad.final_urls, "
                 "ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions "
                 "FROM ad_group_ad WHERE ad_group_ad.status != 'REMOVED' AND campaign.status != 'REMOVED' "
                 "AND ad_group.status != 'REMOVED'"),
    "pmax_canaux": (f"SELECT campaign.id, campaign.name, segments.ad_network_type, {METRICS} FROM campaign "
                    "WHERE campaign.advertising_channel_type = 'PERFORMANCE_MAX' AND segments.date BETWEEN '{a}' AND '{b}'"),
    "produits": (f"SELECT segments.product_item_id, segments.product_title, {METRICS} FROM shopping_performance_view "
                 "WHERE segments.date BETWEEN '{a}' AND '{b}'"),
    "recommandations_auto": "SELECT recommendation_subscription.type, recommendation_subscription.status FROM recommendation_subscription",
}
# Versions plus simples d'une lecture, essayées dans l'ordre si Google refuse la requête complète (champ retiré d'une version
# de l'API, champ non disponible pour ce type de compte…)
EXTRA_FALLBACK = {
    "elements_campagne": [
        "SELECT campaign.id, campaign_asset.field_type FROM campaign_asset WHERE campaign_asset.status = 'ENABLED'",
        "SELECT campaign.id, campaign_asset.field_type FROM campaign_asset",
    ],
    "parametres_campagnes": [
        ("SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, campaign.bidding_strategy_type, "
         "campaign.network_settings.target_search_network, campaign.network_settings.target_content_network, "
         "campaign.network_settings.target_partner_search_network, campaign.geo_target_type_setting.positive_geo_target_type, "
         "campaign.start_date FROM campaign WHERE campaign.status != 'REMOVED'"),
        ("SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, campaign.bidding_strategy_type "
         "FROM campaign WHERE campaign.status != 'REMOVED'"),
    ],
}


def _failure_summary(details) -> str:
    """Raison lisible d'un refus Google Ads : code d'erreur, message et champ en cause."""
    out = []
    for d in details or []:
        for e in (d.get("errors") or []) if isinstance(d, dict) else []:
            code = " / ".join(f"{v}" for v in (e.get("errorCode") or {}).values())
            field = ".".join(x.get("fieldName", "") for x in ((e.get("location") or {}).get("fieldPathElements") or []))
            out.append(" · ".join(filter(None, [e.get("message"), code, f"champ {field}" if field else ""])))
    return " | ".join(out)[:400]


EXTRA_LABELS = {"negatifs_campagne": "Mots-clés négatifs", "listes_negatives": "Listes de mots-clés négatifs",
                "listes_campagnes": "Listes de mots-clés négatifs", "conversions": "Suivi des conversions",
                "conversions_volume": "Suivi des conversions", "suivi_conversions": "Suivi des conversions",
                "elements_campagne": "Extensions d'annonces", "elements_compte": "Extensions d'annonces",
                "parametres_campagnes": "Paramètres des campagnes", "ciblages": "Ciblages", "annonces": "Annonces",
                "pmax_canaux": "Performance Max", "produits": "Shopping et produits",
                "recommandations_auto": "Recommandations automatiques"}


FETCH_STEPS = 7 + len(EXTRA)  # compte, 2 x 2 fenêtres, termes, mots-clés, lectures complémentaires (au plus)


def fetch(client: GoogleAds, log: Callable[[str], None] = print, today: date | None = None,
          step: Callable[[str], None] | None = None) -> dict:
    step = step or (lambda _label: None)
    w = _windows(today)
    step("Lecture du compte")
    info = client.search("SELECT customer.descriptive_name, customer.currency_code, customer.time_zone, "
                         "customer.auto_tagging_enabled FROM customer")
    cust = (info[0] if info else {}).get("customer", {})
    log(f"Compte {cust.get('descriptiveName')} ({cust.get('currencyCode')}) : campagnes, mots-clés et termes de recherche")
    raw = {"compte": {"name": cust.get("descriptiveName"), "currency": cust.get("currencyCode"),
                      "fuseau": cust.get("timeZone"), "auto_tagging": cust.get("autoTaggingEnabled")},
           "fenetres": w, "avertissements": [], "customer_id": client.customer}
    for k, (a, b) in w.items():
        step(f"Campagnes sur {k.replace('j', ' jours')}")
        raw[f"campagnes_{k}"] = client.search(f"SELECT {CAMPAIGN_FIELDS} FROM campaign WHERE segments.date BETWEEN '{a}' AND '{b}' "
                                              "AND campaign.status != 'REMOVED'")
        step(f"Mots-clés sur {k.replace('j', ' jours')}")
        raw[f"mots_cles_{k}"] = client.search(f"SELECT {KW_FIELDS}, {METRICS} FROM keyword_view WHERE segments.date BETWEEN '{a}' "
                                              f"AND '{b}' AND ad_group_criterion.status != 'REMOVED' AND campaign.status != 'REMOVED'")
    a, b = w["28j"]
    step("Termes de recherche")
    raw["termes_28j"] = client.search("SELECT search_term_view.search_term, search_term_view.status, campaign.id, campaign.name, "
                                      f"ad_group.id, ad_group.name, segments.search_term_match_type, {METRICS} FROM search_term_view "
                                      f"WHERE segments.date BETWEEN '{a}' AND '{b}'")
    step("Liste des mots-clés")
    raw["mots_cles"] = client.search(f"SELECT {KW_FIELDS} FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' "
                                     "AND ad_group_criterion.status != 'REMOVED' AND ad_group.status != 'REMOVED' "
                                     "AND campaign.status != 'REMOVED'")
    channels = {(r.get("campaign") or {}).get("advertisingChannelType") for r in raw["campagnes_28j"]}
    for name, query in EXTRA.items():
        if name == "pmax_canaux" and "PERFORMANCE_MAX" not in channels:
            continue
        if name == "produits" and not channels & {"SHOPPING", "PERFORMANCE_MAX"}:
            continue
        step(EXTRA_LABELS.get(name, "Lectures complémentaires"))
        errs = []
        for q in [query] + EXTRA_FALLBACK.get(name, []):
            try:
                raw[name] = client.search(q.replace("{a}", a).replace("{b}", b))
                if errs:
                    log(f"{name} : lu avec une requête simplifiée ({errs[0]})")
                break
            except Exception as exc:  # noqa: BLE001
                errs.append(str(exc)[:400])
        else:
            raw[name] = []
            raw["avertissements"].append(f"{name} : {errs[0]}")
    log(f"{len(raw['campagnes_28j'])} campagnes, {len(raw['mots_cles'])} mots-clés, {len(raw['termes_28j'])} lignes de termes "
        f"de recherche, {len(raw.get('annonces', []))} annonces" + (f" ({len(raw['avertissements'])} lecture(s) partielle(s))"
                                                                    if raw["avertissements"] else ""))
    return raw


# ------------------------------------------------------------------ format du moteur claude-ads (AccountSnapshot)
PMAX_NETWORK = {"SEARCH": "SEARCH", "SEARCH_PARTNERS": "SEARCH_PARTNERS", "CONTENT": "DISPLAY", "YOUTUBE": "YOUTUBE",
                "YOUTUBE_SEARCH": "YOUTUBE", "YOUTUBE_WATCH": "YOUTUBE", "DISCOVER": "DISCOVER", "GMAIL": "GMAIL", "MAPS": "MAPS",
                "GOOGLE_TV": "YOUTUBE", "MIXED": "MIXED"}
YES = {"oui": True, "non": False}


def _signal(v: str | None):
    v = (v or "inconnu").strip().lower()
    return "not_applicable" if v == "sans_objet" else YES.get(v)


def snapshot(raw: dict, p: dict[str, str]) -> dict:
    """Compte Google (28 jours) au format AccountSnapshot du moteur claude-ads."""
    a, b = raw.get("fenetres", _windows())["28j"]
    camps = []
    for row in raw.get("campagnes_28j", []):
        c, m = row.get("campaign", {}), _m(row)
        tcpa = (_f((c.get("targetCpa") or {}).get("targetCpaMicros")) or _f((c.get("maximizeConversions") or {}).get("targetCpaMicros"))
                or 0) / MICROS or None
        troas = _f((c.get("targetRoas") or {}).get("targetRoas")) or _f((c.get("maximizeConversionValue") or {}).get("targetRoas"))
        rec = {"campaign_id": str(c.get("id")), "name": c.get("name"), "status": str(c.get("status") or "").lower(),
               "channel_type": c.get("advertisingChannelType"), "spend": m["depense"], "impressions": m["impressions"],
               "clicks": m["clics"], "conversions": m["conversions"], "conversion_value": m["valeur"],
               "bidding_strategy": str(c.get("biddingStrategyType") or "").lower() or None, "target_cpa": tcpa, "target_roas": troas,
               "search_is": m["part_impr"], "is_lost_budget": m["perte_budget"], "is_lost_rank": m["perte_rang"]}
        camps.append({k: v for k, v in rec.items() if v is not None})
    pos_scope = {}
    keywords = []
    for row in raw.get("mots_cles", []):
        crit, ag, c = row.get("adGroupCriterion", {}), row.get("adGroup", {}), row.get("campaign", {})
        kwd = crit.get("keyword") or {}
        rec = {"keyword": kwd.get("text"), "is_negative": bool(crit.get("negative")), "match_type": str(kwd.get("matchType") or "").lower(),
               "campaign_id": str(c.get("id")), "campaign_name": c.get("name"), "ad_group_id": str(ag.get("id")),
               "ad_group_name": ag.get("name"), "criterion_id": str(crit.get("criterionId")), "status": str(crit.get("status") or "").lower()}
        if rec["is_negative"]:
            rec["scope"] = "ad_group"
        keywords.append(rec)
        pos_scope[(rec["ad_group_id"], rec["criterion_id"])] = rec
    for row in raw.get("mots_cles_28j", []):
        crit, ag = row.get("adGroupCriterion", {}), row.get("adGroup", {})
        rec = pos_scope.get((str(ag.get("id")), str(crit.get("criterionId"))))
        if rec:
            m = _m(row)
            rec.update({"impressions": m["impressions"], "clicks": m["clics"], "spend": m["depense"], "conversions": m["conversions"]})
    for row in raw.get("negatifs_campagne", []):
        cc, c = row.get("campaignCriterion", {}), row.get("campaign", {})
        kwd = cc.get("keyword") or {}
        keywords.append({"keyword": kwd.get("text"), "is_negative": True, "match_type": str(kwd.get("matchType") or "").lower(),
                         "scope": "campaign", "campaign_id": str(c.get("id")), "campaign_name": c.get("name"),
                         "criterion_id": str(cc.get("criterionId")), "status": "enabled"})
    attached = defaultdict(list)
    for row in raw.get("listes_campagnes", []):
        attached[str((row.get("sharedSet") or {}).get("id"))].append(str((row.get("campaign") or {}).get("id")))
    for row in raw.get("listes_negatives", []):
        ss, kwd = row.get("sharedSet", {}), (row.get("sharedCriterion") or {}).get("keyword") or {}
        if attached.get(str(ss.get("id"))):
            keywords.append({"keyword": kwd.get("text"), "is_negative": True, "match_type": str(kwd.get("matchType") or "").lower(),
                             "scope": "shared_list", "campaign_ids": attached[str(ss.get("id"))], "list_name": ss.get("name"),
                             "status": "enabled"})
    terms = []
    for row in raw.get("termes_28j", []):
        st, c, ag, m = row.get("searchTermView", {}), row.get("campaign", {}), row.get("adGroup", {}), _m(row)
        terms.append({"search_term": st.get("searchTerm"), "campaign_id": str(c.get("id")), "campaign_name": c.get("name"),
                      "ad_group_id": str(ag.get("id")), "ad_group_name": ag.get("name"),
                      "added_excluded": {"ADDED": "added", "EXCLUDED": "excluded", "ADDED_EXCLUDED": "excluded"}.get(st.get("status")),
                      "match_type": str((row.get("segments") or {}).get("searchTermMatchType") or "").lower() or None,
                      "impressions": m["impressions"], "clicks": m["clics"], "spend": m["depense"], "conversions": m["conversions"],
                      "conversion_value": m["valeur"]})
    volume = {}
    for row in raw.get("conversions_volume", []):
        rn = str((row.get("segments") or {}).get("conversionAction") or "")
        volume[rn.rsplit("/", 1)[-1]] = (_f((row.get("metrics") or {}).get("allConversions"), 0.0),
                                        _f((row.get("metrics") or {}).get("allConversionsValue"), 0.0))
    tracking = ((raw.get("suivi_conversions") or [{}])[0].get("customer") or {}).get("conversionTrackingSetting") or {}
    convs = []
    for row in raw.get("conversions", []):
        ca = row.get("conversionAction", {})
        vol = volume.get(str(ca.get("id")))
        rec = {"name": ca.get("name"), "action_id": str(ca.get("id")), "primary_for_goal": bool(ca.get("primaryForGoal")),
               "status": str(ca.get("status") or "").lower(), "category": ca.get("category"), "origin": ca.get("origin"),
               "counting_type": str(ca.get("countingType") or "").lower() or None, "type": ca.get("type"),
               "conversions": vol[0] if vol else None, "conversion_value": vol[1] if vol else None}
        if tracking.get("enhancedConversionsForLeadsEnabled") is not None and ca.get("category") in (
                "SUBMIT_LEAD_FORM", "IMPORTED_LEAD", "QUALIFIED_LEAD", "CONVERTED_LEAD", "CONTACT", "SIGNUP", "BOOK_APPOINTMENT"):
            rec["enhanced_conversions_enabled"] = bool(tracking.get("enhancedConversionsForLeadsEnabled"))
        convs.append({k: v for k, v in rec.items() if v is not None})
    asset_types = {str((r.get("asset") or {}).get("type") or (r.get("campaignAsset") or r.get("customerAsset") or {}).get("fieldType"))
                   for r in raw.get("elements_campagne", []) + raw.get("elements_compte", [])}
    signals = {}
    for name in SIGNALS:
        v = _signal(p.get(f"pubs.google.signal.{name}"))
        if v is not None:
            signals[name] = v
    if "call_assets" not in signals and ("elements_campagne" in raw or "elements_compte" in raw) and "CALL" in asset_types:
        signals["call_assets"] = True
    if not sum(c.get("conversions", 0) for c in camps):
        signals["conversion_cold_start"] = True
    pmax = []
    for row in raw.get("pmax_canaux", []):
        c, m = row.get("campaign", {}), _m(row)
        net = str((row.get("segments") or {}).get("adNetworkType") or "UNKNOWN")
        pmax.append({"campaign_id": str(c.get("id")), "campaign_name": c.get("name"), "channel": PMAX_NETWORK.get(net, net),
                     "spend": m["depense"], "impressions": m["impressions"], "clicks": m["clics"], "conversions": m["conversions"],
                     "conversion_value": m["valeur"]})
    products = []
    for row in raw.get("produits", []):
        sg, m = row.get("segments", {}), _m(row)
        products.append({"product_id": sg.get("productItemId"), "title": sg.get("productTitle"), "impressions": m["impressions"],
                         "clicks": m["clics"], "spend": m["depense"], "conversions": m["conversions"], "conversion_value": m["valeur"]})
    snap = {"schema_version": "1.0.0", "account": {"platform": "google", "account_id": str(raw.get("customer_id") or "google"),
                                                   "name": (raw.get("compte") or {}).get("name") or "Google Ads"},
            "window": {"start": a, "end": b}, "currency": (raw.get("compte") or {}).get("currency") or "EUR",
            "spend": sum(c.get("spend", 0) for c in camps), "campaigns": camps, "creatives": [], "conversions": [], "budgets": [],
            "search_terms": terms, "keywords": keywords, "account_signals": signals}
    if "conversions" in raw:
        snap["conversion_actions"] = convs
    if pmax:
        snap["pmax_channels"] = pmax
    if products:
        snap["products"] = products
    if raw.get("avertissements"):
        snap["data_quality_warnings"] = list(raw["avertissements"])
    return snap


# ------------------------------------------------------------------ analyse (sans réseau : testable)
def _m(row: dict) -> dict:
    m = row.get("metrics") or {}
    spend = int(m.get("costMicros") or 0) / MICROS
    impr, clicks, conv = _f(m.get("impressions"), 0.0), _f(m.get("clicks"), 0.0), _f(m.get("conversions"), 0.0)
    return {"depense": spend, "impressions": impr, "clics": clicks, "conversions": conv, "cpa": spend / conv if conv else None,
            "valeur": _f(m.get("conversionsValue"), 0.0),
            "ctr": clicks / impr * 100 if impr else None, "part_impr": _f(m.get("searchImpressionShare")),
            "perte_budget": _f(m.get("searchBudgetLostImpressionShare")), "perte_rang": _f(m.get("searchRankLostImpressionShare"))}


EMPTY = {"depense": 0.0, "impressions": 0.0, "clics": 0.0, "conversions": 0.0, "cpa": None, "valeur": 0.0, "ctr": None, "part_impr": None,
         "perte_budget": None, "perte_rang": None}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _pc(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.0f} %"


STOPWORDS = {"de", "des", "du", "la", "le", "les", "un", "une", "et", "en", "pour", "sur", "avec", "a", "à", "au", "aux", "d", "l",
             "the", "for", "and", "of", "to", "in", "par", "dans", "ou", "est", "qui", "que", "pas", "plus", "mon", "ma", "mes"}


def _scope_ids(niveau: str, cid: str, agid: str | None) -> str:
    return f"g:{agid}" if niveau == "groupe" else f"c:{cid}"


def _negative_candidates(snap: dict, ng: dict, t: dict, cold: bool) -> tuple[list[dict], list[dict]]:
    """Candidats aux mots-clés négatifs, filtrés par les garde-fous de claude-ads, avant le tri de pertinence par Claude.

    1. Termes : générateur de négatifs de claude-ads (generate_google_ads_editor_csv) : sans conversion, au moins
       min_clics_negatif clics et un coût moyen par conversion de dépense, jamais un terme qui bloquerait un mot-clé actif
       (garde-fou #75), correspondance exacte au niveau du groupe d'annonces.
    2. N-grammes : mots ou groupes de 2-3 mots qui gaspillent sur plusieurs requêtes (analyze_search_term_ngrams), en
       correspondance « expression » au niveau de la campagne, refusés s'ils bloqueraient un mot-clé positif (même garde-fou)
       ou une recherche qui convertit.
    """
    from . import pubs_engine as eng

    terms = snap.get("search_terms") or []
    skipped: list[dict] = []
    if cold or not terms or ng.get("conversions_known") is False:
        return [], skipped
    floor = t["min_depense_terme"] or (_f(ng.get("total_spend"), 0.0) / _f(ng.get("total_conversions"), 0.0)
                                       if _f(ng.get("total_conversions"), 0.0) else 0.0)
    ids = {}
    for r in terms:
        ids.setdefault((r.get("campaign_name"), r.get("ad_group_name")), (r["campaign_id"], r["ad_group_id"]))
    positives = [k for k in snap.get("keywords") or [] if k.get("is_negative") is False
                 and k.get("status") not in ("removed", "deleted")] + eng.search_term_report_positives(terms)
    existing = {(k.get("campaign_id"), eng.term_key(k.get("keyword") or "")) for k in snap.get("keywords") or [] if k.get("is_negative")}

    # --- n-grammes
    out: list[dict] = []
    chosen: list[tuple[str, tuple[str, ...]]] = []
    full = eng.analyze_search_term_ngrams(terms, top_n=80)
    for g in sorted(full.get("top_wasted_ngrams") or [], key=lambda g: (g["n"], -_f(g.get("zero_conv_spend"), 0.0))):
        toks = eng._tokens(g["ngram"])
        if (_f(g.get("conversions"), 0.0) or g.get("term_count", 0) < 2 or _f(g.get("clicks"), 0.0) < t["min_clics_negatif"]
                or _f(g.get("zero_conv_spend"), 0.0) < floor or all(x in STOPWORDS or len(x) < 3 for x in toks)):
            continue
        if any(any(toks[i:i + len(c)] == c for i in range(len(toks) - len(c) + 1)) for _, c in chosen):
            continue  # déjà couvert par un n-gramme plus court
        by_camp: dict[str, dict] = {}
        for r in terms:
            rt = eng._tokens(r.get("search_term") or "")
            if any(rt[i:i + len(toks)] == toks for i in range(len(rt) - len(toks) + 1)):
                e = by_camp.setdefault(r["campaign_id"], {"nom": r.get("campaign_name"), "depense": 0.0, "clics": 0.0, "conv": 0.0,
                                                          "termes": set(), "convertit": []})
                e["depense"] += _f(r.get("spend"), 0.0)
                e["clics"] += _f(r.get("clicks"), 0.0)
                e["conv"] += _f(r.get("conversions"), 0.0)
                e["termes"].add(r.get("search_term"))
                if _f(r.get("conversions"), 0.0):
                    e["convertit"].append(r.get("search_term"))
        for cid, e in by_camp.items():
            if e["conv"] or len(e["termes"]) < 2 or e["clics"] < t["min_clics_negatif"] or (cid, eng.term_key(g["ngram"])) in existing:
                continue
            neg = {"keyword": g["ngram"], "is_negative": True, "match_type": "phrase", "scope": "campaign", "campaign_id": cid,
                   "campaign_name": e["nom"]}
            blocked = next((pos for pos in positives if eng._negative_in_scope(neg, pos) is not False
                            and eng._negative_blocks_positive(toks, "phrase", eng._tokens(pos.get("keyword") or ""))), None)
            if blocked:
                skipped.append({"terme": g["ngram"], "campagne": e["nom"], "raison": f"bloquerait le mot-clé « {blocked.get('keyword')} »"})
                continue
            out.append({"id": f"c:{cid}|phrase|{g['ngram']}", "type_cand": "ngramme", "terme": g["ngram"], "campagne_id": cid,
                        "campagne": e["nom"], "niveau": "campagne", "correspondance": "phrase", "depense": e["depense"],
                        "clics": e["clics"], "conversions": 0.0, "requetes": len(e["termes"]), "exemples": sorted(e["termes"])[:4]})
            chosen.append((cid, toks))
        if len([c for c in out if c["type_cand"] == "ngramme"]) >= 15:
            break

    # --- termes (générateur de claude-ads)
    try:
        exp = eng.generate_google_ads_editor_csv(snap, kind="negatives", max_rows=60, min_clicks=t["min_clics_negatif"],
                                                 min_spend=floor)
    except eng.EditorExportError as exc:
        skipped.append({"terme": "—", "campagne": "—", "raison": str(exc)[:200]})
        return out, skipped
    for c in exp.get("skipped_conflicts") or []:
        skipped.append({"terme": c.get("candidate_negative"), "campagne": c.get("campaign"),
                        "raison": f"bloquerait le mot-clé « {c.get('blocked_positive')} »"})
    import csv
    import io

    stats = defaultdict(lambda: {"depense": 0.0, "clics": 0.0})
    for r in terms:
        s_ = stats[(r["campaign_id"], r["ad_group_id"], eng.term_key(r.get("search_term") or ""))]
        s_["depense"] += _f(r.get("spend"), 0.0)
        s_["clics"] += _f(r.get("clicks"), 0.0)
    for row in csv.DictReader(io.StringIO(exp.get("csv_text") or "")):
        cid, agid = ids.get((row.get("Campaign"), row.get("Ad Group") or None), (None, None))
        if cid is None:
            cid, agid = ids.get((row.get("Campaign"), row.get("Ad Group")), (None, None))
        if cid is None:
            continue
        text, toks = row["Keyword"], eng._tokens(row["Keyword"])
        if any(c == cid and any(toks[i:i + len(n)] == n for i in range(len(toks) - len(n) + 1)) for c, n in chosen):
            continue  # couvert par un n-gramme proposé
        niveau = "groupe" if row.get("Ad Group") else "campagne"
        st = stats[(cid, agid, eng.term_key(text))]
        out.append({"id": f"{_scope_ids(niveau, cid, agid)}|exact|{text}", "type_cand": "terme", "terme": text, "campagne_id": cid,
                    "campagne": row.get("Campaign"), "groupe_id": agid, "groupe": row.get("Ad Group"), "niveau": niveau,
                    "correspondance": "exact", "depense": st["depense"], "clics": st["clics"], "conversions": 0.0})
        if len([c for c in out if c["type_cand"] == "terme"]) >= 25:
            break
    return out, skipped


def _unblock_proposals(blocking: dict, snap: dict) -> list[dict]:
    """Négatifs qui bloquent un mot-clé actif (G14) : retrait proposé quand le négatif est au niveau d'une campagne ou d'un groupe.
    Un négatif d'une liste partagée est seulement signalé (à corriger dans la liste, elle sert peut-être ailleurs)."""
    out, seen = [], set()
    negs = [k for k in snap.get("keywords") or [] if k.get("is_negative")]
    for c in blocking.get("conflicts") or []:
        scope = c.get("scope")
        if scope not in ("campaign", "ad_group"):
            c["manuel"] = True
            continue
        n = next((k for k in negs if k.get("scope") == scope and k.get("keyword") == c["negative_keyword"]
                  and str(k.get("match_type")) == str(c.get("negative_match_type"))
                  and k.get("campaign_id") == c.get("campaign_id")
                  and (scope == "campaign" or k.get("ad_group_id") == c.get("ad_group_id"))), None)
        if not n:
            c["manuel"] = True
            continue
        niveau = "groupe" if scope == "ad_group" else "campagne"
        cible = f"{_scope_ids(niveau, n['campaign_id'], n.get('ad_group_id'))}|{n['match_type']}|{n['keyword']}"
        if cible in seen:
            continue
        seen.add(cible)
        where = f"groupe « {n.get('ad_group_name')} »" if niveau == "groupe" else f"campagne « {n.get('campaign_name')} »"
        why = (f"Le mot-clé négatif « {n['keyword']} » ({MATCH.get(n['match_type'], n['match_type'])}, {where}) empêche le mot-clé "
               f"actif « {c['positive_keyword']} » de diffuser (G14, détection claude-ads).")
        out.append({"type": "remove_negative", "cible_id": cible, "cible_nom": f"« {n['keyword']} » · {n.get('campaign_name')}",
                    "avant": {"negatif": True}, "apres": {"negatif": False}, "raison": why, "garde_fous": [
                        _gate("Délai de conversion", True, "Sans objet : le mot-clé bloqué ne peut pas diffuser du tout."),
                        _gate("Volume suffisant", True, "Le blocage est certain : le négatif contient exactement le mot-clé positif."),
                        _gate("Hypothèse contraire", True, "Le négatif a peut-être été ajouté exprès pour couper ce mot-clé : dans ce "
                              "cas, mettez plutôt le mot-clé en pause dans Google Ads et refusez cette proposition."),
                        _gate("Conditions limites", True, "Seul ce négatif est retiré ; le mot-clé reste tel quel."),
                        _gate("Retour arrière", True, "Remettre exactement le même négatif en un clic depuis l'historique."),
                    ]})
    return out


def inventory(raw: dict) -> dict:
    """Inventaire compact du compte pour l'audit complet par Claude (structure, annonces, extensions, ciblages, mesure)."""
    camps = {}
    for row in raw.get("parametres_campagnes", []):
        c = row.get("campaign", {})
        ns = c.get("networkSettings") or {}
        camps[str(c.get("id"))] = {"nom": c.get("name"), "statut": c.get("status"), "type": c.get("advertisingChannelType"),
                                   "enchere": c.get("biddingStrategyType"), "reseau_recherche": ns.get("targetSearchNetwork"),
                                   "reseau_display": ns.get("targetContentNetwork"),
                                   "partenaires_recherche": ns.get("targetPartnerSearchNetwork"),
                                   "ciblage_geo": (c.get("geoTargetTypeSetting") or {}).get("positiveGeoTargetType"),
                                   "debut": c.get("startDate"), "expansion_url_desactivee": c.get("urlExpansionOptOut"),
                                   "elements": defaultdict(int), "ciblages": defaultdict(int), "groupes": set(), "annonces": 0,
                                   "force_annonces": defaultdict(int), "refusees": 0}
    for row in raw.get("elements_campagne", []):
        c = camps.get(str((row.get("campaign") or {}).get("id")))
        if c:
            c["elements"][str((row.get("campaignAsset") or {}).get("fieldType") or (row.get("asset") or {}).get("type"))] += 1
    for row in raw.get("ciblages", []):
        c = camps.get(str((row.get("campaign") or {}).get("id")))
        if c:
            cc = row.get("campaignCriterion") or {}
            c["ciblages"][str(cc.get("type")) + (" (exclusion)" if cc.get("negative") else "")] += 1
    urls, rsa = defaultdict(int), []
    for row in raw.get("annonces", []):
        c = camps.get(str((row.get("campaign") or {}).get("id")))
        ad = row.get("adGroupAd") or {}
        if not c or ad.get("status") != "ENABLED":
            continue
        c["groupes"].add(str((row.get("adGroup") or {}).get("id")))
        c["annonces"] += 1
        c["force_annonces"][str(ad.get("adStrength") or "—")] += 1
        if (ad.get("policySummary") or {}).get("approvalStatus") in ("DISAPPROVED", "APPROVED_LIMITED"):
            c["refusees"] += 1
        a_ = ad.get("ad") or {}
        for u in a_.get("finalUrls") or []:
            urls[u] += 1
        r = a_.get("responsiveSearchAd")
        if r and len(rsa) < 12:
            rsa.append({"campagne": c["nom"], "groupe": (row.get("adGroup") or {}).get("name"), "force": ad.get("adStrength"),
                        "titres": [h.get("text") for h in r.get("headlines") or []][:15],
                        "titres_epingles": sum(1 for h in r.get("headlines") or [] if h.get("pinnedField")),
                        "descriptions": [d.get("text") for d in r.get("descriptions") or []][:4]})
    kw_by_group = defaultdict(int)
    match = defaultdict(int)
    for row in raw.get("mots_cles", []):
        crit = row.get("adGroupCriterion") or {}
        if not crit.get("negative") and crit.get("status") == "ENABLED":
            kw_by_group[str((row.get("adGroup") or {}).get("id"))] += 1
            match[str((crit.get("keyword") or {}).get("matchType"))] += 1
    for c in camps.values():
        c["groupes"] = len(c["groupes"])
        for k in ("elements", "ciblages", "force_annonces"):
            c[k] = dict(c[k])
    compte_elements = defaultdict(int)
    for row in raw.get("elements_compte", []):
        compte_elements[str((row.get("customerAsset") or {}).get("fieldType") or (row.get("asset") or {}).get("type"))] += 1
    sizes = sorted(kw_by_group.values())
    return {"compte": raw.get("compte"), "campagnes": list(camps.values()), "elements_compte": dict(compte_elements),
            "mots_cles_par_groupe": {"min": sizes[0], "max": sizes[-1], "median": sizes[len(sizes) // 2]} if sizes else None,
            "types_correspondance": dict(match), "pages_arrivee": dict(sorted(urls.items(), key=lambda x: -x[1])[:15]),
            "annonces_rsa": rsa, "listes_negatives": len({str((r.get("sharedSet") or {}).get("id")) for r in raw.get("listes_negatives", [])}),
            "recommandations_auto": [{"type": (r.get("recommendationSubscription") or {}).get("type"),
                                      "statut": (r.get("recommendationSubscription") or {}).get("status")}
                                     for r in raw.get("recommandations_auto", [])],
            "suivi_conversions": ((raw.get("suivi_conversions") or [{}])[0].get("customer") or {}).get("conversionTrackingSetting"),
            "lectures_partielles": raw.get("avertissements") or []}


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

    # --- moteur claude-ads : contrôles notés, score de santé, n-grammes, auto-blocage, budget, PMax, Shopping
    from . import pubs_engine as eng

    snap = snapshot(raw, p)
    diag = eng.diagnose(snap)
    checks = eng.checks(diag)
    ng = diag.get("search_term_ngrams") or {}
    blocking = diag.get("keyword_self_blocking") or {}

    # --- mots-clés négatifs : termes (générateur de claude-ads) et n-grammes (mots qui gaspillent sur plusieurs requêtes)
    candidates, skipped = _negative_candidates(snap, ng, t, cold)
    proposals.extend(_unblock_proposals(blocking, snap))

    # contrôles complémentaires (hors score)
    active_kw = [k for k in positives if k["statut"] == "ENABLED" and camps.get(k["campagne_id"], {}).get("statut") == "ENABLED"]
    critical = [k["nom"] for k in active_kw if k["qs"] and k["qs"] <= 3 and k["28j"]["depense"] > 0]
    checks.append({"id": "G21", "titre": "Niveau de qualité critique", "ok": not critical, "statut": "fail" if critical else "pass",
                   "hors_score": True, "detail": ("Niveau de qualité 3/10 ou moins : " + ", ".join(critical[:6])) if critical else
                   "Aucun mot-clé qui dépense avec un niveau de qualité critique."})
    if cold:
        checks.append({"id": "FROID", "titre": "Démarrage à froid", "ok": False, "statut": "fail", "hors_score": True,
                       "detail": "Aucune conversion mesurée sur 28 jours : pas de décision sur le coût. Vérifiez le suivi des conversions."})
    if not target:
        checks.append({"id": "CIBLE", "titre": "Coût cible", "ok": False, "statut": "fail", "hors_score": True,
                       "detail": "Aucun coût par conversion cible : fixez-le dans les réglages pour obtenir des propositions."})
    term_spend, waste = _f(ng.get("total_spend"), 0.0), _f(ng.get("zero_conversion_spend"), 0.0)

    totals = {}
    for w in ("7j", "28j"):
        tw = {k: sum(c[w][k] for c in camps.values()) for k in ("depense", "impressions", "clics", "conversions")}
        tw["cpa"] = tw["depense"] / tw["conversions"] if tw["conversions"] else None
        tw["ctr"] = tw["clics"] / tw["impressions"] * 100 if tw["impressions"] else None
        totals[w] = tw
    lignes = sorted(camps.values(), key=lambda c: -c["28j"]["depense"]) + sorted(positives, key=lambda k: -k["28j"]["depense"])
    return {"genere_le": now(), "plateforme": KEY, "compte": raw.get("compte") or {}, "devise": cur, "evenement_libelle": "Conversions",
            "seuils": t, "demarrage_froid": cold, "totaux": totals, "lignes": lignes, "propositions": proposals, "controles": checks,
            "score": eng.score(diag),
            "termes": {"depense": term_spend, "sans_conversion": waste, "candidats": candidates, "ecartes": skipped,
                       "tri": "a_faire" if candidates else "rien"},
            "ngrammes": {k: ng.get(k) for k in ("top_wasted_ngrams", "top_wasted_terms", "zero_conversion_spend_share_pct",
                                                "conversions_known")},
            "auto_blocage": blocking, "budget_part_impr": diag.get("budget_is_triage"), "pmax": diag.get("pmax_channels"),
            "shopping": diag.get("shopping_products"), "avertissements": raw.get("avertissements") or [],
            "inventaire": inventory(raw)}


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

    def line(c: dict) -> str:
        if c.get("type_cand") == "ngramme":
            return (f"- id={c['id']} · mot ou expression « {c['terme']} » présent dans {c['requetes']} recherches sans conversion "
                    f"(ex. : {', '.join('« ' + x + ' »' for x in c.get('exemples', []))}) · campagne {c['campagne']}")
        return f"- id={c['id']} · recherche « {c['terme']} » · campagne {c['campagne']}"

    lines = "\n".join(line(c) for c in candidates)
    out = presse._tool_call(presse._client(api_key), TRI_SYSTEM, f"{presse.FLUGIA}\n\nTermes à trier :\n{lines}", TRI_TOOL, max_tokens=6000)
    return {x["id"]: x for x in out.get("termes", []) if isinstance(x, dict) and "id" in x}


def enrich(analysis: dict, api_key: str | None = None, classifier: Callable[[list[dict]], dict] | None = None) -> None:
    """Fait trier les candidats ; ceux jugés non pertinents deviennent des propositions de mot-clé négatif."""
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
        ngram = c.get("type_cand") == "ngramme"
        what = (f"« {c['terme']} » revient dans {c['requetes']} recherches sans conversion" if ngram else f"« {c['terme']} »")
        why = f"{what} : {_money(c['depense'], cur)} et {c['clics']:.0f} clics en 28 jours sans conversion. {v.get('raison') or ''}".strip()
        where = f"groupe « {c.get('groupe')} »" if c.get("niveau") == "groupe" else f"campagne « {c['campagne']} »"
        gates = [
            _gate("Délai de conversion", True, "28 jours arrêtés à hier : délai suffisant pour un terme sans aucune conversion."),
            _gate("Volume suffisant", True, f"{c['clics']:.0f} clics et {_money(c['depense'], cur)} dépensés (seuils claude-ads : "
                  f"{analysis['seuils']['min_clics_negatif']} clics et un coût moyen par conversion)" + (f", cible {_money(target, cur)}." if target else ".")),
            _gate("Hypothèse contraire", True, "Tri de pertinence par Claude : " + (v.get("raison") or "non pertinent pour l'activité.")),
            _gate("Conditions limites", True, (f"Correspondance « expression » au niveau de la {where} : toutes les recherches contenant "
                                               f"« {c['terme']} » seront exclues de cette campagne. " if ngram else
                                               f"Correspondance exacte, {where} : seule cette recherche précise est exclue. ")
                  + "Vérifié par le garde-fou de claude-ads : ne bloque aucun mot-clé positif" + (" ni aucune recherche qui convertit." if ngram else ".")),
            _gate("Retour arrière", True, "Retirer ce mot-clé négatif en un clic depuis l'historique."),
        ]
        analysis["propositions"].append({"type": "add_negative", "cible_id": c["id"],
                                         "cible_nom": f"« {c['terme']} » ({MATCH[c['correspondance']]}) · {c['campagne']}",
                                         "avant": {"negatif": False}, "apres": {"negatif": True}, "raison": why, "garde_fous": gates})
    analysis["termes"]["tri"] = "fait"


# ------------------------------------------------------------------ audit complet (catalogue google-audit.md, évalué par Claude)
AUDIT_TOOL = {
    "name": "audit_google",
    "description": "Audit complet d'un compte Google Ads selon le catalogue de contrôles claude-ads.",
    "input_schema": {"type": "object", "properties": {
        "resume": {"type": "string", "description": "3 à 5 phrases : état général du compte et les 3 chantiers prioritaires."},
        "controles": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string", "description": "Identifiant du catalogue (G01, G-PM1…)"},
            "titre": {"type": "string", "description": "Intitulé court en français"},
            "categorie": {"type": "string"},
            "statut": {"type": "string", "enum": ["conforme", "a_corriger", "inconnu", "sans_objet"]},
            "gravite": {"type": "string", "enum": ["critique", "elevee", "moyenne", "faible"]},
            "constat": {"type": "string", "description": "Ce que montrent les données (chiffres repris tels quels) ou la donnée qui manque"},
            "action": {"type": "string", "description": "Correction concrète, vide si conforme"}},
            "required": ["id", "titre", "categorie", "statut", "gravite", "constat"]}}},
        "required": ["resume", "controles"]},
}
AUDIT_SYSTEM = ("Tu es l'auditeur Google Ads de FLUGIA. Tu évalues le compte contrôle par contrôle avec le catalogue claude-ads "
                "ci-dessous. Règles : un contrôle n'est « conforme » ou « à corriger » que si les données fournies le prouvent ; "
                "sinon « inconnu » en nommant la donnée manquante ; « sans objet » quand il ne s'applique pas (pas de Shopping, "
                "pas de Performance Max…). Les contrôles déjà évalués par le moteur sont fournis : reprends leur verdict sans le "
                "contredire. N'invente aucun chiffre. Français, phrases courtes.")


def full_audit(analysis: dict, api_key: str | None = None, caller=None) -> dict:
    """Évalue les ~90 contrôles du catalogue google-audit.md (Claude), à partir de l'analyse et de l'inventaire du compte."""
    import json

    from . import presse, pubs_engine as eng

    catalogue = eng.reference("google-audit")
    data = {"inventaire": analysis.get("inventaire"), "totaux": analysis.get("totaux"),
            "controles_moteur": [{k: c.get(k) for k in ("id", "titre", "statut", "detail")} for c in analysis.get("controles", [])],
            "score_moteur": analysis.get("score"), "termes": {k: analysis["termes"].get(k) for k in ("depense", "sans_conversion")},
            "ngrammes_gaspilleurs": (analysis.get("ngrammes") or {}).get("top_wasted_ngrams"),
            "auto_blocage": (analysis.get("auto_blocage") or {}).get("conflicts"), "pmax": analysis.get("pmax"),
            "shopping": {k: (analysis.get("shopping") or {}).get(k) for k in ("product_count", "bleeder_count", "zombie_count",
                                                                              "waste_spend_share_pct")} if analysis.get("shopping") else None,
            "campagnes": [{k: r.get(k) for k in ("nom", "statut", "canal", "enchere", "budget", "decision", "28j")}
                          for r in analysis.get("lignes", []) if r.get("type_ligne") == "campagne"]}
    prompt = (f"{presse.FLUGIA}\n\n## Catalogue de contrôles (claude-ads, google-audit.md)\n{catalogue}\n\n"
              f"## Données du compte (28 jours)\n{json.dumps(data, ensure_ascii=False, default=str)[:60000]}\n\n"
              "Évalue chaque contrôle du catalogue.")
    out = (caller or (lambda: presse._tool_call(presse._client(api_key), AUDIT_SYSTEM, prompt, AUDIT_TOOL, max_tokens=16000)))()
    rows = [c for c in out.get("controles", []) if isinstance(c, dict)]
    count = {k: sum(1 for c in rows if c.get("statut") == k) for k in ("conforme", "a_corriger", "inconnu", "sans_objet")}
    return {"genere_le": now(), "plateforme": KEY, "resume": out.get("resume"), "controles": rows, "compte": count}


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


def _neg_parts(a: dict) -> tuple[str, str, str, str]:
    """cible_id d'un négatif : « c:<campagne>|<correspondance>|<texte> » ou « g:<groupe>|… » (ancien format « <campagne>|<texte> »)."""
    head, _, rest = a["cible_id"].partition("|")
    if ":" not in head:
        return "c", head, "exact", rest
    level, _, ident = head.partition(":")
    match, _, text = rest.partition("|")
    return level, ident, match, text


def _neg_query(level: str, ident: str, match: str, text: str) -> str:
    mt = {"exact": "EXACT", "phrase": "PHRASE", "broad": "BROAD"}[match]
    if level == "g":
        return ("SELECT ad_group_criterion.resource_name FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' "
                f"AND ad_group_criterion.negative = TRUE AND ad_group.id = {int(ident)} AND ad_group_criterion.status != 'REMOVED' "
                f"AND ad_group_criterion.keyword.text = {_q(text)} AND ad_group_criterion.keyword.match_type = '{mt}'")
    return ("SELECT campaign_criterion.resource_name FROM campaign_criterion WHERE campaign_criterion.type = 'KEYWORD' "
            f"AND campaign_criterion.negative = TRUE AND campaign.id = {int(ident)} AND campaign_criterion.status != 'REMOVED' "
            f"AND campaign_criterion.keyword.text = {_q(text)} AND campaign_criterion.keyword.match_type = '{mt}'")


def _neg_rows(client: GoogleAds, a: dict) -> list[str]:
    level, ident, match, text = _neg_parts(a)
    key = "adGroupCriterion" if level == "g" else "campaignCriterion"
    return [(r.get(key) or {}).get("resourceName") for r in client.search(_neg_query(level, ident, match, text))]


def current_state(client: GoogleAds, a: dict) -> dict:
    if a["type"] in SIMPLE_OPS:
        _svc, _res, _q, path, _mask, field = SIMPLE_OPS[a["type"]]
        rows = client.search(_simple_query(a))
        val = _dig(rows[0], path) if rows else None
        if field in ("primary_for_goal", "target_content_network", "target_partner_search_network") and rows:
            val = bool(val)  # l'API omet les booléens à false
        return {field: val}
    if a["type"] in ("pause_keyword", "enable_keyword"):
        ag, crit = a["cible_id"].split("~")
        rows = client.search(f"SELECT ad_group_criterion.status FROM ad_group_criterion WHERE ad_group.id = {int(ag)} "
                             f"AND ad_group_criterion.criterion_id = {int(crit)}")
        return {"status": (rows[0].get("adGroupCriterion") or {}).get("status") if rows else None}
    if a["type"] == "set_campaign_budget":
        rows = client.search(f"SELECT campaign_budget.amount_micros FROM campaign_budget WHERE campaign_budget.id = {int(a['cible_id'])}")
        return {"amount_micros": int(_f((rows[0].get("campaignBudget") or {}).get("amountMicros"), 0)) if rows else None}
    return {"negatif": bool(_neg_rows(client, a))}


def _operation(client: GoogleAds, a: dict) -> tuple[str, dict]:
    """(service, opération) de l'API Google Ads pour une action."""
    cust = client.customer
    if a["type"] in SIMPLE_OPS:
        service, res, _q, path, mask, field = SIMPLE_OPS[a["type"]]
        upd = {"resourceName": f"customers/{cust}/" + res.format(id=a["cible_id"])}
        node = upd
        for k in path[1:-1]:
            node = node.setdefault(k, {})
        node[path[-1]] = a["apres"][field]
        return service, {"update": upd, "updateMask": mask}
    if a["type"] in ("pause_keyword", "enable_keyword"):
        return "adGroupCriteria", {"update": {"resourceName": f"customers/{cust}/adGroupCriteria/{a['cible_id']}",
                                              "status": a["apres"]["status"]}, "updateMask": "status"}
    if a["type"] == "set_campaign_budget":
        return "campaignBudgets", {"update": {"resourceName": f"customers/{cust}/campaignBudgets/{a['cible_id']}",
                                              "amountMicros": str(int(a["apres"]["amount_micros"]))}, "updateMask": "amountMicros"}
    level, ident, match, text = _neg_parts(a)
    service = "adGroupCriteria" if level == "g" else "campaignCriteria"
    if a["type"] == "add_negative":
        parent = {"adGroup": f"customers/{cust}/adGroups/{int(ident)}"} if level == "g" else \
            {"campaign": f"customers/{cust}/campaigns/{int(ident)}"}
        return service, {"create": {**parent, "negative": True, "keyword": {"text": text, "matchType": match.upper()}}}
    # remove_negative : retrait d'un négatif (ajouté depuis l'interface, ou qui bloque un mot-clé actif) ; retour arrière = le remettre
    rows = _neg_rows(client, a)
    rn = (a.get("resultat") or {}).get("resource_name") or (rows[0] if rows else None)
    if not rn:
        raise RuntimeError("mot-clé négatif introuvable")
    return service, {"remove": rn}


def validate(client: GoogleAds, a: dict) -> None:
    """Essai à blanc : Google vérifie les droits et la valeur sans rien modifier."""
    service, op = _operation(client, a)
    client.mutate(service, [op], validate_only=True)


def apply(client: GoogleAds, a: dict) -> dict | None:
    service, op = _operation(client, a)
    res = client.mutate(service, [op])
    if a["type"] == "add_negative":
        return {"resource_name": (res.get("results") or [{}])[0].get("resourceName")}
    return None


def check_write(client: GoogleAds) -> dict:
    """Test de l'accès en écriture sans effet : réécrit à blanc l'état actuel d'un mot-clé et d'un budget."""
    out = {"lecture": False, "ecriture": None, "details": []}
    kws = client.search("SELECT ad_group.id, ad_group_criterion.criterion_id, ad_group_criterion.status, ad_group_criterion.keyword.text "
                        "FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.negative = FALSE "
                        "AND ad_group_criterion.status IN ('ENABLED', 'PAUSED') LIMIT 1")
    buds = client.search("SELECT campaign_budget.id, campaign_budget.name, campaign_budget.amount_micros FROM campaign_budget "
                         "WHERE campaign_budget.status = 'ENABLED' LIMIT 1")
    out["lecture"] = True
    cust = client.customer
    tests = []
    if kws:
        k = kws[0]
        crit = k.get("adGroupCriterion") or {}
        tests.append((f"Mot-clé « {(crit.get('keyword') or {}).get('text')} »", "adGroupCriteria",
                      {"update": {"resourceName": f"customers/{cust}/adGroupCriteria/{k['adGroup']['id']}~{crit.get('criterionId')}",
                                  "status": crit.get("status")}, "updateMask": "status"}))
    if buds:
        b = buds[0].get("campaignBudget") or {}
        tests.append((f"Budget « {b.get('name')} »", "campaignBudgets",
                      {"update": {"resourceName": f"customers/{cust}/campaignBudgets/{b.get('id')}", "amountMicros": str(b.get("amountMicros"))},
                       "updateMask": "amountMicros"}))
    for name, service, op in tests:
        try:
            client.mutate(service, [op], validate_only=True)
            out["details"].append({"objet": name, "ok": True, "detail": "écriture acceptée (essai à blanc)"})
        except Exception as e:  # noqa: BLE001
            out["details"].append({"objet": name, "ok": False, "detail": str(e)[:300]})
    if out["details"]:
        out["ecriture"] = all(d["ok"] for d in out["details"])
    return out


def inverse(a: dict) -> dict:
    kind = {"pause_keyword": "enable_keyword", "enable_keyword": "pause_keyword", "set_campaign_budget": "set_campaign_budget",
            "add_negative": "remove_negative", "remove_negative": "add_negative", "pause_campaign": "enable_campaign",
            "enable_campaign": "pause_campaign", "pause_ad": "enable_ad", "enable_ad": "pause_ad"}.get(a["type"], a["type"])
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
                       term("ia gratuite entreprise", "1", c1, "101", 22, 9, 0),
                       term("emploi comptable bruxelles", "3", c3, "103", 46, 15, 0), term("automatiser factures pme", "3", c3, "103", 90, 30, 3),
                       term("offre emploi comptable", "3", c3, "103", 21, 8, 0)],
        "negatifs_campagne": [{"campaign": {"id": "3", "name": c3},
                               "campaignCriterion": {"criterionId": "5001", "resourceName": "customers/1/campaignCriteria/3~5001",
                                                     "keyword": {"text": "robot", "matchType": "PHRASE"}}}],
        "listes_negatives": [{"sharedSet": {"id": "77", "name": "Exclusions générales"},
                              "sharedCriterion": {"keyword": {"text": "recrutement", "matchType": "PHRASE"}}}],
        "listes_campagnes": [{"campaign": {"id": cid}, "sharedSet": {"id": "77"}} for cid in ("1", "2", "3")],
        "conversions": [{"conversionAction": {"id": "11", "name": "Inscription essai", "status": "ENABLED", "primaryForGoal": True,
                                              "category": "SIGNUP", "type": "WEBPAGE", "origin": "WEBSITE", "countingType": "ONE_PER_CLICK"}},
                        {"conversionAction": {"id": "12", "name": "GA4 sign_up (importé)", "status": "ENABLED", "primaryForGoal": True,
                                              "category": "SIGNUP", "type": "GOOGLE_ANALYTICS_4_CUSTOM", "origin": "GOOGLE_HOSTED",
                                              "countingType": "ONE_PER_CLICK"}},
                        {"conversionAction": {"id": "13", "name": "Clic sur l'e-mail", "status": "ENABLED", "primaryForGoal": False,
                                              "category": "CONTACT", "type": "WEBPAGE", "origin": "WEBSITE", "countingType": "MANY_PER_CLICK"}}],
        "conversions_volume": [{"segments": {"conversionAction": "customers/1/conversionActions/11"}, "metrics": {"allConversions": 43}},
                               {"segments": {"conversionAction": "customers/1/conversionActions/12"}, "metrics": {"allConversions": 39}},
                               {"segments": {"conversionAction": "customers/1/conversionActions/13"}, "metrics": {"allConversions": 17}}],
        "suivi_conversions": [{"customer": {"conversionTrackingSetting": {"enhancedConversionsForLeadsEnabled": False,
                                                                           "acceptedCustomerDataTerms": True}}}],
        "elements_campagne": [{"campaign": {"id": "1"}, "asset": {"type": "SITELINK"}, "campaignAsset": {"fieldType": "SITELINK"}},
                              {"campaign": {"id": "1"}, "asset": {"type": "CALLOUT"}, "campaignAsset": {"fieldType": "CALLOUT"}},
                              {"campaign": {"id": "2"}, "asset": {"type": "SITELINK"}, "campaignAsset": {"fieldType": "SITELINK"}}],
        "elements_compte": [{"asset": {"type": "IMAGE"}, "customerAsset": {"fieldType": "BUSINESS_LOGO"}}],
        "parametres_campagnes": [{"campaign": {"id": cid, "name": name, "status": "ENABLED", "advertisingChannelType": "SEARCH",
                                               "biddingStrategyType": "MAXIMIZE_CONVERSIONS", "startDate": "2026-06-02",
                                               "networkSettings": {"targetSearchNetwork": True, "targetContentNetwork": cid == "3",
                                                                   "targetPartnerSearchNetwork": True},
                                               "geoTargetTypeSetting": {"positiveGeoTargetType": "PRESENCE_OR_INTEREST"}}}
                                 for cid, name in (("1", c1), ("2", c2), ("3", c3))],
        "ciblages": [{"campaign": {"id": cid}, "campaignCriterion": {"type": "LOCATION", "negative": False}} for cid in ("1", "2", "3")],
        "annonces": [{"campaign": {"id": "1"}, "adGroup": {"id": "101", "name": "Assistant IA"},
                      "adGroupAd": {"status": "ENABLED", "adStrength": "AVERAGE", "policySummary": {"approvalStatus": "APPROVED"},
                                    "ad": {"type": "RESPONSIVE_SEARCH_AD", "finalUrls": ["https://flugia.com/"],
                                           "responsiveSearchAd": {"headlines": [{"text": "Assistant IA pour PME", "pinnedField": "HEADLINE_1"},
                                                                                {"text": "Essai gratuit 14 jours"}, {"text": "FLUGIA"}],
                                                                  "descriptions": [{"text": "Automatisez vos tâches répétitives en quelques minutes."}]}}}},
                     {"campaign": {"id": "3"}, "adGroup": {"id": "103", "name": "Factures"},
                      "adGroupAd": {"status": "ENABLED", "adStrength": "POOR", "policySummary": {"approvalStatus": "APPROVED"},
                                    "ad": {"type": "RESPONSIVE_SEARCH_AD", "finalUrls": ["https://flugia.com/comptabilite"],
                                           "responsiveSearchAd": {"headlines": [{"text": "Factures automatisées"}, {"text": "Comptabilité IA"}],
                                                                  "descriptions": [{"text": "Vos factures traitées par l'IA."}]}}}}],
        "avertissements": [],
    }
