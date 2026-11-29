"""Assistant de questions-réponses de la vue d'ensemble.

Claude répond aux questions sur les données de pilotage (ex. « pourquoi les visites ont-elles baissé ? »).
Il ne voit jamais la base directement : il appelle des outils qui interrogent les tableaux déjà chargés
par l'interface (indicateurs quotidiens, comptes clients agrégés sans nom ni e-mail, alertes, veille).
"""
from __future__ import annotations

import json
import os
from datetime import date
from typing import Callable, Iterator

import pandas as pd

MODEL = os.environ.get("ASSISTANT_MODEL", "claude-opus-5-5")
MAX_TOOL_ROUNDS = 8
MAX_ROWS = 120

SYSTEM = """Tu es l'analyste marketing et commercial de FLUGIA, une startup belge qui vend des « AI Co-Workers » \
(agents IA pour PME) avec un essai gratuit de 15 jours puis un abonnement. Tu réponds aux questions de l'équipe \
dans le tableau de bord de pilotage.

Le tunnel suivi : Visibilité (vues) → Intérêt (visites du site) → Conversion (inscriptions, démos) → Rétention (paiements).

Méthode :
- Appuie chaque affirmation sur des chiffres obtenus avec les outils. N'invente aucun chiffre ; si une donnée manque, dis-le.
- Pour expliquer une hausse ou une baisse, compare la période à la précédente, puis décompose par canal \
(group_by="famille") ou par source détaillée (group_by="canal") pour trouver d'où vient l'écart. Croise avec les \
dépenses publicitaires, les vues, les changements détectés sur le site, les événements, les sources en erreur \
(une collecte en erreur peut expliquer une fausse baisse) et les alertes.
- Distingue ce qui est établi par les chiffres de ce qui est une hypothèse.

Réponse : en français, concise (150 à 250 mots sauf demande contraire), en markdown simple. Commence par la réponse \
en une phrase, puis les chiffres clés (avec la période), puis 1 à 3 actions recommandées si c'est pertinent. \
Écris toujours FLUGIA en capitales. Format des nombres à la française (1 234 ; 12,5 %)."""

TOOLS = [
    {
        "name": "lister_indicateurs",
        "description": "Liste les indicateurs disponibles (code, libellé, étape du tunnel), leurs canaux et la plage de dates couverte.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "serie",
        "description": "Évolution d'un indicateur dans le temps, éventuellement découpée. Agrégation : somme (moyenne pour les taux et les indicateurs de stock).",
        "input_schema": {
            "type": "object",
            "properties": {
                "indicateur": {"type": "string", "description": "Code de l'indicateur, ex. sessions"},
                "debut": {"type": "string", "description": "AAAA-MM-JJ"},
                "fin": {"type": "string", "description": "AAAA-MM-JJ (inclus)"},
                "granularite": {"type": "string", "enum": ["jour", "semaine", "mois"]},
                "group_by": {"type": "string", "enum": ["aucun", "famille", "canal"],
                             "description": "famille = canal marketing (Google Ads, LinkedIn, SEO…) ; canal = source détaillée"},
            },
            "required": ["indicateur", "debut", "fin"],
        },
    },
    {
        "name": "comparer",
        "description": "Total d'un indicateur sur deux périodes, avec l'écart, découpé par canal ou source. Idéal pour expliquer une variation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "indicateur": {"type": "string"},
                "debut": {"type": "string"}, "fin": {"type": "string"},
                "debut_ref": {"type": "string", "description": "Début de la période de référence"},
                "fin_ref": {"type": "string", "description": "Fin de la période de référence"},
                "group_by": {"type": "string", "enum": ["aucun", "famille", "canal"]},
            },
            "required": ["indicateur", "debut", "fin", "debut_ref", "fin_ref"],
        },
    },
    {
        "name": "clients",
        "description": "Comptes de l'application, agrégés (aucun nom) : inscriptions, essais, conversions en payants, résiliations, MRR, par canal d'origine, sur une période.",
        "input_schema": {
            "type": "object",
            "properties": {"debut": {"type": "string"}, "fin": {"type": "string"}},
            "required": ["debut", "fin"],
        },
    },
]


def _d(v) -> pd.Timestamp:
    return pd.Timestamp(str(v)[:10])


def _round(df: pd.DataFrame) -> list[dict]:
    out = df.head(MAX_ROWS).copy()
    for c in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[c]):
            out[c] = out[c].dt.strftime("%Y-%m-%d")
        elif pd.api.types.is_float_dtype(out[c]):
            out[c] = out[c].round(2)
    return out.where(out.notna(), None).to_dict(orient="records")


