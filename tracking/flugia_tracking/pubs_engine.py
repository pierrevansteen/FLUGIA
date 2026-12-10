"""Moteur claude-ads intégré tel quel (vendor/claude_ads_core, licence MIT, © 2026 Daniel Agrici).

Ce module relie le moteur à FLUGIA :
  - diagnose(snapshot) : diagnostic déterministe (contrôles notés, n-grammes, auto-blocage des négatifs, budget et part
    d'impressions, Performance Max, Shopping, fatigue Meta) et score de santé par plateforme, via le registre officiel
    des contrôles (control-plane/manifests) ;
  - libellés français des contrôles et des catégories ;
  - skill(nom) / reference(nom) : textes des compétences et références claude-ads, utilisés comme consignes pour Claude.
Le score de santé est celui du moteur, et lui seul (contrat « scoring-system » de claude-ads) : les autres contrôles du
catalogue, évalués par Claude, sont affichés à part et ne modifient pas le score.
"""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

VENDOR = Path(__file__).resolve().parent / "vendor"
ROOT = VENDOR / "claude_ads"
if str(VENDOR) not in sys.path:  # le moteur et ses scripts importent « claude_ads_core » au premier niveau
    sys.path.insert(0, str(VENDOR))

from claude_ads_core.control_registry import load_control_registry  # noqa: E402
from claude_ads_core.diagnostics import (  # noqa: E402,F401
    _negative_blocks_positive,
    _negative_in_scope,
    _tokens,
    analyze_search_term_ngrams,
    run_diagnostics,
    search_term_report_positives,
    term_key,
)
from claude_ads_core.editor_export import EditorExportError, generate_google_ads_editor_csv  # noqa: E402,F401


@lru_cache(maxsize=1)
def registry():
    return load_control_registry(ROOT)


def diagnose(snapshot: dict, **kw) -> dict:
    return run_diagnostics(snapshot, registry=registry(), **kw)


def controls(platform: str) -> dict[str, dict]:
    """Contrôles notés d'une plateforme : catégorie, gravité, intitulé."""
    prof = registry().profile_for(platform)
    out = {}
    for e in registry().entries_for(platform):
        if e.control_id in prof.health_control_ids:
            d = e.control_definition
            out[e.control_id] = {"categorie": d["category"], "gravite": d["severity"], "intention": e.intent}
    return out


# ------------------------------------------------------------------ libellés
CATEGORIES = {
    "measurement": "Mesure des conversions", "keywords-and-queries": "Mots-clés et recherches",
    "bidding-and-budgets": "Enchères et budgets", "extensions-and-assets": "Extensions et éléments",
    "delivery-and-learning": "Diffusion et apprentissage", "attribution": "Attribution",
}
GRAVITE = {"critical": "critique", "high": "élevée", "medium": "moyenne", "informational": "info"}
STATUT = {"pass": "conforme", "fail": "à corriger", "unknown": "information manquante", "not_applicable": "sans objet"}
SCORE_STATUT = {"normal": "Score fiable", "provisional": "Score provisoire (données partielles)",
                "insufficient_evidence": "Données insuffisantes pour noter"}