class DataTools:
    """Outils de lecture appelés par Claude. `metrics` : colonnes day, channel, metric, value, canal, famille."""

    def __init__(self, metrics: pd.DataFrame, accounts: pd.DataFrame, names: dict[str, str], stages: dict[str, str],
                 avg_metrics: set[str]):
        self.m, self.a, self.names, self.stages, self.avg = metrics, accounts, names, stages, avg_metrics

    def _how(self, metric: str) -> str:
        return "mean" if metric in self.avg else "sum"

    def _key(self, group_by: str | None) -> str | None:
        return {"famille": "famille", "canal": "canal"}.get(group_by or "aucun")

    def _slice(self, metric: str, a, b) -> pd.DataFrame:
        d = self.m[(self.m["metric"] == metric) & (self.m["day"] >= _d(a)) & (self.m["day"] <= _d(b))].copy()
        for c in ("famille", "canal"):
            if c in d:
                d[c] = d[c].fillna("Non attribué")
        return d

    def lister_indicateurs(self) -> dict:
        rows = []
        for metric, g in self.m.groupby("metric"):
            rows.append({"code": metric, "libelle": self.names.get(metric, metric), "etape": self.stages.get(metric, "Autres"),
                         "agregation": "moyenne" if metric in self.avg else "somme",
                         "familles": sorted(g["famille"].dropna().unique().tolist()),
                         "du": g["day"].min().strftime("%Y-%m-%d"), "au": g["day"].max().strftime("%Y-%m-%d")})
        return {"indicateurs": rows, "comptes_clients_disponibles": not self.a.empty}

    def serie(self, indicateur: str, debut: str, fin: str, granularite: str = "semaine", group_by: str = "aucun") -> dict:
        d = self._slice(indicateur, debut, fin)
        if d.empty:
            return {"erreur": f"Aucune donnée pour « {indicateur} » entre {debut} et {fin}."}
        rule = {"jour": "D", "semaine": "W-MON", "mois": "MS"}.get(granularite, "W-MON")
        key = self._key(group_by)
        keys = [pd.Grouper(key="day", freq=rule, label="left", closed="left")] + ([key] if key else [])
        r = d.groupby(keys)["value"].agg(self._how(indicateur)).reset_index().rename(columns={"day": "periode", "value": "valeur"})
        if key:
            r = r.pivot(index="periode", columns=key, values="valeur").reset_index()
        return {"indicateur": self.names.get(indicateur, indicateur), "granularite": granularite,
                "lignes": _round(r), "tronque": len(r) > MAX_ROWS}

    def comparer(self, indicateur: str, debut: str, fin: str, debut_ref: str, fin_ref: str, group_by: str = "famille") -> dict:
        how, key = self._how(indicateur), self._key(group_by)
        cur, ref = self._slice(indicateur, debut, fin), self._slice(indicateur, debut_ref, fin_ref)
        if cur.empty and ref.empty:
            return {"erreur": f"Aucune donnée pour « {indicateur} » sur ces périodes."}
        tot = lambda d: float(d["value"].agg(how)) if not d.empty else None  # noqa: E731
        out = {"indicateur": self.names.get(indicateur, indicateur), "agregation": "moyenne" if how == "mean" else "somme",
               "periode": f"{debut} → {fin}", "reference": f"{debut_ref} → {fin_ref}",
               "total": tot(cur), "total_reference": tot(ref)}
        if out["total"] is not None and out["total_reference"]:
            out["evolution_pct"] = round(100 * (out["total"] - out["total_reference"]) / out["total_reference"], 1)
        if key:
            t = cur.groupby(key)["value"].agg(how).rename("periode")
            tr = ref.groupby(key)["value"].agg(how).rename("reference")
            j = pd.concat([t, tr], axis=1).fillna(0.0)
            j["ecart"] = j["periode"] - j["reference"]
            j["evolution_pct"] = [round(100 * (p - r) / r, 1) if r else None for p, r in zip(j["periode"], j["reference"])]
            out["detail"] = _round(j.sort_values("ecart").reset_index().rename(columns={key: group_by}))
        return out

    def clients(self, debut: str, fin: str) -> dict:
        a = self.a
        if a.empty:
            return {"erreur": "La base de l'application (comptes clients) n'est pas encore raccordée."}
        s, e = _d(debut), _d(fin)
        inr = lambda col: a[col].between(s, e) if col in a else pd.Series(False, index=a.index)  # noqa: E731
        fam = a["famille"].fillna("Non attribué") if "famille" in a else pd.Series("Non attribué", index=a.index)
        by = pd.DataFrame({"inscriptions": inr("created_at").groupby(fam).sum(),
                           "conversions_payantes": inr("converted_at").groupby(fam).sum(),
                           "resiliations": inr("churned_at").groupby(fam).sum()}).astype(int)
        ended = a[inr("trial_ends_at")]
        status = a["status"].value_counts().to_dict() if "status" in a else {}
        return {"periode": f"{debut} → {fin}",
                "inscriptions": int(inr("created_at").sum()), "conversions_payantes": int(inr("converted_at").sum()),
                "resiliations": int(inr("churned_at").sum()),
                "essais_termines": len(ended),
                "taux_conversion_essai_pct": round(100 * ended["converted_at"].notna().mean(), 1) if len(ended) else None,
                "statuts_actuels": {str(k): int(v) for k, v in status.items()},
                "mrr_actuel": float(a.loc[a["status"].isin(["active", "past_due"]), "mrr"].fillna(0).sum()) if "mrr" in a else None,
                "par_canal_origine": _round(by.reset_index().rename(columns={"index": "famille", "famille": "famille"}))}

    def run(self, name: str, args: dict) -> dict:
        fn = {"lister_indicateurs": self.lister_indicateurs, "serie": self.serie,
              "comparer": self.comparer, "clients": self.clients}.get(name)
        if fn is None:
            return {"erreur": f"Outil inconnu : {name}"}
        try:
            return fn(**(args or {}))
        except Exception as exc:  # noqa: BLE001 - l'erreur est renvoyée à Claude, qui peut corriger sa demande
            return {"erreur": f"{type(exc).__name__} : {exc}"}