# (titre, constat si conforme, constat si à corriger, donnée manquante)
LABELS: dict[str, tuple[str, str, str, str]] = {
    "G42": ("Action de conversion principale", "Au moins une action de conversion principale active : les enchères ont un objectif.",
            "Aucune action de conversion principale active : les enchères automatiques n'ont rien à optimiser.",
            "liste des actions de conversion"),
    "G43": ("Conversions avancées", "Les conversions avancées (enhanced conversions) sont activées.",
            "Les conversions avancées ne sont pas activées alors que le compte y est éligible.",
            "statut des conversions avancées (réglages, signaux de mesure)"),
    "G45": ("Mode consentement", "Le mode consentement Google (v2) est configuré.",
            "Le mode consentement n'est pas configuré : obligatoire pour les visiteurs européens.",
            "statut du mode consentement (réglages, signaux de mesure)"),
    "G-CT1": ("Pas de double comptage", "Pas de conversion principale comptée deux fois (balise et import Analytics, par exemple).",
              "Plusieurs actions principales comptent la même conversion : le coût par conversion est faussé.",
              "liste des actions de conversion"),
    "G14": ("Négatifs qui bloquent des mots-clés", "Aucun mot-clé négatif ne bloque un mot-clé actif.",
            "Un ou plusieurs mots-clés négatifs bloquent des mots-clés actifs (détail ci-dessous).",
            "inventaire complet des mots-clés et négatifs"),
    "G16": ("Dépense sans conversion (termes)", "La part de la dépense des termes de recherche sans conversion reste sous 30 %.",
            "Plus de 30 % de la dépense des termes de recherche ne produit aucune conversion.",
            "rapport des termes de recherche (ou démarrage à froid)"),
    "G-KW1": ("Mots-clés sans impression", "Moins de 30 % des mots-clés actifs sont sans impression.",
              "Plus de 30 % des mots-clés actifs n'ont eu aucune impression.", "inventaire des mots-clés"),
    "G37": ("Cible d'enchère", "Les cibles de CPA ou de ROAS sont cohérentes avec les résultats réels.",
            "Une cible d'enchère est trop lâche ou trop serrée par rapport au coût réel.",
            "campagnes avec une cible d'enchère et assez de conversions"),
    "G39": ("Budget et part d'impressions", "Aucune campagne ne perd plus de 20 % de ses impressions faute de budget ou de classement.",
            "Des campagnes perdent plus de 20 % de leurs impressions faute de budget ou de classement.",
            "parts d'impressions perdues"),
    "G54": ("Extensions d'appel", "Des extensions d'appel sont en place.", "Aucune extension d'appel alors que les appels sont utiles.",
            "extensions d'appel (ou « sans objet » dans les réglages)"),
    "M01": ("Pixel Meta", "Le pixel Meta reçoit des événements.", "Le pixel Meta n'est pas installé ou ne reçoit plus d'événements.",
            "statut du pixel"),
    "M02": ("API Conversions (serveur)", "L'API Conversions envoie des événements depuis le serveur.",
            "Aucun événement serveur (API Conversions) : une partie des conversions est perdue.", "statut de l'API Conversions"),
    "M03": ("Dédoublonnage pixel + serveur", "Les événements pixel et serveur partagent un identifiant : pas de double comptage.",
            "Les événements pixel et serveur ne sont pas dédoublonnés.", "statut du dédoublonnage (réglages, signaux de mesure)"),
    "M04": ("Qualité de correspondance", "La qualité de correspondance des événements est bonne.",
            "La qualité de correspondance des événements est faible.", "qualité de correspondance (réglages, signaux de mesure)"),
    "M05": ("Domaine vérifié", "Le domaine est vérifié dans le Business Manager.", "Le domaine n'est pas vérifié dans le Business Manager.",
            "vérification du domaine (réglages, signaux de mesure)"),
    "M13": ("Apprentissage limité", "Moins de 40 % de la dépense dans des ensembles en apprentissage limité.",
            "Au moins 40 % de la dépense part dans des ensembles en apprentissage limité.", "statut d'apprentissage des ensembles"),
    "M35": ("Attribution vue 1 jour", "Les conversions « vue 1 jour » restent une part raisonnable des résultats.",
            "Une grande part des conversions vient de simples vues (1 jour) : résultats probablement gonflés.",
            "conversions par fenêtre d'attribution"),
}


def checks(result: dict) -> list[dict]:
    """Résultats du moteur → contrôles affichables (id, titre, ok, statut, detail, gravite, categorie, moteur)."""
    meta = controls(result["platform"])
    out = []
    for f_ in result.get("findings") or []:
        cid, st = f_["control_id"], f_["status"]
        title, ok_txt, ko_txt, missing = LABELS.get(cid, (cid, "Conforme.", "À corriger.", "donnée"))
        detail = {"pass": ok_txt, "fail": ko_txt, "not_applicable": "Sans objet pour ce compte."}.get(
            st, f"Information manquante : {missing}. Le contrôle n'est pas noté.")
        info = meta.get(cid, {})
        out.append({"id": cid, "titre": title, "ok": st != "fail", "statut": st, "detail": detail,
                    "gravite": info.get("gravite"), "categorie": info.get("categorie"),
                    "moteur": f_.get("observation"), "preuves": f_.get("evidence") or []})
    order = {"fail": 0, "unknown": 1, "pass": 2, "not_applicable": 3}
    return sorted(out, key=lambda c: (order.get(c["statut"], 9), c["id"]))


def score(result: dict) -> dict | None:
    s = result.get("scoring")
    if not s:
        return None
    return {"note": s.get("health_score"), "couverture": s.get("evidence_coverage"), "statut": s.get("status"),
            "statut_libelle": SCORE_STATUT.get(s.get("status"), s.get("status")),
            "categories": [{"categorie": CATEGORIES.get(c["category"], c["category"]), "poids": c["category_weight"],
                            "note": c["health_score"], "couverture": c["evidence_coverage"], "conformes": c["passed_controls"],
                            "a_corriger": c["failed_controls"], "inconnus": c["unknown_controls"]} for c in s.get("categories", [])]}


# ------------------------------------------------------------------ textes claude-ads (consignes pour Claude)
def skill(name: str) -> str:
    p = ROOT / "skills" / name / "SKILL.md"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    if text.startswith("---"):
        text = text.split("---", 2)[-1]
    return text.strip()


def reference(name: str, limit: int | None = None) -> str:
    p = ROOT / "skills" / "ads" / "references" / f"{name}.md"
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    return text[:limit] if limit else text


def asset(skill_name: str, name: str) -> str:
    p = ROOT / "skills" / skill_name / "assets" / f"{name}.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def assets(skill_name: str) -> list[str]:
    d = ROOT / "skills" / skill_name / "assets"
    return sorted(p.stem for p in d.glob("*.md")) if d.exists() else []