def context_block(today: date, period: str, compare: str, alerts: list[dict], runs: pd.DataFrame,
                  changes: list[dict], events: list[dict], objectives: dict) -> str:
    """Contexte fixe ajouté au prompt système : date, période affichée, alertes, collecte, veille."""
    lines = [f"Date du jour : {today.isoformat()}.", f"Période affichée dans le tableau de bord : {period} ({compare})."]
    if objectives:
        lines.append("Objectifs mensuels : " + json.dumps(objectives, ensure_ascii=False))
    if alerts:
        lines.append("Alertes en cours :")
        lines += [f"- [{a.get('stage', a.get('etape'))} · {a.get('severite')}] {a.get('titre')} : {a.get('detail')}" for a in alerts[:25]]
    if not runs.empty:
        lr = runs.sort_values("run_at").groupby("collector").tail(1)
        lines.append("Dernière collecte par source : " + "; ".join(
            f"{r.collector} = {r.status} ({str(r.run_at)[:16]})" + (f" — {str(r.message)[:120]}" if r.status != "ok" and r.message else "")
            for r in lr.itertuples()))
    if changes:
        lines.append("Changements détectés sur flugia.com (récents) : " + "; ".join(
            f"{str(c.get('detecte_le'))[:10]} {c.get('champ')} : {str(c.get('avant'))[:60]} → {str(c.get('apres'))[:60]}" for c in changes[:15]))
    if events:
        lines.append("Événements notés (levées, lancements, prix…) : " + "; ".join(
            f"{str(e.get('cree_le') or '')[:10]} {e.get('type') or ''} : {e.get('description') or ''}" for e in events[:15]))
    return "\n".join(lines)


def answer(client, history: list[dict], tools: DataTools, context: str,
           on_tool: Callable[[str, dict], None] | None = None) -> Iterator[str]:
    """Génère la réponse au fil de l'eau. `history` : messages {role, content(str)} de la conversation."""
    messages = [{"role": m["role"], "content": m["content"]} for m in history]
    system = SYSTEM + "\n\n" + context
    for _ in range(MAX_TOOL_ROUNDS):
        with client.messages.stream(model=MODEL, max_tokens=8000, system=system, tools=TOOLS, messages=messages,
                                    output_config={"effort": "medium"}) as stream:
            for text in stream.text_stream:
                yield text
            final = stream.get_final_message()
        if final.stop_reason != "tool_use":
            if final.stop_reason == "refusal":
                yield "\n\n_Réponse non générée pour cette question._"
            return
        messages.append({"role": "assistant", "content": final.content})
        results = []
        for block in final.content:
            if block.type == "tool_use":
                if on_tool:
                    on_tool(block.name, block.input)
                res = tools.run(block.name, block.input)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(res, ensure_ascii=False, default=str)})
        messages.append({"role": "user", "content": results})
        yield "\n\n"
    yield "\n\n_Analyse interrompue : trop d'étapes. Reformulez la question de façon plus précise._"
