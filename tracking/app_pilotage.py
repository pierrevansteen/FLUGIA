"""Interface de pilotage FLUGIA (Streamlit) : tunnel Visibilité > Intérêt > Conversion > Rétention, alertes et objectifs.

Lancer en local :   streamlit run app_pilotage.py
En ligne :          Streamlit Community Cloud, fichier principal « tracking/app_pilotage.py »,
                    secret DATABASE_URL (utilisateur Postgres en lecture seule, avec écriture sur les tables ui_*).
"""
from __future__ import annotations

import html
import json
import os
import random
import re
import time
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
import yaml

from flugia_tracking import brand
from flugia_tracking import crunchbase as cb
from flugia_tracking import objectives as obj_mod
from flugia_tracking.kpis import BEHAVIOR, family_from_utm, label

ROOT = Path(__file__).resolve().parent
C = brand.COLORS
esc = lambda t: html.escape(str(t))  # noqa: E731

st.set_page_config(page_title="Pilotage FLUGIA", page_icon=str(ROOT / "assets" / "logo-flugia.svg"), layout="wide",
                   initial_sidebar_state="expanded")

# ------------------------------------------------------------------ référentiels
FAMILY_ORDER = ["Google Ads", "Meta", "LinkedIn", "SEO", "GEO", "Referral", "Direct / autre"]
FAMILY_LABEL = {"Referral": "Sites référents", "GEO": "GEO (IA)"}
FAMILY_COLORS = {"Google Ads": "#1334CB", "Meta": "#4CC9F0", "LinkedIn": "#008CFC", "SEO": "#4361EE", "GEO": "#7B61FF",
                 "Referral": "#0E7C9A", "Direct / autre": "#C9D3DF"}
AD_COLORS = {"Google Ads": "#1334CB", "Meta Ads": "#4CC9F0", "LinkedIn Ads": "#008CFC"}
STAGE_COLORS = {"Visibilité": "#4361EE", "Intérêt": "#008CFC", "Conversion": "#4CC9F0", "Rétention": "#1334CB", "Système": "#6B7280",
                "Relations presse": "#7B61FF", "Automatisations": "#0E7C9A", "Création vidéo": "#D9488F"}
SEQ = px.defaults.color_discrete_sequence = ["#4361EE", "#4CC9F0", "#1334CB", "#008CFC", "#7B61FF", "#0E7C9A", "#86D9F5", "#9AA5B1",
                                       "#2A2F8F", "#C9D3DF"]

METRIC_NAMES = {
    "impressions": "Vues (impressions)", "reach": "Portée", "clicks": "Clics", "spend": "Dépenses publicitaires (€)",
    "ad_conversions": "Conversions publicitaires", "engagement": "Interactions", "sessions": "Visites du site",
    "visitors": "Visiteurs", "web_signups": "Inscriptions (site)", "web_demo_requests": "Démos réservées (site)",
    "demos_booked": "Démos réservées", "demos_held": "Démos tenues", "demos_cancelled": "Démos annulées",
    "branded_searches": "Recherches « flugia »", "ai_sessions": "Visites depuis les IA", "ai_mention_rate": "Citation par les IA (%)",
    "ai_mentioned": "Question citée par l'IA (0/1)", "ai_mentions": "Mentions dans les réponses IA", "ai_prompts_tested": "Questions testées (GEO)",
    "referral_sessions": "Visites depuis des sites référents", "referral_signups": "Inscriptions depuis des sites référents",
    "mrr": "Revenu mensuel récurrent (€)", "paying_customers": "Clients payants", "payment_failures": "Paiements échoués",
    **{m: f"Clarity · {lbl}" + (f" ({u})" if u else "") for lbl, m, _h, _g, u in BEHAVIOR},
}
METRIC_STAGE = {
    **dict.fromkeys(["impressions", "reach", "clicks", "spend", "engagement", "branded_searches", "ai_mention_rate", "ai_mentioned",
                     "ai_mentions", "ai_prompts_tested"], "Visibilité"),
    **dict.fromkeys(["sessions", "visitors", "ai_sessions", "referral_sessions"], "Intérêt"),
    **dict.fromkeys(["web_signups", "web_demo_requests", "demos_booked", "demos_held", "demos_cancelled", "ad_conversions",
                     "referral_signups"], "Conversion"),
    **dict.fromkeys(["mrr", "paying_customers", "payment_failures"], "Rétention"),
}
# Métriques à moyenner (taux, stocks) plutôt qu'à additionner
AVG_METRICS = {"ai_mention_rate", "mrr", "paying_customers"} | {m for _l, m, how, _g, _u in BEHAVIOR if how == "avg"}

STAGE_ACTION = {
    "Visibilité": "Augmenter la diffusion : renforcer le budget des campagnes au meilleur coût pour 1 000 vues et publier plus souvent sur LinkedIn.",
    "Intérêt": "Transformer les vues en visites : appels à l'action plus visibles dans les publicités, liens vers le site dans chaque publication, contenus SEO.",
    "Conversion": "Transformer les visites en inscriptions : mettre l'essai gratuit en avant sur les pages les plus visitées et tester le formulaire de bout en bout.",
    "Rétention": "Transformer les essais en clients : appeler les essais actifs avant le 10e jour et proposer une session d'accompagnement aux essais non activés.",
}


# ------------------------------------------------------------------ accès aux données
def _database_url() -> str:
    try:
        if "DATABASE_URL" in st.secrets:
            return st.secrets["DATABASE_URL"]
    except Exception:
        pass
    return os.environ.get("DATABASE_URL", "")


def family_of(ch: str) -> str | None:
    """Famille de canal ; None = donnée non attribuable à un canal (toujours affichée, quel que soit le filtre)."""
    if ch == "google_ads" or ch == "site:google_ads":
        return "Google Ads"
    if ch in ("meta_ads", "instagram", "facebook", "facebook_organique", "site:social_payant"):
        return "Meta"
    if ch.startswith("linkedin") or ch == "site:social_organique":
        return "LinkedIn"
    if ch in ("seo", "seo_marque", "site:seo"):
        return "SEO"
    if ch.startswith("geo") or ch == "site:geo_ia":
        return "GEO"
    if ch.startswith("referral:") or ch == "site:referral":
        return "Referral"
    if ch.startswith("site:"):
        return "Direct / autre"
    return None


@st.cache_data(ttl=600, show_spinner="Chargement des données…")
def load(db_url: str):
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    m = pd.DataFrame(db.query("SELECT day, source, channel, metric, value FROM metrics_daily"))
    a = pd.DataFrame(db.query("SELECT * FROM accounts"))
    runs = pd.DataFrame(db.query("SELECT run_at, collector, status, rows_written, message FROM collector_runs"))
    db.close()
    if not m.empty:
        m["day"] = pd.to_datetime(m["day"].astype(str).str[:10])
        m["value"] = m["value"].astype(float)
        m["canal"] = m["channel"].map(label)
        m["famille"] = m["channel"].map(family_of)
    for col in ("created_at", "trial_ends_at", "activated_at", "converted_at", "churned_at", "contract_end_at"):
        if col in a:
            a[col] = pd.to_datetime(a[col], errors="coerce", utc=True).dt.tz_localize(None).dt.normalize()
    if not a.empty:
        txt = lambda v: v if isinstance(v, str) else None  # noqa: E731
        a["famille"] = [family_from_utm(txt(s), txt(m_)) for s, m_ in zip(a["first_touch_source"], a["first_touch_medium"])]
    return m, a, runs


def _write_db():
    from flugia_tracking.db import DB

    return DB(DB_URL, create_tables=False)


@st.cache_data(ttl=60, show_spinner=False)
def load_objectives(db_url: str) -> dict:
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        return obj_mod.load(db)
    finally:
        db.close()


@st.cache_data(ttl=60, show_spinner=False)
def load_done(db_url: str) -> dict[str, str]:
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        return {r["alert_key"]: str(r["done_at"]) for r in db.query("SELECT alert_key, done_at FROM ui_alertes_traitees")}
    except Exception:
        return {}
    finally:
        db.close()


@st.cache_data(ttl=60, show_spinner=False)
def load_crunchbase(db_url: str) -> dict:
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        try:
            changes = db.query("SELECT detecte_le, champ, avant, apres FROM veille_changements ORDER BY detecte_le DESC")
            current = db.query("SELECT champ, valeur, vu_le FROM veille_site")
        except Exception:
            changes, current = [], []
        return {"params": cb.params(db), "events": cb.events(db), "changes": changes, "current": current}
    finally:
        db.close()


@st.cache_data(ttl=600, show_spinner="Calcul des alertes…")
def compute_alerts(db_url: str, as_of: date, objectives: tuple):
    from flugia_tracking import alerts as alerts_mod, kpis as kpis_mod
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        snap = kpis_mod.compute(db, as_of)
        return [a.__dict__ for a in alerts_mod.evaluate(snap, dict(objectives), db)]
    finally:
        db.close()


def viewer() -> str | None:
    try:
        return st.user.get("email")
    except Exception:
        return None


# ------------------------------------------------------------------ calculs
def between(df, col, a, b):
    return df[(df[col] >= a) & (df[col] <= b)]


def visibility_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Vues = impressions, ou portée quand la plateforme ne donne que ça (Instagram)."""
    return df[(df["metric"] == "impressions") | ((df["channel"] == "instagram") & (df["metric"] == "reach"))]


def tot(df, metric, channel=None):
    d = df[df["metric"] == metric]
    if channel:
        d = d[d["channel"] == channel]
    return float(d["value"].sum())


def ratio(a, b, mult=100):
    return mult * a / b if b else None


def resample(df: pd.DataFrame, by: str | None = None, how: str = "sum") -> pd.DataFrame:
    rule = {"Jour": "D", "Semaine": "W-MON", "Mois": "MS"}.get(GRAN, "D")
    keys = [pd.Grouper(key="day", freq=rule, label="left", closed="left")] + ([by] if by else [])
    return df.groupby(keys)["value"].agg(how).reset_index()


def period_bounds(preset: str, custom, last_day: date, compare: str):
    if preset == "Personnalisée" and custom and len(custom) == 2:
        start, end = custom
    elif preset == "Ce mois-ci":
        start, end = last_day.replace(day=1), last_day
    elif preset == "Mois dernier":
        end = last_day.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    elif preset == "Cette année":
        start, end = last_day.replace(month=1, day=1), last_day
    else:
        days = {"7 derniers jours": 7, "14 derniers jours": 14, "28 derniers jours": 28, "30 derniers jours": 30,
                "90 derniers jours": 90, "12 derniers mois": 365}[preset]
        end, start = last_day, last_day - timedelta(days=days - 1)
    length = (end - start).days + 1
    if compare == "Même période l'an dernier":
        pstart, pend = pd.Timestamp(start) - pd.DateOffset(years=1), pd.Timestamp(end) - pd.DateOffset(years=1)
    else:
        pstart, pend = pd.Timestamp(start - timedelta(days=length)), pd.Timestamp(start - timedelta(days=1))
    return pd.Timestamp(start), pd.Timestamp(end), pstart, pend


def fmt_period(a: pd.Timestamp, b: pd.Timestamp) -> str:
    return f"{brand.day(a.date(), a.year != b.year)} – {brand.day(b.date(), True)}"


# ------------------------------------------------------------------ composants visuels
FONT = 'Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'


def style(fig, height=320, money=False, percent=False, legend=True):
    fig.update_layout(
        height=height, margin=dict(l=20, r=20, t=30 if legend else 8, b=4), font=dict(family=FONT, size=12, color="#6B7280"),
        legend=dict(orientation="h", y=1.1, x=0, title=None, font=dict(size=12)), showlegend=legend,
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        hoverlabel=dict(font_family=FONT, bgcolor="rgba(255,255,255,0.96)", bordercolor="#DFE6EF", font_color="#0F0F0F"),
        bargap=0.35, hovermode="x unified", separators=", ",
    )
    fig.update_traces(selector=dict(type="bar"), marker_cornerradius=4, marker_line_width=0)
    fig.update_traces(selector=dict(type="scatter"), line_width=2.2, marker_size=4)
    fig.update_xaxes(title=None, automargin=True, showgrid=False, showline=False, tickformat="%d/%m", hoverformat="%d/%m/%Y", ticks="")
    fig.update_yaxes(title=None, automargin=True, tickprefix="\u2002", gridcolor="#EEF2F7", zeroline=False, rangemode="tozero", nticks=5,
                     ticksuffix=" %" if percent else (" €" if money else ""), separatethousands=True)
    return fig


def donut(df: pd.DataFrame, names: str, values: str, colors: dict | None = None, height=320, center: str = ""):
    df = df[df[values] > 0]
    fig = go.Figure(go.Pie(
        labels=df[names], values=df[values], hole=0.62, sort=True, direction="clockwise",
        marker=dict(colors=[(colors or {}).get(n) or SEQ[i % len(SEQ)] for i, n in enumerate(df[names])], line=dict(color="white", width=2)),
        textinfo="percent", textposition="inside", insidetextorientation="horizontal", textfont=dict(color="white", size=12),
        hovertemplate="<b>%{label}</b><br>%{value:,.0f} · %{percent:.1%}<extra></extra>",
    ))
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=10, b=40), showlegend=True, font=dict(family=FONT, size=12, color="#6B7280"),
                      legend=dict(orientation="h", x=0.5, xanchor="center", y=-0.04, yanchor="top", font=dict(size=12)), paper_bgcolor="rgba(0,0,0,0)", separators=", ",
                      annotations=[dict(text=center, x=0.5, y=0.5, showarrow=False, font=dict(size=20, color="#0F0F0F", family=FONT))] if center else [])
    fig.update_traces(texttemplate=[("%{percent:.0%}" if v / max(df[values].sum(), 1) >= 0.05 else "") for v in df[values]])
    return fig


def numeric(df: pd.DataFrame) -> pd.DataFrame:
    """Colonnes chiffrées en float (les cellules vides s'affichent alors vides, pas « None »)."""
    for c in df.columns:
        if df[c].dtype == object:
            conv = pd.to_numeric(df[c], errors="coerce")
            if conv.notna().sum() == df[c].notna().sum():
                df[c] = conv.astype(float)
    return df


def dash(df: pd.DataFrame, formats: dict) -> pd.DataFrame:
    """Met en forme des colonnes en texte ; les valeurs absentes deviennent « — »."""
    for c, fn in formats.items():
        if c in df:
            df[c] = [fn(v) if pd.notna(v) else "—" for v in df[c]]
    return df


def fam_label(f):
    return FAMILY_LABEL.get(f, f)


def delta_html(cur, prev, good_up=True, points=False):
    if not COMPARE_ON:
        return ""
    d = brand.delta(cur, prev, good_up=good_up, points=points)
    if not d:
        return '<span class="fl-delta flat">—</span>'
    arrow = "" if d["tone"] == "flat" else ("↑ " if d["text"].startswith("+") else "↓ ")
    return f'<span class="fl-delta {d["tone"]}">{arrow}{esc(d["text"])}</span>'


def kpi_cols(n: int) -> int:
    """Colonnes de la grille : une ligne jusqu'à 6 cartes, au-delà 2 lignes (5 cartes maximum par ligne)."""
    return n if n <= 6 else min(5, -(-n // 2))


def kpi_cards(items: list[dict], hero: bool = False, hero_label: str | None = None):
    """items : {titre, valeur, cur, prev, good_up, points, aide}. hero=True : bandeau des chiffres clés en tête de page."""
    cells = []
    for it in items:
        sub = it.get("aide") or ""
        cells.append(
            f'<div class="fl-kpi"><div class="t">{esc(it["titre"])}</div><div class="v">{esc(it["valeur"])}</div>'
            + (f'<div class="d">{delta_html(it.get("cur"), it.get("prev"), it.get("good_up", True), it.get("points", False))}'
               f'{"<span class=cmp>" + esc(COMPARE_TXT) + "</span>" if COMPARE_ON and it.get("cur") is not None else ""}</div>'
               if "cur" in it else "")
            + (f'<div class="s">{esc(sub)}</div>' if sub else "") + "</div>")
    if hero:
        st.markdown(f'<div class="fl-hero"><div class="fl-hero-label">{esc(hero_label or "Chiffres clés · " + fmt_period(start, end))}</div>'
                    f'<div class="fl-kpis" style="--n:{kpi_cols(len(cells))}">{"".join(cells)}</div></div>', unsafe_allow_html=True)
    else:
        st.markdown(f'<div class="fl-kpis" style="--n:{kpi_cols(len(cells))}">{"".join(cells)}</div>', unsafe_allow_html=True)


SEC = {"n": 0, "color": "#4361EE", "flat": False}  # numérotation des sections de la page en cours


SECTION_ICONS = {  # début du titre -> pictogramme Material
    "Alertes": "notifications_active", "Questions": "forum", "Répartition": "donut_large", "GEO": "auto_awesome",
    "Détail": "table_rows", "Dépenses": "euro", "D'où viennent": "travel_explore", "Comportement": "mouse",
    "Sites référents": "link", "Origine des inscriptions": "person_add", "Performance": "leaderboard", "Démos": "event_available",
    "Origine des clients": "savings", "Conversion par canal": "conversion_path", "Comptes à traiter": "assignment_ind",
    "Évolution du taux": "trending_up", "Historique": "history", "Concurrents": "groups", "Choisir": "tune",
    "Évolution": "show_chart", "Tableau": "table_chart", "État des données": "database", "Enregistrement": "lock",
    "Objectifs": "flag", "Rythme": "speed", "Réglages par annuaire": "menu_book", "Événements": "campaign",
    "Veille": "radar", "Sujets classés": "leaderboard",
}


def section_icon(title: str) -> str:
    return next((v for k, v in sorted(SECTION_ICONS.items(), key=lambda kv: -len(kv[0])) if title.startswith(k)), "label")


def section(title: str, caption: str | None = None, numbered: bool = True, icon: str | None = None):
    """Titre de section : pictogramme et numéro dans la couleur de l'étape, filet de séparation, sous-titre."""
    num, cls = "", "fl-section"
    if SEC["flat"]:  # première section d'un onglet : pas de filet juste sous les onglets
        cls += " first"
        SEC["flat"] = False
    ico = ""  # comme l'app Appels : titre de section simple, sans pictogramme
    if numbered:
        SEC["n"] += 1  # compteur conservé (non affiché)
    st.markdown(f'<div class="{cls}" style="--c:{SEC["color"]}">{ico}<div><h3>{num}{esc(title)}</h3>' + (f"<p>{esc(caption)}</p>" if caption else "")
                + "</div></div>", unsafe_allow_html=True)


# ------------------------------------------------------------------ tableaux (HTML, charte FLUGIA)
# Les tableaux Streamlit (st.dataframe) dessinent eux-mêmes survol et sélection, hors de la charte et parfois illisibles :
# les tableaux en lecture seule sont rendus en HTML, avec les couleurs de l'app.
def _fmt_num(v, fmt: str | None) -> str:
    if fmt in (None, "", "localized", "compact", "plain"):
        if fmt == "compact" and abs(v) >= 1000:
            for div, suf in ((1e9, " Md"), (1e6, " M"), (1e3, " k")):
                if abs(v) >= div:
                    return brand.num(v / div, 1).replace(",0", "") + suf
        return brand.num(v, None if fmt != "plain" else 0)
    if fmt in ("dollar", "euro", "accounting"):
        return brand.num(v, 2) + " €"
    if fmt == "percent":
        return brand.num(v * 100, 1) + " %"
    if fmt == ",d":
        return brand.num(v, 0)
    m = re.match(r"^(.*?)%([+]?)(?:\.(\d+))?([dfi])(.*)$", fmt)
    if not m:
        return brand.num(v)
    pre, plus, dec, kind, post = m.groups()
    dec = 0 if kind in "di" else int(dec or 6)
    out = brand.num(round(v, dec) if dec else round(v), dec)
    if plus and v > 0:
        out = "+" + out
    return (pre + out + post).replace("%%", "%")


def _fmt_date(v, fmt: str | None) -> str:
    t = pd.to_datetime(v, errors="coerce", utc=True)
    if pd.isna(t):
        return esc(str(v))
    t = t.tz_convert("Europe/Brussels")
    if not fmt or fmt in ("localized", "DD/MM/YYYY"):
        return t.strftime("%d/%m/%Y")
    if "%" in fmt:
        return t.strftime(fmt)
    return t.strftime(fmt.replace("DD", "%d").replace("MM", "%m").replace("YYYY", "%Y").replace("HH", "%H").replace("mm", "%M"))


def _cell(v, cfg: dict | None) -> tuple[str, str]:
    """(HTML, classe) d'une cellule selon la configuration de colonne Streamlit."""
    tc = (cfg or {}).get("type_config") or {}
    kind = tc.get("type")
    if v is None or (not isinstance(v, (list, dict, str)) and pd.isna(v)):
        return ("—", "num" if kind in ("number", "progress") else "")
    if kind == "link":
        url = str(v)
        txt = tc.get("display_text") or url
        if txt and "(" in txt and re.search(r"\((.+)\)", txt):  # display_text en expression régulière
            mm = re.search(txt, url)
            txt = mm.group(1) if mm else url
        return (f'<a href="{esc(url)}" target="_blank" rel="noopener">{esc(short(txt, 60))}</a>', "")
    if kind == "checkbox" or isinstance(v, (bool,)):
        return ("✓" if bool(v) else "", "ctr")
    if kind in ("date", "datetime"):
        return (_fmt_date(v, tc.get("format")), "")
    if isinstance(v, (int, float)) and not isinstance(v, bool) or kind in ("number", "progress"):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return (esc(str(v)), "")
        txt = _fmt_num(x, tc.get("format"))
        if kind == "progress":
            lo, hi = float(tc.get("min_value") or 0), float(tc.get("max_value") or 1)
            w = 0 if hi == lo else max(0.0, min(1.0, (x - lo) / (hi - lo))) * 100
            return (f'<span class="fl-tbar"><i style="width:{w:.0f}%"></i></span><span class="v">{esc(txt)}</span>', "num prog")
        return (esc(txt), "num")
    if isinstance(v, (list, tuple)):
        v = ", ".join(map(str, v))
    if isinstance(v, (pd.Timestamp, datetime)):
        return (_fmt_date(v, None), "")
    return (esc(str(v)), "")


def fl_table(data, column_config: dict | None = None, column_order=None, height: int | None = None, hide_index: bool = True,
             **_ignored):
    """Remplace st.dataframe (lecture seule) : même configuration de colonnes, rendu HTML aux couleurs de l'app."""
    df = data if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    if not hide_index:
        df = df.reset_index()
    cfg = dict(column_config or {})
    cols = [c for c in (column_order or df.columns) if c in df.columns and cfg.get(c, "") is not None]
    if df.empty:
        st.markdown('<div class="fl-empty">Aucune ligne.</div>', unsafe_allow_html=True)
        return
    heads, specs = [], []
    for c in cols:
        cc = cfg.get(c)
        cc = {"label": cc} if isinstance(cc, str) else (cc or {})
        tc = cc.get("type_config") or {}
        numeric = tc.get("type") in ("number", "progress") or (tc.get("type") is None and pd.api.types.is_numeric_dtype(df[c])
                                                               and not pd.api.types.is_bool_dtype(df[c]))
        tip = f' title="{esc(cc["help"])}"' if cc.get("help") else ""
        heads.append(f'<th class="{"num" if numeric else ""}"{tip}>{esc(cc.get("label") or str(c))}</th>')
        specs.append((c, cc))
    rows = []
    for rec in df[cols].to_dict("records"):
        tds = []
        for c, cc in specs:
            html_, cls = _cell(rec[c], cc)
            tds.append(f'<td class="{cls}">{html_}</td>')
        rows.append("<tr>" + "".join(tds) + "</tr>")
    style = f' style="max-height:{int(height)}px"' if height else ""
    st.markdown(f'<div class="fl-table"{style}><table><thead><tr>{"".join(heads)}</tr></thead><tbody>{"".join(rows)}</tbody>'
                "</table></div>", unsafe_allow_html=True)


def fl_card(title: str = "", body: str = "", tags=(), kv=(), foot: str = "", ident: str = "", bullets=(), todo: str = "",
            title_html: str = "") -> str:
    """Carte de contenu lisible : pastilles, titre, texte, lignes « libellé : valeur », liste, « À faire », pied discret.
    tags : (texte, couleur) ; couleur None = pastille neutre. kv : (libellé, valeur)."""
    tg = "".join(f'<span class="tag" style="--c:{c}">{esc(t[:1].upper() + t[1:])}</span>' if c else
                 f'<span class="tag n">{esc(t[:1].upper() + t[1:])}</span>' for t, c in tags if t)
    top = (f'<div class="top">{tg}' + (f'<span class="id">{esc(ident)}</span>' if ident else "") + "</div>") if (tg or ident) else ""
    ttl = f'<div class="ttl">{title_html or esc(title)}</div>' if (title or title_html) else ""
    bod = f"<p>{esc(body)}</p>" if body else ""
    lst = ("<ul>" + "".join(f"<li>{esc(b)}</li>" for b in bullets if b) + "</ul>") if bullets else ""
    rows = [(k, v) for k, v in kv if v not in (None, "")]
    dl = ("<dl>" + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in rows) + "</dl>") if rows else ""
    td = f'<div class="todo"><b>À faire</b>{esc(todo)}</div>' if todo else ""
    ft = f'<div class="cat">{esc(foot)}</div>' if foot else ""
    return f'<div class="fl-check fl-ic">{top}{ttl}{bod}{lst}{dl}{td}{ft}</div>'


def as_items(items, key: str = "titre") -> list[dict]:
    """Liste rédigée par Claude : garde les objets, transforme une phrase seule en {key: phrase}, ignore le reste."""
    items = _pubs().coerce_items(items)
    if isinstance(items, (str, dict)):
        items = [items]
    out = []
    for x in items or []:
        if isinstance(x, dict):
            out.append(x)
        elif isinstance(x, str) and x.strip():
            out.append({key: x.strip()})
    return out


ISSUE_STYLE = {"error": ("error", "#C62F30"), "warn": ("warning", "#B87700"), "info": ("info", "#4361EE")}


def fl_issue(title: str, impact: str = "", todo: str = "", details=None, level: str = "error", target=None) -> None:
    """Design type d'un problème technique : ce qui ne marche pas (titre), ce que ça change (impact), quoi faire,
    et le message technique replié sous « Détails techniques ». details : texte, liste de textes ou exception."""
    icon, color = ISSUE_STYLE.get(level, ISSUE_STYLE["error"])
    if isinstance(details, BaseException):
        details = f"{type(details).__name__} : {details}"
    items = [str(d) for d in (details if isinstance(details, (list, tuple)) else [details]) if d]
    det = ("<details><summary>Détails techniques</summary>"
           + ("<ul>" + "".join(f"<li><code>{esc(d[:600])}</code></li>" for d in items) + "</ul>" if len(items) > 1
              else f"<code>{esc(items[0][:900])}</code>") + "</details>") if items else ""
    (target or st).markdown(
        f'<div class="fl-issue" style="--c:{color}"><span class="ico material-symbols-rounded">{icon}</span><div class="b">'
        f'<b>{esc(title)}</b>' + (f"<p>{esc(impact)}</p>" if impact else "") + (f'<p class="todo">{esc(todo)}</p>' if todo else "")
        + f"{det}</div></div>", unsafe_allow_html=True)


def as_list(v) -> list:
    return v if isinstance(v, list) else [v] if v else []


def fl_cards(cards, min_w: int = 300, title: str = "", hint: str = "") -> str:
    """Grille de cartes (fl_card) avec un petit titre de groupe facultatif."""
    head = (f'<div class="fl-ckhead">{esc(title)}</div>' if title else "") + (f'<div class="fl-ckhint">{esc(hint)}</div>' if hint else "")
    return (f'{head}<div class="fl-ckgrid" style="grid-template-columns:repeat(auto-fill,minmax(min({min_w}px,100%),1fr))">'
            + "".join(cards) + "</div>")


def empty(msg: str):
    st.markdown(f'<div class="fl-empty">{esc(msg)}</div>', unsafe_allow_html=True)


def page_header(stage: str, title: str, question: str, sup: str | None = None, cta: tuple | None = None):
    """En-tête comme l'app Appels : sur-titre gris (étape · période), titre gras, question en gris.
    cta = (page, libellé, icône) remplace le bouton « alertes à traiter » en haut à droite."""
    color = STAGE_COLORS.get(stage, C["cta"])
    SEC.update(n=0, color=color)
    left, right = (HEAD, None) if cta == "none" else HEAD.columns([5, 1.6], vertical_alignment="center", gap="medium")
    when = sup if sup is not None else fmt_period(start, end)
    left.markdown(f'<div class="fl-head"><div><div class="sup">{esc(question)}' + (f' · {esc(when)}' if when else "")
                  + f'</div><h1>{esc(title)}</h1></div></div>', unsafe_allow_html=True)
    if cta == "none":  # pas de bouton en haut à droite (pages Relations presse : barre d'étapes à la place)
        return
    with right.container(key="fl_cta"):  # bouton phare en haut à droite : alertes à traiter -> Vue d'ensemble
        if cta:
            st.page_link(cta[0], label=cta[1], icon=cta[2])
            return
        try:
            n = len(active_alerts()[0])
            lbl = f"{n} alerte{'s' if n > 1 else ''} à traiter" if n else "Aucune alerte à traiter"
        except Exception:  # noqa: BLE001
            lbl = "Alertes"
        st.page_link(PG_HOME, label=lbl, icon=":material/notifications:")


# ------------------------------------------------------------------ apparence (même système visuel que l'app Appels FLUGIA)
st.logo(str(ROOT / "assets" / "logo-flugia.svg"), size="large")
st.markdown(
    f"""<style>
    /* =========================================================================
       Système visuel FLUGIA — repris de l'app Appels (app-cold-call)
       - fond gris-bleu très clair, surfaces blanches à bordure fine, sans ombre
       - cartes arrondies (18 px), boutons en pilule, une seule couleur d'action (#4361EE)
       - dégradé du logo (#4361EE → #4CC9F0) réservé aux éléments phares
       - police Inter, titres serrés, libellés en petites capitales grises
       ========================================================================= */
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
    :root {{
        --ink: #0F0F0F; --ink-2: #3F3F3F; --muted: #6B7280;
        --line: #DFE6EF; --soft: #EEF2F7; --softer: #F6F8FB; --surface: #FFFFFF;
        --cta: {C['cta']}; --deep: {C['deep']}; --main: {C['main']}; --cyan: {C['cyan']};
        --cta-ring: rgba(67,97,238,0.18);
        --good: #0A7D1E; --good-bg: #E7F6EA; --bad: #C62F30; --bad-bg: #FDEDED; --warn: #B87700; --warn-bg: #FFF4DC;
        --grad: linear-gradient(90deg, #4361EE 0%, #4CC9F0 100%);
        --r-card: 18px; --r-md: 14px; --r-sm: 12px;
        --font: {FONT};
    }}
    html, body, .stApp, .stApp p, .stApp label, .stApp input, .stApp textarea, .stApp button, .stApp h1, .stApp h2, .stApp h3,
    div[data-testid="stMarkdownContainer"] {{ font-family: var(--font); -webkit-font-smoothing: antialiased; font-feature-settings: "cv11", "ss01"; }}
    [data-testid="stHeaderActionElements"], .stMarkdown h1 > a, .stMarkdown h2 > a, .stMarkdown h3 > a,
    [data-testid="stMarkdownContainer"] h1 > span > a, [data-testid="stMarkdownContainer"] h3 > span > a {{ display: none !important; }}
    [data-testid="stIconMaterial"], .material-symbols-rounded {{ font-family: "Material Symbols Rounded" !important; }}
    .stApp {{ color: var(--ink); background: var(--softer); font-size: .9375rem; }}
    .stApp p, .stApp li {{ line-height: 1.5; }}
    .block-container {{ padding: 2rem 2.5rem 4rem; max-width: 1232px; }}
    .stApp [data-testid="stVerticalBlock"] {{ gap: 16px; }}
    /* Streamlit place une marge négative (-16 px) sous chaque bloc de texte : elle annule l'espacement entre les blocs
       et colle les titres de section, légendes et cadres à ce qui suit. On la neutralise partout. */
    .stMain [data-testid="stMarkdownContainer"], .stMain [data-testid="stCaptionContainer"] {{ margin-bottom: 0 !important; }}
    .stMain [data-testid="stMarkdownContainer"] > :last-child, .stMain [data-testid="stMarkdownContainer"] p:last-child {{ margin-bottom: 0; }}
    /* Boutons en pilule (sélecteurs « Afficher », « Langue », filtres) : un vrai écart entre chaque choix */
    .stMain [data-testid="stButtonGroup"] div:has(> button) {{ gap: 8px !important; flex-wrap: wrap; }}
    [data-testid="stCaptionContainer"], .stCaption {{ color: var(--muted) !important; font-size: .8125rem; }}

    /* Barre supérieure : invisible (le menu latéral porte la navigation) */
    header[data-testid="stHeader"] {{ background: transparent !important; height: 0; }}
    [data-testid="stToolbarActions"], [data-testid="stMainMenu"], [data-testid="stAppDeployButton"],
    [data-testid="stStatusWidget"], [data-testid="stDecoration"], #MainMenu, .stAppDeployButton {{ display: none !important; }}

    /* ---------- Menu latéral : blanc, bordure fine, liens arrondis ---------- */
    section[data-testid="stSidebar"] {{ background: var(--surface) !important; border-right: 1px solid var(--line); width: 272px !important; min-width: 272px !important; }}
    section[data-testid="stSidebar"] > div {{ background: var(--surface) !important; }}
    [data-testid="stSidebarHeader"] {{ padding: 20px 16px 12px 20px !important; margin-bottom: 0 !important; height: auto !important; }}
    [data-testid="stSidebarContent"] {{ padding: 0 !important; }}
    img[data-testid="stSidebarLogo"] {{ height: 24px !important; width: auto !important; max-width: 140px; }}
    [data-testid="stSidebarHeader"] {{ position: relative; }}
    [data-testid="stSidebarHeader"] :is(a, div, button):has(> img[data-testid="stSidebarLogo"]) {{
        display: inline-flex !important; align-items: center; gap: 8px; text-decoration: none; }}
    [data-testid="stSidebarHeader"] :is(a, div, button):has(> img[data-testid="stSidebarLogo"])::after {{ content: "Pilotage"; display: inline-flex; align-items: center;
        border-radius: 999px; padding: 2px 10px; font-size: .75rem; font-weight: 600; line-height: 1.4; color: var(--cta); background: var(--soft); }}
    [data-testid="stSidebarHeader"] > div:first-child {{ display: flex; align-items: center; flex: 1; gap: 8px; padding-right: 8px; }}
    [data-testid="stSidebarHeader"] > div:first-child > div, [data-testid="stSidebarHeader"] div:has(> img[data-testid="stSidebarLogo"]) {{
        width: max-content !important; flex: none !important; min-width: max-content !important; max-width: none !important; }}
    [data-testid="stSidebarUserContent"] {{ padding: 4px 16px 20px !important; flex: 1; display: flex; flex-direction: column; }}
    [data-testid="stSidebarUserContent"] > div, [data-testid="stSidebarUserContent"] > div > [data-testid="stVerticalBlock"] {{ flex: 1; display: flex; flex-direction: column; }}
    [data-testid="stSidebarContent"] {{ display: flex; flex-direction: column; }}
    section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{ gap: 4px; }}
    .fl-space {{ border-radius: var(--r-sm); background: var(--softer); padding: 12px 14px; font-size: .875rem; font-weight: 600; color: var(--ink); margin: 4px 0 18px; }}
    .fl-space small {{ display: block; font-size: .75rem; font-weight: 500; color: var(--muted); margin-top: 1px; }}
    /* Liens du menu */
    section[data-testid="stSidebar"] [data-testid="stPageLink"] a {{ border-radius: var(--r-sm); padding: 8px 12px; margin: 0; gap: 12px;
        transition: background-color 150ms ease, color 150ms ease; }}
    section[data-testid="stSidebar"] [data-testid="stPageLink"] a p, section[data-testid="stSidebar"] [data-testid="stPageLink"] a span {{
        font-size: .875rem !important; font-weight: 500; color: var(--ink-2) !important; }}
    section[data-testid="stSidebar"] [data-testid="stPageLink"] a [data-testid="stIconMaterial"] {{ font-size: 18px; color: var(--ink-2) !important; }}
    section[data-testid="stSidebar"] [data-testid="stPageLink"] a:hover {{ background: var(--softer) !important; }}
    section[data-testid="stSidebar"] [data-testid="stPageLink"] a {{ background: transparent !important; }}
    section[data-testid="stSidebar"] .st-key-fl_nav_on [data-testid="stPageLink"] a {{ background: var(--soft) !important; }}
    section[data-testid="stSidebar"] .st-key-fl_nav_on [data-testid="stPageLink"] a *,
    section[data-testid="stSidebar"] .st-key-fl_nav_on [data-testid="stPageLink"] a [data-testid="stIconMaterial"] {{ color: var(--cta) !important; }}
    /* Sections du menu avec sous-menu (dépliables) */
    section[data-testid="stSidebar"] [data-testid="stExpander"] details {{ border: 0 !important; background: transparent !important; border-radius: var(--r-sm) !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary {{ padding: 9px 12px !important; border-radius: var(--r-sm); min-height: 0;
        transition: background-color 150ms ease; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary {{ background: transparent !important; border: 0 !important; display: flex; align-items: center; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary > span {{ flex: 1; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary::after {{ content: "expand_more"; font-family: "Material Symbols Rounded";
        font-size: 18px; color: var(--muted); transition: transform 150ms ease; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary::after {{ transform: rotate(180deg); }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary::-webkit-details-marker {{ display: none; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary:hover {{ background: var(--softer) !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpanderDetails"] {{ border: 0 !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] details > div {{ border: 0 !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary p, section[data-testid="stSidebar"] [data-testid="stExpander"] summary span {{
        font-size: .875rem !important; font-weight: 500 !important; color: var(--ink-2) !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary p {{ color: var(--ink) !important; font-weight: 600 !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary [data-testid="stIconMaterial"] {{ font-size: 18px; color: var(--ink-2) !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] {{ margin: 0; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary {{ height: auto !important; line-height: 1.25; padding: 8px 12px !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary * {{ line-height: 1.25 !important; margin: 0 !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpanderDetails"] {{ padding: 2px 0 6px 18px !important; }}
    section[data-testid="stSidebar"] [data-testid="stExpanderDetails"] > div {{ border-left: 0; padding-left: 0; }}
    section[data-testid="stSidebar"] [data-testid="stExpanderDetails"] [data-testid="stPageLink"] a {{ padding: 7px 12px; }}

    /* Bas du menu */
    div[data-testid="stLayoutWrapper"]:has(> .st-key-fl_side_bottom) {{ margin-top: auto; padding-top: 16px; }}
    .st-key-fl_side_bottom {{ gap: 8px !important; }}
    .st-key-fl_side_bottom [data-testid="stMarkdownContainer"] {{ margin-bottom: 0 !important; }}
    .st-key-fl_side_bottom .stElementContainer {{ height: auto !important; }}
    .fl-side-card {{ display: block; border: 1px solid var(--line); border-radius: var(--r-sm); padding: 14px 16px; margin-bottom: 4px; color: var(--ink); text-decoration: none; }}
    .fl-side-card .row {{ display: flex; justify-content: space-between; font-size: .75rem; font-weight: 600; }}
    .fl-side-card .row span:last-child {{ color: var(--muted); }}
    .fl-side-card .track {{ margin-top: 8px; height: 6px; border-radius: 999px; background: var(--soft); overflow: hidden; }}
    .fl-side-card .track i {{ display: block; height: 100%; border-radius: 999px; background: var(--grad); }}
    .fl-src-card {{ background: var(--surface); max-width: 420px; margin: 4px 0 8px; }}
    .fl-side-card small {{ display: block; margin-top: 6px; font-size: .75rem; color: var(--muted); }}
    .fl-jobs {{ padding: 14px 0 4px; }}
    .fl-jobs-title {{ margin: 0 4px 8px; font-size: .6875rem; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }}
    .fl-job {{ display: flex; gap: 10px; align-items: flex-start; padding: 8px 10px; margin-bottom: 4px; border: 1px solid var(--line);
               border-radius: var(--r-sm); background: var(--soft); }}
    .fl-job b {{ display: block; font-size: .8125rem; font-weight: 600; line-height: 1.3; }}
    .fl-job small {{ display: block; font-size: .72rem; color: var(--muted); line-height: 1.35; margin-top: 2px; }}
    .fl-job .dot, .fl-job-live .dot {{ flex: none; width: 8px; height: 8px; margin-top: 6px; border-radius: 50%; background: {C["cta"]};
               animation: fl-pulse 1.2s ease-in-out infinite; }}
    .fl-job-live {{ display: flex; gap: 10px; align-items: center; }}
    .fl-job-live .dot {{ margin-top: 0; }}
    .fl-job-live .t {{ margin-left: auto; font-size: .75rem; color: var(--muted); font-variant-numeric: tabular-nums; }}
    @keyframes fl-pulse {{ 0%, 100% {{ opacity: 1; transform: scale(1); }} 50% {{ opacity: .35; transform: scale(.8); }} }}
    .fl-user {{ display: flex; align-items: center; gap: 12px; border-top: 1px solid var(--line); padding-top: 12px; margin-top: 8px; }}
    .fl-user .av {{ flex: none; width: 36px; height: 36px; border-radius: 50%; display: grid; place-items: center; background: var(--soft);
        color: var(--cta); font-size: .75rem; font-weight: 700; }}
    .fl-user .who {{ min-width: 0; }}
    .fl-user .who b {{ display: block; font-size: .875rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
    .fl-user .who span {{ display: block; font-size: .75rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}

    /* ---------- Barre de filtres : carte blanche, comme le bloc « Agendas » ---------- */
    div:has(> .st-key-fl_toolbar), .st-key-fl_toolbar {{ position: sticky; top: 8px; z-index: 50; }}
    .st-key-fl_toolbar {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 18px 24px 20px;
        margin: 0 0 8px; box-shadow: 0 6px 18px -14px rgba(15,15,15,0.18); }}
    .fl-filterlabel {{ font-size: .75rem; font-weight: 600; color: var(--ink-2); margin: 0 0 6px 2px; }}
    div[data-testid="stPopover"] button, div[data-testid="stPopoverButton"] {{ border-radius: var(--r-sm) !important; border: 1px solid var(--line) !important;
        background: var(--surface) !important; color: var(--ink) !important; font-weight: 500; min-height: 40px; justify-content: space-between;
        box-shadow: none !important; transition: border-color 150ms ease; }}
    div[data-testid="stPopover"] button:hover {{ border-color: var(--cta) !important; }}
    div[data-testid="stPopoverBody"] {{ border-radius: var(--r-md); border: 1px solid var(--line); box-shadow: 0 12px 32px -12px rgba(15,15,15,0.18); }}

    /* ---------- Boutons : pilules ---------- */
    .stButton button, .stFormSubmitButton button, .stDownloadButton button {{ transition: background-color 150ms ease, border-color 150ms ease, color 150ms ease; }}
    .stButton button[kind="primary"], .stFormSubmitButton button {{ border-radius: 999px !important; background: var(--cta) !important; color: #fff !important;
        border: 0 !important; font-weight: 600; padding: 0 20px; min-height: 40px; }}
    .stButton button[kind="primary"]:hover, .stFormSubmitButton button:hover {{ background: var(--deep) !important; }}
    .stButton button[kind="secondary"], .stDownloadButton button {{ border-radius: 999px !important; border: 1px solid var(--line) !important;
        color: var(--ink) !important; background: var(--surface) !important; font-weight: 600; min-height: 40px; }}
    .stButton button[kind="secondary"]:hover, .stDownloadButton button:hover {{ border-color: var(--cta) !important; color: var(--cta) !important; }}
    .stButton button[kind="secondary"]:hover * {{ color: var(--cta) !important; }}
    .stButton button[kind="tertiary"] {{ color: var(--cta) !important; font-weight: 600; }}
    div[data-baseweb="select"] > div, div[data-baseweb="input"] > div, div[data-testid="stDateInput"] > div > div,
    div[data-testid="stNumberInputContainer"], div[data-baseweb="textarea"] {{ border-radius: var(--r-sm) !important; border-color: var(--line) !important; background: var(--surface) !important; }}
    [data-testid="stSelectbox"] [data-baseweb="select"] > div, [data-testid="stSelectbox"] [data-baseweb="select"] div {{ background-color: var(--surface) !important; }}
    div[data-baseweb="select"] > div:focus-within, div[data-baseweb="input"] > div:focus-within {{ border-color: var(--cta) !important;
        box-shadow: 0 0 0 3px var(--cta-ring) !important; }}
    div[data-baseweb="popover"] ul {{ border-radius: var(--r-sm); }}
    .stMain [data-testid="stWidgetLabel"] p {{ font-size: .8rem !important; font-weight: 600 !important; color: var(--ink-2) !important; }}
    div[data-baseweb="textarea"] textarea, div[data-baseweb="input"] input {{ background: var(--surface) !important; }}
    [data-testid="InputInstructions"] {{ display: none !important; }}  /* « Press Enter to submit form » (en anglais) */
    .stCheckbox label span[role="checkbox"], [data-baseweb="checkbox"] > span {{ border-radius: 6px !important; }}

    /* ---------- Onglets : soulignés, comme l'app Appels ---------- */
    .stTabs [role="tablist"] {{ gap: 24px; display: flex; overflow-x: auto; background: transparent; border: 0; border-bottom: 1px solid var(--line);
        border-radius: 0; padding: 0; margin-bottom: 16px; box-shadow: none; }}
    .stTabs [role="tablist"]::after, .stTabs [role="tablist"]::before {{ display: none !important; }}
    .stTabs [data-testid="stTab"], .stTabs [role="tab"] {{ padding: 0 0 10px; height: auto; min-height: 0; border-radius: 0; color: var(--muted);
        background: transparent !important; border: 0; border-bottom: 2px solid transparent; margin-bottom: -1px; transition: color 150ms ease, border-color 150ms ease; white-space: nowrap; }}
    .stTabs [role="tab"] p {{ font-size: .875rem !important; font-weight: 600; margin: 0; color: inherit; }}
    .stTabs [role="tab"]:hover {{ color: var(--ink); }}
    .stTabs [role="tab"][aria-selected="true"] {{ border-bottom-color: var(--cta); color: var(--cta) !important; }}
    .stTabs [role="tab"][aria-selected="true"] p {{ color: var(--cta) !important; }}
    .stTabs .react-aria-SelectionIndicator, .stTabs [data-baseweb="tab-highlight"], .stTabs [data-baseweb="tab-border"] {{ display: none !important; }}

    /* ---------- Bouton en haut à droite : pilule blanche à bordure fine (btn-ghost de l'app Appels) ---------- */
    .st-key-fl_cta {{ align-items: flex-end; }}
    .st-key-fl_cta [data-testid="stPageLink"] a {{ background: var(--surface) !important; border: 1px solid var(--line); justify-content: center; border-radius: 999px !important;
        padding: 8px 16px !important; transition: border-color 150ms ease, color 150ms ease; }}
    .st-key-fl_cta [data-testid="stPageLink"] a:hover {{ border-color: var(--cta); }}
    .stApp .st-key-fl_cta [data-testid="stPageLink"] a *, .stApp .st-key-fl_cta [data-testid="stPageLink"] a [data-testid="stIconMaterial"] {{
        color: var(--ink) !important; font-weight: 600 !important; font-size: .875rem !important; }}
    .stApp .st-key-fl_cta [data-testid="stPageLink"] a:hover * {{ color: var(--cta) !important; }}

    /* ---------- En-tête de page : sur-titre gris, titre gras serré ---------- */
    .fl-head {{ display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 16px; margin: 0 0 8px; }}
    .fl-head .sup {{ font-size: .875rem; color: var(--muted); margin-bottom: 4px; line-height: 1.4; }}
    .fl-head h1 {{ font-size: 1.5rem; font-weight: 700; color: var(--ink); letter-spacing: -0.025em; line-height: 1.15; margin: 0; padding: 0; }}
    .fl-head p {{ color: var(--muted); margin: 6px 0 0; font-size: .9375rem; line-height: 1.45; }}
    .fl-chip {{ display: inline-flex; align-items: center; gap: 6px; font-size: .75rem; font-weight: 600; padding: 3px 10px; border-radius: 999px;
        color: var(--cta); background: var(--soft); }}
    .fl-chip::before {{ content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--c, var(--cta)); }}
    .fl-status {{ font-size: .8125rem; color: var(--muted); display: flex; gap: 8px; align-items: center; justify-content: flex-end; height: 100%; }}
    .fl-dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--good); display: inline-block; }}
    .fl-dot.warn {{ background: var(--warn); }}
    .fl-dot.bad {{ background: var(--bad); }}

    /* ---------- Sections ---------- */
    .fl-section {{ display: flex; gap: 12px; align-items: center; margin: 20px 0 0; }}
    .fl-section.first {{ margin-top: 8px; }}
    .fl-section .ico {{ flex: none; width: 36px; height: 36px; border-radius: var(--r-sm); display: inline-flex; align-items: center; justify-content: center;
        font-size: 20px; color: var(--cta); background: var(--surface); border: 1px solid var(--line); }}
    .fl-section h3 {{ font-size: 1rem; font-weight: 700; color: var(--ink); letter-spacing: -0.015em; line-height: 1.25; margin: 0; padding: 0; }}
    .fl-section p {{ font-size: .8125rem; color: var(--muted); margin: 2px 0 0; line-height: 1.45; }}

    /* ---------- Cartes indicateurs (comme « Appels analysés ») ---------- */
    .fl-kpis {{ display: grid; grid-template-columns: repeat(var(--n, 4), minmax(0, 1fr)); gap: 16px; margin-bottom: 4px; }}
    @media (max-width: 1100px) {{ .fl-kpis {{ grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); }} }}
    .fl-kpi {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 22px 24px; }}
    .fl-kpi .t {{ font-size: .6875rem; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .06em; line-height: 1.35; min-height: 2.7em; }}
    .fl-kpi .v {{ font-size: 1.875rem; font-weight: 700; color: var(--ink); letter-spacing: -0.025em; line-height: 1.1; font-variant-numeric: tabular-nums;
        margin: 10px 0 8px; white-space: nowrap; }}
    .fl-kpi .d {{ font-size: .8125rem; display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }}
    .fl-kpi .s {{ font-size: .8125rem; color: var(--muted); margin-top: 6px; }}
    .cmp {{ color: var(--muted); }}
    .fl-delta {{ display: inline-flex; align-items: center; border-radius: 999px; padding: 1px 8px; font-size: .75rem; font-weight: 600; font-variant-numeric: tabular-nums; }}
    .fl-delta.good {{ color: var(--good); background: var(--good-bg); }} .fl-delta.bad {{ color: var(--bad); background: var(--bad-bg); }}
    .fl-delta.flat {{ color: var(--muted); background: var(--soft); }}
    .fl-empty {{ border: 1px dashed var(--line); border-radius: var(--r-card); padding: 22px 24px; color: var(--muted); font-size: .875rem; background: var(--surface); }}

    /* ---------- Bloc phare (premier bloc de chaque page) : carte avec liseré dégradé, comme « Prochaine étape » ---------- */
    .fl-hero, .fl-hero-panel {{ position: relative; overflow: hidden; background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card);
        padding: 32px 32px 28px; margin: 0 0 4px; }}
    .fl-hero::before, .fl-hero-panel::before {{ content: ""; position: absolute; inset: 0 0 auto 0; height: 4px; background: var(--grad); }}
    .fl-hero-label {{ display: inline-flex; align-items: center; gap: 6px; color: var(--cta); background: var(--soft); border-radius: 999px;
        padding: 4px 12px; font-size: .8125rem; font-weight: 600; margin: 0 0 20px; }}
    .fl-hero-label::before {{ content: "✦"; font-size: .8rem; }}
    .fl-hero .fl-kpis {{ gap: 0; margin: 0; }}
    .fl-hero .fl-kpi {{ background: transparent; border: 0; border-left: 1px solid var(--line); border-radius: 0; padding: 4px 24px; }}
    .fl-hero .fl-kpi:first-child {{ border-left: 0; padding-left: 0; }}
    .fl-hero .fl-kpi .v {{ font-size: clamp(1.5rem, 2.1vw, 2.125rem); }}
    @media (max-width: 1100px) {{ .fl-hero .fl-kpis {{ gap: 16px 0; }} .fl-hero .fl-kpi {{ border-left: 0; padding-left: 0; }} }}

    /* ---------- Tunnel ---------- */
    .fl-funnel {{ display: grid; grid-template-columns: minmax(0,1fr) 108px minmax(0,1fr) 108px minmax(0,1fr) 108px minmax(0,1fr); align-items: stretch; gap: 0; }}
    .fl-step {{ background: var(--softer); border: 1px solid var(--line); border-radius: var(--r-md); padding: 22px 22px 20px; position: relative; }}
    .fl-step .n {{ display: inline-flex; align-items: center; gap: 6px; font-size: .6875rem; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; }}
    .fl-step .n::before {{ content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--c, var(--cta)); }}
    .fl-step .w {{ font-size: .9375rem; color: var(--ink); font-weight: 600; margin-top: 4px; }}
    .fl-step .v {{ white-space: nowrap; font-size: clamp(1.375rem, 2.1vw, 2.125rem); font-weight: 700; color: var(--ink); letter-spacing: -0.03em; line-height: 1.1;
        margin: 10px 0 8px; font-variant-numeric: tabular-nums; }}
    .fl-step .d {{ font-size: .8125rem; min-height: 1.2em; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
    .fl-bar {{ height: 6px; background: var(--soft); border-radius: 99px; margin: 16px 0 6px; overflow: hidden; }}
    .fl-bar i {{ display: block; height: 100%; border-radius: 99px; background: var(--grad); }}
    .fl-step .o {{ font-size: .75rem; color: var(--muted); }}
    .fl-conv {{ display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 0 8px; text-align: center; gap: 4px; }}
    .fl-conv .arrow {{ width: 28px; height: 28px; border-radius: 50%; display: grid; place-items: center; background: var(--surface); border: 1px solid var(--line);
        color: var(--cta); font-size: .875rem; line-height: 1; }}
    .fl-conv b {{ font-size: 1.0625rem; color: var(--ink); font-weight: 700; font-variant-numeric: tabular-nums; }}
    .fl-conv small {{ font-size: .6875rem; color: var(--muted); line-height: 1.3; }}
    .fl-conv .fl-delta {{ font-size: .6875rem; }}
    @media (max-width: 900px) {{ .fl-funnel {{ grid-template-columns: 1fr; }} .fl-conv {{ flex-direction: row; gap: 8px; padding: 8px 0; }}
        .fl-conv .arrow {{ transform: rotate(90deg); }} }}
    .fl-focus {{ display: block; margin-top: 4px; border-radius: var(--r-md); padding: 16px 22px; background: var(--soft);
        color: var(--ink-2); font-size: .9rem; }}
    .fl-focus::before {{ content: "✦"; color: var(--cta); font-weight: 700; margin-right: 10px; }}
    .fl-focus b {{ color: var(--cta); }}

    /* ---------- Alertes ---------- */
    .fl-alert-head {{ display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 6px; }}
    .fl-alert-title {{ font-weight: 700; color: var(--ink); font-size: 1rem; letter-spacing: -0.01em; line-height: 1.35; margin: 4px 0 6px; }}
    .fl-alert-detail {{ color: var(--muted); font-size: .875rem; line-height: 1.5; margin-bottom: 14px; }}
    .fl-alert-act {{ font-size: .875rem; color: var(--ink-2); background: var(--softer); border: 1px solid var(--line); border-radius: var(--r-sm); padding: 14px 16px; line-height: 1.5; }}
    .fl-alert-act b {{ color: var(--cta); font-weight: 600; }}
    [class*="st-key-done_"] {{ margin-top: 4px; }}
    [class*="st-key-done_"] button[kind] {{ min-height: 40px !important; border-radius: 999px !important; font-weight: 600 !important;
        color: var(--ink) !important; background: var(--surface) !important; border: 1px solid var(--line) !important; box-shadow: none !important; }}
    [class*="st-key-done_"] button[kind]:hover {{ border-color: var(--cta) !important; color: var(--cta) !important; }}
    [class*="st-key-done_"] button:hover * {{ color: var(--cta) !important; }}
    [class*="st-key-done_"] button:focus-visible {{ box-shadow: 0 0 0 3px var(--cta-ring) !important; }}
    .fl-prio {{ display: inline-flex; align-items: center; font-size: .75rem; font-weight: 600; padding: 3px 10px; border-radius: 999px; color: var(--c); background: var(--b); }}
    div[data-testid="stVerticalBlockBorderWrapper"], div[data-testid="stLayoutWrapper"] > div[data-testid="stVerticalBlock"][class*="border"] {{
        border-radius: var(--r-card) !important; border-color: var(--line) !important; background: var(--surface); box-shadow: none; }}
    div[data-testid="stVerticalBlockBorderWrapper"]:has(.fl-alert-title) {{ padding: 8px 8px 4px; transition: border-color 150ms ease; }}
    div[data-testid="stVerticalBlockBorderWrapper"]:has(.fl-alert-title):hover {{ border-color: #C9D3DF !important; }}

    /* ---------- Relations presse ---------- */
    .st-key-fl_pr_toolbar {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 18px 24px 20px; margin: 8px 0 0; }}
    .fl-tag {{ display: inline-flex; align-items: center; border-radius: 999px; padding: 3px 10px; font-size: .75rem; font-weight: 600;
        color: var(--ink-2); background: var(--soft); margin: 0 6px 6px 0; }}
    .fl-tag.strong {{ color: var(--cta); background: var(--soft); }}
    .fl-tag.kw {{ color: #7B61FF; background: #F1EEFF; }}
    .fl-tag.status {{ color: #fff; background: #7B61FF; }}
    [class*="st-key-pp_pick_"] {{ margin-top: 10px; }}
    .fl-tag.media {{ color: var(--ink-2); background: var(--surface); border: 1px solid var(--line); }}
    .fl-muted {{ color: var(--muted); font-size: .8125rem; }}
    .fl-subject .head {{ display: flex; gap: 20px; align-items: flex-start; }}
    .fl-subject .score {{ flex: none; width: 72px; height: 72px; border-radius: 18px; background: var(--bg); color: var(--fg);
        display: flex; flex-direction: column; align-items: center; justify-content: center; line-height: 1; }}
    .fl-subject .score b {{ font-size: 1.625rem; font-weight: 800; letter-spacing: -0.03em; }}
    .fl-subject .score small {{ font-size: .6875rem; font-weight: 600; opacity: .75; margin-top: 3px; }}
    .fl-subject .t {{ min-width: 0; flex: 1; }}
    .fl-subject .meta {{ display: flex; flex-wrap: wrap; align-items: center; }}
    .fl-subject .lvl {{ display: inline-flex; border-radius: 999px; padding: 3px 10px; font-size: .75rem; font-weight: 700; color: var(--fg); background: var(--bg); margin: 0 6px 6px 0; }}
    .fl-subject h4 {{ font-size: 1.0625rem; font-weight: 700; letter-spacing: -0.01em; line-height: 1.35; margin: 2px 0 6px; color: var(--ink); }}
    .fl-subject p {{ font-size: .875rem; color: var(--ink-2); line-height: 1.55; margin: 0 0 8px; }}
    .fl-subject .src {{ font-size: .75rem; color: var(--muted); }}
    .fl-subject .grid {{ display: grid; grid-template-columns: 1.3fr 1fr; gap: 28px; margin-top: 18px; padding-top: 18px; border-top: 1px solid var(--line); }}
    @media (max-width: 1000px) {{ .fl-subject .grid {{ grid-template-columns: 1fr; }} }}
    .fl-subject .lbl, .fl-pos .lbl, .fl-checks .lbl {{ font-size: .6875rem; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); margin: 0 0 6px; }}
    .fl-subject .q {{ font-weight: 600; color: var(--ink); }}
    .fl-subject .grid p + .lbl, .fl-subject .grid p + div + .lbl {{ margin-top: 16px; }}
    .fl-subject .crits {{ background: var(--softer); border: 1px solid var(--line); border-radius: var(--r-md); padding: 16px 18px; }}
    .fl-subject .crit {{ display: grid; grid-template-columns: 1fr 90px 44px; gap: 10px; align-items: center; font-size: .8125rem; color: var(--ink-2); margin: 8px 0; }}
    .fl-subject .crit .bar {{ height: 6px; border-radius: 99px; background: var(--soft); overflow: hidden; }}
    .fl-subject .crit .bar i {{ display: block; height: 100%; border-radius: 99px; background: var(--grad); }}
    .fl-subject .crit b {{ text-align: right; font-variant-numeric: tabular-nums; color: var(--ink); }}
    .fl-subject .crit.bonus b {{ color: #7B61FF; }}
    .stMain div[data-testid="stVerticalBlock"][class*="st-key-pr_card_"], .stMain div[data-testid="stVerticalBlock"][class*="st-key-pp_card_"] {{
        padding: 24px 26px 18px !important; border-radius: var(--r-card) !important; border-color: var(--line) !important; background: var(--surface); gap: 16px; }}
    .fl-pos {{ height: 100%; border: 1px solid var(--line); border-radius: var(--r-card); padding: 22px 24px; background: var(--surface); margin-bottom: 4px; }}
    .fl-pos.on {{ border: 2px solid var(--cta); background: #FAFBFF; }}
    .fl-pos .top {{ display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }}
    .fl-pos .top .fl-tag {{ margin: 0; }}
    .fl-pos .n {{ font-size: .6875rem; font-weight: 700; text-transform: uppercase; letter-spacing: .08em; color: #7B61FF; margin-right: 4px; }}
    .fl-pos .chosen {{ margin-left: auto; font-size: .75rem; font-weight: 700; color: var(--cta); }}
    .fl-pos h4 {{ font-size: 1.125rem; font-weight: 800; letter-spacing: -0.015em; margin: 4px 0 6px; }}
    .fl-pos .these {{ font-size: .9375rem; font-weight: 600; color: var(--ink); line-height: 1.5; margin: 0 0 14px; }}
    .fl-pos .quote {{ font-style: italic; font-size: .9rem; color: var(--ink-2); background: var(--softer); border-left: 3px solid var(--cta);
        border-radius: 0 10px 10px 0; padding: 12px 16px; margin: 0 0 16px; line-height: 1.5; }}
    .fl-pos ul {{ margin: 0 0 14px; padding-left: 18px; }}
    .fl-pos li {{ font-size: .875rem; color: var(--ink-2); line-height: 1.5; margin-bottom: 4px; }}
    .fl-pos ul.obj li {{ color: var(--muted); }}
    .fl-pos .tp {{ font-weight: 700; font-size: .9rem; margin: 0 0 14px; }}
    .fl-pos .risk {{ font-size: .8125rem; color: var(--muted); margin: 0 0 12px; }}
    .fl-checks {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 20px 22px; }}
    .fl-checks ul {{ list-style: none; margin: 0; padding: 0; }}
    .fl-checks li {{ display: flex; gap: 10px; align-items: flex-start; font-size: .875rem; color: var(--ink-2); line-height: 1.45; margin: 0 0 10px; }}
    .fl-checks li span {{ flex: none; width: 20px; height: 20px; border-radius: 50%; display: grid; place-items: center; font-size: .7rem; font-weight: 800; }}
    .fl-checks li.ok span {{ color: var(--good); background: var(--good-bg); }}
    .fl-checks li.ko span {{ color: var(--warn); background: var(--warn-bg); }}
    .fl-checks .lbl {{ margin-top: 16px; }}
    .fl-checks ul.todo li {{ display: list-item; list-style: disc; margin-left: 18px; }}
    .fl-valid {{ border-radius: var(--r-md); padding: 14px 18px; background: var(--warn-bg); color: var(--ink-2); font-size: .9rem; line-height: 1.5; }}
    .fl-valid b {{ color: var(--warn); }}
    .fl-valid.ok {{ background: var(--good-bg); }}
    .fl-valid.ok b {{ color: var(--good); }}
    .st-key-fl_cp_validate {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 16px 20px; }}
    .fl-li {{ background: #fff; border: 1px solid var(--line); border-radius: var(--r-card); padding: 20px 22px 8px;
        font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }}
    .fl-li .who {{ display: flex; gap: 12px; align-items: center; margin-bottom: 14px; }}
    .fl-li .av {{ width: 48px; height: 48px; border-radius: 50%; background: var(--grad); color: #fff; display: grid; place-items: center; font-weight: 700; }}
    .fl-li .who b {{ display: block; font-size: .9375rem; color: rgba(0,0,0,.9); }}
    .fl-li .who span, .fl-li .who small {{ display: block; font-size: .75rem; color: rgba(0,0,0,.6); line-height: 1.35; }}
    .fl-li .txt {{ font-size: .875rem; line-height: 1.45; color: rgba(0,0,0,.9); margin-bottom: 14px; }}
    .fl-li .tag {{ color: #0a66c2; font-weight: 600; }}
    .fl-li .more {{ color: rgba(0,0,0,.6); font-weight: 600; margin-left: 2px; }}
    .fl-li .rest {{ display: block; color: rgba(0,0,0,.42); border-top: 1px dashed var(--line); margin-top: 10px; padding-top: 10px; }}
    .fl-li .bar {{ display: flex; justify-content: space-around; border-top: 1px solid #e8e8e8; padding: 8px 0 4px; font-size: .8125rem; font-weight: 600; color: rgba(0,0,0,.6); }}
    .fl-hook {{ font-size: .9rem; line-height: 1.45; color: var(--ink-2); }}
    .fl-hook.on {{ color: var(--cta); font-weight: 600; }}
    .stMain div[data-testid="stVerticalBlock"][class*="st-key-li_hook_"] {{ padding: 14px 18px 12px !important; border-radius: var(--r-md) !important;
        border-color: var(--line) !important; background: var(--surface); gap: 4px; }}
    div[data-testid="stCode"] pre {{ border-radius: var(--r-md) !important; }}
    .st-key-fl_pr_steps {{ margin: 0 0 8px; }}
    .st-key-fl_pr_steps {{ border-bottom: 1px solid var(--line); }}
    .st-key-fl_pr_steps [data-testid="stPageLink"] a {{ background: transparent !important; border: 0; border-bottom: 2px solid transparent; border-radius: 0 !important;
        padding: 0 4px 10px !important; margin-bottom: -1px; justify-content: center; transition: border-color 150ms ease, color 150ms ease; }}
    .st-key-fl_pr_steps [data-testid="stPageLink"] a:hover * {{ color: var(--ink) !important; }}
    .st-key-fl_pr_steps [data-testid="stPageLink"] a * {{ font-size: .875rem !important; font-weight: 600 !important; color: var(--muted) !important; }}
    .st-key-fl_pr_steps [data-testid="stPageLink"] a [data-testid="stIconMaterial"] {{ color: var(--good) !important; }}
    .st-key-fl_pr_steps .st-key-fl_step_on [data-testid="stPageLink"] a {{ border-bottom-color: var(--cta); }}
    .st-key-fl_pr_steps .st-key-fl_step_on [data-testid="stPageLink"] a * {{ color: var(--cta) !important; }}
    .fl-jr .who {{ display: flex; gap: 12px; align-items: center; }}
    .fl-jr .av {{ flex: none; width: 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; background: var(--soft);
        color: var(--cta); font-size: .8rem; font-weight: 700; }}
    .fl-jr .who b {{ display: block; font-size: .95rem; color: var(--ink); }}
    .fl-jr .who span {{ display: block; font-size: .8125rem; color: var(--muted); }}
    .fl-jr .contact {{ margin-left: auto; font-size: .75rem; font-weight: 600; text-align: right; }}
    .fl-jr .contact .ok {{ color: var(--good); }}
    .fl-jr .contact .ko {{ color: var(--warn); background: var(--warn-bg); border-radius: 999px; padding: 3px 10px; white-space: nowrap; }}
    .fl-jr .contact .chk {{ color: var(--warn); font-weight: 500; }}
    .fl-fiche {{ display: flex; flex-direction: column; gap: 18px; }}
    .fl-fiche .head {{ display: flex; gap: 14px; align-items: center; }}
    .fl-fiche .av {{ flex: none; width: 52px; height: 52px; border-radius: 50%; display: grid; place-items: center; background: var(--soft);
        color: var(--cta); font-size: 1rem; font-weight: 700; }}
    .fl-fiche .head b {{ display: block; font-size: 1.15rem; color: var(--ink); }}
    .fl-fiche .head span {{ display: block; font-size: .875rem; color: var(--muted); margin-top: 2px; }}
    .fl-fiche .tags {{ margin-left: auto; display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }}
    .fl-fiche .tag {{ font-size: .75rem; font-weight: 600; border-radius: 999px; padding: 3px 10px; background: var(--softer); color: var(--ink-2); }}
    .fl-fiche .tag.on {{ background: var(--good-bg, #E7F6EE); color: var(--good); }}
    .fl-fiche .tag.off {{ background: var(--warn-bg); color: var(--warn); }}
    .fl-fiche dl {{ display: grid; grid-template-columns: 150px 1fr; gap: 10px 16px; margin: 0; font-size: .9rem; }}
    .fl-fiche dt {{ color: var(--muted); font-weight: 500; }}
    .fl-fiche dd {{ margin: 0; color: var(--ink); word-break: break-word; }}
    .fl-fiche dd a {{ color: var(--cta); text-decoration: none; font-weight: 500; }}
    .fl-fiche dd .src {{ font-size: .75rem; color: var(--muted); margin-left: 8px; }}
    .fl-fiche dd .src.chk {{ color: var(--warn); }}
    .fl-fiche h4 {{ font-size: .6875rem; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; margin: 0 0 8px; }}
    .fl-fiche ul {{ margin: 0; padding-left: 18px; font-size: .875rem; line-height: 1.6; color: var(--ink-2); }}
    .fl-fiche ul a {{ color: var(--cta); text-decoration: none; }}
    .fl-fiche .none {{ font-size: .875rem; color: var(--muted); }}
    .stMain div[data-testid="stVerticalBlock"].st-key-jr_fiche {{ padding: 24px 26px 20px !important; border-radius: var(--r-card) !important;
        border-color: var(--line) !important; background: var(--surface); gap: 16px; }}
    .fl-jr .why {{ font-size: .8125rem; color: var(--ink-2); margin: 12px 0 4px; line-height: 1.45; }}
    .fl-jr .art {{ font-size: .8125rem; color: var(--muted); margin: 6px 0 0; line-height: 1.45; }}
    .fl-jr a, .fl-jr-links a {{ color: var(--cta); text-decoration: none; font-weight: 500; }}
    .fl-jr-links {{ font-size: .875rem; color: var(--muted); padding-top: 10px; }}
    .stMain div[data-testid="stVerticalBlock"][class*="st-key-jr_reco_"], .stMain div[data-testid="stVerticalBlock"][class*="st-key-jr_mail_"] {{
        padding: 20px 22px 16px !important; border-radius: var(--r-card) !important; border-color: var(--line) !important; background: var(--surface); gap: 12px; }}
    iframe {{ border-radius: var(--r-card); }}

    /* Assistant */
    .st-key-fl_chat {{ background: var(--surface) !important; border-radius: var(--r-card) !important; border: 1px solid var(--line) !important; padding: 20px 22px 12px !important; }}
    .fl-chat-empty {{ font-size: .6875rem; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .06em; margin-bottom: 8px; }}
    [data-testid="stChatMessage"] {{ background: transparent; padding: 8px 0; }}
    [data-testid="stChatInput"] {{ border-radius: var(--r-sm) !important; }}
    [data-testid="stChatInput"] > div {{ border-radius: var(--r-sm) !important; border-color: var(--line) !important; background: var(--softer) !important; }}
    .stPills button, [data-testid="stPills"] button, [data-testid="stButtonGroup"] button {{ border-radius: 999px !important; border-color: var(--line) !important;
        font-weight: 500; transition: background-color 150ms ease, border-color 150ms ease; }}
    [data-testid="stButtonGroup"] button[kind*="Active"], .stPills button[aria-checked="true"] {{ background: var(--soft) !important; border-color: var(--cta) !important; color: var(--cta) !important; }}
    [data-testid="stButtonGroup"] button[kind*="Active"] *, .stPills button[aria-checked="true"] * {{ color: var(--cta) !important; }}

    /* GEO */
    .fl-geo {{ border-radius: var(--r-card); padding: 22px 24px; background: var(--surface); border: 1px solid var(--line); }}
    .fl-geo h4 {{ margin: 0 0 4px; font-size: 1rem; font-weight: 700; color: var(--ink); letter-spacing: -0.01em; }}
    .fl-geo p {{ margin: 0; color: var(--muted); font-size: .875rem; }}

    /* Tableaux, graphiques, expanders, messages */
    .fl-ckgrid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 12px; margin: 0 0 18px; }}
    .fl-ckhead {{ font-size: .8rem; font-weight: 700; color: var(--ink-2); text-transform: uppercase; letter-spacing: .04em; margin: 2px 0 8px; }}
    .fl-ckhead span {{ color: var(--muted); font-weight: 600; margin-left: 4px; }}
    .fl-ckhint {{ font-size: .8rem; color: var(--muted); margin: -4px 0 10px; }}
    .fl-check {{ background: var(--surface); border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; display: flex; flex-direction: column; gap: 6px; }}
    .fl-check .top {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
    .fl-check .sev {{ font-size: .72rem; font-weight: 600; color: var(--ink-2); background: var(--soft); padding: 3px 9px; border-radius: 999px; }}
    .fl-check .sev.critical {{ color: #C62F30; background: #FDECEC; }}
    .fl-check .id {{ margin-left: auto; font-size: .72rem; color: var(--muted); font-variant-numeric: tabular-nums; }}
    .fl-check .ttl {{ font-weight: 700; font-size: .95rem; color: var(--ink); line-height: 1.3; }}
    .fl-check p {{ margin: 0; font-size: .85rem; line-height: 1.45; color: var(--ink-2); }}
    .fl-ic.plain {{ display: flex; flex-direction: column; gap: 6px; }}
    .fl-check.plain {{ background: none; border: 0; padding: 0; }}
    .fl-reco-done {{ font-size: .8rem; line-height: 1.5; color: var(--ink-2); margin: 2px 0 0; }}
    .fl-reco-done li {{ list-style: none; margin: 0 0 2px -18px; font-size: .8rem; line-height: 1.45; color: var(--ink-2); }}
    [class*="st-key-reco_ok_"] button:disabled, [class*="st-key-reco_man_"] button:disabled {{ background: var(--soft) !important;
        border-color: var(--soft) !important; color: var(--ink-2) !important; opacity: 1 !important; }}
    [class*="st-key-reco_cta_"] div[data-testid="stPopover"] > div > button, [class*="st-key-reco_cta_"] div[data-testid="stPopoverButton"] {{
        background: var(--cta) !important; border-color: var(--cta) !important; color: #fff !important; }}
    [class*="st-key-reco_cta_"] div[data-testid="stPopover"] button * {{ color: #fff !important; }}
    [class*="st-key-reco_ok_"] button:disabled span[data-testid="stIconMaterial"] {{ color: #0A7D1E !important; }}
    .fl-reco-done li::before {{ content: "✓"; color: #0A7D1E; font-weight: 700; margin-right: 6px; }}
    .fl-reco-done li.m::before {{ content: "•"; color: var(--muted); }}
    .fl-ic .tag {{ font-size: .72rem; font-weight: 700; color: var(--c); background: color-mix(in srgb, var(--c) 10%, white); padding: 3px 9px; border-radius: 999px; }}
    .fl-ic .tag.n {{ color: var(--ink-2); background: var(--soft); font-weight: 600; }}
    .fl-ic ul {{ margin: 0; padding-left: 18px; font-size: .85rem; line-height: 1.5; color: var(--ink-2); }}
    .fl-ic dl {{ display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 2px 0 0; font-size: .82rem; line-height: 1.4; }}
    .fl-ic dt {{ color: var(--muted); }}
    .fl-ic dd {{ margin: 0; color: var(--ink-2); }}
    .fl-ic .todo {{ background: var(--softer); border-radius: 10px; padding: 8px 10px; font-size: .84rem; line-height: 1.45; color: var(--ink-2); }}
    .fl-ic .todo b {{ display: block; font-size: .7rem; text-transform: uppercase; letter-spacing: .04em; color: var(--cta); margin-bottom: 2px; }}
    .fl-check .cat {{ margin-top: auto; padding-top: 4px; font-size: .75rem; color: var(--muted); }}
    .fl-adgroup {{ display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; margin: 18px 2px 8px; }}
    .fl-adgroup b {{ font-size: .95rem; color: var(--ink); }}
    .fl-adgroup span {{ font-size: .8rem; color: var(--muted); margin-left: 8px; }}
    .fl-adgroup .k {{ margin: 0; color: var(--ink-2); font-variant-numeric: tabular-nums; }}
    .fl-ad {{ display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(260px, 1fr); gap: 18px; background: var(--surface); border: 1px solid var(--line);
        border-radius: 14px; padding: 16px 18px; margin-bottom: 10px; }}
    @media (max-width: 760px) {{ .fl-ad {{ grid-template-columns: 1fr; }} }}
    .fl-ad .l {{ display: flex; flex-direction: column; gap: 6px; min-width: 0; }}
    .fl-ad .tag {{ font-size: .72rem; font-weight: 700; color: var(--c); background: color-mix(in srgb, var(--c) 10%, white); padding: 3px 9px; border-radius: 999px; }}
    .fl-ad .ttl {{ font-weight: 700; font-size: .98rem; color: var(--ink); overflow-wrap: anywhere; }}
    .fl-ad .sub {{ font-size: .8rem; color: var(--muted); }}
    .fl-ad p {{ margin: 2px 0 0; font-size: .86rem; line-height: 1.45; color: var(--ink-2); }}
    .fl-mt {{ width: 100%; border-collapse: collapse; font-size: .8rem; font-variant-numeric: tabular-nums; }}
    .fl-mt th, .fl-mt td {{ padding: 4px 6px; text-align: right; border-bottom: 1px solid var(--soft); }}
    .fl-mt thead th {{ font-size: .68rem; font-weight: 600; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }}
    .fl-mt tbody th {{ text-align: left; font-weight: 500; color: var(--muted); }}
    .fl-mt td {{ color: var(--ink); font-weight: 600; }}
    .fl-mt td + td {{ color: var(--ink-2); font-weight: 400; }}
    .fl-mt tr:last-child th, .fl-mt tr:last-child td {{ border-bottom: 0; }}
    .fl-issue {{ display: flex; gap: 12px; align-items: flex-start; background: color-mix(in srgb, var(--c) 5%, white);
        border: 1px solid color-mix(in srgb, var(--c) 25%, white); border-radius: 14px; padding: 14px 16px; margin: 4px 0 12px; }}
    .fl-issue .ico {{ color: var(--c); font-size: 22px; line-height: 1.2; flex: none; }}
    .fl-issue .b {{ display: flex; flex-direction: column; gap: 4px; min-width: 0; }}
    .fl-issue b {{ font-size: .92rem; color: var(--ink); }}
    .fl-issue p {{ margin: 0; font-size: .85rem; line-height: 1.45; color: var(--ink-2); }}
    .fl-issue p.todo {{ color: var(--ink); font-weight: 500; }}
    .fl-issue details {{ margin-top: 4px; font-size: .78rem; color: var(--muted); }}
    .fl-issue summary {{ cursor: pointer; font-weight: 600; }}
    .fl-issue code {{ display: block; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--surface); border: 1px solid var(--line);
        border-radius: 8px; padding: 6px 8px; margin-top: 6px; font-size: .74rem; color: var(--ink-2); }}
    .fl-issue ul {{ margin: 0; padding-left: 16px; }}
    .fl-table {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); overflow: auto; max-height: 560px; }}
    .fl-table table {{ width: 100%; border-collapse: separate; border-spacing: 0; font-size: .875rem; color: var(--ink); }}
    .fl-table th {{ position: sticky; top: 0; z-index: 1; background: var(--surface); text-align: left; font-size: .75rem; font-weight: 600;
        text-transform: uppercase; letter-spacing: .04em; color: var(--muted); padding: 12px 16px; border-bottom: 1px solid var(--line); white-space: nowrap; }}
    .fl-table td {{ padding: 11px 16px; border-bottom: 1px solid var(--soft); vertical-align: middle; line-height: 1.4; }}
    .fl-table tr:last-child td {{ border-bottom: 0; }}
    .fl-table tbody tr {{ transition: background-color 120ms ease; }}
    .fl-table tbody tr:hover {{ background: var(--softer); }}
    .fl-table tbody tr:hover td {{ background: #F1F4FF; }}
    .fl-table .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .fl-table .ctr {{ text-align: center; color: var(--good); font-weight: 700; }}
    .fl-table a {{ color: var(--cta); text-decoration: none; font-weight: 500; }}
    .fl-table a:hover {{ text-decoration: underline; }}
    .fl-table td.prog {{ display: flex; align-items: center; justify-content: flex-end; gap: 10px; }}
    .fl-tbar {{ flex: 1; max-width: 120px; height: 6px; border-radius: 99px; background: var(--soft); overflow: hidden; }}
    .fl-tbar i {{ display: block; height: 100%; border-radius: 99px; background: var(--grad); }}
    div[data-testid="stDataFrame"] {{ border-radius: var(--r-card); overflow: hidden; border: 1px solid var(--line); background: var(--surface); }}
    div[data-testid="stPlotlyChart"] {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 20px 4px 12px; overflow: hidden; }}
    div[data-testid="stExpander"] details {{ border-radius: var(--r-card) !important; border-color: var(--line) !important; background: var(--surface); }}
    div[data-testid="stExpander"] summary {{ font-weight: 600; padding: 14px 20px; }}
    .stMain div[data-testid="stExpanderDetails"] {{ padding: 4px 20px 20px; }}
    div[data-testid="stPopoverBody"] {{ padding: 18px 20px !important; }}
    /* Cadres (st.container(border=True)) : marge intérieure confortable */
    .stMain div[data-testid="stVerticalBlock"]:has(> .stElementContainer .fl-alert-title) {{ padding: 22px 24px 20px !important;
        border-radius: var(--r-card) !important; border-color: var(--line) !important; background: var(--surface); gap: 14px; transition: border-color 150ms ease; }}
    .stMain div[data-testid="stVerticalBlock"]:has(> .stElementContainer .fl-alert-title):hover {{ border-color: #C9D3DF !important; }}
    div[data-testid="stAlert"] > div {{ border-radius: var(--r-md) !important; }}
    div[role="radiogroup"] label p {{ font-size: .9375rem; }}
    hr {{ border-color: var(--line) !important; }}

    /* Accessibilité */
    @media (prefers-reduced-motion: reduce) {{ *, *::before, *::after {{ animation: none !important; transition-duration: 1ms !important; }} }}
    @media (prefers-contrast: more) {{ :root {{ --line: #9AA5B1; --muted: #3F3F3F; }} }}
    </style>""",
    unsafe_allow_html=True,
)

# ------------------------------------------------------------------ données
DB_URL = _database_url()
m_all, accounts, runs = load(DB_URL)
if m_all.empty:
    st.info("Aucune donnée pour l'instant. La première collecte de la nuit remplira cette page ; "
            "vous pouvez aussi la lancer depuis GitHub, onglet Actions, « Run workflow ».")
    st.stop()
last_day = m_all[m_all["metric"].isin(["sessions", "impressions"])]["day"].max().date()
FAMILIES = [f for f in FAMILY_ORDER if f in set(m_all["famille"].dropna()) or (not accounts.empty and f in set(accounts["famille"]))]

# ------------------------------------------------------------------ pages (menu du haut)
def p_accueil(): page_accueil()
def p_visibilite(): page_visibilite()
def p_interet(): page_interet()
def p_conversion(): page_conversion()
def p_retention(): page_retention()
def p_explorer(): page_explorer()
def p_parametres(): page_parametres()
def p_presse_sujets(): page_presse_sujets()
def p_presse_positions(): page_presse_positions()
def p_presse_communiques(): page_presse_communiques()
def p_presse_linkedin(): page_presse_linkedin()
def p_presse_journalistes(): page_presse_journalistes()
def p_presse_x(): page_presse_x()
def p_dm(): page_dm_automations()
def p_dm_li(): page_dm_linkedin()
def p_dm_rapport(): page_dm_rapport()
def p_dm_cpt(): page_dm_comptes()
def p_video_new(): page_video_new()
def p_video_list(): page_video_list()
def p_video_library(): page_video_library()
def p_pub_home(): page_pub_home()
def p_pub_meta(): pub_platform_page("meta")
def p_pub_google(): pub_platform_page("google")
def p_pub_set(): page_pub_settings()
def p_pub_creation(): page_pub_atelier("creation")
def p_pub_strategie(): page_pub_atelier("strategie")
def p_pub_landing(): page_pub_atelier("landing")
def p_pub_mesure(): page_pub_atelier("mesure")


PG_HOME = st.Page(p_accueil, title="Vue d'ensemble", url_path="accueil", default=True, icon=":material/home:")
PG_SETTINGS = st.Page(p_parametres, title="Paramétrages", url_path="parametrages", icon=":material/settings:")
# Structure du menu : un lien seul, ou une section (titre, pictogramme, sous-pages) qui se déplie.
# Pour ajouter une section : ajouter un tuple ("Nom", ":material/xxx:", [st.Page(...), ...]) à la liste.
MENU = [
    PG_HOME,
    ("Analytics Marketing", ":material/monitoring:", [
        st.Page(p_visibilite, title="Visibilité", url_path="visibilite", icon=":material/visibility:"),
        st.Page(p_interet, title="Intérêt", url_path="interet", icon=":material/ads_click:"),
        st.Page(p_conversion, title="Conversion", url_path="conversion", icon=":material/how_to_reg:"),
        st.Page(p_retention, title="Rétention", url_path="retention", icon=":material/payments:"),
        st.Page(p_explorer, title="Explorer", url_path="explorer", icon=":material/query_stats:"),
    ]),
    ("Relations presse", ":material/campaign:", [
        PG_PR_SUJETS := st.Page(p_presse_sujets, title="Sujets à traiter", url_path="presse-sujets", icon=":material/radar:"),
        PG_PR_POSITIONS := st.Page(p_presse_positions, title="Prises de position", url_path="presse-positions", icon=":material/balance:"),
        PG_PR_CP := st.Page(p_presse_communiques, title="Communiqués", url_path="presse-communiques", icon=":material/article:"),
        PG_PR_J := st.Page(p_presse_journalistes, title="Journalistes", url_path="presse-journalistes", icon=":material/contact_mail:"),
        PG_PR_LI := st.Page(p_presse_linkedin, title="LinkedIn", url_path="presse-linkedin", icon=":material/share:"),
        PG_PR_X := st.Page(p_presse_x, title="Veille X", url_path="presse-veille-x", icon=":material/trending_up:"),
    ]),
    ("Automatisations", ":material/bolt:", [
        PG_DM := st.Page(p_dm, title="Automatisations DM", url_path="automatisations", icon=":material/forum:"),
        PG_DM_LI := st.Page(p_dm_li, title="LinkedIn assisté", url_path="automatisations-linkedin", icon=":material/work:"),
        PG_DM_RAPPORT := st.Page(p_dm_rapport, title="Rapport des clics", url_path="automatisations-rapport", icon=":material/insights:"),
        PG_DM_CPT := st.Page(p_dm_cpt, title="Comptes connectés", url_path="automatisations-comptes", icon=":material/hub:"),
    ]),
    ("Création vidéo", ":material/movie:", [
        PG_VID_NEW := st.Page(p_video_new, title="Nouvelle vidéo", url_path="video-nouvelle", icon=":material/video_call:"),
        PG_VID_LIST := st.Page(p_video_list, title="Mes vidéos", url_path="video-mes-videos", icon=":material/video_library:"),
        PG_VID_LIB := st.Page(p_video_library, title="Bibliothèque de plans", url_path="video-bibliotheque", icon=":material/theaters:"),
    ]),
    ("Publicité", ":material/ads_click:", [
        PG_PUB_HOME := st.Page(p_pub_home, title="Vue d'ensemble", url_path="publicite", icon=":material/dashboard:"),
        PG_PUB_META := st.Page(p_pub_meta, title="Meta", url_path="publicite-meta", icon=":material/campaign:"),
        PG_PUB_GOOGLE := st.Page(p_pub_google, title="Google Ads", url_path="publicite-google", icon=":material/travel_explore:"),
        PG_PUB_CREA := st.Page(p_pub_creation, title="Création", url_path="publicite-creation", icon=":material/palette:"),
        PG_PUB_STRAT := st.Page(p_pub_strategie, title="Stratégie", url_path="publicite-strategie", icon=":material/strategy:"),
        PG_PUB_LAND := st.Page(p_pub_landing, title="Pages d'arrivée", url_path="publicite-pages-arrivee", icon=":material/web:"),
        PG_PUB_MES := st.Page(p_pub_mesure, title="Mesure et attribution", url_path="publicite-mesure", icon=":material/conversion_path:"),
        PG_PUB_SET := st.Page(p_pub_set, title="Historique et réglages", url_path="publicite-reglages", icon=":material/tune:"),
    ]),
]
PUB_PAGES = {"meta": PG_PUB_META, "google": PG_PUB_GOOGLE}  # une page par plateforme (TikTok… à ajouter ici)
ATL_PAGES = {"creation": PG_PUB_CREA, "strategie": PG_PUB_STRAT, "landing": PG_PUB_LAND, "mesure": PG_PUB_MES}
ALL_PAGES = [x for item in MENU for x in (item[2] if isinstance(item, tuple) else [item])] + [PG_SETTINGS]
# Menu dessiné à la main (comme l'app Appels) : sections dépliables, puis réglages et compte en bas
nav = st.navigation(ALL_PAGES, position="hidden")
PAGES_BY_PATH = {pg.url_path: pg for pg in ALL_PAGES}


# ------------------------------------------------------------------ tâches de fond
# Les générations IA tournent dans un fil du serveur (flugia_tracking/jobs.py) : on peut changer de page pendant
# qu'elles travaillent. Le menu affiche « Tâches en cours », puis une notification quand le résultat est prêt.
@st.cache_resource
def job_manager():
    from flugia_tracking.jobs import JobManager

    return JobManager(workers=4)


JOBS = job_manager()


def short(text: str, n: int = 38) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def start_job(key: str, label: str, fn, page=None, refresh: tuple = ()):
    """Lance fn(job) en fond. refresh : fonctions en cache (st.cache_data) à vider quand la tâche se termine."""
    def on_done(_job):
        for f in refresh:
            f.clear()

    job = JOBS.submit(key, label, fn, page=page.url_path if page else None, owner=viewer(), on_done=on_done)
    mine = st.session_state.setdefault("my_jobs", [])
    if job.id not in mine:
        mine.append(job.id)
    return job


def bg_write(action):
    """Écriture en base depuis une tâche de fond (sans st.*) : les erreurs remontent dans la tâche."""
    with JOBS.write_lock:
        db = _write_db()
        try:
            return action(db)
        finally:
            db.close()


def busy_job(key: str):
    """Tâche en cours pour cette clé (ou None)."""
    j = JOBS.latest(key)
    return j if j and j.running else None


@st.fragment(run_every=2)
def job_live(job_id: str, title: str):
    """Encadré de progression dans la page ; recharge la page quand la tâche se termine."""
    job = JOBS.get(job_id)
    if job is None:
        return
    if not job.running:
        st.rerun(scope="app")
    with st.container(border=True, key=f"fl_job_live_{job_id}"):
        right = f"{job.pct} %" if job.pct is not None else f"{int(job.elapsed)} s"
        st.markdown(f'<div class="fl-job-live"><span class="dot"></span><b>{esc(title)}</b>'
                    f'<span class="t">{right}</span></div>', unsafe_allow_html=True)
        if job.pct is not None:
            st.progress(job.pct / 100, text=job.step or None)
        st.caption((esc(job.last_line[:220]) + " · " if job.last_line and job.pct is None else "")
                   + "Vous pouvez changer de page : la tâche continue et le résultat s'affichera ici.")


def job_error(key: str):
    """Affiche une seule fois l'échec de la dernière tâche de cette clé."""
    j = JOBS.latest(key)
    seen = st.session_state.setdefault("jobs_err_seen", set())
    if j and j.status == "erreur" and j.id not in seen:
        seen.add(j.id)
        fl_issue(f"La tâche « {j.label} » n'a pas abouti", "Rien n'a été modifié.", "Relancez-la dans un instant.", j.error)


def notify_finished() -> list:
    """Notifie (une fois) les tâches lancées par cette session qui viennent de se terminer."""
    seen = st.session_state.setdefault("jobs_seen", set())
    fresh = []
    for jid in st.session_state.get("my_jobs", []):
        j = JOBS.get(jid)
        if j and not j.running and jid not in seen:
            seen.add(jid)
            fresh.append(j)
            if j.status == "termine":
                st.toast(f"Terminé : {j.label}", icon=":material/task_alt:")
            else:
                st.toast(f"Échec : {j.label}", icon=":material/error:")
    return fresh


def jobs_panel_body(live: bool):
    running = JOBS.running()
    if live:
        fresh = notify_finished()
        if not running or any(j.page == nav.url_path for j in fresh):
            st.rerun(scope="app")  # résultat à afficher dans la page ouverte, ou plus rien en cours : on rafraîchit
    dismissed = st.session_state.setdefault("jobs_dismissed", set())
    ready = [j for jid in st.session_state.get("my_jobs", []) if (j := JOBS.get(jid)) and j.status == "termine"
             and jid not in dismissed and j.page and j.page != nav.url_path]
    if not running and not ready:
        return
    # Titre et tâches en un seul bloc : l'espacement ne dépend plus des marges négatives des blocs Streamlit
    cards = "".join(
        f'<div class="fl-job"><span class="dot"></span><div><b>{esc(j.label)}</b>'
        + (f'<small>{j.pct} %{" · " + esc(j.step[:60]) if j.step else ""}</small></div></div>' if j.pct is not None else
           f'<small>{int(j.elapsed)} s{" · " + esc(j.last_line[:70]) if j.last_line else ""}</small></div></div>')
        for j in running)
    st.markdown(f'<div class="fl-jobs"><div class="fl-jobs-title">Tâches</div>{cards}</div>', unsafe_allow_html=True)
    for j in ready[:4]:
        pg = PAGES_BY_PATH.get(j.page)
        if pg is not None:
            with st.container(key=f"fl_job_ready_{j.id}"):
                st.page_link(pg, label=f"Prêt : {j.label}", icon=":material/task_alt:")


@st.fragment(run_every=2)
def jobs_panel_live():
    jobs_panel_body(live=True)


def jobs_panel():
    # La page ouverte « consomme » les notifications « Prêt » qui la concernent
    dismissed = st.session_state.setdefault("jobs_dismissed", set())
    for jid in st.session_state.get("my_jobs", []):
        j = JOBS.get(jid)
        if j and not j.running and j.page == nav.url_path:
            dismissed.add(jid)
    notify_finished()
    if JOBS.running():
        jobs_panel_live()
    else:
        jobs_panel_body(live=False)

# ------------------------------------------------------------------ barre de filtres (codes GA4 / Meta Ads)
PRESETS = ["7 derniers jours", "14 derniers jours", "28 derniers jours", "30 derniers jours", "90 derniers jours",
           "Ce mois-ci", "Mois dernier", "Cette année", "12 derniers mois", "Personnalisée"]
COMPARES = ["Période précédente", "Même période l'an dernier", "Aucune comparaison"]
ss = st.session_state
ss.setdefault("f_preset", "30 derniers jours")
ss.setdefault("f_compare", "Période précédente")
GRANS = ["Auto", "Jour", "Semaine", "Mois"]
if ss.get("f_gran") not in GRANS:  # valeur invalide (ancienne version, libellé) : retour à l'automatique
    ss["f_gran"] = "Auto"
ss.setdefault("f_custom", (last_day - timedelta(days=29), last_day))
for f in FAMILIES:
    ss.setdefault(f"ch_{f}", True)


def _custom_changed():
    ss["f_preset"] = "Personnalisée"


def _preset_changed():
    if ss["f_preset"] != "Personnalisée":
        a_, b_, _p0, _p1 = period_bounds(ss["f_preset"], None, last_day, ss["f_compare"])
        ss["f_custom"] = (a_.date(), b_.date())


def _all_channels(value: bool):
    for f_ in FAMILIES:
        ss[f"ch_{f_}"] = value


start, end, pstart, pend = period_bounds(ss["f_preset"], ss["f_custom"], last_day, ss["f_compare"])
COMPARE_ON = ss["f_compare"] != "Aucune comparaison"
COMPARE_TXT = "vs période préc." if ss["f_compare"] == "Période précédente" else "vs an dernier"
days_n = (end - start).days + 1
GRAN = ss["f_gran"] if ss["f_gran"] != "Auto" else ("Jour" if days_n <= 31 else "Semaine" if days_n <= 180 else "Mois")
chosen = [f for f in FAMILIES if ss.get(f"ch_{f}", True)]

HEAD = st.container()  # l'en-tête de page s'affiche au-dessus de la barre de filtres
PRESS_PAGES = {"presse-sujets", "presse-positions", "presse-communiques", "presse-journalistes", "presse-linkedin", "presse-veille-x",
               "automatisations", "automatisations-linkedin", "automatisations-rapport", "automatisations-comptes",  # + pages Automatisations (période propre)
               "video-nouvelle", "video-mes-videos", "video-bibliotheque",  # + Création vidéo (pas de période)
               "publicite", "publicite-meta", "publicite-google", "publicite-reglages",
               "publicite-creation", "publicite-strategie", "publicite-pages-arrivee", "publicite-mesure"}  # + Publicité (fenêtres 7 et 28 jours fixes)
SHOW_FILTERS = nav.url_path not in PRESS_PAGES  # la barre période / canaux ne concerne que les pages marketing
if SHOW_FILTERS:
    bar = st.container(key="fl_toolbar").columns([3.8, 2.2, 1.7, 2.3], gap="small", vertical_alignment="bottom")
    with bar[0]:
        st.markdown('<div class="fl-filterlabel">Période</div>', unsafe_allow_html=True)
        cmp_lbl = f"{brand.day(pstart.date())} – {brand.day(pend.date(), pstart.year != end.year)}"
        with st.popover(f"{fmt_period(start, end)}" + (f"  ·  vs {cmp_lbl}" if COMPARE_ON else ""), icon=":material/calendar_today:",
                        width="stretch"):
            c1_, c2_ = st.columns([1, 1.3])
            c1_.radio("Plage de dates", PRESETS, key="f_preset", on_change=_preset_changed)
            with c2_:
                st.date_input("Dates personnalisées", key="f_custom", max_value=last_day, format="DD/MM/YYYY", on_change=_custom_changed)
                st.selectbox("Comparer à", COMPARES, key="f_compare")
                st.caption(f"Données disponibles jusqu'au {brand.day(last_day, True)} (collecte chaque nuit).")
    with bar[1]:
        st.markdown('<div class="fl-filterlabel">Canaux</div>', unsafe_allow_html=True)
        ch_label = "Tous les canaux" if len(chosen) == len(FAMILIES) else (
            "Aucun canal" if not chosen else f"{len(chosen)} canaux sur {len(FAMILIES)}")
        with st.popover(ch_label, icon=":material/filter_list:", width="stretch"):
            b1, b2 = st.columns(2)
            b1.button("Tout sélectionner", on_click=_all_channels, args=(True,), type="tertiary", width="stretch")
            b2.button("Tout désélectionner", on_click=_all_channels, args=(False,), type="tertiary", width="stretch")
            for f in FAMILIES:
                st.checkbox(fam_label(f), key=f"ch_{f}")
            st.caption("Les données sans canal (démos, comportement Clarity, facturation) restent toujours affichées.")
    with bar[2]:
        st.markdown('<div class="fl-filterlabel">Afficher par</div>', unsafe_allow_html=True)
        st.selectbox("Afficher par", GRANS, key="f_gran", label_visibility="collapsed",
                     format_func=lambda g: "Automatique" if g == "Auto" else g,
                     help="Automatique : par jour jusqu'à 31 jours, par semaine jusqu'à 6 mois, par mois au-delà.")
if not chosen:
    st.warning("Aucun canal sélectionné : tous les canaux sont affichés.", icon=":material/info:")
    chosen = FAMILIES

m = m_all[m_all["famille"].isna() | m_all["famille"].isin(chosen)]
cur, prev = between(m, "day", start, end), between(m, "day", pstart, pend)
acc = accounts[accounts["famille"].isin(chosen)] if not accounts.empty else accounts
OBJ = load_objectives(DB_URL)


def objective(key: str) -> float | None:
    v = OBJ.get(key)
    if v is None:
        return None
    kind = obj_mod.OBJECTIVES[key][4]
    return obj_mod.prorata(v, days_n) if kind in ("somme", "plafond") else v


# ------------------------------------------------------------------ indicateurs du tunnel
def signups(a0, a1, df=None):
    if not acc.empty:
        return float(((acc["created_at"] >= a0) & (acc["created_at"] <= a1)).sum())
    return tot(between(m, "day", a0, a1) if df is None else df, "web_signups")


def payments(a0, a1):
    if acc.empty or "converted_at" not in acc:
        return None
    return float(((acc["converted_at"] >= a0) & (acc["converted_at"] <= a1)).sum())


def demos(df):
    return tot(df, "demos_booked") or tot(df, "web_demo_requests")


def geo_rate_points():
    g = m_all[(m_all["metric"] == "ai_mention_rate") & (m_all["channel"] == "geo")].sort_values("day")
    return g


def funnel_values():
    f = {
        "Visibilité": (visibility_rows(cur)["value"].sum(), visibility_rows(prev)["value"].sum(), "impressions"),
        "Intérêt": (tot(cur, "sessions"), tot(prev, "sessions"), "sessions"),
        "Conversion": (signups(start, end), signups(pstart, pend), "signups"),
        "Rétention": (payments(start, end), payments(pstart, pend), "trial_conversions"),
    }
    return f


# ------------------------------------------------------------------ alertes
def mark_done(key: str, title: str):
    ss.setdefault("done_local", {})[key] = datetime.now(timezone.utc).isoformat()
    try:
        db = _write_db()
        db.execute("DELETE FROM ui_alertes_traitees WHERE alert_key = ?", (key,))
        db.execute("INSERT INTO ui_alertes_traitees (alert_key, done_at, done_by) VALUES (?, ?, ?)",
                   (key, datetime.now(timezone.utc).isoformat(), viewer()))
        db.commit()
        plat, _, rest = key.partition("_")
        if plat in cb.PLATFORMS and rest.startswith("revue:"):  # revue faite = date de dernière mise à jour de la fiche
            cb.set_param(db, f"{plat}_maj", date.today().isoformat())
        elif key.startswith("crunchbase_evenement:"):
            cb.mark_event(db, key.split(":", 1)[1])
        elif plat in cb.PLATFORMS and rest.startswith("fiche:") and key.split(":", 1)[1] in cb.PLATFORMS[plat]["fields"]:
            cb.mark_field(db, key.split(":", 1)[1], platform=plat)
        db.close()
        load_done.clear()
        load_crunchbase.clear()
        compute_alerts.clear()
        st.toast(f"Alerte traitée : {title[:60]}", icon=":material/check_circle:")
    except Exception:
        ss["persist_error"] = True
        st.toast("Alerte masquée pour cette session (enregistrement impossible, voir Paramétrages).", icon=":material/info:")


def restore_done(key: str):
    ss.get("done_local", {}).pop(key, None)
    try:
        db = _write_db()
        db.execute("DELETE FROM ui_alertes_traitees WHERE alert_key = ?", (key,))
        db.commit()
        if key.startswith("crunchbase_evenement:"):
            cb.mark_event(db, key.split(":", 1)[1], reported=False)
        elif key.partition("_")[0] in cb.PLATFORMS and key.partition("_")[2].startswith("fiche:") \
                and key.split(":", 1)[1] in cb.PLATFORMS[key.partition("_")[0]]["fields"]:
            cb.mark_field(db, key.split(":", 1)[1], present=False, platform=key.partition("_")[0])
        db.close()
        load_done.clear()
        load_crunchbase.clear()
        compute_alerts.clear()
    except Exception:
        ss["persist_error"] = True


# Alertes ponctuelles : une fois cochées, elles ne reviennent pas (un changement de site, un article, un événement).
PERMANENT_DONE = tuple(f"{p_}_{k_}:" for p_ in cb.PLATFORMS for k_ in ("site", "presse", "evenement", "fiche", "avis"))


def active_alerts():
    al = compute_alerts(DB_URL, end.date(), tuple(sorted(OBJ.items())))
    done = {**load_done(DB_URL), **ss.get("done_local", {})}
    keep_days = 7
    now = datetime.now(timezone.utc)
    shown, hidden = [], []
    for a in al:
        a = {**a, "stage": obj_mod.stage_of(a)}
        d = done.get(a["key"])
        recent = False
        if d and a["key"].startswith(PERMANENT_DONE):
            recent = True
        elif d:
            try:
                recent = now - datetime.fromisoformat(d.replace("Z", "+00:00")) < timedelta(days=keep_days)
            except ValueError:
                recent = True
        (hidden if recent else shown).append(a)
    return shown, hidden


def alert_card(a: dict, k: int):
    sev = brand.SEVERITY.get(a["severite"], brand.SEVERITY["info"])
    color = STAGE_COLORS.get(a["stage"], "#6B7280")
    with st.container(border=True):
        st.markdown(
            f'<div class="fl-alert-head"><span class="fl-chip" style="--c:{color}">{esc(a["stage"])}</span>'
            f'<span class="fl-prio" style="--c:{sev["color"]};--b:{sev["bg"]}">{esc(sev["label"])}</span></div>'
            f'<div class="fl-alert-title">{esc(a["titre"])}</div>'
            f'<div class="fl-alert-detail">{esc(a["detail"])}</div>'
            f'<div class="fl-alert-act"><b>Recommandé :</b> {esc(a["action"])}</div>',
            unsafe_allow_html=True)
        st.button("Marquer comme fait", key=f"done_{k}_{a['key']}", icon=":material/check_circle:", type="secondary",
                  use_container_width=True, on_click=mark_done, args=(a["key"], a["titre"]))


# ------------------------------------------------------------------ 1. Vue d'ensemble
def page_accueil():
    page_header("Vue d'ensemble", "Tunnel de conversion", "De la première vue au paiement : où le tunnel perd des prospects, et quoi faire.")
    fv = funnel_values()
    parts, attain = [], {}
    stages = obj_mod.STAGES
    conv_labels = ["des vues deviennent des visites", "des visites deviennent des inscriptions", "des inscrits deviennent clients"]
    for i, s in enumerate(stages):
        c_, p_, okey = fv[s]
        color = STAGE_COLORS[s]
        if c_ is None:
            val, d_html, obj_html = "—", '<span class="fl-delta flat">Source à raccorder (base de l\'application ou facturation)</span>', ""
        else:
            val = brand.num(c_, 0)
            d_html = delta_html(c_, p_) + (f' <span class="cmp">{esc(COMPARE_TXT)}</span>' if COMPARE_ON else "")
            target = objective(okey)
            if target:
                rate = 100 * c_ / target
                attain[s] = rate
                obj_html = (f'<div class="fl-bar"><i style="width:{min(rate, 100):.0f}%"></i></div>'
                            f'<div class="o">{brand.num(rate, 0)} % de l\'objectif ({brand.num(target, 0)} sur la période)</div>')
            else:
                obj_html = '<div class="fl-bar"></div><div class="o">Pas d\'objectif fixé · Paramétrages</div>'
        parts.append(f'<div class="fl-step" style="--c:{color}"><div class="n">{i + 1} · {esc(s)}</div>'
                     f'<div class="w">{esc(obj_mod.STAGE_SUB[s])}</div><div class="v">{val}</div><div class="d">{d_html}</div>{obj_html}</div>')
        if i < 3:
            n_c, n_p = fv[stages[i + 1]][0], fv[stages[i + 1]][1]
            r_c = ratio(n_c, c_) if (n_c is not None and c_) else None
            r_p = ratio(n_p, p_) if (n_p is not None and p_) else None
            dec = 2 if (r_c or 0) < 10 else 1
            parts.append(f'<div class="fl-conv"><span class="arrow">→</span><b>{brand.pct(r_c, dec) if r_c is not None else "—"}</b>'
                         f'<small>{conv_labels[i]}</small>{delta_html(r_c, r_p, points=True) if r_c is not None else ""}</div>')
    st.markdown(f'<div class="fl-hero-panel"><div class="fl-hero-label">Tunnel · {esc(fmt_period(start, end))}</div>'
                f'<div class="fl-funnel">{"".join(parts)}</div></div>', unsafe_allow_html=True)

    behind = {s: r for s, r in attain.items() if r < 100}
    if behind:
        s_ = min(behind, key=behind.get)
        st.markdown(f'<div class="fl-focus">Étape la plus en retard sur l\'objectif : <b>{esc(s_)}</b> '
                    f'({brand.num(behind[s_], 0)} % atteint). {esc(STAGE_ACTION[s_])}</div>', unsafe_allow_html=True)
    elif attain:
        st.markdown('<div class="fl-focus">Toutes les étapes suivies atteignent leur objectif sur la période.</div>', unsafe_allow_html=True)

    # Alertes
    shown, hidden = active_alerts()
    section("Alertes et actions recommandées",
            f"Calculées au {brand.day(end.date(), True)}. Cliquez sur « Marquer comme fait » quand l'action est réalisée : l'alerte disparaît "
            "(elle revient au bout de 7 jours si le problème persiste).")
    f1, f2 = st.columns([3, 2])
    stage_opts = obj_mod.STAGES + (["Système"] if any(a["stage"] == "Système" for a in shown) else [])
    sel_stage = f1.pills("Étape", stage_opts, default=stage_opts, selection_mode="multi", key="al_stage") or stage_opts
    sel_prio = f2.pills("Priorité", ["haute", "moyenne", "info"], default=["haute", "moyenne", "info"], selection_mode="multi",
                        format_func=lambda s_: brand.SEVERITY[s_]["label"], key="al_prio") or ["haute", "moyenne", "info"]
    view = [a for a in shown if a["stage"] in sel_stage and a["severite"] in sel_prio]
    order = {s: i for i, s in enumerate(obj_mod.STAGES + ["Système"])}
    view.sort(key=lambda a: ({"haute": 0, "moyenne": 1, "info": 2}.get(a["severite"], 3), order.get(a["stage"], 9)))
    if not view:
        st.success("Rien à traiter : aucun indicateur suivi n'est hors des seuils fixés.", icon=":material/check_circle:")
    cols = st.columns(2, gap="medium")
    for k, a in enumerate(view):
        with cols[k % 2]:
            alert_card(a, k)
    if hidden:
        with st.expander(f"Alertes traitées ({len(hidden)})"):
            for a in hidden:
                h1, h2 = st.columns([5, 1], vertical_alignment="center")
                h1.markdown(f"~~{esc(a['titre'])}~~  \n<span style='color:#6B7280;font-size:.8rem'>{esc(a['stage'])}</span>",
                            unsafe_allow_html=True)
                h2.button("Réafficher", key=f"undo_{a['key']}", on_click=restore_done, args=(a["key"],), type="tertiary")

    assistant_chat(shown)


@st.fragment(run_every=1)
def chat_live(job_id: str):
    """Réponse de l'assistant en cours de rédaction (elle continue si l'on change de page)."""
    job = JOBS.get(job_id)
    if job is None:
        return
    if not job.running:
        st.rerun(scope="app")
    with st.chat_message("assistant", avatar=":material/insights:"):
        if job.lines:
            with st.expander(f"Données consultées ({len(job.lines)})", icon=":material/database:"):
                st.markdown("\n".join(f"- {esc(x)}" for x in job.lines))
        if job.partial:
            st.markdown(job.partial + " ▍")
        else:
            st.caption("Analyse des données… vous pouvez changer de page, la réponse vous attendra ici.")


def _anthropic_key() -> str | None:
    try:
        if "ANTHROPIC_API_KEY" in st.secrets:
            return st.secrets["ANTHROPIC_API_KEY"]
    except Exception:  # noqa: BLE001
        pass
    return os.environ.get("ANTHROPIC_API_KEY")


def _secret(name: str) -> str | None:
    """Secret Streamlit ; pour Google Ads et Meta Ads, le compte connecté dans les Paramétrages passe d'abord."""
    if name in CONN_NAMES:
        ovr = _conn_state()["ovr"]
        if name in ovr:
            return ovr[name]
    return _raw_secret(name)


def _raw_secret(name: str) -> str | None:
    try:
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:  # noqa: BLE001
        pass
    return os.environ.get(name)


def _smtp() -> dict | None:
    """Réglages d'envoi direct (secrets SMTP_USER / SMTP_PASSWORD) ; None si non configuré."""
    return _jr().smtp_config(_secret)


CHAT_SUGGESTIONS = [
    "Pourquoi le nombre de visites du site a-t-il évolué sur la période ?",
    "Quel canal apporte les inscriptions au meilleur coût ?",
    "Que faire en priorité cette semaine pour atteindre les objectifs ?",
    "FLUGIA est-elle plus citée par les IA qu'il y a un mois ?",
]
TOOL_LABELS = {"lister_indicateurs": "Inventaire des indicateurs", "serie": "Lecture de l'évolution",
               "comparer": "Comparaison des périodes", "clients": "Lecture des comptes clients"}


def assistant_chat(alerts: list[dict]):
    """Section « Questions sur les données » : Claude répond en interrogeant les données du tableau de bord."""
    from flugia_tracking import assistant as ast_mod

    section("Questions sur les données",
            "Posez une question en français : l'assistant consulte les données de tous les outils (publicité, site, GEO, "
            "inscriptions, veille) et explique les chiffres.")
    key = _anthropic_key()
    if not key:
        st.info("L'assistant s'activera dès que la clé ANTHROPIC_API_KEY sera ajoutée aux secrets de l'application Streamlit "
                "(Manage app → Settings → Secrets).", icon=":material/key:")
        return
    ss.setdefault("chat", [])
    ss.setdefault("chat_n", 0)
    box = st.container(border=True, key="fl_chat")
    with box:
        if not ss["chat"]:
            st.markdown('<div class="fl-chat-empty">Exemples de questions</div>', unsafe_allow_html=True)
            pick = st.pills("Exemples", CHAT_SUGGESTIONS, label_visibility="collapsed", key=f"chat_sugg_{ss['chat_n']}")
        else:
            pick = None
        for msg in ss["chat"]:
            with st.chat_message(msg["role"], avatar=":material/person:" if msg["role"] == "user" else ":material/insights:"):
                st.markdown(msg["content"])
        cj = JOBS.get(ss.get("chat_job"))
        if cj and not cj.running:  # réponse arrivée (éventuellement pendant qu'on était sur une autre page)
            if cj.status == "termine":
                text = cj.result or "_Réponse vide._"
            else:
                why = ("la clé ANTHROPIC_API_KEY est refusée : vérifiez-la dans les secrets de l'application"
                       if (cj.error or "").startswith(("AuthenticationError", "PermissionDeniedError"))
                       else f"{(cj.error or 'erreur').split(':')[0]}, réessayez dans un instant")
                text = f"_L'assistant n'a pas pu répondre ({why})._"
            ss["chat"].append({"role": "assistant", "content": text})
            ss.pop("chat_job", None)
            st.rerun()
        if cj:
            chat_live(cj.id)
        typed = st.chat_input("Ex. : comment se fait-il que le site a chuté en nombre de visites ?", key="chat_in", disabled=bool(cj))
        question = typed or pick
        if question and not cj:
            ss["chat_n"] += 1
            ss["chat"].append({"role": "user", "content": question})
            tools = ast_mod.DataTools(m_all, accounts, METRIC_NAMES, METRIC_STAGE, AVG_METRICS)
            cbd = load_crunchbase(DB_URL)
            context = ast_mod.context_block(
                date.today(), fmt_period(start, end),
                f"comparée à {brand.day(pstart.date())} – {brand.day(pend.date(), True)}" if COMPARE_ON else "sans comparaison",
                alerts, runs, cbd.get("changes", []), cbd.get("events", []), OBJ)

            def work(job, history=[dict(m_) for m_ in ss["chat"]]):
                import anthropic

                client = anthropic.Anthropic(api_key=key)

                def on_tool(name, args):
                    detail = ", ".join(f"{v}" for k_, v in (args or {}).items() if k_ in ("indicateur", "group_by", "debut", "fin"))
                    job.log(f"{TOOL_LABELS.get(name, name)}" + (f" · {detail}" if detail else ""))

                for chunk in ast_mod.answer(client, history, tools, context, on_tool):
                    job.partial += str(chunk)
                return job.partial

            ss.setdefault("chat_sid", os.urandom(6).hex())
            job = start_job(f"chat:{ss['chat_sid']}", "Réponse de l'assistant", work, page=PG_HOME)
            ss["chat_job"] = job.id
            st.rerun()
    if ss["chat"]:
        st.button("Nouvelle conversation", icon=":material/restart_alt:", type="tertiary",
                  on_click=lambda: (ss.update(chat=[], chat_n=ss["chat_n"] + 1), ss.pop("chat_job", None)))


# ------------------------------------------------------------------ 2. Visibilité
def geo_block(context: str):
    g = geo_rate_points()
    last = g["value"].iloc[-1] if len(g) else None
    before = g["value"].iloc[-2] if len(g) > 1 else None
    ai_c, ai_p = tot(cur, "ai_sessions"), tot(prev, "ai_sessions")
    comp = m_all[(m_all["metric"] == "ai_mentions") & m_all["channel"].str.startswith("geo_concurrent:")]
    last_comp = comp[comp["day"] == comp["day"].max()] if not comp.empty else comp
    sessions = tot(cur, "sessions")
    left, right = st.columns([1.15, 1], gap="medium")
    with left:
        target = OBJ.get("geo_taux")
        if context == "visibilite":
            sub = f"Dernière mesure le {brand.day(g['day'].iloc[-1].date(), True)}" if len(g) else "Mesure chaque lundi"
            st.markdown(f'<div class="fl-geo"><h4>Visibilité dans les assistants IA (GEO)</h4><p>{esc(sub)} · '
                        f'questions posées à l\'IA par un prospect type</p></div>', unsafe_allow_html=True)
            st.write("")
            kpi_cards([
                {"titre": "Citée par les IA", "valeur": brand.pct(last, 0) if last is not None else "—", "cur": last, "prev": before,
                 "points": True, "aide": f"Objectif : {brand.pct(target, 0)} minimum" if target else "des questions testées"},
                {"titre": "Visites depuis les IA", "valeur": brand.num(ai_c, 0), "cur": ai_c, "prev": ai_p},
            ])
        else:
            st.markdown('<div class="fl-geo"><h4>Visites venant des assistants IA (GEO)</h4>'
                        '<p>ChatGPT, Perplexity, Gemini, Claude, Copilot…</p></div>', unsafe_allow_html=True)
            st.write("")
            kpi_cards([
                {"titre": "Visites depuis les IA", "valeur": brand.num(ai_c, 0), "cur": ai_c, "prev": ai_p},
                {"titre": "Part des visites totales", "valeur": brand.pct(ratio(ai_c, sessions), 1) if sessions else "—",
                 "cur": ratio(ai_c, sessions), "prev": ratio(ai_p, tot(prev, "sessions")), "points": True},
                {"titre": "Citée par les IA", "valeur": brand.pct(last, 0) if last is not None else "—", "cur": last, "prev": before, "points": True},
            ])
    with right:
        if context == "visibilite" and not last_comp.empty:
            sov = last_comp.assign(nom=last_comp["channel"].str.split(":", n=1).str[1]).groupby("nom")["value"].sum()
            tested = m_all[(m_all["metric"] == "ai_prompts_tested") & (m_all["day"] == comp["day"].max())]["value"].sum()
            flugia_hits = (last or 0) / 100 * tested if tested else None
            if flugia_hits is not None:
                sov = pd.concat([sov, pd.Series({"FLUGIA": flugia_hits})])
            sov = sov.sort_values()
            fig = go.Figure(go.Bar(x=sov.values, y=sov.index, orientation="h",
                                   marker_color=[C["cta"] if n == "FLUGIA" else "#C9D3DF" for n in sov.index],
                                   hovertemplate="%{y} : %{x:.0f} réponse(s)<extra></extra>"))
            fig.update_layout(title=dict(text="Marques citées dans les réponses IA (dernière mesure)", font=dict(size=13, color="#0F0F0F", family=FONT), x=0, xref="container", xanchor="left", pad=dict(l=20)))
            st.plotly_chart(style(fig, 70 + 30 * len(sov), legend=False).update_xaxes(tickformat=",d", rangemode="tozero")
                            .update_yaxes(type="category", tickmode="linear", ticksuffix="  ").update_layout(hovermode="closest", margin=dict(t=36)),
                            width="stretch")
        else:
            ai = cur[cur["metric"] == "ai_sessions"]
            if ai.empty:
                empty("Pas encore de visite venant d'un assistant IA sur la période.")
            else:
                fig = px.line(resample(ai), x="day", y="value", markers=True, color_discrete_sequence=["#7B61FF"])
                fig.update_layout(title=dict(text="Évolution des visites venant des IA", font=dict(size=13, color="#0F0F0F", family=FONT), x=0, xref="container", xanchor="left", pad=dict(l=20)))
                st.plotly_chart(style(fig, 260, legend=False).update_layout(margin=dict(t=36)), width="stretch")


def page_visibilite():
    page_header("Visibilité", "Vues de la marque", "Combien de personnes voient FLUGIA, sur quels canaux et à quel coût ?")
    v_c, v_p = visibility_rows(cur)["value"].sum(), visibility_rows(prev)["value"].sum()
    clicks_c, clicks_p = tot(cur, "clicks"), tot(prev, "clicks")
    spend_c, spend_p = tot(cur, "spend"), tot(prev, "spend")
    paid_imp_c = tot(cur[cur["channel"].isin(["google_ads", "meta_ads", "linkedin_ads"])], "impressions")
    paid_imp_p = tot(prev[prev["channel"].isin(["google_ads", "meta_ads", "linkedin_ads"])], "impressions")
    budget = objective("budget_pub")
    kpi_cards(hero=True, items=[
        {"titre": "Vues (tous canaux)", "valeur": brand.num(v_c, 0), "cur": v_c, "prev": v_p,
         "aide": f"Objectif : {brand.num(objective('impressions'), 0)}" if objective("impressions") else None},
        {"titre": "Clics", "valeur": brand.num(clicks_c, 0), "cur": clicks_c, "prev": clicks_p},
        {"titre": "Taux de clic", "valeur": brand.pct(ratio(clicks_c, v_c), 2), "cur": ratio(clicks_c, v_c), "prev": ratio(clicks_p, v_p), "points": True},
        {"titre": "Dépenses publicitaires", "valeur": brand.eur(spend_c), "cur": spend_c, "prev": spend_p, "good_up": False,
         "aide": f"Budget sur la période : {brand.eur(budget)}" if budget else None},
        {"titre": "Coût pour 1 000 vues", "valeur": brand.eur(ratio(spend_c, paid_imp_c, 1000)) if paid_imp_c else "—",
         "cur": ratio(spend_c, paid_imp_c, 1000), "prev": ratio(spend_p, paid_imp_p, 1000), "good_up": False, "aide": "publicité uniquement"},
        {"titre": "Recherches « flugia »", "valeur": brand.num(tot(cur, "branded_searches"), 0), "cur": tot(cur, "branded_searches"),
         "prev": tot(prev, "branded_searches"), "aide": "notoriété (Google)"},
    ])

    section("Répartition et évolution", "Quels canaux génèrent les vues, et comment elles évoluent.")
    vis = visibility_rows(cur).dropna(subset=["famille"])
    l, r = st.columns([1, 1.6], gap="medium")
    with l:
        if vis.empty:
            empty("Pas de vues mesurées sur la période.")
        else:
            share = vis.groupby("famille")["value"].sum().reset_index()
            share["famille"] = share["famille"].map(fam_label)
            st.plotly_chart(donut(share, "famille", "value", {fam_label(k): v for k, v in FAMILY_COLORS.items()}, center=brand.num(v_c, 0)),
                            width="stretch")
    with r:
        if not vis.empty:
            t = resample(vis.assign(famille=vis["famille"].map(fam_label)), "famille")
            fig = px.line(t, x="day", y="value", color="famille", markers=True,
                          color_discrete_map={fam_label(k): v for k, v in FAMILY_COLORS.items()}, labels={"famille": ""})
            st.plotly_chart(style(fig, 300), width="stretch")

    section("GEO : présence dans les réponses des IA", "Part des questions de prospects pour lesquelles une IA (Claude) cite FLUGIA, mesurée chaque lundi.")
    geo_block("visibilite")

    section("Détail par canal", "Ce qui fonctionne le mieux : volume, taux de clic et coût de chaque canal.")
    rows = []
    for ch in sorted(set(visibility_rows(m)["channel"])):
        vc = visibility_rows(cur[cur["channel"] == ch])["value"].sum()
        vp = visibility_rows(prev[prev["channel"] == ch])["value"].sum()
        if not vc and not vp:
            continue
        clicks, spend = tot(cur, "clicks", ch), tot(cur, "spend", ch)
        rows.append({"Canal": label(ch), "Vues": vc, "Évolution": (100 * (vc - vp) / vp) if vp else None,
                     "Clics": clicks or None, "Taux de clic": ratio(clicks, vc) if clicks else None,
                     "Dépenses": spend or None, "Coût / 1 000 vues": ratio(spend, vc, 1000) if spend else None})
    if rows:
        vt = numeric(pd.DataFrame(rows)).sort_values("Vues", ascending=False)
        vt = dash(vt, {"Clics": lambda v: brand.num(v, 0), "Taux de clic": lambda v: brand.pct(v, 2), "Dépenses": brand.eur,
                       "Coût / 1 000 vues": lambda v: f"{brand.num(v, 2)} €"})
        fl_table(vt, hide_index=True, width="stretch",
                     column_config={
                         "Vues": st.column_config.ProgressColumn("Vues", format="%d", min_value=0, max_value=float(max(r_["Vues"] for r_ in rows))),
                         "Évolution": st.column_config.NumberColumn(f"Évolution ({COMPARE_TXT})", format="%+.0f %%"),
                         })
    sp = cur[cur["metric"] == "spend"]
    if not sp.empty:
        section("Dépenses publicitaires", "Répartition du budget par régie.")
        l, r = st.columns([1, 1.6], gap="medium")
        with l:
            sh = sp.groupby("canal")["value"].sum().reset_index()
            st.plotly_chart(donut(sh, "canal", "value", AD_COLORS, center=brand.eur(spend_c)), width="stretch")
        with r:
            fig = px.bar(resample(sp, "canal"), x="day", y="value", color="canal", color_discrete_map=AD_COLORS, labels={"canal": ""})
            st.plotly_chart(style(fig, 300, money=True), width="stretch")


# ------------------------------------------------------------------ 3. Intérêt
def page_interet():
    page_header("Intérêt", "Visites du site", "Combien de personnes viennent sur flugia.com, d'où, et que font-elles sur le site ?")
    s_c, s_p = tot(cur, "sessions"), tot(prev, "sessions")
    ref_c, ref_p = tot(cur, "referral_sessions"), tot(prev, "referral_sessions")
    items = [
        {"titre": "Visites du site", "valeur": brand.num(s_c, 0), "cur": s_c, "prev": s_p,
         "aide": f"Objectif : {brand.num(objective('sessions'), 0)}" if objective("sessions") else None},
        {"titre": "Taux vue → visite", "valeur": brand.pct(ratio(s_c, visibility_rows(cur)["value"].sum()), 2),
         "cur": ratio(s_c, visibility_rows(cur)["value"].sum()), "prev": ratio(s_p, visibility_rows(prev)["value"].sum()), "points": True},
        {"titre": "Visites depuis les IA", "valeur": brand.num(tot(cur, "ai_sessions"), 0), "cur": tot(cur, "ai_sessions"), "prev": tot(prev, "ai_sessions")},
        {"titre": "Visites via sites référents", "valeur": brand.num(ref_c, 0), "cur": ref_c, "prev": ref_p, "aide": "presse, partenaires, annuaires"},
    ]
    if tot(cur, "visitors"):
        items.insert(1, {"titre": "Visiteurs", "valeur": brand.num(tot(cur, "visitors"), 0), "cur": tot(cur, "visitors"), "prev": tot(prev, "visitors")})
    kpi_cards(items, hero=True)

    section("D'où viennent les visites", "Répartition par source et tendance du trafic.")
    s = cur[cur["metric"] == "sessions"]
    l, r = st.columns([1, 1.6], gap="medium")
    if s.empty:
        empty("Pas de visites mesurées sur la période (GA4).")
    else:
        with l:
            sh = s.assign(source=s["channel"].map(lambda c: label(c).replace("Site · ", ""))).groupby("source")["value"].sum().reset_index()
            st.plotly_chart(donut(sh, "source", "value", center=brand.num(s_c, 0)), width="stretch")
        with r:
            t = resample(s)
            tp = resample(prev[prev["metric"] == "sessions"]) if COMPARE_ON else pd.DataFrame()
            fig = go.Figure(go.Scatter(x=t["day"], y=t["value"], name="Période", mode="lines+markers", line=dict(color=C["main"])))
            if COMPARE_ON and not tp.empty:
                shift = start - pstart
                fig.add_trace(go.Scatter(x=tp["day"] + shift, y=tp["value"], name="Période de comparaison", mode="lines",
                                         line=dict(color="#C9D3DF", dash="dot")))
            st.plotly_chart(style(fig, 300), width="stretch")

    section("GEO : trafic venant des assistants IA", "Visites arrivant depuis ChatGPT, Claude, Perplexity, Gemini ou Copilot, et citation de FLUGIA par les IA.")
    geo_block("interet")

    if not s.empty:
        section("Détail par source", "Volume, évolution et capacité de chaque source à générer des inscriptions.")
        t = s.groupby("canal")["value"].sum().rename("Visites").reset_index()
        tp = prev[prev["metric"] == "sessions"].groupby("canal")["value"].sum().rename("prev").reset_index()
        sg = cur[cur["metric"] == "web_signups"].groupby("canal")["value"].sum().rename("Inscriptions").reset_index()
        t = t.merge(tp, on="canal", how="left").merge(sg, on="canal", how="left").fillna(0)
        t["Évolution"] = [(100 * (a_ - b_) / b_) if b_ else None for a_, b_ in zip(t["Visites"], t["prev"])]
        t["Taux d'inscription"] = 100 * t["Inscriptions"] / t["Visites"].where(t["Visites"] > 0)
        t["canal"] = t["canal"].str.replace("Site · ", "", regex=False)
        if sg.empty:  # inscriptions suivies par la base de l'application : voir l'onglet Conversion
            t = t.drop(columns=["Inscriptions", "Taux d'inscription"])
        fl_table(t.drop(columns="prev").rename(columns={"canal": "Source"}).sort_values("Visites", ascending=False), hide_index=True,
                     width="stretch", column_config={
                         "Visites": st.column_config.ProgressColumn(format="%d", min_value=0, max_value=float(t["Visites"].max())),
                         "Évolution": st.column_config.NumberColumn(f"Évolution ({COMPARE_TXT})", format="%+.0f %%"),
                         "Inscriptions": st.column_config.NumberColumn(format="%d"),
                         "Taux d'inscription": st.column_config.NumberColumn(format="%.2f %%")})

    beh = m_all[m_all["channel"] == "clarity"]
    section("Comportement sur le site (Microsoft Clarity)", "Engagement des visiteurs et signaux de frustration.")
    bc, bp = between(beh, "day", start, end), between(beh, "day", pstart, pend)
    if bc.empty:
        empty("Pas encore de relevé Clarity sur la période (collecte quotidienne, historique limité à 3 jours par appel).")
    else:
        items = []
        for lbl, metric, how, good_up, unit in BEHAVIOR:
            vc, vp = bc[bc["metric"] == metric]["value"], bp[bp["metric"] == metric]["value"]
            if vc.empty:
                continue
            c_ = vc.sum() if how == "sum" else vc.mean()
            p_ = (vp.sum() if how == "sum" else vp.mean()) if not vp.empty else None
            val = brand.pct(c_, 1) if unit == "%" else (f"{brand.num(c_, 0)} s" if unit == "s" else brand.num(c_, 1 if how == "avg" else 0))
            items.append({"titre": lbl, "valeur": val, "cur": c_, "prev": p_, "good_up": good_up, "points": unit == "%"})
        kpi_cards(items)
        st.caption(f"{bc['day'].nunique()} jour(s) mesuré(s) sur la période. Les signaux de frustration (rage clicks, clics morts) doivent baisser.")

    r_ = m[m["metric"].isin(["referral_sessions", "referral_signups"])]
    if not r_.empty:
        section("Sites référents", "Presse, partenaires et annuaires qui envoient des visiteurs.")
        r_ = r_.assign(site=r_["channel"].str.split(":", n=1).str[1])
        rc = between(r_, "day", start, end).pivot_table(index="site", columns="metric", values="value", aggfunc="sum").fillna(0)
        rp = between(r_, "day", pstart, pend).pivot_table(index="site", columns="metric", values="value", aggfunc="sum").fillna(0)
        out = pd.DataFrame({"Visites": rc.get("referral_sessions", pd.Series(dtype=float)),
                            "Période de comparaison": rp.get("referral_sessions", pd.Series(dtype=float)),
                            "Inscriptions": rc.get("referral_signups", pd.Series(dtype=float))}).fillna(0)
        out["Première visite"] = r_[r_["metric"] == "referral_sessions"].groupby("site")["day"].min().dt.strftime("%d/%m/%Y")
        out = out[(out["Visites"] > 0) | (out["Période de comparaison"] > 0)].sort_values("Visites", ascending=False)
        fl_table(out.reset_index().rename(columns={"site": "Site"}), hide_index=True, width="stretch")


# ------------------------------------------------------------------ 4. Conversion
def page_conversion():
    page_header("Conversion", "Inscriptions", "Combien de visiteurs s'inscrivent à l'essai gratuit ou réservent une démo, et par quel canal ?")
    sg_c, sg_p = signups(start, end), signups(pstart, pend)
    s_c, s_p = tot(cur, "sessions"), tot(prev, "sessions")
    d_c, d_p = demos(cur), demos(prev)
    sp_c, sp_p = tot(cur, "spend"), tot(prev, "spend")
    kpi_cards(hero=True, items=[
        {"titre": "Inscriptions", "valeur": brand.num(sg_c, 0), "cur": sg_c, "prev": sg_p,
         "aide": f"Objectif : {brand.num(objective('signups'), 0)}" if objective("signups") else ("base de l'application" if not acc.empty else "événement GA4")},
        {"titre": "Taux visite → inscription", "valeur": brand.pct(ratio(sg_c, s_c), 2), "cur": ratio(sg_c, s_c), "prev": ratio(sg_p, s_p), "points": True,
         "aide": f"Objectif : {brand.pct(OBJ['taux_inscription'], 1)}" if OBJ.get("taux_inscription") else None},
        {"titre": "Démos réservées", "valeur": brand.num(d_c, 0), "cur": d_c, "prev": d_p,
         "aide": f"Objectif : {brand.num(objective('demos_booked'), 0)}" if objective("demos_booked") else "pages de remerciement"},
        {"titre": "Coût par inscription", "valeur": brand.eur(sp_c / sg_c) if sg_c and sp_c else "—",
         "cur": sp_c / sg_c if sg_c and sp_c else None, "prev": sp_p / sg_p if sg_p and sp_p else None, "good_up": False, "aide": "dépenses pub ÷ inscriptions"},
    ])

    section("Origine des inscriptions et tendance", "Canal d'arrivée des nouveaux inscrits et évolution des inscriptions sur la période.")
    if not acc.empty:
        a_cur = acc[(acc["created_at"] >= start) & (acc["created_at"] <= end)]
        by = a_cur.groupby("famille").size().rename("value").reset_index()
        trend = pd.DataFrame({"day": a_cur["created_at"], "value": 1.0})
    else:
        w = cur[cur["metric"] == "web_signups"]
        by = w.dropna(subset=["famille"]).groupby("famille")["value"].sum().reset_index()
        trend = w[["day", "value"]]
    l, r = st.columns([1, 1.6], gap="medium")
    with l:
        if by.empty or by["value"].sum() == 0:
            empty("Pas d'inscription mesurée sur la période.")
        else:
            by["famille"] = by["famille"].map(fam_label)
            st.plotly_chart(donut(by, "famille", "value", {fam_label(k): v for k, v in FAMILY_COLORS.items()}, center=brand.num(sg_c, 0)),
                            width="stretch")
    with r:
        frames = []
        if not trend.empty:
            frames.append(resample(trend).assign(serie="Inscriptions"))
        dm = cur[cur["metric"].isin(["demos_booked"])] if tot(cur, "demos_booked") else cur[cur["metric"] == "web_demo_requests"]
        if not dm.empty:
            frames.append(resample(dm).assign(serie="Démos réservées"))
        if frames:
            fig = px.line(pd.concat(frames), x="day", y="value", color="serie", markers=True,
                          color_discrete_map={"Inscriptions": C["cta"], "Démos réservées": C["cyan"]}, labels={"serie": ""})
            st.plotly_chart(style(fig, 300), width="stretch")

    section("Performance par canal", "Quel canal convertit le mieux, et à quel coût par inscription.")
    rows = []
    sess = cur[cur["metric"] == "sessions"].dropna(subset=["famille"]).groupby("famille")["value"].sum()
    spend = cur[cur["metric"] == "spend"].dropna(subset=["famille"]).groupby("famille")["value"].sum()
    sgs = by.assign(famille=by["famille"]).set_index("famille")["value"] if not by.empty else pd.Series(dtype=float)
    for f in chosen:
        v, sgn, sp = sess.get(f, 0), sgs.get(fam_label(f), 0), spend.get(f, 0)
        if not v and not sgn:
            continue
        rows.append({"Canal": fam_label(f), "Visites": v, "Inscriptions": sgn, "Taux d'inscription": ratio(sgn, v) if v else None,
                     "Dépenses": sp or None, "Coût par inscription": sp / sgn if sp and sgn else None})
    if rows:
        ct = numeric(pd.DataFrame(rows)).sort_values("Inscriptions", ascending=False)
        ct = dash(ct, {"Taux d'inscription": lambda v: brand.pct(v, 2), "Dépenses": brand.eur, "Coût par inscription": brand.eur})
        fl_table(ct, hide_index=True, width="stretch",
                     column_config={"Visites": st.column_config.NumberColumn(format="%d"),
                                    "Inscriptions": st.column_config.ProgressColumn(format="%d", min_value=0, max_value=float(max(r_["Inscriptions"] for r_ in rows) or 1)),
                                    })
    else:
        empty("Pas assez de données pour comparer les canaux sur la période.")

    d = cur[cur["metric"].isin(["demos_booked", "demos_held", "demos_cancelled", "web_demo_requests"])]
    if not d.empty:
        section("Démos", "Réservations par langue de page (FR, NL, EN) et tenue des rendez-vous.")
        d = d.assign(serie=d["metric"].map(METRIC_NAMES))
        fig = px.bar(resample(d, "serie"), x="day", y="value", color="serie", barmode="group", labels={"serie": ""})
        st.plotly_chart(style(fig, 260), width="stretch")


# ------------------------------------------------------------------ 5. Rétention
def page_retention():
    page_header("Rétention", "Paiements", "Combien d'essais deviennent clients payants, et combien restent ?")
    mrr = m_all[m_all["metric"] == "mrr"].sort_values("day")
    if acc.empty:
        empty("Cette page s'activera quand la base de l'application (ou la facturation Stripe) sera raccordée : clients payants, "
              "conversion après l'essai, revenu mensuel, résiliations et comptes à relancer.")
        if not mrr.empty:
            kpi_cards([{"titre": "Revenu mensuel récurrent", "valeur": brand.eur(mrr["value"].iloc[-1])}], hero=True)
        return
    a = acc
    pay_c, pay_p = payments(start, end), payments(pstart, pend)
    ended = a[(a["trial_ends_at"] >= start) & (a["trial_ends_at"] <= end)]
    ended_p = a[(a["trial_ends_at"] >= pstart) & (a["trial_ends_at"] <= pend)]
    conv = 100 * ended["converted_at"].notna().mean() if len(ended) else None
    conv_p = 100 * ended_p["converted_at"].notna().mean() if len(ended_p) else None
    paying = a[a["status"].isin(["active", "past_due"])]
    churn_c = float(((a["churned_at"] >= start) & (a["churned_at"] <= end)).sum())
    churn_p = float(((a["churned_at"] >= pstart) & (a["churned_at"] <= pend)).sum())
    mrr_c = between(mrr, "day", start, end)["value"]
    mrr_p = between(mrr, "day", pstart, pend)["value"]
    kpi_cards(hero=True, items=[
        {"titre": "Nouveaux clients payants", "valeur": brand.num(pay_c, 0), "cur": pay_c, "prev": pay_p,
         "aide": f"Objectif : {brand.num(objective('trial_conversions'), 0)}" if objective("trial_conversions") else None},
        {"titre": "Conversion après l'essai", "valeur": brand.pct(conv, 0), "cur": conv, "prev": conv_p, "points": True,
         "aide": f"{len(ended)} essai(s) terminé(s) sur la période"},
        {"titre": "Clients payants actifs", "valeur": brand.num(len(paying), 0), "aide": "aujourd'hui"},
        {"titre": "Revenu mensuel récurrent", "valeur": brand.eur(mrr_c.iloc[-1]) if len(mrr_c) else "—",
         "cur": mrr_c.iloc[-1] if len(mrr_c) else None, "prev": mrr_p.iloc[-1] if len(mrr_p) else None},
        {"titre": "Résiliations", "valeur": brand.num(churn_c, 0), "cur": churn_c, "prev": churn_p, "good_up": False},
    ])

    section("Origine des clients et revenu", "Canal d'origine des clients payants et évolution du revenu mensuel récurrent.")
    l, r = st.columns([1, 1.6], gap="medium")
    conv_rows = a[(a["converted_at"] >= start) & (a["converted_at"] <= end)]
    with l:
        if conv_rows.empty:
            empty("Aucun nouveau client sur la période.")
        else:
            by = conv_rows.groupby("famille").size().rename("value").reset_index()
            by["famille"] = by["famille"].map(fam_label)
            st.plotly_chart(donut(by, "famille", "value", {fam_label(k): v for k, v in FAMILY_COLORS.items()}, center=brand.num(pay_c, 0)),
                            width="stretch")
    with r:
        if not mrr.empty:
            t = between(mrr, "day", start, end)
            t = t.groupby(pd.Grouper(key="day", freq={"Jour": "D", "Semaine": "W-MON", "Mois": "MS"}.get(GRAN, "D")))["value"].last().reset_index()
            fig = px.area(t, x="day", y="value", color_discrete_sequence=[C["deep"]])
            fig.update_traces(fillcolor="rgba(19,52,203,0.08)")
            fig.update_layout(title=dict(text="Revenu mensuel récurrent", font=dict(size=13, color="#0F0F0F", family=FONT), x=0, xref="container", xanchor="left", pad=dict(l=20)))
            st.plotly_chart(style(fig, 300, money=True, legend=False).update_layout(margin=dict(t=36)), width="stretch")

    section("Conversion par canal", "Taux d'essais convertis en clients, par canal d'origine (essais terminés sur la période).")
    if len(ended):
        g = ended.groupby("famille").agg(Essais=("account_id", "count"), Clients=("converted_at", "count")).reset_index()
        g["Taux de conversion"] = 100 * g["Clients"] / g["Essais"]
        g["famille"] = g["famille"].map(fam_label)
        fig = px.bar(g.sort_values("Taux de conversion"), x="Taux de conversion", y="famille", orientation="h",
                     color_discrete_sequence=[C["cta"]], text=g.sort_values("Taux de conversion")["Taux de conversion"].map(lambda v: brand.pct(v, 0)))
        fig = style(fig, 60 + 36 * len(g), legend=False).update_layout(hovermode="closest")
        fig.update_yaxes(type="category", tickmode="linear", ticksuffix="  ").update_xaxes(ticksuffix=" %", range=[0, 100])
        fig.update_traces(hovertemplate="%{y} : %{x:.0f} %<extra></extra>")
        st.plotly_chart(fig, width="stretch")

    section("Comptes à traiter", "Essais à relancer et clients à risque : la liste des comptes qui demandent une action commerciale.")
    t1, t2, t3 = st.tabs(["Essais à conclure", "Essais non activés", "Clients à risque"])
    today = pd.Timestamp(end)
    cols = {"name": "Compte", "famille": "Origine", "created_at": st.column_config.DateColumn("Inscription", format="DD/MM/YYYY"),
            "trial_ends_at": st.column_config.DateColumn("Fin d'essai", format="DD/MM/YYYY"), "usage_7d": "Crédits 7 j",
            "usage_30d": "Crédits 30 j", "usage_prev_30d": "Crédits 30 j préc.", "mrr": st.column_config.NumberColumn("MRR", format="%.0f €")}
    trial = a[a["status"] == "trial"]
    with t1:
        hot = trial[(trial["usage_7d"].fillna(0) >= 20)].sort_values("trial_ends_at")
        if hot.empty:
            empty("Aucun essai actif à forte utilisation.")
        else:
            fl_table(hot[["name", "famille", "created_at", "trial_ends_at", "usage_7d"]], hide_index=True, width="stretch", column_config=cols)
    with t2:
        cold = trial[trial["activated_at"].isna() & ((today - trial["created_at"]).dt.days >= 3)].sort_values("created_at")
        if cold.empty:
            empty("Aucun essai bloqué.")
        else:
            fl_table(cold[["name", "famille", "created_at", "trial_ends_at"]], hide_index=True, width="stretch", column_config=cols)
    with t3:
        risk = paying[(paying["usage_prev_30d"].fillna(0) >= 20) & (paying["usage_30d"].fillna(0) < 0.5 * paying["usage_prev_30d"].fillna(0))]
        if risk.empty:
            empty("Aucun client dont l'usage s'effondre.")
        else:
            fl_table(risk[["name", "famille", "usage_30d", "usage_prev_30d", "mrr"]], hide_index=True, width="stretch", column_config=cols)


# ------------------------------------------------------------------ 6. GEO
def geo_questions() -> dict[str, str]:
    try:
        cfg = yaml.safe_load((ROOT / "config" / "geo_prompts.yaml").read_text(encoding="utf-8"))
        return {q["id"]: q["question"] for q in cfg.get("questions", [])}
    except Exception:
        return {}


def geo_content():
    """Onglet GEO de l'Explorer : citation de FLUGIA dans les réponses des IA."""
    st.caption("Chaque lundi, Claude pose les questions d'un prospect type et vérifie si FLUGIA est citée.")
    g = geo_rate_points()
    if g.empty:
        empty("Pas encore de mesure GEO. La mesure est faite chaque lundi à partir des questions de config/geo_prompts.yaml.")
        return
    q = m_all[(m_all["metric"] == "ai_mentioned") & m_all["channel"].str.startswith("geo:")].copy()
    q["qid"] = q["channel"].str.split(":", n=1).str[1]
    last_day_geo = g["day"].iloc[-1]
    last_q = q[q["day"] == last_day_geo]
    target = OBJ.get("geo_taux")
    kpi_cards(hero=True, items=[
        {"titre": "Citée par les IA (dernière mesure)", "valeur": brand.pct(g["value"].iloc[-1], 0), "cur": g["value"].iloc[-1],
         "prev": g["value"].iloc[-2] if len(g) > 1 else None, "points": True,
         "aide": f"Objectif : {brand.pct(target, 0)}" if target else brand.day(last_day_geo.date(), True)},
        {"titre": "Questions où FLUGIA est citée", "valeur": f"{int(last_q['value'].sum())} / {len(last_q)}" if len(last_q) else "—"},
        {"titre": "Moyenne sur la période", "valeur": brand.pct(between(g, "day", start, end)["value"].mean(), 0) if len(between(g, "day", start, end)) else "—"},
        {"titre": "Visites depuis les IA", "valeur": brand.num(tot(cur, "ai_sessions"), 0), "cur": tot(cur, "ai_sessions"), "prev": tot(prev, "ai_sessions")},
    ])

    section("Évolution du taux de citation", "Part des questions testées pour lesquelles une IA cite FLUGIA.")
    fig = px.line(g, x="day", y="value", markers=True, color_discrete_sequence=["#7B61FF"])
    if target:
        fig.add_hline(y=target, line_dash="dot", line_color="#9AA5B1", annotation_text=f"Objectif {brand.pct(target, 0)}",
                      annotation_font_color="#6B7280")
    fig.update_yaxes(range=[0, 100])
    st.plotly_chart(style(fig, 280, percent=True, legend=False), width="stretch")

    section("Historique par question", "Chaque colonne est une mesure hebdomadaire : bleu = FLUGIA citée, gris = absente.")
    labels = geo_questions()
    piv = q.pivot_table(index="qid", columns="day", values="value", aggfunc="max").sort_index(axis=1).iloc[:, -16:]
    if piv.empty:
        empty("Pas encore d'historique par question.")
    else:
        rate = piv.mean(axis=1).mul(100)
        piv = piv.loc[rate.sort_values(ascending=True).index]
        names = [((labels.get(i) or i.replace("_", " "))[:70] + ("…" if len(labels.get(i) or i) > 70 else "")) for i in piv.index]
        names = [f"{n}  ·  {brand.pct(rate[i], 0)}" for n, i in zip(names, piv.index)]
        heat = go.Figure(go.Heatmap(
            z=piv.values, x=[d.strftime("%d/%m") for d in piv.columns], y=names, zmin=0, zmax=1,
            colorscale=[[0, "#EEF2F7"], [0.5, "#EEF2F7"], [0.5, C["cta"]], [1, C["cta"]]], showscale=False, xgap=3, ygap=3,
            customdata=[[("Citée" if v == 1 else "Non citée" if v == 0 else "Non mesurée") for v in row] for row in piv.values],
            hovertemplate="%{y}<br>%{x} : %{customdata}<extra></extra>"))
        heat.update_layout(height=60 + 38 * len(piv), margin=dict(l=0, r=0, t=10, b=0), font=dict(family=FONT, size=12, color="#3F3F3F"),
                           plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
        heat.update_xaxes(side="top", showgrid=False)
        heat.update_yaxes(showgrid=False)
        st.plotly_chart(heat, width="stretch")
        with st.expander("Voir les questions complètes"):
            for i in piv.index[::-1]:
                st.markdown(f"**{brand.pct(rate[i], 0)}** · {labels.get(i, i)}")

    comp = m_all[(m_all["metric"] == "ai_mentions") & m_all["channel"].str.startswith("geo_concurrent:")]
    if not comp.empty:
        section("Concurrents cités dans les réponses", "Nombre de réponses citant chaque concurrent, mesure après mesure.")
        comp = comp.assign(concurrent=comp["channel"].str.split(":", n=1).str[1])
        fig = px.line(comp.groupby(["day", "concurrent"])["value"].sum().reset_index(), x="day", y="value", color="concurrent", markers=True,
                      labels={"concurrent": ""})
        st.plotly_chart(style(fig, 300), width="stretch")


# ------------------------------------------------------------------ 7. Explorer
def page_explorer():
    page_header("Explorer", "Explorer les données", "Analysez n'importe quel indicateur, ou suivez la citation de FLUGIA par les IA (GEO).")
    t_ind, t_geo = st.tabs(["Indicateurs", "GEO : citations par les IA"])
    with t_ind:
        SEC["flat"] = True
        explorer_indicators()
    with t_geo:
        SEC.update(n=0, flat=False)
        geo_content()


def explorer_indicators():
    section("Choisir l'indicateur", "Un indicateur, éventuellement comparé à un second, découpé par canal ou par source.")
    present = [x for x in METRIC_NAMES if x in set(m["metric"])] + sorted(set(m["metric"]) - set(METRIC_NAMES))
    stage_of_m = lambda x: METRIC_STAGE.get(x, "Comportement" if x.startswith("clarity_") else "Autres")  # noqa: E731
    order = {s: i for i, s in enumerate(obj_mod.STAGES + ["Comportement", "Autres"])}
    present.sort(key=lambda x: order.get(stage_of_m(x), 9))
    c1, c2, c3, c4 = st.columns([2.4, 2.4, 1.5, 1.6])
    met = c1.selectbox("Indicateur", present, index=present.index("sessions") if "sessions" in present else 0,
                       format_func=lambda x: f"{stage_of_m(x)} · {METRIC_NAMES.get(x, x)}")
    met2 = c2.selectbox("Comparer avec (facultatif)", [None] + [x for x in present if x != met],
                        format_func=lambda x: "—" if x is None else f"{stage_of_m(x)} · {METRIC_NAMES.get(x, x)}")
    split = c3.selectbox("Découper par", ["Canal", "Source détaillée", "Aucun"])
    kind = c4.selectbox("Graphique", ["Courbes", "Barres empilées", "Barres groupées", "Camembert", "Tableau"])
    how = "mean" if met in AVG_METRICS else "sum"

    ex = cur[cur["metric"] == met]
    if ex.empty:
        empty("Aucune donnée pour cet indicateur sur la période et les canaux choisis.")
        return
    by = {"Canal": "famille", "Source détaillée": "canal", "Aucun": None}[split]
    if by == "famille":
        ex = ex.assign(famille=ex["famille"].map(lambda f: fam_label(f) if isinstance(f, str) else "Sans canal"))
    total_c = ex["value"].agg(how)
    total_p = prev[prev["metric"] == met]["value"].agg(how) if not prev[prev["metric"] == met].empty else None
    kpi_cards([{"titre": METRIC_NAMES.get(met, met) + (" (moyenne)" if how == "mean" else ""), "valeur": brand.num(total_c),
                "cur": total_c, "prev": total_p}])
    section("Évolution" if kind != "Camembert" else "Répartition", f"{METRIC_NAMES.get(met, met)} · {fmt_period(start, end)}")
    if kind == "Camembert" and by:
        sh = ex.groupby(by)["value"].agg(how).reset_index()
        st.plotly_chart(donut(sh, by, "value", height=380), width="stretch")
    elif kind != "Tableau":
        r_ = resample(ex, by, how)
        if kind == "Courbes" or kind == "Camembert":
            fig = px.line(r_, x="day", y="value", color=by, markers=True, labels={by or "": ""})
        else:
            fig = px.bar(r_, x="day", y="value", color=by, barmode="stack" if kind == "Barres empilées" else "group", labels={by or "": ""})
        if met2:
            from plotly.subplots import make_subplots
            sec = resample(cur[cur["metric"] == met2], None, "mean" if met2 in AVG_METRICS else "sum")
            fig2 = make_subplots(specs=[[{"secondary_y": True}]])
            for tr in fig.data:
                fig2.add_trace(tr, secondary_y=False)
            fig2.add_trace(go.Scatter(x=sec["day"], y=sec["value"], name=METRIC_NAMES.get(met2, met2), mode="lines",
                                      line=dict(color="#9AA5B1", dash="dot", width=2)), secondary_y=True)
            fig2.update_layout(barmode=fig.layout.barmode)
            fig = fig2
        st.plotly_chart(style(fig, 380), width="stretch")

    section("Tableau", "Totaux par découpage, comparés à la période de comparaison.")
    key = by or "metric"
    t = ex.groupby(key)["value"].agg(how).rename("Période").reset_index()
    pp = prev[prev["metric"] == met]
    if by == "famille":
        pp = pp.assign(famille=pp["famille"].map(lambda f: fam_label(f) if isinstance(f, str) else "Sans canal"))
    tp = pp.groupby(key)["value"].agg(how).rename("Comparaison").reset_index() if not pp.empty else pd.DataFrame(columns=[key, "Comparaison"])
    t = t.merge(tp, on=key, how="left")
    t["Évolution"] = [(100 * (a_ - b_) / b_) if b_ else None for a_, b_ in zip(t["Période"], t["Comparaison"].fillna(0))]
    t = t.rename(columns={"famille": "Canal", "canal": "Source", "metric": "Indicateur"}).sort_values("Période", ascending=False)
    fl_table(t, hide_index=True, width="stretch",
                 column_config={"Période": st.column_config.NumberColumn(format="localized"),
                                "Comparaison": st.column_config.NumberColumn(format="localized"),
                                "Évolution": st.column_config.NumberColumn(format="%+.0f %%")})
    detail = resample(ex, by, how).rename(columns={"day": "Date", "value": METRIC_NAMES.get(met, met)})
    st.download_button("Télécharger en CSV", detail.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       file_name=f"flugia-{met}-{start.date()}-{end.date()}.csv", mime="text/csv", icon=":material/download:")


# ------------------------------------------------------------------ 8. Paramétrages
SETUP_SQL = """-- À exécuter une fois dans Supabase (SQL Editor)
CREATE TABLE IF NOT EXISTS ui_objectifs (cle TEXT PRIMARY KEY, valeur DOUBLE PRECISION, updated_at TEXT);
CREATE TABLE IF NOT EXISTS ui_alertes_traitees (alert_key TEXT PRIMARY KEY, done_at TEXT NOT NULL, done_by TEXT);
CREATE TABLE IF NOT EXISTS ui_parametres (cle TEXT PRIMARY KEY, valeur TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS ui_evenements (id TEXT PRIMARY KEY, cree_le TEXT NOT NULL, type TEXT NOT NULL, description TEXT, reporte_le TEXT);
CREATE TABLE IF NOT EXISTS veille_site (champ TEXT PRIMARY KEY, valeur TEXT, vu_le TEXT);
CREATE TABLE IF NOT EXISTS veille_changements (detecte_le TEXT NOT NULL, champ TEXT NOT NULL, avant TEXT, apres TEXT);
GRANT SELECT, INSERT, UPDATE, DELETE ON ui_objectifs, ui_alertes_traitees, ui_parametres, ui_evenements TO lecture_tableau;
GRANT SELECT ON veille_site, veille_changements TO lecture_tableau;"""


def data_settings():
    """État de la collecte de nuit et actualisation des données affichées."""
    latest_run = pd.to_datetime(runs["run_at"].max(), utc=True) if not runs.empty else None
    age_h = (datetime.now(timezone.utc) - latest_run).total_seconds() / 3600 if latest_run is not None else None
    failing = []
    if not runs.empty:
        last_runs = runs.sort_values("run_at").groupby("collector").tail(1)
        failing = list(last_runs[last_runs["status"] == "erreur"]["collector"])
    warn = failing or age_h is None or age_h > 30
    status = ("Données à jour" if not warn else "Données à vérifier") + (
        f" · dernière collecte il y a {brand.num(age_h, 0)} h" if age_h is not None else "") + (
        f" · {len(failing)} source(s) en erreur" if failing else "")
    c1, c2 = st.columns([4, 1.3], vertical_alignment="center")
    c1.markdown(f'<div class="fl-status" style="justify-content:flex-start;padding-top:0"><span class="fl-dot {"warn" if warn else ""}">'
                f'</span>{esc(status)}</div>', unsafe_allow_html=True)
    if c2.button("Actualiser les données", icon=":material/refresh:", type="secondary", width="stretch",
                 help="Recharge les données depuis la base (la collecte elle-même a lieu chaque nuit)."):
        st.cache_data.clear()
        st.rerun()
    st.caption(f"Données disponibles jusqu'au {brand.day(last_day, True)}. La collecte tourne chaque nuit depuis GitHub Actions ; "
               "le tableau de bord garde les données en cache 10 minutes.")
    if not runs.empty:
        lr = runs.sort_values("run_at").groupby("collector").tail(1).sort_values("collector")
        lr = lr.assign(run_at=pd.to_datetime(lr["run_at"], utc=True).dt.tz_convert("Europe/Brussels").dt.strftime("%d/%m/%Y %H:%M"))
        fl_table(lr.rename(columns={"collector": "Source", "run_at": "Dernière collecte", "status": "Statut",
                                        "rows_written": "Lignes", "message": "Message"}),
                     hide_index=True, width="stretch")


# ------------------------------------------------------------------ comptes publicitaires (connexion depuis l'app)
def _conn():
    from flugia_tracking import connexions

    return connexions


CONN_NAMES = {n for names in (("GOOGLE_ADS_CUSTOMER_ID", "GOOGLE_ADS_LOGIN_CUSTOMER_ID", "GOOGLE_ADS_REFRESH_TOKEN"),
                              ("META_AD_ACCOUNT_ID", "META_ADS_ACCESS_TOKEN")) for n in names}


@st.cache_data(ttl=120, show_spinner=False)
def load_connexions(db_url: str, key: str | None) -> dict:
    """État des connexions (sans jeton) et variables qu'elles imposent à l'onglet Publicité."""
    from flugia_tracking.db import DB

    out = {"rows": {}, "ovr": {}}
    try:
        db = DB(db_url, read_only=True)
    except Exception:  # noqa: BLE001
        return out
    try:
        C = _conn()
        for k in C.PLATFORMS:
            row = C.get(db, k)
            if row:
                row.pop("jeton", None)
                out["rows"][k] = row
        out["ovr"] = C.overrides(db, key)
    except Exception:  # noqa: BLE001
        pass
    finally:
        db.close()
    return out


def _conn_state() -> dict:
    try:
        return load_connexions(DB_URL, _raw_secret("CONNEXIONS_KEY"))
    except Exception:  # noqa: BLE001
        return {"rows": {}, "ovr": {}}


def conn_redirect() -> str | None:
    base = _secret("APP_URL") or _secret("DASHBOARD_URL")
    if not base:
        try:
            u = urllib.parse.urlsplit(st.context.url)
            base = f"{u.scheme}://{u.netloc}" if u.netloc else None
        except Exception:  # noqa: BLE001
            base = None
    return f"{base.rstrip('/')}/{PG_SETTINGS.url_path}" if base else None


def conn_callback() -> None:
    """Retour de Google / Meta sur la page Paramétrages : termine la connexion puis nettoie l'adresse."""
    qp = st.query_params
    if "state" not in qp or not ("code" in qp or "error" in qp):
        return
    code, state, err = qp.get("code"), qp.get("state"), qp.get("error_description") or qp.get("error")
    st.query_params.clear()
    C, key = _conn(), _raw_secret("CONNEXIONS_KEY")
    if err:
        ss["conn_flash"] = ("warn", f"Connexion annulée ({str(err)[:120]}).")
        return
    if not key:
        ss["conn_flash"] = ("err", "Connexion impossible : le secret CONNEXIONS_KEY manque dans Streamlit.")
        return
    try:
        db = _write_db()
        try:
            with st.spinner("Connexion du compte publicitaire…"):
                k = C.handle_callback(db, key, code, state, _raw_secret, conn_redirect(), par=viewer())
            row = C.get(db, k) or {}
        finally:
            db.close()
        ss["conn_flash"] = ("ok", f"{C.PLATFORMS[k]} connecté : {row.get('compte_nom')}." if row.get("statut") == "connecte"
                            else f"{C.PLATFORMS[k]} autorisé : choisissez le compte publicitaire à utiliser.")
    except Exception as e:  # noqa: BLE001
        ss["conn_flash"] = ("err", f"Connexion impossible : {str(e)[:220]}")
    load_connexions.clear()
    load_pub.clear()


def conn_write(action) -> bool:
    try:
        db = _write_db()
        try:
            _conn().init(db)
            action(db)
        finally:
            db.close()
        return True
    except Exception as e:  # noqa: BLE001
        fl_issue("La connexion n'a pas pu être enregistrée", "Le compte reste dans son état précédent.",
                 "Vérifiez la migration 20261211_connexions.sql et les droits d'écriture de la base.", e)
        return False
    finally:
        load_connexions.clear()
        load_pub.clear()


CONN_STATUS = {"connecte": ("Connecté", "var(--good)", "var(--good-bg)"), "a_choisir": ("Compte à choisir", "var(--warn)", "var(--warn-bg)"),
               "deconnecte": ("Déconnecté", "var(--bad)", "var(--bad-bg)"), None: ("Accès GitHub", "var(--ink-2)", "var(--soft)")}


def conn_card(k: str, row: dict | None, key: str | None, redirect: str | None):
    C = _conn()
    label = C.PLATFORMS[k]
    statut = (row or {}).get("statut")
    txt, fg, bg = CONN_STATUS.get(statut, CONN_STATUS[None])
    with st.container(border=True, key=f"conn_{k}"):
        st.markdown(f'<div class="fl-alert-head"><span class="fl-alert-title" style="margin:0">{esc(label)}</span>'
                    f'<span class="fl-prio" style="--c:{fg};--b:{bg}">{esc(txt)}</span></div>', unsafe_allow_html=True)
        if statut == "connecte":
            acc = next((a for a in row.get("comptes") or [] if str(a["id"]) == str(row.get("compte_id"))), {})
            st.markdown(f"**{esc(row.get('compte_nom') or row.get('compte_id'))}**  \n"
                        f"<span class='fl-muted'>{esc(acc.get('detail') or row.get('compte_id') or '')}</span>", unsafe_allow_html=True)
            when = pd.to_datetime(row.get("maj_le"), utc=True, errors="coerce")
            meta_ = [f"par {row['connecte_par']}" if row.get("connecte_par") else None,
                     f"le {brand.day(when.date(), True)}" if pd.notna(when) else None]
            st.caption("Connecté " + " ".join(m for m in meta_ if m) + ". La collecte et l'onglet Publicité utilisent ce compte.")
            exp = pd.to_datetime(row.get("expire_le"), utc=True, errors="coerce")
            if pd.notna(exp):
                days = (exp - pd.Timestamp.now(tz="UTC")).days
                (st.warning if days < 10 else st.caption)(
                    f"Accès Meta valable jusqu'au {brand.day(exp.date(), True)}" + (" : reconnectez le compte avant cette date." if days < 10 else "."),
                    **({"icon": ":material/schedule:"} if days < 10 else {}))
            others = [a for a in row.get("comptes") or [] if str(a["id"]) != str(row.get("compte_id"))]
            if others:
                with st.popover("Changer de compte", icon=":material/swap_horiz:", width="stretch"):
                    pick = st.selectbox("Compte publicitaire", others, format_func=lambda a: f"{a['nom']} · {a['detail']}", key=f"conn_sw_{k}")
                    if st.button("Utiliser ce compte", key=f"conn_swb_{k}", type="primary", width="stretch"):
                        if conn_write(lambda db: C.choose(db, k, pick["id"])):
                            st.rerun()
        elif statut == "a_choisir":
            comptes = row.get("comptes") or []
            st.caption(f"Autorisation reçue : {len(comptes)} compte(s) accessible(s). Choisissez celui que FLUGIA doit suivre.")
            pick = st.selectbox("Compte publicitaire", comptes, format_func=lambda a: f"{a['nom']} · {a['detail']}", key=f"conn_pick_{k}")
            if st.button("Utiliser ce compte", key=f"conn_use_{k}", type="primary", icon=":material/check:"):
                if conn_write(lambda db: C.choose(db, k, pick["id"])):
                    st.rerun()
        elif statut == "deconnecte":
            st.caption("Désactivé : ni la collecte ni l'onglet Publicité n'utilisent ce compte, même si des accès restent dans GitHub.")
        else:
            st.caption("Aucun compte connecté depuis l'app : la collecte utilise les accès définis dans les secrets GitHub, s'il y en a.")

        cfg_ok = conn_ready(k, key, redirect)[0]
        go = "Reconnecter" if statut in ("connecte", "a_choisir") else f"Connecter {'Google' if k == 'google' else 'Facebook'}"
        c1, c2 = st.columns(2)
        with c1:
            if cfg_ok:
                url = (C.google_auth_url(_raw_secret("GOOGLE_ADS_CLIENT_ID"), redirect, C.make_state(key, k)) if k == "google" else
                       C.meta_auth_url(C.meta_app(_raw_secret)[0], redirect, C.make_state(key, k), _raw_secret("META_ADS_CONFIG_ID")))
                st.link_button(go, url, icon=":material/link:", type="secondary" if statut in ("connecte", "a_choisir") else "primary",
                               width="stretch")
            else:
                st.button(go, key=f"conn_off_{k}", disabled=True, icon=":material/link:", width="stretch",
                          help="Connexion pas encore disponible.")
        with c2:
            if statut in ("connecte", "a_choisir") or statut is None:
                with st.popover("Déconnecter", icon=":material/link_off:", width="stretch"):
                    st.markdown(f"La collecte et l'onglet Publicité cesseront d'utiliser **{esc(label)}**"
                                + (" et l'accès accordé à FLUGIA sera révoqué." if statut else "."))
                    if st.button("Confirmer la déconnexion", key=f"conn_dis_{k}", type="primary", width="stretch"):
                        warn = []
                        if conn_write(lambda db: warn.append(C.disconnect(db, key, k))):
                            ss["conn_flash"] = ("ok" if not warn[0] else "warn", f"{label} déconnecté." + (f" {warn[0]}" if warn[0] else ""))
                            st.rerun()
            else:
                if st.button("Revenir aux accès GitHub", key=f"conn_reset_{k}", icon=":material/undo:", width="stretch",
                             help="Oublie la déconnexion : les accès définis dans les secrets GitHub reprennent la main."):
                    if conn_write(lambda db: C.reset(db, k)):
                        st.rerun()


def conn_ready(k: str, key: str | None, redirect: str | None) -> tuple[bool, str]:
    if not key:
        return False, "Configuration à terminer : secret CONNEXIONS_KEY (voir « Configuration unique » ci-dessous)."
    if not redirect:
        return False, "Configuration à terminer : secret APP_URL (adresse de l'app)."
    if k == "google" and not (_raw_secret("GOOGLE_ADS_CLIENT_ID") and _raw_secret("GOOGLE_ADS_CLIENT_SECRET")):
        return False, "Configuration à terminer : secrets GOOGLE_ADS_CLIENT_ID et GOOGLE_ADS_CLIENT_SECRET (client OAuth Google)."
    if k == "meta" and not all(_conn().meta_app(_raw_secret)):
        return False, "Configuration à terminer : secrets META_ADS_APP_ID et META_ADS_APP_SECRET (app Meta)."
    return True, ""


def connexions_settings():
    C = _conn()
    flash = ss.pop("conn_flash", None)
    if flash:
        {"ok": st.success, "warn": st.warning, "err": st.error}[flash[0]](flash[1])
    key, redirect = _raw_secret("CONNEXIONS_KEY"), conn_redirect()
    rows = _conn_state()["rows"]
    section("Comptes publicitaires", "Connectez ou déconnectez Google Ads et Meta Ads. Le compte choisi sert à la collecte "
            "de nuit et à l'onglet Publicité (rapports, actions validées).")
    cols = st.columns(2, gap="medium")
    for col, k in zip(cols, C.PLATFORMS):
        with col:
            conn_card(k, rows.get(k), key, redirect)


def page_parametres():
    conn_callback()  # retour de Google / Meta après « Se connecter »
    page_header("Paramétrages", "Réglages du tableau de bord", "Objectifs mensuels, comptes publicitaires, veille des annuaires, relations presse et collecte des données.")
    t_obj, t_conn, t_ann, t_pr, t_data = st.tabs(["Objectifs", "Comptes publicitaires", "Veille des annuaires", "Relations presse",
                                                  "Données et collecte"], default="Comptes publicitaires" if ss.get("conn_flash") else None)
    with t_conn:
        SEC.update(n=0, flat=True)
        connexions_settings()
    with t_pr:
        SEC.update(n=0, flat=True)
        presse_settings()
    with t_obj:
        SEC["flat"] = True
        objectives_settings()
    with t_ann:
        SEC.update(n=0, flat=True)
        crunchbase_settings()
    with t_data:
        SEC.update(n=0, flat=True)
        if card := sources_card_html():
            st.markdown(card, unsafe_allow_html=True)
        section("État des données", "Dernière collecte, sources en erreur et actualisation de l'affichage.")
        data_settings()
        section("Enregistrement des réglages", "Droits d'écriture nécessaires à l'interface.")
        with st.expander("Script SQL des tables de l'interface", expanded=bool(ss.get("persist_error"))):
            st.markdown("L'interface lit la base avec un utilisateur en lecture seule. Pour enregistrer les objectifs, les alertes "
                        "cochées « Fait » et la veille des annuaires, cet utilisateur doit pouvoir écrire dans quelques petites tables dédiées "
                        "(et uniquement celles-ci) :")
            st.code(SETUP_SQL, language="sql")


def objectives_settings():
    section("Objectifs mensuels", "Ils alimentent le tunnel, les alertes et les actions recommandées.")
    st.caption("Les objectifs sont saisis par mois et ramenés automatiquement à la durée de la période affichée. "
               "La collecte de nuit s'en sert aussi pour les alertes Slack et le rapport du lundi. Laissez vide pour ne pas suivre un objectif.")
    with st.form("objectifs", border=False):
        values = {}
        for stage in obj_mod.STAGES:
            keys = [k for k, v in obj_mod.OBJECTIVES.items() if v[2] == stage]
            if not keys:
                continue
            st.markdown(f"**{stage} · {obj_mod.STAGE_SUB[stage]}**")
            cols = st.columns(3)
            for i, k in enumerate(keys):
                lbl, unit, _s, _m, kind = obj_mod.OBJECTIVES[k]
                values[k] = cols[i % 3].number_input(f"{lbl} ({unit})", min_value=0.0, value=float(OBJ[k]) if OBJ.get(k) is not None else None, step=1.0 if kind != "taux" else 0.5,
                                                     format="%.0f" if kind != "taux" else "%.1f", placeholder="Pas d'objectif", key=f"obj_{k}")
        st.write("")
        if st.form_submit_button("Enregistrer les objectifs", type="primary"):
            try:
                db = _write_db()
                obj_mod.save(db, values)
                db.close()
                load_objectives.clear()
                compute_alerts.clear()
                st.success("Objectifs enregistrés. Le tunnel et les alertes sont mis à jour.", icon=":material/check_circle:")
                st.rerun()
            except Exception as e:  # noqa: BLE001
                ss["persist_error"] = True
                fl_issue("Les objectifs n'ont pas pu être enregistrés", "La base n'autorise pas encore l'écriture.",
                         "Voir « Enregistrement des réglages » plus bas.", e)

    section("Rythme actuel par rapport aux objectifs", f"Période affichée : {fmt_period(start, end)} ({days_n} jours).")
    fv = funnel_values()
    rows = []
    for k, (lbl, unit, stage, metric, kind) in obj_mod.OBJECTIVES.items():
        target = objective(k)
        if target is None:
            continue
        if k == "geo_taux":
            g = between(geo_rate_points(), "day", start, end)["value"]
            got = g.mean() if len(g) else None
        elif k == "taux_inscription":
            got = ratio(fv["Conversion"][0], fv["Intérêt"][0])
        elif k == "demos_booked":
            got = demos(cur)
        elif k == "budget_pub":
            got = tot(cur, "spend")
        else:
            got = next((v[0] for v in fv.values() if v[2] == k), None)
        att = (100 * got / target) if got is not None and target else None
        f_ = (lambda v: brand.pct(v, 1)) if kind == "taux" else (brand.eur if k == "budget_pub" else (lambda v: brand.num(v, 0)))
        rows.append({"Étape": stage, "Objectif": lbl + (" (plafond)" if kind == "plafond" else ""),
                     "Cible sur la période": f_(target), "Réalisé": f_(got) if got is not None else "—", "Atteinte": att})
    if rows:
        fl_table(numeric(pd.DataFrame(rows)), hide_index=True, width="stretch",
                     column_config={"Atteinte": st.column_config.ProgressColumn("Atteinte (%)", format="%.0f %%", min_value=0, max_value=100)})
    else:
        empty("Aucun objectif fixé.")



def _cb_write(fn, *args):
    try:
        db = _write_db()
        fn(db, *args)
        db.close()
        load_crunchbase.clear()
        compute_alerts.clear()
        return True
    except Exception:  # noqa: BLE001
        ss["persist_error"] = True
        st.error("Enregistrement impossible : la base n'autorise pas encore l'écriture (voir ci-dessous).")
        return False


PLATFORM_URL_HINT = {"crunchbase": "https://www.crunchbase.com/organization/…", "alternativeto": "https://alternativeto.net/software/…/about/",
                     "aiagentsdirectory": "https://aiagentsdirectory.com/agent/… (page publique)",
                     "producthunt": "https://www.producthunt.com/products/… (après le lancement)",
                     "aiagentsinfo": "https://www.aiagentsinfo.com/directory/…",
                     "europeanalternatives": "https://european-alternatives.eu/product/… (page publique)",
                     "saashub": "https://www.saashub.com/…",
                     "agenthivex": "https://agenthivex.com/agent/… (page publique)",
                     "startupage": "https://startupa.ge/startups/…",
                     "uneed": "https://www.uneed.best/tool/…"}


def ph_launch_settings(p: dict):
    st.markdown("**Préparation du lancement**")
    cfg = cb._cfg()
    c1, c2, c3, c4 = st.columns([1.2, 1.4, 1.4, 1], vertical_alignment="bottom")
    g2 = c1.number_input("Avis G2", min_value=0, step=1, value=int(float(p.get("producthunt_g2") or 0)), key="ph_g2_in",
                         help="À mettre à jour à chaque nouvel avis : G2 bloque la lecture automatique de ses pages.")
    created = p.get("producthunt_compte")
    compte = c2.date_input("Compte Product Hunt créé le", value=date.fromisoformat(created[:10]) if created else None,
                           max_value=date.today(), format="DD/MM/YYYY", key="ph_compte_in")
    planned = p.get("producthunt_lancement")
    launch = c3.date_input("Lancement prévu le", value=date.fromisoformat(planned[:10]) if planned else None,
                           format="DD/MM/YYYY", key="ph_launch_in", help="Laisser vide tant que le lancement n'est pas programmé.")
    if c4.button("Enregistrer", key="ph_launch_save", type="secondary", width="stretch"):
        if _cb_write(lambda db: (cb.set_param(db, "producthunt_g2", str(int(g2))),
                                 cb.set_param(db, "producthunt_compte", compte.isoformat() if compte else None),
                                 cb.set_param(db, "producthunt_lancement", launch.isoformat() if launch else None))):
            st.toast("Préparation Product Hunt enregistrée.", icon=":material/check_circle:")
            st.rerun()
    done = set(filter(None, (p.get("producthunt_prepa") or "").split(",")))
    with st.form("ph_prepa_form", border=False):
        cols = st.columns(2)
        ticks = {k: cols[i % 2].checkbox(lbl, value=k in done, key=f"ph_prep_{k}") for i, (k, lbl) in enumerate(cb.PH_PREP.items())}
        if st.form_submit_button("Enregistrer la préparation"):
            if _cb_write(cb.set_param, "producthunt_prepa", ",".join(sorted(k for k, v in ticks.items() if v)) or ","):
                st.rerun()
    missing = cb.ph_readiness(p, date.today(), cfg)
    slots = " ou ".join(cb.ph_slots(date.today()))
    if missing:
        st.markdown(f'<div class="fl-focus"><b>Lancement pas encore recommandé.</b> À réunir : {esc(" ; ".join(missing))}.<br>'
                    f'Le bon moment : quand G2 a au moins {cfg["ph_g2_avis_min"]} avis et que le compte a au moins '
                    f'{cfg["ph_compte_jours_min"]} jours d\'activité. Lancer un mardi ou un mercredi à 00:01, heure du Pacifique '
                    f'(prochains créneaux : {esc(slots)}, heure de Bruxelles).</div>', unsafe_allow_html=True)
    else:
        st.markdown(f'<div class="fl-focus"><b>Conditions réunies.</b> Prochains créneaux : {esc(slots)} (heure de Bruxelles), '
                    f'soit 00:01 heure du Pacifique.</div>', unsafe_allow_html=True)
    st.markdown("**Contenu de la fiche produit (après le lancement)**")


def platform_settings(platform: str, p: dict):
    nom = cb.PLATFORMS[platform]["nom"]
    fields = cb.PLATFORMS[platform]["fields"]
    c1, c2, c3 = st.columns([2.4, 1.4, 1], vertical_alignment="bottom")
    url = c1.text_input(f"Adresse de la fiche {nom}", value=p.get(f"{platform}_url", ""), placeholder=PLATFORM_URL_HINT[platform],
                        key=f"{platform}_url_in")
    last = p.get(f"{platform}_maj")
    maj = c2.date_input("Dernière mise à jour de la fiche", value=date.fromisoformat(last[:10]) if last else None,
                        max_value=date.today(), format="DD/MM/YYYY", key=f"{platform}_maj_in")
    if c3.button("Enregistrer", key=f"{platform}_save", type="secondary", width="stretch"):
        if _cb_write(lambda db: (cb.set_param(db, f"{platform}_url", url.strip()),
                                 cb.set_param(db, f"{platform}_maj", maj.isoformat() if maj else None))):
            st.toast(f"Réglages {nom} enregistrés.", icon=":material/check_circle:")
            st.rerun()
    age = (date.today() - date.fromisoformat(last[:10])).days if last else None
    st.caption(("Date non renseignée." if age is None else
                f"Dernière mise à jour il y a {age} jours. Une revue est demandée au-delà de {cb._cfg()['revue_jours']} jours.")
               + " Cocher « Fait » sur l'alerte de revue met cette date à jour automatiquement.")

    if platform == "producthunt":
        ph_launch_settings(p)
    if platform == "uneed":
        planned = p.get("uneed_lancement")
        u1, u2 = st.columns([1.4, 1], vertical_alignment="bottom")
        launch = u1.date_input("Lancement prévu le", value=date.fromisoformat(planned[:10]) if planned else None,
                               format="DD/MM/YYYY", key="uneed_launch_in")
        if u2.button("Enregistrer la date", key="uneed_launch_save", type="secondary", width="stretch"):
            if _cb_write(cb.set_param, "uneed_lancement", launch.isoformat() if launch else None):
                st.rerun()
        st.markdown("**Préparation du lancement** (alerte à partir de J-30, compte à rebours à J-7, J-1 et le jour J)")
    if not fields:  # fiche lue automatiquement chaque nuit : pas de liste à cocher
        auto = {r["champ"]: r["valeur"] for r in load_crunchbase(DB_URL)["current"] if r["champ"].startswith(f"annuaire.{platform}.")}
        if auto:
            labels = {k: v[0].split(" : ", 1)[-1] for k, v in cb.FIELDS.items()}
            st.caption("Relevé automatique de la fiche (chaque nuit) : " + " · ".join(
                f"{labels.get(k, k)} : {v}" for k, v in sorted(auto.items())))
        else:
            st.caption("La fiche est lue automatiquement chaque nuit (publication, informations affichées, prix) ; "
                       "premier relevé lors de la prochaine collecte.")
        return
    present = p.get(f"{platform}_fiche")
    done = set(filter(None, (present or "").split(",")))
    with st.form(f"{platform}_fiche_form", border=False):
        st.caption("Cochez ce qui figure déjà sur la fiche. Chaque information non cochée crée une alerte « information à ajouter » ; "
                   "cocher « Fait » sur l'alerte la coche ici automatiquement.")
        cols = st.columns(3)
        ticks = {k: cols[i % 3].checkbox(lbl, value=k in done, key=f"{platform}_f_{k}") for i, (k, (lbl, _s, _a)) in enumerate(fields.items())}
        if st.form_submit_button("Enregistrer le contenu de la fiche"):
            value = ",".join(sorted(k for k, v in ticks.items() if v)) or ","
            if _cb_write(cb.set_param, f"{platform}_fiche", value):
                st.toast("Contenu de la fiche enregistré.", icon=":material/check_circle:")
                st.rerun()
    if present is not None:
        missing = [lbl for k, (lbl, _s, _a) in fields.items() if k not in done]
        st.caption(("À ajouter : " + ", ".join(missing) + ".") if missing else "Fiche complète.")


def crunchbase_settings():
    data = load_crunchbase(DB_URL)
    p = data["params"]
    section("Réglages par annuaire", "Les fiches se mettent à jour à la main : ces réglages (adresse de la fiche, dernière mise à jour, "
                                    "informations présentes) déclenchent les alertes de chaque annuaire dans la vue d'ensemble.")
    tabs = st.tabs([conf["nom"] for conf in cb.PLATFORMS.values()])
    for tab, platform in zip(tabs, cb.PLATFORMS):
        with tab:
            platform_settings(platform, p)

    section("Événements à reporter sur les fiches", "Levées, lancements, prix : à ajouter sur chaque fiche.")
    with st.form("cb_event", clear_on_submit=True, border=False):
        e1, e2, e3 = st.columns([1.6, 3, 1], vertical_alignment="bottom")
        kind = e1.selectbox("Type", cb.EVENT_TYPES)
        desc = e2.text_input("Description", placeholder="Ex. : levée de 1,2 M€ auprès de …, lancement du Co-Worker juridique…")
        if e3.form_submit_button("Ajouter", width="stretch") and desc.strip():
            if _cb_write(cb.add_event, kind, desc.strip()):
                st.rerun()
    evs = data["events"]
    pending = [e for e in evs if not e["reporte_le"]]
    if not pending:
        st.caption("Aucun événement en attente sur Crunchbase. Chaque événement ajouté crée une alerte Crunchbase ; les nouvelles offres, "
                   "partenariats et distinctions créent aussi une alerte AlternativeTo.")
    for e in pending:
        r1, r2, r3 = st.columns([5, 1.6, 0.8], vertical_alignment="center")
        r1.markdown(f"**{esc(e['type'])}** · {esc(e['description'])}  \n<span style='color:#6B7280;font-size:.8rem'>"
                    f"saisi le {brand.day(str(e['cree_le'])[:10], True)}</span>", unsafe_allow_html=True)
        if r2.button("Reporté sur Crunchbase", key=f"cb_done_{e['id']}", type="tertiary"):
            if _cb_write(cb.mark_event, e["id"]):
                st.rerun()
        if r3.button("", key=f"cb_del_{e['id']}", icon=":material/delete:", help="Supprimer", type="tertiary"):
            if _cb_write(cb.delete_event, e["id"]):
                st.rerun()
    done_evs = [e for e in evs if e["reporte_le"]]
    if done_evs:
        with st.expander(f"Événements déjà reportés ({len(done_evs)})"):
            for e in done_evs:
                st.markdown(f"~~{esc(e['type'])} · {esc(e['description'])}~~ — reporté le {brand.day(str(e['reporte_le'])[:10], True)}")

    section("Veille de flugia.com", "Changements détectés chaque nuit sur le site, à reporter sur les fiches.")
    labels = {k: v[0] for k, v in cb.FIELDS.items()}
    if not data["current"]:
        st.caption("Premier relevé lors de la prochaine collecte de nuit. Ensuite, chaque changement (titre, description, accroche, "
                   "gamme de Co-Workers, tarifs, réseaux sociaux) crée une alerte Crunchbase.")
    else:
        ch = pd.DataFrame(data["changes"][:20])
        if ch.empty:
            st.caption(f"Aucun changement détecté depuis le premier relevé ({len(data['current'])} éléments suivis).")
        else:
            ch["detecte_le"] = pd.to_datetime(ch["detecte_le"], utc=True).dt.strftime("%d/%m/%Y")
            ch["champ"] = ch["champ"].map(lambda c: labels.get(c, c))
            fl_table(ch.rename(columns={"detecte_le": "Détecté le", "champ": "Élément", "avant": "Avant", "apres": "Maintenant"}),
                         hide_index=True, width="stretch")
        with st.expander("Valeurs suivies actuellement"):
            cur_df = pd.DataFrame(data["current"])
            cur_df["champ"] = cur_df["champ"].map(lambda c: labels.get(c, c))
            fl_table(cur_df[["champ", "valeur"]].rename(columns={"champ": "Élément", "valeur": "Valeur relevée"}),
                         hide_index=True, width="stretch")


# ------------------------------------------------------------------ Relations presse
PR_STAGE = "Relations presse"


@st.cache_data(ttl=30, show_spinner=False)
def load_presse(db_url: str) -> dict:
    from flugia_tracking import presse as pr
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        subs = pr.load_subjects(db)
        arts: dict[str, list] = {}
        last = None
        try:
            for a in db.query("SELECT * FROM ui_presse_articles WHERE sujet_id IS NOT NULL AND sujet_id <> '-' ORDER BY publie_le DESC"):
                arts.setdefault(a["sujet_id"], []).append(a)
            last = db.query("SELECT MAX(collecte_le) AS d, COUNT(*) AS n FROM ui_presse_articles")[0]
        except Exception:  # noqa: BLE001
            db.conn.rollback()
        from flugia_tracking import journalistes as jr

        return {"sujets": subs, "articles": arts, "params": pr.press_params(db), "last": last,
                "journalistes": jr.load(db), "contacts": jr.load_contacts(db)}
    finally:
        db.close()


def presse_write(action) -> bool:
    """Exécute action(db) avec l'utilisateur d'écriture, puis rafraîchit les données affichées."""
    try:
        db = _write_db()
        try:
            action(db)
        finally:
            db.close()
        load_presse.clear()
        return True
    except Exception as e:  # noqa: BLE001
        fl_issue("Le changement n'a pas pu être enregistré", "Rien n'a été modifié dans les relations presse.",
                 "Vérifiez les droits d'écriture sur les tables ui_presse_* (Paramétrages › Relations presse).", e)
        return False


def score_tone(score: float) -> tuple[str, str, str]:
    """Couleur du score : (texte, fond, libellé)."""
    if score >= 75:
        return "#1334CB", "#E8ECFD", "Prioritaire"
    if score >= 60:
        return "#008CFC", "#E5F3FF", "Intéressant"
    return "#6B7280", "#EEF2F7", "Secondaire"


def last_watch_txt(data: dict) -> str:
    last = (data.get("last") or {}).get("d")
    if not last:
        return "Aucune veille pour l'instant"
    d = pd.to_datetime(last, utc=True).tz_convert("Europe/Brussels")
    return f"Veille du {brand.day(d.date(), True)} à {d:%H:%M}"


def presse_steps(subs: list[dict], contacts: list[dict] | None = None) -> list[tuple]:
    """Étapes du parcours Relations presse : (page, numéro, nom, nombre en attente, libellé du nombre)."""
    cps = lambda s: s.get("communiques") or {}  # noqa: E731
    langs = lambda s: [l for l in cps(s) if l in ("fr", "nl", "en")]  # noqa: E731
    a_publier = sum(1 for s in subs for l in langs(s) if cps(s)[l].get("valide_le") and not li_closed(s, l))
    subs = [s for s in subs if s["statut"] not in _pr().CLOS]
    a_trier = sum(1 for s in subs if s["statut"] == "nouveau")
    a_choisir = sum(1 for s in subs if s["statut"] == "selectionne")
    a_rediger = sum(1 for s in subs if s["statut"] == "position" or
                    (s["statut"] == "communique" and not any(cps(s)[l].get("valide_le") for l in langs(s))))
    sent = {(c["sujet_id"], c["langue"]) for c in contacts or [] if c["statut"] != "brouillon"}
    a_envoyer = sum(1 for s in subs for l in langs(s) if cps(s)[l].get("valide_le") and (s["id"], l) not in sent)
    return [(PG_PR_SUJETS, 1, "Sujets", a_trier, "à trier"), (PG_PR_POSITIONS, 2, "Positions", a_choisir, "à choisir"),
            (PG_PR_CP, 3, "Communiqués", a_rediger, "à rédiger ou valider"), (PG_PR_J, 4, "Journalistes", a_envoyer, "à contacter"),
            (PG_PR_LI, 5, "LinkedIn", a_publier, "à publier")]


def presse_header(title: str, question: str, data: dict, current: int):
    """En-tête + barre d'étapes cliquable (Sujets → Positions → Communiqués → Journalistes → LinkedIn) avec le travail en attente."""
    page_header(PR_STAGE, title, question, sup=last_watch_txt(data), cta="none")
    steps = presse_steps(data["sujets"], data.get("contacts") or [])
    with st.container(key="fl_pr_steps"):
        cols = st.columns(len(steps), gap="small")
        for col, (pg, n, name, count, what) in zip(cols, steps):
            with col.container(key=f"fl_step_{'on' if n == current else n}"):
                label = f"{n}. {name}" + (f" · {count}" if count else "")
                st.page_link(pg, label=label, icon=":material/check_circle:" if not count and n != current else None, width="stretch",
                             help=f"{count} {what}" if count else "À jour")


def chips(items, cls="fl-tag") -> str:
    return "".join(f'<span class="{cls}">{esc(x)}</span>' for x in items if x)


def subject_html(s: dict, arts: list, compact: bool = False, status: str | None = None) -> str:
    d = s.get("details") or {}
    fg, bg, lvl = score_tone(s["score"] or 0)
    notes = d.get("notes") or {}
    from flugia_tracking.presse import CRITERES

    crit = "".join(
        f'<div class="crit"><span>{esc(lbl)}</span><div class="bar"><i style="width:{100 * notes.get(k, 0) / 25:.0f}%"></i></div>'
        f'<b>{notes.get(k, 0)}/25</b></div>' for k, (lbl, _h) in CRITERES.items())
    if d.get("bonus_mots_cles"):
        crit += f'<div class="crit bonus"><span>Mots-clés suivis</span><div class="bar"></div><b>+{d["bonus_mots_cles"]}</b></div>'
    meta = chips([status], "fl-tag status") + chips([f"Sous {d.get('urgence')}" if d.get("urgence") else None, d.get("format")], "fl-tag strong") + \
        chips([f"# {k}" for k in d.get("mots_cles") or []], "fl-tag kw")
    srcs = sorted({a["source"] for a in arts})
    src_txt = f"{len(arts)} article{'s' if len(arts) > 1 else ''} · " + ", ".join(srcs[:4]) + ("…" if len(srcs) > 4 else "")
    body = "" if compact else (
        f'<div class="grid"><div><div class="lbl">Angle pour la presse belge</div><p>{esc(d.get("angle_belge") or "—")}</p>'
        f'<div class="lbl">La question qui divise</div><p class="q">{esc(d.get("question_debat") or "—")}</p>'
        f'<div class="lbl">Médias à viser</div><div>{chips(d.get("medias_cibles") or [], "fl-tag media")}</div></div>'
        f'<div class="crits"><div class="lbl">Détail de la note</div>{crit}</div></div>')
    return (f'<div class="fl-subject"><div class="head"><div class="score" style="--fg:{fg};--bg:{bg}"><b>{s["score"]:.0f}</b><small>/100</small></div>'
            f'<div class="t"><div class="meta"><span class="lvl" style="--fg:{fg};--bg:{bg}">{lvl}</span>{meta}</div>'
            f'<h4>{esc(s["titre"])}</h4><p>{esc(s.get("resume") or "")}</p>'
            + (f'<p class="q">{esc(d.get("question_debat"))}</p>' if compact and d.get("question_debat") else "")
            + f'<div class="src">{esc(src_txt)}</div></div></div>{body}</div>')


def sources_expander(arts: list, key: str):
    if not arts:
        return
    with st.expander(f"Sources ({len(arts)})", icon=":material/link:"):
        for a in arts[:15]:
            when = brand.day(pd.to_datetime(a["publie_le"]).date(), True) if a.get("publie_le") else ""
            st.markdown(f"[{esc(a['titre'])}]({a['url']})  \n<span class='fl-muted'>{esc(a['source'])}"
                        f"{' · ' + esc(a['pays']) if a.get('pays') else ''}{' · ' + when if when else ''}</span>", unsafe_allow_html=True)


def run_watch():
    """Lance la veille en tâche de fond (1 à 2 minutes) : on peut naviguer pendant qu'elle tourne."""
    key = _anthropic_key()
    if not key:
        st.error("La clé ANTHROPIC_API_KEY manque dans les secrets de l'application : la notation des sujets en a besoin.", icon=":material/key:")
        return

    def work(job):
        from flugia_tracking import presse as pr

        job.log("Lecture de la presse internationale…")
        out = {}
        bg_write(lambda db: out.update(pr.run(db, api_key=key, log=job.log)))
        return out

    start_job("presse:veille", "Veille presse", work, page=PG_PR_SUJETS, refresh=(load_presse,))


def watch_status():
    """Progression de la veille, ou bilan de la dernière veille lancée depuis l'interface."""
    j = JOBS.latest("presse:veille")
    if not j:
        return
    if j.running:
        job_live(j.id, "Veille en cours : lecture de la presse internationale")
    elif j.status == "termine" and (j.finished or 0) > time.time() - 900:
        out = j.result or {}
        st.caption(f"Dernière veille : {out.get('nouveaux', 0)} nouveaux articles, {len(out.get('sujets', []))} sujets notés"
                   + (" · sources indisponibles : " + ", ".join(out["erreurs"]) if out.get("erreurs") else ""))
    job_error("presse:veille")


# ---------- page 1 : sujets à traiter
def page_presse_sujets():
    data = load_presse(DB_URL)
    presse_header("Sujets à traiter", "Ce qui se dit sur l'IA dans le monde et mérite une prise de parole du CEO dans la presse belge.", data, 1)
    subs = data["sujets"]
    week = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=7)
    recent = [s for s in subs if pd.to_datetime(s["cree_le"], utc=True) >= week]
    seuil = 75
    kpi_cards(hero=True, hero_label="Veille presse · 7 derniers jours", items=[
        {"titre": "Sujets détectés (7 jours)", "valeur": brand.num(len(recent), 0), "aide": f"{(data.get('last') or {}).get('n') or 0} articles analysés au total"},
        {"titre": "Sujets prioritaires", "valeur": brand.num(sum(1 for s in recent if s["score"] >= seuil), 0), "aide": f"note de {seuil}/100 ou plus"},
        {"titre": "Sujets sélectionnés", "valeur": brand.num(sum(1 for s in subs if s["statut"] in ("selectionne", "position", "communique")), 0),
         "aide": "en cours de traitement"},
        {"titre": "Communiqués rédigés", "valeur": brand.num(sum(1 for s in subs if s["statut"] == "communique"), 0), "aide": "prêts à envoyer"},
    ])
    with st.container(key="fl_pr_toolbar"):
        c1, c2, c3 = st.columns([2.4, 1.6, 1.4], vertical_alignment="bottom", gap="medium")
        view = c1.segmented_control("Afficher", ["À trier", "Sélectionnés", "Écartés", "Tous"], default="À trier", key="pr_view")
        mini = c2.slider("Note minimale", 0, 100, 50, step=5, key="pr_min")
        watching = busy_job("presse:veille")
        if c3.button("Veille en cours…" if watching else "Lancer la veille maintenant", icon=":material/travel_explore:", type="primary",
                     width="stretch", disabled=bool(watching),
                     help="Lit les sources de presse, puis l'IA regroupe et note les nouveaux sujets (1 à 2 minutes). "
                          "Vous pouvez changer de page pendant ce temps."):
            run_watch()
            st.rerun()
    watch_status()
    want = {"À trier": ("nouveau",), "Sélectionnés": ("selectionne", "position", "communique"), "Écartés": ("ecarte",),
            "Tous": tuple(STATUS_ALL)}.get(view or "À trier", ("nouveau",))
    shown = [s for s in subs if s["statut"] in want and (s["score"] or 0) >= mini]
    section("Sujets classés par note", "Note sur 100 : actualité, intérêt pour la Belgique, potentiel de débat et légitimité de FLUGIA "
                                         "(bonus si un mot-clé suivi apparaît). Sélectionnez ceux sur lesquels prendre la parole.")
    if not subs:
        empty("Aucun sujet pour l'instant. Lancez la veille (bouton ci-dessus) ou attendez la veille de 18h.")
        return
    if not shown:
        empty("Aucun sujet ne correspond à ces filtres.")
    for s in shown:
        arts = data["articles"].get(s["id"], [])
        with st.container(border=True, key=f"pr_card_{s['id']}"):
            st.markdown(subject_html(s, arts), unsafe_allow_html=True)
            b1, b2, b3 = st.columns([1.3, 1, 3], vertical_alignment="center")
            if s["statut"] == "nouveau":
                if b1.button("Sélectionner", key=f"pr_sel_{s['id']}", icon=":material/check:", type="primary", width="stretch"):
                    if presse_write(lambda db, sid=s["id"]: _pr().update_subject(db, sid, viewer(), statut="selectionne")):
                        st.toast("Sujet sélectionné : proposez les positions dans « Prises de position ».", icon=":material/balance:")
                        st.rerun()
                if b2.button("Écarter", key=f"pr_rej_{s['id']}", type="tertiary", width="stretch"):
                    if presse_write(lambda db, sid=s["id"]: _pr().update_subject(db, sid, viewer(), statut="ecarte")):
                        st.rerun()
            elif s["statut"] == "ecarte":
                if b1.button("Remettre à trier", key=f"pr_back_{s['id']}", type="secondary", width="stretch"):
                    if presse_write(lambda db, sid=s["id"]: _pr().update_subject(db, sid, viewer(), statut="nouveau")):
                        st.rerun()
            else:
                b1.page_link(PG_PR_POSITIONS if s["statut"] == "selectionne" else PG_PR_CP,
                             label="Choisir la position" if s["statut"] == "selectionne" else "Voir le communiqué",
                             icon=":material/arrow_forward:")
            with b3:
                sources_expander(arts, s["id"])


STATUS_ALL = ("nouveau", "selectionne", "ecarte", "position", "communique", "envoye", "archive")


def _pr():
    from flugia_tracking import presse as pr

    return pr


# ---------- page 2 : prises de position
def position_html(p_: dict, i: int, chosen: bool) -> str:
    risk = {"faible": ("#0A7D1E", "#E7F6EA"), "modéré": ("#B87700", "#FFF4DC"), "élevé": ("#C62F30", "#FDEDED")}.get(p_.get("risque"), ("#6B7280", "#EEF2F7"))
    args = "".join(f"<li>{esc(a)}</li>" for a in p_.get("arguments", []))
    objs = "".join(f"<li>{esc(a)}</li>" for a in p_.get("contre_arguments", []))
    return (f'<div class="fl-pos{" on" if chosen else ""}"><div class="top"><span class="n">Position {"AB"[i]}</span>'
            f'<span class="fl-tag" style="color:{risk[0]};background:{risk[1]}">Risque {esc(p_.get("risque", "—"))}</span>'
            f'{"<span class=chosen>✓ Position choisie</span>" if chosen else ""}</div>'
            f'<h4>{esc(p_.get("etiquette", ""))}</h4><p class="these">{esc(p_.get("these", ""))}</p>'
            f'<div class="quote">« {esc(p_.get("citation", "").strip("«» "))} »</div>'
            f'<div class="lbl">Arguments</div><ul>{args}</ul>'
            f'<div class="lbl">Ce que les journalistes objecteront</div><ul class="obj">{objs}</ul>'
            f'<div class="lbl">Titre possible</div><p class="tp">{esc(p_.get("titre_presse", ""))}</p>'
            f'<div class="lbl">Risque d\'image</div><p class="risk">{esc(p_.get("risque_note", ""))}</p>'
            f'<div>{chips(p_.get("medias_cibles") or [], "fl-tag media")}</div></div>')


def page_presse_positions():
    data = load_presse(DB_URL)
    presse_header("Prises de position", "Pour chaque sujet sélectionné, deux positions tranchées et opposées : choisissez celle que le CEO défendra.",
                  data, 2)
    todo = [s for s in data["sujets"] if s["statut"] in ("selectionne", "position", "communique")]
    todo.sort(key=lambda s: ({"selectionne": 0, "position": 1, "communique": 2}[s["statut"]], -(s["score"] or 0)))
    if not todo:
        empty("Aucun sujet sélectionné. Commencez par « Sujets à traiter ».")
        st.page_link(PG_PR_SUJETS, label="Aller aux sujets à traiter", icon=":material/arrow_forward:")
        return
    key = _anthropic_key()
    for s in todo:
        arts = data["articles"].get(s["id"], [])
        with st.container(border=True, key=f"pp_card_{s['id']}"):
            st.markdown(subject_html(s, arts, compact=True, status=STATUS_LABEL(s)), unsafe_allow_html=True)
            pos = s.get("positions") or []
            pjob = busy_job(f"presse:positions:{s['id']}")
            job_error(f"presse:positions:{s['id']}")
            if pjob:
                job_live(pjob.id, "Analyse du sujet et rédaction de deux positions opposées")
            elif not pos:
                c1, c2 = st.columns([1.4, 3], vertical_alignment="center")
                if c1.button("Proposer 2 positions", key=f"pp_gen_{s['id']}", icon=":material/auto_awesome:", type="primary", width="stretch",
                             disabled=not key):
                    start_positions(s, arts, data["params"], key)
                    st.rerun()
                c2.caption("L'IA analyse les sources et propose deux avis nettement opposés, défendables par le CEO, avec arguments, "
                           "citation, objections attendues et risque d'image." if key else "Ajoutez ANTHROPIC_API_KEY aux secrets pour activer cette étape.")
            else:
                cols = st.columns(2, gap="medium")
                for i, p_ in enumerate(pos[:2]):
                    chosen = s.get("position_choisie") == i
                    with cols[i]:
                        st.markdown(position_html(p_, i, chosen), unsafe_allow_html=True)
                        if not chosen and st.button(f"Défendre la position {'AB'[i]}", key=f"pp_pick_{s['id']}_{i}", icon=":material/check:",
                                                    type="primary" if s.get("position_choisie") is None else "secondary", width="stretch"):
                            if presse_write(lambda db, sid=s["id"], ii=i: _pr().update_subject(
                                    db, sid, viewer(), position_choisie=ii, statut="position" if s["statut"] != "communique" else "communique")):
                                st.toast("Position choisie : rédigez le communiqué.", icon=":material/article:")
                                st.rerun()
                r1, r2, r3 = st.columns([1.3, 1.3, 2.4], vertical_alignment="center")
                if s.get("position_choisie") is not None:
                    r1.page_link(PG_PR_CP, label="Rédiger le communiqué", icon=":material/arrow_forward:")
                if r2.button("Proposer d'autres positions", key=f"pp_regen_{s['id']}", icon=":material/refresh:", type="tertiary", disabled=not key):
                    start_positions(s, arts, data["params"], key, regen=True)
                    st.rerun()
                if r3.button("Retirer ce sujet", key=f"pp_drop_{s['id']}", type="tertiary"):
                    if presse_write(lambda db, sid=s["id"]: _pr().update_subject(db, sid, viewer(), statut="ecarte")):
                        st.rerun()


def start_positions(s: dict, arts: list, params: dict, key: str, regen: bool = False):
    sid, who = s["id"], viewer()

    def work(job):
        job.log("Lecture des sources et rédaction de deux avis opposés…")
        res = _pr().positions(s, arts, params, api_key=key)
        if not res:
            raise RuntimeError("aucune position proposée")
        kw = dict(positions=res, position_choisie=None, statut="selectionne") if regen else dict(positions=res)
        bg_write(lambda db: _pr().update_subject(db, sid, who, **kw))
        return res

    start_job(f"presse:positions:{sid}", f"Positions · {short(s['titre'])}", work, page=PG_PR_POSITIONS, refresh=(load_presse,))


def fresh_communiques(db, sid: str) -> dict:
    """Communiqués du sujet tels qu'en base au moment d'écrire (une autre tâche a pu en ajouter entre-temps)."""
    rows = db.query("SELECT communiques FROM ui_presse_sujets WHERE id = ?", (sid,))
    raw = rows[0]["communiques"] if rows else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    return raw if isinstance(raw, dict) else {}


def STATUS_LABEL(s: dict) -> str:  # noqa: N802
    return _pr().STATUTS.get(s["statut"], s["statut"])


# ---------- page 3 : communiqués
def cp_checks(cp: dict, p: dict) -> list[tuple[bool, str]]:
    pr = _pr()
    wc = pr.word_count(cp, p)
    words = lambda t: len(re.findall(r"\w+(?:[-'’]\w+)*", t or ""))  # noqa: E731
    chapo_w, title_w = words(cp.get("chapo")), words(cp.get("titre"))
    return [
        (wc <= pr.MAX_MOTS, f"Une page A4 : {wc} mots sur {pr.MAX_MOTS} maximum (après le titre, sans le footer)"),
        (title_w <= 14 and not (cp.get("titre") or "").rstrip().endswith(("!", "?")), f"Titre informatif de {title_w} mots (14 maximum), sans « ! » ni « ? »"),
        (35 <= chapo_w <= 80, f"Chapô de {chapo_w} mots (50 à 70 conseillés) avec qui, quoi, quand, où, pourquoi"),
        (len(cp.get("paragraphes") or []) in (2, 3), f"Corps qui développe l'avis du porte-parole : {len(cp.get('paragraphes') or [])} paragraphes"),
        (bool(cp.get("citation")), "Une citation du porte-parole qui porte la position"),
        ((pr.flugia_mentions(cp) <= 1) if not cp.get("flugia") else (pr.flugia_mentions(cp) <= 3),
         f"FLUGIA citée {pr.flugia_mentions(cp)} fois dans le texte" + (" (1 maximum : présentation du porte-parole)" if not cp.get("flugia")
                                                                         else " (mise en avant activée : rester sobre)")),
        (pr.cp_sources(cp) <= 2, f"{pr.cp_sources(cp)} source(s) nommée(s) (2 maximum : une pour l'actualité, une pour le chiffre "
                                 "qui valide la position) : le texte défend un avis, il n'énumère pas qui a dit quoi"),
        (not pr.cp_unsourced(cp), "Chaque étude, article ou expert cité a sa source nommée" if not pr.cp_unsourced(cp) else
         f"Source manquante : {len(pr.cp_unsourced(cp))} référence(s) vague(s) — « {pr.cp_unsourced(cp)[0][:90]}… »"),
        (not p["presse.porte_parole"].startswith("["), "Nom du porte-parole renseigné (Paramétrages › Relations presse)"),
        (bool(p.get("presse.contact_email") or p.get("presse.contact_tel")), "Contact presse renseigné (e-mail ou téléphone)"),
        (True, "Date, lieu, « Pour diffusion immédiate », citation mise en évidence, coordonnées cliquables puis « À propos » ajoutés automatiquement"),
    ]


def closed_communiques(closed: list[dict]):
    """Communiqués envoyés ou archivés : hors des listes de travail, restaurables."""
    if not closed:
        return
    with st.expander(f"Communiqués envoyés ou archivés ({len(closed)})", icon=":material/inventory_2:"):
        for c in sorted(closed, key=lambda x: x.get("decide_le") or "", reverse=True):
            when = pd.to_datetime(c["decide_le"], utc=True).tz_convert("Europe/Brussels") if c.get("decide_le") else None
            a, b = st.columns([5, 1.2], vertical_alignment="center")
            a.markdown(f"**{esc(c['titre'])}**  \n<span style='color:var(--fl-muted,#6b7280)'>{_pr().STATUTS.get(c['statut'], c['statut'])}"
                       + (f" le {esc(brand.day(when.date(), True))}" if when is not None else "") + "</span>", unsafe_allow_html=True)
            if b.button("Restaurer", key=f"cp_restore_{c['id']}", icon=":material/unarchive:", type="secondary", width="stretch"):
                back = "communique" if c.get("communiques") else ("position" if c.get("position_choisie") is not None else "selectionne")
                if presse_write(lambda db, c=c, back=back: _pr().update_subject(db, c["id"], viewer(), statut=back)):
                    st.session_state["cp_flash"] = f"« {c['titre']} » restauré."
                    st.rerun()


def delete_draft_button(col, c: dict, j: dict):
    """Supprime l'e-mail pré-rédigé : le journaliste repasse dans les recommandations."""
    if col.button("Supprimer", key=f"jr_del_{c['id']}", icon=":material/delete:", type="tertiary", width="stretch",
                  help="Supprime cet e-mail pré-rédigé (le journaliste reste dans le fichier presse)."):
        if presse_write(lambda db: _jr().delete_draft(db, c["id"])):
            st.session_state["jr_flash"] = f"E-mail pour {j.get('nom')} supprimé."
            st.rerun()


def page_presse_communiques():
    data = load_presse(DB_URL)
    presse_header("Communiqués de presse", "Rédaction automatique d'un communiqué d'une page A4, à relire, ajuster et envoyer aux rédactions.",
                  data, 3)
    closed = [s for s in data["sujets"] if s["statut"] in _pr().CLOS]
    ready = [s for s in data["sujets"] if s.get("position_choisie") is not None and s.get("positions") and s["statut"] not in _pr().CLOS]
    if not ready:
        closed_communiques(closed)
        empty("Aucun sujet avec une position choisie. Choisissez d'abord une position dans « Prises de position ».")
        st.page_link(PG_PR_POSITIONS, label="Aller aux prises de position", icon=":material/arrow_forward:")
        return
    ready.sort(key=lambda s: s.get("decide_le") or "", reverse=True)
    p = data["params"]
    key = _anthropic_key()
    with st.container(key="fl_pr_toolbar"):
        c1, c2, c3 = st.columns([2.8, 2.2, 1.4], vertical_alignment="bottom", gap="medium")
        sid = c1.selectbox("Sujet", [s["id"] for s in ready], format_func=lambda i: next(s["titre"] for s in ready if s["id"] == i), key="cp_sujet")
        lang = c2.segmented_control("Langue", list(_pr().LANGUES), format_func=lambda k: _pr().LANGUES[k], default="fr", key="cp_lang") or "fr"
        s = next(x for x in ready if x["id"] == sid)
        cps = s.get("communiques") or {}
        exists = lang in cps
        cp_job = busy_job(f"presse:cp:{sid}:{lang}")
        go = c3.button("Rédaction en cours…" if cp_job else ("Régénérer" if exists else "Rédiger le communiqué"),
                       icon=":material/refresh:" if exists else ":material/edit_note:",
                       type="secondary" if exists else "primary", width="stretch", disabled=not key or bool(cp_job))
        promo = st.toggle("Mettre en avant FLUGIA dans le contenu", value=bool(cps.get(lang, {}).get("flugia", False)), key=f"cp_promo_{sid}_{lang}",
                          help="Désactivé (recommandé) : vous parlez en votre nom d'expert, FLUGIA n'apparaît que dans votre fonction et le bas "
                               "de page présente votre parcours. Activé : une ou deux phrases sobres sur l'approche de FLUGIA en fin de texte, "
                               "et « À propos de FLUGIA » en bas de page.")
    if st.session_state.get("cp_flash"):
        st.toast(st.session_state.pop("cp_flash"), icon=":material/check_circle:")
    pos = s["positions"][s["position_choisie"]]
    arts = data["articles"].get(s["id"], [])
    if go:
        who, lang_name = viewer(), _pr().LANGUES[lang].lower()

        def work(job, s=s, pos=pos, arts=arts, p=p, lang=lang, promo=promo):
            job.log(f"Rédaction du communiqué ({lang_name})…")
            cp = _pr().communique(s, pos, arts, p, lang, api_key=key, mettre_en_avant=promo)
            if not cp:
                raise RuntimeError("communiqué vide")
            bg_write(lambda db: _pr().update_subject(db, s["id"], who, communiques={**fresh_communiques(db, s["id"]), lang: cp},
                                                     statut="communique"))
            return True

        start_job(f"presse:cp:{sid}:{lang}", f"Communiqué {lang} · {short(s['titre'])}", work, page=PG_PR_CP, refresh=(load_presse,))
        st.rerun()
    job_error(f"presse:cp:{sid}:{lang}")
    if cp_job:
        job_live(cp_job.id, f"Rédaction du communiqué ({_pr().LANGUES[lang].lower()})")
    st.markdown(f'<div class="fl-focus">Position défendue : <b>{esc(pos.get("etiquette", ""))}</b> — {esc(pos.get("these", ""))}</div>',
                unsafe_allow_html=True)
    _sp, arch = st.columns([4.6, 1.4])
    if arch.button("Archiver ce communiqué", key=f"cp_arch_{sid}", icon=":material/archive:", type="tertiary", width="stretch",
                   help="Le retire des listes sans le supprimer (toutes langues). Restaurable en bas de page."):
        if presse_write(lambda db: _pr().update_subject(db, s["id"], viewer(), statut="archive")):
            st.session_state["cp_flash"] = f"« {s['titre']} » archivé."
            st.rerun()
    if not exists:
        closed_communiques(closed)
        empty("Choisissez la langue puis cliquez sur « Rédiger le communiqué ». Comptez une trentaine de secondes."
              if key else "Ajoutez ANTHROPIC_API_KEY aux secrets de l'application pour rédiger les communiqués.")
        return
    cp = cps[lang]
    if bool(cp.get("flugia", False)) != promo:
        st.caption("Le réglage « Mettre en avant FLUGIA » a changé : cliquez sur « Régénérer » pour l'appliquer à ce communiqué.")
    with st.container(key="fl_cp_validate"):
        v1, v2 = st.columns([3, 1.4], vertical_alignment="center", gap="medium")
        if cp.get("valide_le"):
            when = pd.to_datetime(cp["valide_le"], utc=True).tz_convert("Europe/Brussels")
            v1.markdown(f'<div class="fl-valid ok"><b>✓ Communiqué validé</b> le {esc(brand.day(when.date(), True))} à {when:%H:%M} — '
                        f'prêt à envoyer aux journalistes et à décliner sur LinkedIn.</div>', unsafe_allow_html=True)
            with v2:
                st.page_link(PG_PR_J, label="Envoyer aux journalistes", icon=":material/contact_mail:", width="stretch")
                st.page_link(PG_PR_LI, label="Créer le post LinkedIn", icon=":material/share:", width="stretch")
                if st.button("Marquer comme envoyé", key=f"cp_done_{sid}", icon=":material/done_all:", type="secondary", width="stretch",
                             help="Le communiqué est terminé : il quitte les listes (Communiqués, Journalistes, LinkedIn). Restaurable en bas de page."):
                    if presse_write(lambda db: _pr().update_subject(db, s["id"], viewer(), statut="envoye")):
                        st.session_state["cp_flash"] = f"« {s['titre']} » marqué comme envoyé."
                        st.rerun()
                if st.button("Retirer la validation", key=f"cp_unval_{sid}_{lang}", type="tertiary", width="stretch"):
                    if presse_write(lambda db: _pr().update_subject(db, s["id"], viewer(), communiques={**cps, lang: {**cp, "valide_le": None}})):
                        st.rerun()
        else:
            v1.markdown('<div class="fl-valid"><b>À valider</b> — relisez, ajustez si besoin, puis validez : le post LinkedIn se crée à partir '
                        'de la version validée.</div>', unsafe_allow_html=True)
            if v2.button("Valider le communiqué", key=f"cp_val_{sid}_{lang}", icon=":material/verified:", type="primary", width="stretch"):
                if presse_write(lambda db: _pr().update_subject(db, s["id"], viewer(), communiques={**cps, lang: {**cp, "valide_le": _pr().now_iso()}})):
                    st.toast("Communiqué validé : créez maintenant le post LinkedIn.", icon=":material/share:")
                    st.rerun()
    left, right = st.columns([1.35, 1], gap="large")
    with left:
        section("Aperçu A4", "Mise en page prête à imprimer ou à enregistrer en PDF.", icon="description")
        preview = _pr().to_html(cp, p).replace("</style>", " body{padding:14px 0;} .page{zoom:.74; box-shadow:0 1px 3px rgba(0,0,0,.08), 0 12px 32px -16px rgba(0,0,0,.18);}</style>", 1)
        components.html(preview, height=900, scrolling=True)
    with right:
        section("Contrôle des règles", "Vérifications automatiques avant envoi.", icon="fact_check")
        rows = "".join(f'<li class="{"ok" if ok else "ko"}"><span>{"✓" if ok else "!"}</span>{esc(t)}</li>' for ok, t in cp_checks(cp, p))
        todo = "".join(f"<li>{esc(x)}</li>" for x in cp.get("a_verifier") or [])
        st.markdown(f'<div class="fl-checks"><ul>{rows}</ul>' + (f'<div class="lbl">À vérifier avant envoi</div><ul class="todo">{todo}</ul>' if todo else "")
                    + "</div>", unsafe_allow_html=True)
        section("Télécharger", "Word pour retoucher, PDF ou page web pour joindre, texte pour le corps de l'e-mail.", icon="download")
        name = lambda ext: _pr().export_name(cp, ext)  # noqa: E731  date du jour + titre (dans la langue du communiqué)
        d1, d2 = st.columns(2)
        d1.download_button("Word (.docx)", _pr().to_docx(cp, p), name("docx"), icon=":material/description:", width="stretch",
                           mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        d2.download_button("Page A4 (.html)", _pr().to_html(cp, p), name("html"), icon=":material/web:", width="stretch",
                           mime="text/html", help="Ouvrir dans le navigateur puis Imprimer › Enregistrer en PDF.")
        d3, d4 = st.columns(2)
        d3.download_button("Texte (.txt)", _pr().to_text(cp, p), name("txt"), icon=":material/notes:", width="stretch")
        pdf = pdf_bytes(json.dumps(cp, ensure_ascii=False, sort_keys=True), json.dumps(p, sort_keys=True))
        if pdf:
            d4.download_button("PDF", pdf, name("pdf"), icon=":material/picture_as_pdf:", width="stretch", mime="application/pdf")
    section("Ajuster le texte", "Modifiez directement le communiqué : l'aperçu, le contrôle et les fichiers sont mis à jour à l'enregistrement.", icon="edit")
    with st.form(key=f"cp_edit_{s['id']}_{lang}", border=True):
        t = st.text_input("Titre", cp.get("titre", ""))
        st_ = st.text_input("Sous-titre", cp.get("sous_titre", ""))
        ch = st.text_area("Chapô", cp.get("chapo", ""), height=110)
        paras = [st.text_area(f"Paragraphe {i + 1}", x, height=130, key=f"cp_p{i}_{s['id']}_{lang}") for i, x in enumerate(cp.get("paragraphes", []))]
        q = st.text_area("Citation du porte-parole", _pr()._quote(cp), height=90)
        if st.form_submit_button("Enregistrer les modifications", icon=":material/save:"):
            new = {**cp, "titre": t, "sous_titre": st_, "chapo": ch, "paragraphes": [x for x in paras if x.strip()], "citation": q}
            if presse_write(lambda db: _pr().update_subject(db, s["id"], viewer(), communiques={**cps, lang: new}, statut="communique")):
                st.toast("Communiqué mis à jour.", icon=":material/check_circle:")
                st.rerun()
    sources_expander(arts, f"cp_{s['id']}")
    closed_communiques(closed)

# ---------- page : journalistes (fichier presse et envoi)


def _jr():
    from flugia_tracking import journalistes as jr

    return jr


def journalist_card_html(j: dict, show_reasons: bool = True) -> str:
    art = j.get("article_proche") or ((j.get("articles") or [None])[0])
    if not j.get("email"):
        contact = '<span class="ko">E-mail à compléter</span>'
    elif j.get("email_source") == "format":
        contact = f'<span class="ok">✓ {esc(j["email"])}</span><br><span class="chk">format du média, à vérifier</span>'
    else:
        contact = f'<span class="ok">✓ {esc(j["email"])}</span>'
    reasons = " · ".join(esc(r) for r in (j.get("raisons") or [])) if show_reasons else ""
    flag = {"BE": "Belgique", "FR": "France"}.get(j.get("pays") or "", j.get("pays") or "")
    lang = {"fr": "FR", "nl": "NL", "en": "EN"}.get(j.get("langue") or "", "")
    return (f'<div class="fl-jr"><div class="who"><div class="av">{esc("".join(w[0] for w in j["nom"].split()[:2]).upper())}</div>'
            f'<div><b>{esc(j["nom"])}</b><span>{esc(j.get("media") or "Média ?")} · {esc(flag)}{" · " + lang if lang else ""}</span></div>'
            f'<div class="contact">{contact}</div></div>'
            + (f'<p class="why">{reasons}</p>' if reasons else "")
            + (f'<p class="art">Dernier article : <a href="{esc(art["url"])}" target="_blank">{esc(art["titre"][:120])}</a>'
               f'{" · " + esc(art.get("date") or "") if art.get("date") else ""}</p>' if art else "")
            + "</div>")


JR_PAYS = ["BE", "FR", "LU", "CH", "NL", "Autre"]


@st.dialog("Fiche journaliste", width="large")
def journalist_dialog(j: dict | None):
    """Ajout (j=None) ou modification d'une fiche."""
    jr = _jr()
    j = j or {}
    pays_opts = JR_PAYS if (j.get("pays") or "BE") in JR_PAYS else [j["pays"], *JR_PAYS]
    src_keys = ["", *jr.EMAIL_SOURCES]
    with st.form("jr_dialog_form", border=False):
        c1, c2 = st.columns(2)
        nom = c1.text_input("Prénom et nom *", j.get("nom") or "")
        media = c2.text_input("Média *", j.get("media") or "")
        c3, c4, c5 = st.columns([1, 1, 1.4])
        pays = c3.selectbox("Pays", pays_opts, index=pays_opts.index(j.get("pays") or "BE"))
        langue = c4.selectbox("Langue", ["fr", "nl", "en"], index=["fr", "nl", "en"].index(j.get("langue") or "fr")
                              if (j.get("langue") or "fr") in ("fr", "nl", "en") else 0, format_func=str.upper)
        actif = c5.toggle("Actif (proposé pour les envois)", value=bool(j.get("actif", 1)))
        c6, c7 = st.columns([1.6, 1])
        email = c6.text_input("E-mail", j.get("email") or "", placeholder="prenom.nom@media.be")
        cur = j.get("email_source") or ""
        email_source = c7.selectbox("Fiabilité de l'e-mail", src_keys, index=src_keys.index(cur) if cur in src_keys else 0,
                                    format_func=lambda k: jr.EMAIL_SOURCES.get(k, "—"))
        c8, c9 = st.columns(2)
        tel = c8.text_input("Téléphone", j.get("telephone") or "")
        li = c9.text_input("Profil LinkedIn", j.get("linkedin") or "", placeholder="https://www.linkedin.com/in/…")
        page = st.text_input("Page auteur ou profil", j.get("page_auteur") or "", placeholder="https://…")
        notes = st.text_area("Notes (rubrique, sujets suivis, source de l'e-mail…)", j.get("notes") or "", height=90)
        ok = st.form_submit_button("Enregistrer la fiche" if j else "Ajouter au fichier", type="primary", width="stretch",
                                   icon=":material/check:")
    if ok:
        if len(nom.split()) < 2 or not media.strip():
            st.warning("Indiquez au moins le prénom, le nom et le média.")
            return
        if email.strip() and not re.match(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", email.strip(), re.I):
            st.warning("Cette adresse e-mail ne semble pas valide.")
            return
        fiche = {**j, "nom": nom, "media": media, "pays": pays, "langue": langue, "actif": actif, "email": email,
                 "email_source": email_source or None, "telephone": tel, "linkedin": li, "page_auteur": page, "notes": notes}
        if presse_write(lambda db: jr.save_journalist(db, fiche)):
            st.session_state["jr_flash"] = f"Fiche de {nom.strip()} enregistrée."
            st.rerun()


@st.dialog("Supprimer ce journaliste ?")
def journalist_delete_dialog(j: dict):
    st.markdown(f"**{esc(j['nom'])}** ({esc(j.get('media') or '')}) sera retiré du fichier presse. "
                "Les e-mails pas encore envoyés seront effacés ; l'historique des envois est gardé. "
                "La veille de 18h ne le rajoutera pas.")
    st.caption("Pour ne plus le proposer sans perdre sa fiche, désactivez-le plutôt.")
    b1, b2 = st.columns(2)
    if b1.button("Annuler", width="stretch", key="jr_del_no"):
        st.rerun()
    if b2.button("Supprimer", type="primary", width="stretch", icon=":material/delete:", key="jr_del_yes"):
        if presse_write(lambda db: _jr().delete_journalist(db, j["id"])):
            st.session_state.pop("jr_table", None)
            st.session_state["jr_flash"] = f"{j['nom']} a été retiré du fichier presse."
            st.rerun()


def journalist_fiche(j: dict, history: list[dict], titles: dict):
    jr = _jr()
    flag = {"BE": "Belgique", "FR": "France"}.get(j.get("pays") or "", j.get("pays") or "")
    lang = (j.get("langue") or "").upper()
    initials = esc("".join(w[0] for w in j["nom"].split()[:2]).upper())
    tags = (f'<span class="tag {"on" if j.get("actif", 1) else "off"}">{"Actif" if j.get("actif", 1) else "Inactif"}</span>'
            f'<span class="tag">{"Repéré automatiquement" if j.get("source") == "auto" else "Ajout manuel"}</span>')

    def link(url):
        return f'<a href="{esc(url)}" target="_blank">{esc(re.sub(r"^https?://(www\.)?", "", url)[:60])}</a>'

    if j.get("email"):
        s = j.get("email_source") or ""
        email = (f'<a href="mailto:{esc(j["email"])}">{esc(j["email"])}</a>'
                 + (f'<span class="src{" chk" if s == "format" else ""}">{esc(jr.EMAIL_SOURCES.get(s, ""))}</span>' if s else ""))
    else:
        email = (f'<span class="none">À compléter</span> · <a href="{esc(jr.linkedin_search_url(j["nom"], j.get("media")))}" '
                 'target="_blank">chercher sur LinkedIn</a>')
    dl = [("E-mail", email), ("Téléphone", esc(j.get("telephone") or "") or '<span class="none">—</span>'),
          ("LinkedIn", link(j["linkedin"]) if j.get("linkedin") else '<span class="none">—</span>'),
          ("Page auteur", link(j["page_auteur"]) if j.get("page_auteur") else '<span class="none">—</span>'),
          ("Articles IA (90 j)", f'{j.get("nb_ia") or 0}' + (f' · dernier le {esc(j["derniere_parution"])}' if j.get("derniere_parution") else "")),
          ("Notes", esc(j.get("notes") or "") or '<span class="none">—</span>')]
    arts = j.get("articles") or []
    arts_html = ("<ul>" + "".join(f'<li><a href="{esc(a["url"])}" target="_blank">{esc(a["titre"][:140])}</a>'
                                   f'{" · " + esc(a["date"]) if a.get("date") else ""}</li>' for a in arts[:6]) + "</ul>"
                 if arts else '<div class="none">Aucun article repéré pour l\'instant.</div>')
    hist_html = ("<ul>" + "".join(f'<li>{esc(titles.get(c["sujet_id"], "Communiqué"))} ({esc((c.get("langue") or "").upper())}) · '
                                   f'{esc(jr.STATUTS.get(c["statut"], c["statut"]))}'
                                   f'{" le " + esc(c["envoye_le"][:10]) if c.get("envoye_le") else ""}</li>' for c in history) + "</ul>"
                 if history else '<div class="none">Aucun e-mail préparé ou envoyé.</div>')
    with st.container(border=True, key="jr_fiche"):
        st.markdown(f'<div class="fl-fiche"><div class="head"><div class="av">{initials}</div><div><b>{esc(j["nom"])}</b>'
                    f'<span>{esc(j.get("media") or "Média ?")} · {esc(flag)}{" · " + lang if lang else ""}</span></div>'
                    f'<div class="tags">{tags}</div></div>'
                    f'<dl>{"".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in dl)}</dl>'
                    f'<div><h4>Articles récents</h4>{arts_html}</div><div><h4>Envois</h4>{hist_html}</div></div>',
                    unsafe_allow_html=True)
        b1, b2, b3, _ = st.columns([1.1, 1.2, 1.1, 2], vertical_alignment="center")
        if b1.button("Modifier", icon=":material/edit:", type="primary", width="stretch", key=f"jr_edit_{j['id']}"):
            journalist_dialog(j)
        if b2.button("Désactiver" if j.get("actif", 1) else "Réactiver", width="stretch", key=f"jr_toggle_{j['id']}",
                     icon=":material/block:" if j.get("actif", 1) else ":material/check_circle:"):
            if presse_write(lambda db: jr.save_journalist(db, {**j, "actif": not j.get("actif", 1)})):
                st.rerun()
        if b3.button("Supprimer", icon=":material/delete:", width="stretch", key=f"jr_del_{j['id']}"):
            journalist_delete_dialog(j)


def start_pitches(s: dict, sid: str, lang: str, cp: dict, chosen: list, p: dict, key: str):
    """Traduit le communiqué si besoin puis rédige un e-mail par journaliste, en tâche de fond."""
    from flugia_tracking import journalistes as jr

    langs_needed = sorted({jr.target_lang(j) for j in chosen})
    others = [x for x in langs_needed if x != lang]
    have_all = dict(s.get("communiques") or {})
    who = viewer()

    def work(job):
        translated, batches = {}, []
        for tl in langs_needed:
            group = [j for j in chosen if jr.target_lang(j) == tl]
            cp_tl = cp
            if tl != lang:
                have = have_all.get(tl)
                if isinstance(have, dict) and have.get("traduit_de") == lang and have.get("source_valide_le") == cp.get("valide_le"):
                    cp_tl = have
                else:
                    job.log(f"Traduction du communiqué ({_pr().LANGUES[tl].lower()})…")
                    cp_tl = {**_pr().translate(cp, tl, p, api_key=key), "valide_le": cp.get("valide_le"),
                             "source_valide_le": cp.get("valide_le")}
                    translated[tl] = cp_tl
            job.log(f"Rédaction de {len(group)} e-mail(s) en {_pr().LANGUES[tl].lower()}…")
            batches.append((tl, jr.pitches(s, cp_tl, group, p, api_key=key)))

        def act(db):
            if translated:
                _pr().update_subject(db, sid, who, communiques={**fresh_communiques(db, sid), **translated})
            for tl, mails in batches:
                jr.save_contacts(db, sid, tl, mails)

        bg_write(act)
        n = sum(len(m) for _tl, m in batches)
        job.log(f"{n} e-mail(s) prêts")
        return n

    label = f"{len(chosen)} e-mail(s) journalistes" + (" + traduction" if others else "")
    start_job(f"presse:pitch:{sid}:{lang}", label, work, page=PG_PR_J, refresh=(load_presse,))


def page_presse_journalistes():
    data = load_presse(DB_URL)
    presse_header("Journalistes", "Les journalistes belges et français qui écrivent sur l'IA : à qui envoyer le communiqué, "
                  "avec un e-mail personnalisé pour chacun.", data, 4)
    p = data["params"]
    jr = _jr()
    journalists = data.get("journalistes") or []
    contacts = data.get("contacts") or []
    by_id = {j["id"]: j for j in journalists}
    if st.session_state.get("jr_flash"):
        st.toast(st.session_state.pop("jr_flash"), icon=":material/check_circle:")
    tab_send, tab_file, tab_follow = st.tabs(["Envoyer un communiqué", f"Fichier presse ({len(journalists)})", "Suivi des envois"])

    # ----- 1. envoyer un communiqué validé
    with tab_send:
        ready = [(s, lang) for s in data["sujets"] for lang, cp in (s.get("communiques") or {}).items()
                 if lang in _pr().LANGUES and isinstance(cp, dict) and cp.get("valide_le") and not cp.get("traduit_de")
                 and s["statut"] not in _pr().CLOS]
        if not ready:
            empty("Aucun communiqué validé. Validez d'abord un communiqué dans « Communiqués » : vous choisirez ensuite ici à qui l'envoyer.")
        elif not journalists:
            empty("Le fichier presse est vide pour l'instant : il se remplit chaque jour à 18h avec les journalistes qui écrivent sur l'IA. "
                  "Vous pouvez aussi en ajouter dans l'onglet « Fichier presse ».")
        else:
            ready.sort(key=lambda x: (x[0]["communiques"][x[1]].get("valide_le") or ""), reverse=True)
            opts = [f"{s['id']}|{lang}" for s, lang in ready]
            label = {f"{s['id']}|{lang}": f"{s['titre']} ({_pr().LANGUES[lang]})" for s, lang in ready}
            with st.container(key="fl_pr_toolbar"):
                pick = st.selectbox("Communiqué validé à envoyer", opts, format_func=label.get, key="jr_pick")
            sid, lang = pick.split("|")
            s = next(x for x, _l in ready if x["id"] == sid)
            cp = s["communiques"][lang]
            mine = [c for c in contacts if c["sujet_id"] == sid]  # toutes langues : le communiqué est traduit si besoin
            done = {c["journaliste_id"] for c in mine}
            section("Journalistes recommandés", "Classés selon les sujets qu'ils ont traités récemment, leur langue et les médias visés "
                    "pour ce sujet. Cochez ceux à contacter (5 à 10 suffisent).", icon="person_search")
            recos = [j for j in jr.recommend(s, cp, journalists, top=12) if j["id"] not in done]
            chosen = []
            cols = st.columns(2, gap="medium")
            for i, j in enumerate(recos):
                with cols[i % 2].container(border=True, key=f"jr_reco_{j['id']}"):
                    st.markdown(journalist_card_html(j), unsafe_allow_html=True)
                    if st.checkbox("Contacter", key=f"jr_pick_{sid}_{lang}_{j['id']}", value=i < 5):
                        chosen.append(j)
            reco_ids = {j["id"] for j in recos}
            others = sorted([j for j in journalists if j.get("actif", 1) and j["id"] not in reco_ids and j["id"] not in done],
                            key=lambda j: (j.get("media") or "", j["nom"]))
            extra_ids = st.multiselect(
                "Ajouter d'autres journalistes du fichier presse", [j["id"] for j in others], key=f"jr_extra_{sid}_{lang}",
                format_func=lambda i: next((f"{j['nom']} · {j.get('media') or '?'} ({(j.get('langue') or '?').upper()})"
                                            + ("" if j.get("email") else " · sans e-mail") for j in others if j["id"] == i), i),
                placeholder="Rechercher un nom ou un média…",
                help="Tous les journalistes actifs du fichier presse, en plus des recommandations ci-dessus.")
            chosen += [j for j in others if j["id"] in extra_ids]
            key = _anthropic_key()
            b1, b2 = st.columns([1.6, 3], vertical_alignment="center")
            pj = busy_job(f"presse:pitch:{sid}:{lang}")
            if b1.button("Rédaction en cours…" if pj else
                         f"Préparer {len(chosen)} e-mail{'s' if len(chosen) > 1 else ''} personnalisé{'s' if len(chosen) > 1 else ''}",
                         icon=":material/auto_awesome:", type="primary", width="stretch", disabled=not (key and chosen) or bool(pj)):
                start_pitches(s, sid, lang, cp, list(chosen), p, key)
                st.rerun()
            b2.caption("Chaque e-mail cite un article récent du journaliste, résume l'actualité et votre avis en deux phrases, "
                       "et propose une interview. Vous relisez et envoyez vous-même depuis votre messagerie.")
            job_error(f"presse:pitch:{sid}:{lang}")
            if pj:
                job_live(pj.id, "Rédaction des e-mails personnalisés")

            drafts = [c for c in mine if c["statut"] == "brouillon"]
            if drafts:
                section("E-mails à envoyer", ("Relisez chaque e-mail puis cliquez sur « Envoyer avec le PDF » : il part de votre adresse "
                                              "avec le communiqué en pièce jointe, dans la langue du journaliste.") if _smtp() else
                        ("Ouvrez chaque e-mail dans Gmail (ou votre messagerie), joignez le communiqué en PDF, envoyez, puis cliquez "
                         "sur « Envoyé »."), icon="outgoing_mail")
                cps_all = s.get("communiques") or {}
                draft_langs = sorted({c.get("langue") or lang for c in drafts}, key=lambda x: (x != lang, x))
                dl_cols = st.columns(max(1, len(draft_langs)))
                for col, dl in zip(dl_cols, draft_langs):
                    cp_dl = cps_all.get(dl) if isinstance(cps_all.get(dl), dict) else cp
                    label = "Télécharger le communiqué" + (f" en {_pr().LANGUES[dl].lower()}" if len(draft_langs) > 1 or dl != lang else "")
                    pdf = pdf_bytes(json.dumps(cp_dl, ensure_ascii=False, sort_keys=True), json.dumps(p, sort_keys=True))
                    if pdf:
                        col.download_button(f"{label} (PDF)", pdf, _pr().export_name(cp_dl, "pdf"), icon=":material/picture_as_pdf:",
                                            mime="application/pdf", key=f"jr_dl_{sid}_{dl}", width="stretch")
                    else:
                        col.download_button(f"{label} (Word)", _pr().to_docx(cp_dl, p), _pr().export_name(cp_dl, "docx"),
                                            icon=":material/description:", key=f"jr_dl_{sid}_{dl}", width="stretch",
                                            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                for c in drafts:
                    j = by_id.get(c["journaliste_id"], {"nom": "?", "id": c["journaliste_id"]})
                    with st.container(border=True, key=f"jr_mail_{c['id']}"):
                        st.markdown(journalist_card_html(j, show_reasons=False), unsafe_allow_html=True)
                        if (c.get("langue") or lang) != lang:
                            st.caption(f"E-mail et communiqué en {_pr().LANGUES.get(c['langue'], c['langue']).lower()} : "
                                       f"« {_pr().export_name(cps_all.get(c['langue']) or cp, 'pdf')} ».")
                        e1, e2 = st.columns([2, 3])
                        email = e1.text_input("E-mail du journaliste", j.get("email") or "", key=f"jr_email_{c['id']}",
                                              placeholder="prenom.nom@media.be")
                        e2.markdown(f'<div class="fl-filterlabel">Trouver ses coordonnées</div><div class="fl-jr-links">'
                                    f'<a href="{esc(jr.linkedin_search_url(j["nom"], j.get("media")))}" target="_blank">LinkedIn</a>'
                                    + (f' · <a href="{esc(j["page_auteur"])}" target="_blank">page auteur</a>' if j.get("page_auteur") else "")
                                    + (f' · <a href="{esc((j.get("articles") or [{}])[0].get("url", ""))}" target="_blank">dernier article</a>'
                                       if j.get("articles") else "") + "</div>", unsafe_allow_html=True)
                        subj = st.text_input("Objet", c.get("objet") or "", key=f"jr_subj_{c['id']}")
                        body = st.text_area("Message", c.get("message") or "", height=230, key=f"jr_body_{c['id']}")
                        cp_c = cps_all.get(c.get("langue")) if isinstance(cps_all.get(c.get("langue")), dict) else cp
                        smtp = _smtp()

                        def save_fields(db, c=c, j=j, email=email, subj=subj, body=body, **extra):
                            jr.update_contact(db, c["id"], objet=subj, message=body, **extra)
                            if email and email != (j.get("email") or "") and j.get("nom") != "?":
                                jr.save_journalist(db, {**j, "email": email})

                        if smtp:
                            a1, a2, a3, a4 = st.columns([1.6, 1, 1.1, 0.9], vertical_alignment="center")
                            fname = _pr().export_name(cp_c, "pdf")
                            if a1.button("Envoyer avec le PDF", key=f"jr_send_{c['id']}", icon=":material/send:", type="primary",
                                         width="stretch", disabled=not email, help=f"Envoyé depuis {smtp['user']} avec « {fname} » en pièce jointe."):
                                with st.spinner("Préparation du PDF et envoi…"):
                                    att = pdf_bytes(json.dumps(cp_c, ensure_ascii=False, sort_keys=True), json.dumps(p, sort_keys=True))
                                    mime = "application/pdf"
                                    if not att:  # Chromium indisponible : le Word plutôt que rien
                                        att, fname = _pr().to_docx(cp_c, p), _pr().export_name(cp_c, "docx")
                                        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                                    try:
                                        jr.send_email(smtp, email.strip(), subj, body, att, fname, mime)
                                        ok = True
                                    except Exception as e:  # noqa: BLE001
                                        ok = False
                                        fl_issue("Le message n'est pas parti", "Le journaliste n'a rien reçu.",
                                                 "Vérifiez l'adresse et les réglages d'envoi (Paramétrages › Relations presse).", e)
                                if ok and presse_write(lambda db: save_fields(db, statut="envoye")):
                                    st.session_state["jr_flash"] = f"E-mail envoyé à {j.get('nom')} avec « {fname} » en pièce jointe."
                                    st.rerun()
                            if a2.button("Enregistrer", key=f"jr_save_{c['id']}", type="secondary", width="stretch"):
                                if presse_write(save_fields):
                                    st.toast("Enregistré.", icon=":material/check_circle:")
                                    st.rerun()
                            a3.link_button("Ouvrir dans Gmail", jr.gmail_url(email, subj, body), icon=":material/mail:", width="stretch",
                                           help="Sans pièce jointe : Gmail ne permet pas de joindre un fichier depuis un lien.")
                            delete_draft_button(a4, c, j)
                        else:
                            st.info("Pour envoyer l'e-mail avec le PDF en pièce jointe directement d'ici, configurez l'envoi dans "
                                    "Paramétrages › Relations presse (une seule fois). En attendant, ouvrez l'e-mail dans Gmail et "
                                    "joignez le PDF téléchargé ci-dessus : Gmail ne permet pas de le joindre automatiquement.",
                                    icon=":material/info:")
                            a1, a2, a3, a4, a5 = st.columns([1.2, 1.2, 1, 1, 0.9], vertical_alignment="center")
                            a1.link_button("Ouvrir dans Gmail", jr.gmail_url(email, subj, body), icon=":material/mail:", width="stretch")
                            a2.link_button("Autre messagerie", jr.mailto_url(email, subj, body), icon=":material/forward_to_inbox:", width="stretch")
                            if a3.button("Enregistrer", key=f"jr_save_{c['id']}", type="secondary", width="stretch"):
                                if presse_write(save_fields):
                                    st.toast("Enregistré.", icon=":material/check_circle:")
                                    st.rerun()
                            if a4.button("Envoyé", key=f"jr_sent_{c['id']}", icon=":material/check:", type="primary", width="stretch"):
                                if presse_write(lambda db: save_fields(db, statut="envoye")):
                                    st.rerun()
                            delete_draft_button(a5, c, j)

    # ----- 2. fichier presse
    with tab_file:
        section("Fichier presse", "Repérés chaque jour à 18h dans les articles sur l'IA des médias belges et français, complétés à la main. "
                "Cliquez sur un journaliste pour ouvrir sa fiche : la modifier, le désactiver ou le supprimer.", icon="contacts")
        t1, t2, t3 = st.columns([2.6, 2.4, 1.3], vertical_alignment="center")
        q = t1.text_input("Rechercher", placeholder="Rechercher un nom, un média…", key="jr_search", label_visibility="collapsed")
        flt = t2.pills("Afficher", ["Tous", "Actifs", "Sans e-mail", "Belgique"], default="Tous", key="jr_flt",
                       label_visibility="collapsed") or "Tous"
        if t3.button("Nouveau journaliste", icon=":material/person_add:", type="primary", width="stretch", key="jr_new"):
            journalist_dialog(None)
        rows = journalists
        if q:
            ql = q.lower()
            rows = [j for j in rows if ql in j["nom"].lower() or ql in (j.get("media") or "").lower()]
        rows = {"Actifs": [j for j in rows if j.get("actif", 1)], "Sans e-mail": [j for j in rows if not j.get("email")],
                "Belgique": [j for j in rows if j.get("pays") == "BE"]}.get(flt, rows)
        if not journalists:
            empty("Aucun journaliste pour l'instant : le fichier se remplit chaque jour à 18h. Ajoutez-en avec « Nouveau journaliste ».")
        elif not rows:
            empty("Aucun journaliste ne correspond à cette recherche.")
        else:
            src = {"publie": "Publié", "format": "À vérifier", "redaction": "Rédaction", "manuel": "Saisi"}
            df = pd.DataFrame([{"Nom": j["nom"], "Média": j.get("media") or "", "Pays": j.get("pays") or "",
                                "Langue": (j.get("langue") or "").upper(), "E-mail": j.get("email") or "—",
                                "Fiabilité": src.get(j.get("email_source") or "", "") if j.get("email") else "",
                                "Articles IA": j.get("nb_ia") or 0, "Dernier article": j.get("derniere_parution") or "",
                                "Statut": "Actif" if j.get("actif", 1) else "Inactif"} for j in rows])
            ev = st.dataframe(df, hide_index=True, width="stretch", key="jr_table", on_select="rerun", selection_mode="single-row",
                              height=min(38 + 35 * len(df), 460))
            st.caption(f"{len(rows)} journaliste(s) · {sum(1 for j in rows if j.get('email'))} avec e-mail. "
                       "Cliquez sur une ligne pour ouvrir la fiche.")
            sel = ev.selection.rows if ev and ev.selection else []
            if sel and sel[0] < len(rows):
                journalist_fiche(rows[sel[0]], [c for c in contacts if c["journaliste_id"] == rows[sel[0]]["id"]],
                                 {x["id"]: x["titre"] for x in data["sujets"]})

    # ----- 3. suivi
    with tab_follow:
        section("Suivi des envois", "Qui a reçu quoi, et ce qui s'est passé ensuite. Mettez à jour le statut quand un journaliste répond.",
                icon="fact_check")
        sent = [c for c in contacts if c["statut"] != "brouillon"]
        if not sent:
            empty("Aucun e-mail envoyé pour l'instant.")
        else:
            titles = {x["id"]: x["titre"] for x in data["sujets"]}
            labels = {k: v for k, v in jr.STATUTS.items() if k != "brouillon"}
            df = pd.DataFrame([{"id": c["id"], "Journaliste": by_id.get(c["journaliste_id"], {}).get("nom", "?"),
                                "Média": by_id.get(c["journaliste_id"], {}).get("media", ""), "Sujet": titles.get(c["sujet_id"], "—"),
                                "Langue": (c.get("langue") or "").upper(), "Envoyé le": (c.get("envoye_le") or "")[:10],
                                "Statut": labels.get(c["statut"], c["statut"])} for c in sent])
            edited = st.data_editor(df, hide_index=True, width="stretch", key="jr_follow", column_order=[c for c in df.columns if c != "id"],
                                    disabled=["Journaliste", "Média", "Sujet", "Langue", "Envoyé le"],
                                    column_config={"Statut": st.column_config.SelectboxColumn("Statut", options=list(labels.values()))})
            rev = {v: k for k, v in labels.items()}
            changed = [(r["id"], rev[r["Statut"]]) for _i, r in edited.iterrows()
                       if rev.get(r["Statut"]) and rev[r["Statut"]] != next(c["statut"] for c in sent if c["id"] == r["id"])]
            if changed and st.button(f"Enregistrer {len(changed)} changement(s) de statut", icon=":material/save:", type="primary"):
                def act(db):
                    for cid, stt in changed:
                        jr.update_contact(db, cid, statut=stt)
                if presse_write(act):
                    st.rerun()
            n = len(sent)
            rep = sum(1 for c in sent if c["statut"] in ("repondu", "article"))
            st.caption(f"{n} envoi(s) · {rep} réponse(s) ou article(s) · taux de réponse {100 * rep / n:.0f} %")



# ---------- page 4 : LinkedIn
def li_preview_html(text: str, p: dict) -> str:
    """Aperçu façon LinkedIn : le texte visible avant « … voir plus », puis la suite en gris."""
    pr = _pr()
    name = p["presse.porte_parole"]
    initials = "".join(w[0] for w in name.split() if w[:1].isalpha() and w[0].isupper())[:2] or "PV"
    cut = min(len(text), pr.LI_FOLD)
    nl = [i for i in range(len(text)) if text[i] == "\n"]
    if len(nl) >= 3 and nl[2] < cut:  # LinkedIn coupe aussi après 3 lignes
        cut = nl[2]
    vis, rest = text[:cut], text[cut:]
    fmt = lambda t: esc(t).replace("\n", "<br>")  # noqa: E731
    tags = lambda h: re.sub(r"(?<![&\w])(#\w+)", r'<span class="tag">\1</span>', h)  # noqa: E731  (« &#x27; » n'est pas un hashtag)
    return (f'<div class="fl-li"><div class="who"><div class="av">{esc(initials)}</div><div><b>{esc(name)}</b>'
            f'<span>{esc(p["presse.fonction"])}</span><small>Maintenant · 🌐</small></div></div>'
            f'<div class="txt">{tags(fmt(vis))}<span class="more">… voir plus</span><span class="rest">{tags(fmt(rest))}</span></div>'
            f'<div class="bar"><span>👍 J\'aime</span><span>💬 Commenter</span><span>🔁 Republier</span><span>✈️ Envoyer</span></div></div>')


# ---------- veille X : ce que publient les grands comptes de l'IA
@st.cache_data(ttl=60, show_spinner=False)
def load_xwatch(db_url: str, days: int) -> dict:
    from flugia_tracking import xwatch as xw
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        return {"posts": xw.load_posts(db, days), "comptes": xw.load_comptes(db)}
    finally:
        db.close()


def x_setup_help():
    st.markdown(
        "**Activer la veille X** (une seule fois, environ 10 minutes) :\n\n"
        "1. Sur **console.x.com**, connectez-vous avec le compte X de FLUGIA et créez une app (nom libre, ex. « Veille FLUGIA »).\n"
        "2. Dans **Billing**, achetez des crédits (l'API X est payante à l'usage, sans abonnement) : 25 $ couvrent "
        "environ 1 à 2 mois avec les réglages actuels (au plus 10 posts lus par compte et par jour).\n"
        "3. Dans l'app, onglet **Keys and tokens**, générez le **Bearer token** et copiez-le.\n"
        "4. Sur GitHub (dépôt FLUGIA › Settings › Secrets and variables › Actions), créez le secret **X_BEARER_TOKEN** "
        "et collez-y le jeton.\n\n"
        "La veille tourne ensuite chaque jour à 18h. Les comptes suivis se règlent dans `config/x.yaml`.")


def page_presse_x():
    page_header(PR_STAGE, "Veille X", "Ce que publient les grands comptes X de l'IA, ce qui fonctionne, et quoi en tirer pour FLUGIA.",
                sup="Chaque jour à 18h", cta="none")
    from flugia_tracking import xwatch as xw

    with st.container(key="fl_pr_toolbar"):
        days = st.segmented_control("Période", [7, 14, 30, 90], default=30, format_func=lambda d: f"{d} jours", key="x_days") or 30
    data = load_xwatch(DB_URL, days)
    posts, comptes = data["posts"], data["comptes"]
    if not posts:
        empty("Aucun post pour l'instant. La veille X se remplit chaque jour à 18h dès que le jeton X est configuré.")
        x_setup_help()
        return
    for p in posts:
        p["format_lbl"] = xw.FORMATS.get(p.get("format"), p.get("format") or "")
    fmts = xw.by_format(posts)
    accts = xw.by_account(posts, comptes)
    eng = sorted(p["engagement"] for p in posts)
    kpi_cards(hero=True, hero_label=f"Veille X · {days} derniers jours", items=[
        {"titre": "Posts analysés", "valeur": brand.num(len(posts), 0), "aide": f"{len(accts)} comptes"},
        {"titre": "Engagement médian par post", "valeur": brand.num(eng[len(eng) // 2], 0), "aide": "j'aime + reposts + réponses + citations"},
        {"titre": "Format le plus engageant", "valeur": fmts[0]["format"] if fmts else "—",
         "aide": f"médiane {brand.num(fmts[0]['engagement_median'], 0)}" if fmts else ""},
        {"titre": "Compte le plus engageant", "valeur": f"@{accts[0]['compte']}" if accts else "—",
         "aide": f"médiane {brand.num(accts[0]['engagement_median'], 0)} par post" if accts else ""},
    ])
    missing = [c["compte"] for c in comptes if c.get("statut") == "introuvable"]
    if missing:
        st.caption("Comptes introuvables sur X (à corriger dans config/x.yaml) : " + ", ".join(f"@{m}" for m in missing))

    section("Ce qu'il faut en retenir", "Claude lit les posts de la période : formats et sujets qui marchent, et 5 idées de posts pour FLUGIA.",
            icon="lightbulb")
    key = _anthropic_key()
    xj = JOBS.latest("x:analyse")
    if st.button("Analyse en cours…" if xj and xj.running else "Analyser la veille", icon=":material/auto_awesome:", type="primary",
                 disabled=not key or bool(xj and xj.running), key="x_analyse"):
        def work(job, posts=posts):
            job.log(f"Lecture de {len(posts)} posts…")
            return xw.analyse(posts, api_key=key)

        start_job("x:analyse", "Analyse de la veille X", work, page=PG_PR_X)
        st.rerun()
    job_error("x:analyse")
    if xj and xj.running:
        job_live(xj.id, "Analyse des posts")
    elif xj and xj.status == "termine" and xj.result:
        st.session_state["x_analyse_out"] = xj.result
    out = st.session_state.get("x_analyse_out")
    if out:
        a, b = st.columns([1.3, 1], gap="large")
        with a:
            st.markdown("**Ce qui fonctionne**\n\n" + "\n".join(f"- {esc(x)}" for x in out.get("constats") or []))
        with b:
            st.markdown("**À éviter**\n\n" + "\n".join(f"- {esc(x)}" for x in out.get("a_eviter") or []))
        for i, idee in enumerate(out.get("idees") or [], 1):
            with st.expander(f"Idée {i} · {idee.get('format', '')} · {idee.get('accroche', '')}", icon=":material/edit_note:"):
                st.code(idee.get("texte", ""), language=None, wrap_lines=True)
                st.caption(f"Inspiré de : {idee.get('inspiration', '')}")
    elif not key:
        st.caption("Ajoutez ANTHROPIC_API_KEY aux secrets de l'application pour l'analyse.")

    left, right = st.columns([1, 1.25], gap="large")
    with left:
        section("Engagement par format", "Médiane par post : un post viral isolé ne fausse pas la comparaison.", icon="bar_chart")
        df = pd.DataFrame(fmts)
        st.bar_chart(df, x="format", y="engagement_median", x_label="", y_label="Engagement médian", horizontal=True,
                     sort="-engagement_median", color=STAGE_COLORS[PR_STAGE], height=260)
        fl_table(df.rename(columns={"format": "Format", "posts": "Posts", "engagement_median": "Engagement médian",
                                        "taux_median": "Taux médian (%)"}), hide_index=True, width="stretch",
                     column_config={"Taux médian (%)": st.column_config.NumberColumn(format="%.2f")})
    with right:
        section("Comptes suivis", "Classés par engagement médian par post.", icon="groups")
        fl_table(pd.DataFrame(accts), hide_index=True, width="stretch", column_config={
            "compte": st.column_config.TextColumn("Compte"), "categorie": st.column_config.TextColumn("Type"),
            "abonnes": st.column_config.NumberColumn("Abonnés", format="compact"),
            "posts": st.column_config.NumberColumn("Posts"),
            "engagement_median": st.column_config.NumberColumn("Engagement médian", format="compact"),
            "format_principal": st.column_config.TextColumn("Format le plus utilisé")})

    section("Posts les plus engageants", "Les 25 meilleurs de la période. Cliquez sur le lien pour voir le post sur X.", icon="trending_up")
    names = sorted({p["compte"] for p in posts})
    pick = st.multiselect("Comptes", names, placeholder="Tous les comptes", key="x_comptes")
    top = sorted([p for p in posts if not pick or p["compte"] in pick], key=lambda p: -p["engagement"])[:25]
    fl_table(pd.DataFrame([{"date": pd.to_datetime(p["date"], utc=True).tz_convert("Europe/Brussels").strftime("%d/%m %H:%M"),
                                "compte": f"@{p['compte']}", "format": p["format_lbl"], "texte": p.get("texte") or "",
                                "engagement": p["engagement"], "vues": p.get("impressions") or None, "taux": p["taux"],
                                "lien": p["url"]} for p in top]),
                 hide_index=True, width="stretch", row_height=56, column_config={
                     "date": st.column_config.TextColumn("Date"), "compte": st.column_config.TextColumn("Compte"),
                     "format": st.column_config.TextColumn("Format"), "texte": st.column_config.TextColumn("Post", width="large"),
                     "engagement": st.column_config.NumberColumn("Engagement", format="compact"),
                     "vues": st.column_config.NumberColumn("Vues", format="compact"),
                     "taux": st.column_config.NumberColumn("Taux (%)", format="%.2f"),
                     "lien": st.column_config.LinkColumn("Voir", display_text="Ouvrir")})


def li_closed(s: dict, lang: str) -> bool:
    """Post LinkedIn publié ou archivé : hors de la liste de travail."""
    li = ((s.get("communiques") or {}).get("linkedin") or {}).get(lang) or {}
    return bool(li.get("publie_le") or li.get("archive_le"))


def closed_linkedin(closed: list[tuple]):
    """Posts LinkedIn publiés ou archivés, restaurables."""
    if not closed:
        return
    with st.expander(f"Posts publiés ou archivés ({len(closed)})", icon=":material/inventory_2:"):
        for s, lang in closed:
            cps = s["communiques"]
            lis = cps.get("linkedin") or {}
            li = lis.get(lang) or {}
            stamp = li.get("publie_le") or li.get("archive_le")
            when = pd.to_datetime(stamp, utc=True).tz_convert("Europe/Brussels")
            a, b = st.columns([5, 1.2], vertical_alignment="center")
            a.markdown(f"**{esc(s['titre'])}** ({_pr().LANGUES[lang]})  \n<span style='color:var(--fl-muted,#6b7280)'>"
                       f"{'Publié' if li.get('publie_le') else 'Archivé'} le {esc(brand.day(when.date(), True))}</span>", unsafe_allow_html=True)
            if b.button("Restaurer", key=f"li_restore_{s['id']}_{lang}", icon=":material/unarchive:", type="secondary", width="stretch"):
                back = {k: v for k, v in li.items() if k not in ("publie_le", "archive_le")}
                if presse_write(lambda db, s=s, cps=cps, lis=lis, lang=lang, back=back: _pr().update_subject(
                        db, s["id"], viewer(), communiques={**cps, "linkedin": {**lis, lang: back}})):
                    st.session_state["li_flash"] = "Post restauré."
                    st.rerun()


def page_presse_linkedin():
    data = load_presse(DB_URL)
    presse_header("Post LinkedIn", "À partir du communiqué validé, un post personnel qui respecte les codes de LinkedIn, prêt à publier.",
                  data, 5)
    p = data["params"]
    valid = [(s, lang) for s in data["sujets"] for lang, cp in (s.get("communiques") or {}).items()
             if lang in _pr().LANGUES and isinstance(cp, dict) and cp.get("valide_le")]
    ready = [(s, lang) for s, lang in valid if not li_closed(s, lang)]
    closed = [(s, lang) for s, lang in valid if li_closed(s, lang)]
    if st.session_state.get("li_flash"):
        st.toast(st.session_state.pop("li_flash"), icon=":material/check_circle:")
    if not ready:
        empty("Aucun post LinkedIn à préparer : validez un communiqué dans « Communiqués », le post en découle."
              if not closed else "Tous les posts sont publiés ou archivés.")
        st.page_link(PG_PR_CP, label="Aller aux communiqués", icon=":material/arrow_forward:")
        closed_linkedin(closed)
        return
    ready.sort(key=lambda x: (x[0]["communiques"][x[1]].get("valide_le") or ""), reverse=True)
    opts = [f"{s['id']}|{lang}" for s, lang in ready]
    label = {f"{s['id']}|{lang}": f"{s['titre']} ({_pr().LANGUES[lang]})" for s, lang in ready}
    key = _anthropic_key()
    with st.container(key="fl_pr_toolbar"):
        c1, c2 = st.columns([3.6, 1.4], vertical_alignment="bottom", gap="medium")
        pick = c1.selectbox("Communiqué validé", opts, format_func=label.get, key="li_pick")
        sid, lang = pick.split("|")
        s = next(x for x, _l in ready if x["id"] == sid)
        cps = s["communiques"]
        lis = cps.get("linkedin") or {}
        li = lis.get(lang)
        promo = st.toggle("Mettre en avant FLUGIA dans le post", value=bool((li or {}).get("flugia", False)), key=f"li_promo_{sid}_{lang}",
                          help="Désactivé (recommandé) : le post parle du sujet et de votre avis ; votre titre de CEO FLUGIA s'affiche "
                               "déjà sous votre nom. Activé : une mention naturelle de votre expérience chez FLUGIA.")
        li_job = busy_job(f"presse:li:{sid}:{lang}")
        go = c2.button("Rédaction en cours…" if li_job else ("Régénérer le post" if li else "Créer le post LinkedIn"),
                       icon=":material/refresh:" if li else ":material/auto_awesome:",
                       type="secondary" if li else "primary", width="stretch", disabled=not key or bool(li_job))
    if go:
        who, cp_src = viewer(), cps[lang]

        def work(job, s=s, sid=sid, lang=lang, promo=promo):
            job.log("Rédaction du post LinkedIn…")
            new = _pr().linkedin(s, cp_src, p, lang, mettre_en_avant=promo, api_key=key)
            if not new:
                raise RuntimeError("post vide")

            def act(db):
                cur = fresh_communiques(db, sid)
                _pr().update_subject(db, sid, who, communiques={**cur, "linkedin": {**(cur.get("linkedin") or {}), lang: new}})

            bg_write(act)
            return True

        start_job(f"presse:li:{sid}:{lang}", f"Post LinkedIn · {short(s['titre'])}", work, page=PG_PR_LI, refresh=(load_presse,))
        st.rerun()
    job_error(f"presse:li:{sid}:{lang}")
    if li_job:
        job_live(li_job.id, "Rédaction du post LinkedIn")
        if not li:
            return
    if not li:
        closed_linkedin(closed)
        empty("Cliquez sur « Créer le post LinkedIn » : accroche, texte, question finale, hashtags, premier commentaire et idée de visuel."
              if key else "Ajoutez ANTHROPIC_API_KEY aux secrets de l'application pour créer le post.")
        return
    if bool(li.get("flugia", False)) != promo:
        st.caption("Le réglage « Mettre en avant FLUGIA » a changé : cliquez sur « Régénérer le post » pour l'appliquer.")

    def save(**changes):
        upd = {**li, **changes}
        if "texte" not in changes:
            upd["texte"] = _pr().li_compose(upd)
        return presse_write(lambda db: _pr().update_subject(db, sid, viewer(), communiques={**cps, "linkedin": {**lis, lang: upd}}))

    text = li.get("texte") or _pr().li_compose(li)
    left, right = st.columns([1.2, 1], gap="large")
    with left:
        section("Aperçu", "Tel qu'il apparaîtra dans le fil : la partie avant « … voir plus » est celle qui décide du clic.", icon="visibility")
        st.markdown(li_preview_html(text, p), unsafe_allow_html=True)
        section("Publier", "Copiez le texte ou ouvrez LinkedIn avec le post prérempli, puis ajoutez le visuel et le premier commentaire.",
                icon="send")
        b1, b2 = st.columns(2)
        b1.link_button("Ouvrir LinkedIn (texte prérempli)", _pr().li_share_url(text), icon=":material/open_in_new:", width="stretch")
        if b2.button("Marquer comme publié", icon=":material/check_circle:", type="secondary", width="stretch", key=f"li_pub_{sid}_{lang}",
                     help="Le post quitte la liste (restaurable en bas de page)."):
            if save(publie_le=_pr().now_iso(), texte=text):
                st.session_state["li_flash"] = "Post marqué comme publié."
                st.rerun()
        b3, b4 = st.columns(2)
        if b3.button("Archiver le post", icon=":material/archive:", type="tertiary", width="stretch", key=f"li_arch_{sid}_{lang}",
                     help="Le retire de la liste sans le supprimer (restaurable en bas de page)."):
            if save(archive_le=_pr().now_iso(), texte=text):
                st.session_state["li_flash"] = "Post archivé."
                st.rerun()
        if b4.button("Supprimer le post", icon=":material/delete:", type="tertiary", width="stretch", key=f"li_del_{sid}_{lang}",
                     help="Supprime ce post pré-rédigé. Le communiqué reste : vous pourrez recréer un post."):
            rest = {k: v for k, v in lis.items() if k != lang}
            if presse_write(lambda db: _pr().update_subject(db, sid, viewer(), communiques={**cps, "linkedin": rest})):
                st.session_state["li_flash"] = "Post supprimé."
                st.rerun()
        st.caption("Texte à copier (icône en haut à droite du bloc) :")
        st.code(text, language=None, wrap_lines=True)
        st.caption("Premier commentaire, à publier juste après le post :")
        st.code(li.get("premier_commentaire", ""), language=None, wrap_lines=True)
    with right:
        section("Contrôle des codes LinkedIn", "Vérifications automatiques.", icon="fact_check")
        checks = _pr().li_checks(text)
        vague = _pr().unsourced_refs(text)
        checks.append((not vague, "Chaque étude, article ou expert cité a sa source nommée" if not vague else
                       f"Source manquante : « {vague[0][:90]}… »"))
        n_fl = len(re.findall(r"flugia", text, re.I))
        checks.append(((n_fl == 0) if not li.get("flugia") else (n_fl <= 2),
                       f"FLUGIA citée {n_fl} fois" + (" (0 conseillé : votre titre s'affiche déjà)" if not li.get("flugia") else " (mise en avant : rester naturel)")))
        rows = "".join(f'<li class="{"ok" if ok else "ko"}"><span>{"✓" if ok else "!"}</span>{esc(t)}</li>' for ok, t in checks)
        st.markdown(f'<div class="fl-checks"><ul>{rows}</ul><div class="lbl">Meilleur moment</div>'
                    f'<p class="fl-muted" style="margin:0">Du mardi au jeudi, entre 8 h et 10 h. Répondez aux commentaires dans la première heure : '
                    f'c\'est elle qui décide de la portée du post.</p></div>', unsafe_allow_html=True)
        section("Autres accroches", "La première ligne fait tout : testez une autre accroche en un clic.", icon="bolt")
        for i, h in enumerate(li.get("accroches", [])):
            on = h == li.get("accroche")
            with st.container(border=True, key=f"li_hook_{i}"):
                st.markdown(f'<div class="fl-hook{" on" if on else ""}">{"✓ " if on else ""}{esc(h)}</div>', unsafe_allow_html=True)
                if not on and st.button("Utiliser cette accroche", key=f"li_use_{sid}_{lang}_{i}", type="tertiary"):
                    if save(accroche=h):
                        st.rerun()
        section("Idée de visuel", "Un post avec image ou carrousel est davantage vu qu'un texte seul.", icon="image")
        st.markdown(f'<div class="fl-checks"><p style="margin:0">{esc(li.get("visuel", ""))}</p></div>', unsafe_allow_html=True)
    section("Ajuster le post", "Modifiez librement : l'aperçu et le contrôle se mettent à jour à l'enregistrement.", icon="edit")
    with st.form(key=f"li_edit_{sid}_{lang}", border=True):
        txt = st.text_area("Texte complet du post", text, height=380)
        st.caption(f"{len(txt)} caractères · {_pr().LI_FOLD} visibles avant « voir plus » · limite {_pr().LI_MAX}")
        com = st.text_input("Premier commentaire", li.get("premier_commentaire", ""))
        if st.form_submit_button("Enregistrer le post", icon=":material/save:"):
            if save(texte=txt, premier_commentaire=com):
                st.toast("Post enregistré.", icon=":material/check_circle:")
                st.rerun()

    closed_linkedin(closed)

@st.cache_data(show_spinner=False, max_entries=20)
def pdf_bytes(cp_json: str, p_json: str) -> bytes | None:
    return _pr().to_pdf(json.loads(cp_json), json.loads(p_json))


# ---------- réglages
def presse_settings():
    data = load_presse(DB_URL)
    p = data["params"]
    from flugia_tracking import presse as pr

    section("Porte-parole et contact presse", "Utilisés dans chaque communiqué : citation, coordonnées (cliquables) et « À propos ».", icon="badge")
    with st.form("presse_params", border=True):
        c1, c2, c3 = st.columns(3)
        name = c1.text_input("Nom du porte-parole", "" if p["presse.porte_parole"].startswith("[") else p["presse.porte_parole"],
                             placeholder="Prénom Nom")
        role = c2.text_input("Fonction", p["presse.fonction"])
        city = c3.text_input("Ville (lieu du communiqué)", p["presse.ville"])
        st.markdown('<div class="fl-filterlabel" style="margin-top:8px">Contact presse (affiché en premier en bas du communiqué)</div>',
                    unsafe_allow_html=True)
        c4, c5, c6, c7 = st.columns(4)
        cn = c4.text_input("Prénom et nom", p.get("presse.contact_nom", ""))
        cf = c5.text_input("Fonction ", p.get("presse.contact_fonction", ""))
        ce = c6.text_input("E-mail", p.get("presse.contact_email", ""))
        ct = c7.text_input("Téléphone", p.get("presse.contact_tel", ""))
        bio = st.text_area("À propos du porte-parole — français (bas de communiqué par défaut)", p["presse.bio"], height=100)
        about = st.text_area("À propos de FLUGIA — français (remplace le précédent quand « Mettre en avant FLUGIA » est activé)",
                             p["presse.a_propos"], height=100)
        with st.expander("Versions néerlandaise et anglaise (communiqués NL / EN)"):
            bio_nl = st.text_area("Over de woordvoerder — néerlandais", p.get("presse.bio_nl", ""), height=100)
            bio_en = st.text_area("About the spokesperson — anglais", p.get("presse.bio_en", ""), height=100)
            about_nl = st.text_area("Over FLUGIA — néerlandais", p.get("presse.a_propos_nl", ""), height=100)
            about_en = st.text_area("About FLUGIA — anglais", p.get("presse.a_propos_en", ""), height=100)
        cfg = pr.config()
        kw = st.text_input("Mots-clés suivis (séparés par des virgules)", ", ".join(pr.watched_terms_from(p, cfg)),
                           help="Un article qui contient l'un de ces mots donne un bonus de 5 points au sujet et le signale.")
        if st.form_submit_button("Enregistrer", icon=":material/save:"):
            vals = {"presse.porte_parole": name, "presse.fonction": role, "presse.ville": city, "presse.contact_nom": cn,
                    "presse.contact_fonction": cf, "presse.contact_email": ce, "presse.contact_tel": ct, "presse.a_propos": about,
                    "presse.a_propos_nl": about_nl, "presse.a_propos_en": about_en, "presse.bio": bio, "presse.bio_nl": bio_nl,
                    "presse.bio_en": bio_en, "presse.mots_cles": kw}

            def action(db):
                for k_, v_ in vals.items():
                    cb.set_param(db, k_, v_.strip() if v_ else None)

            if presse_write(action):
                st.toast("Réglages relations presse enregistrés.", icon=":material/check_circle:")
                st.rerun()
    section("Envoi des e-mails aux journalistes", "Pour envoyer depuis la plateforme avec le communiqué en vraie pièce jointe "
            "(Gmail ne permet pas de joindre un fichier depuis un lien).", icon="send")
    smtp = _smtp()
    if smtp:
        st.success(f"Envoi direct activé depuis {smtp['user']} ({smtp['host']}). Les e-mails envoyés apparaissent aussi dans "
                   "« Messages envoyés » de cette boîte.", icon=":material/check_circle:")
        if st.button("M'envoyer un e-mail de test avec un PDF", icon=":material/outgoing_mail:", key="smtp_test"):
            data_t = load_presse(DB_URL)
            cp_t = next((cp for x in data_t["sujets"] for lg, cp in (x.get("communiques") or {}).items()
                         if lg in pr.LANGUES and isinstance(cp, dict) and cp.get("titre")), dict(pr.DEMO_CP, langue="fr"))
            att = pdf_bytes(json.dumps(cp_t, ensure_ascii=False, sort_keys=True), json.dumps(p, sort_keys=True))
            try:
                if att:
                    _jr().send_email(smtp, smtp["user"], "Test FLUGIA Pilotage : communiqué en pièce jointe",
                                     "Ceci est un e-mail de test envoyé depuis la plateforme. Le communiqué est en pièce jointe.",
                                     att, pr.export_name(cp_t, "pdf"))
                else:
                    _jr().send_email(smtp, smtp["user"], "Test FLUGIA Pilotage : communiqué en pièce jointe (Word)",
                                     "Le PDF n'a pas pu être généré sur le serveur : le communiqué est joint en Word.",
                                     pr.to_docx(cp_t, p), pr.export_name(cp_t, "docx"),
                                     "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                st.success(f"E-mail de test envoyé à {smtp['user']} " + ("avec le PDF." if att else "avec le Word (PDF indisponible sur le serveur)."),
                           icon=":material/mark_email_read:")
            except Exception as e:  # noqa: BLE001
                fl_issue("L'envoi n'a pas abouti", "Rien n'a été envoyé.", "Réessayez dans un instant.", e)
    else:
        st.markdown(
            '<div class="fl-checks"><ul>'
            '<li class="ko"><span>1</span>Créez un mot de passe d\'application Google pour pierre@flugia.com : '
            '<a href="https://myaccount.google.com/apppasswords" target="_blank">myaccount.google.com/apppasswords</a> '
            '(la validation en deux étapes doit être activée). Nom : « FLUGIA Pilotage ».</li>'
            '<li class="ko"><span>2</span>Dans Streamlit (share.streamlit.io › votre app › Settings › Secrets), ajoutez :<br>'
            '<code>SMTP_USER = "pierre@flugia.com"</code><br><code>SMTP_PASSWORD = "le mot de passe de 16 lettres"</code><br>'
            '<code>SMTP_FROM_NAME = "Pierre van Steenberghe"</code></li>'
            '<li class="ko"><span>3</span>Enregistrez : l\'application redémarre et le bouton « Envoyer avec le PDF » apparaît '
            'sur chaque e-mail préparé.</li></ul></div>', unsafe_allow_html=True)
    section("Sources lues", "Modifiables dans tracking/config/presse.yaml (sans toucher au code).", icon="rss_feed")
    cfg = pr.config()
    st.markdown(
        f'<div class="fl-checks"><ul>'
        f'<li class="ok"><span>✓</span>GDELT (presse mondiale, plus de 100 langues) : {len(cfg.get("gdelt", {}).get("requetes", []))} recherches</li>'
        f'<li class="ok"><span>✓</span>Google Actualités : {len(cfg.get("google_news", []))} recherches (Belgique, France, Europe, États-Unis, presse belge FR et NL)</li>'
        f'<li class="ok"><span>✓</span>Flux de médias : {esc(", ".join(s["nom"] for s in cfg.get("rss", [])))}</li>'
        f'<li class="ok"><span>✓</span>Alerte Slack / e-mail après la veille de 18h pour les nouveaux sujets notés {cfg.get("seuil_alerte", 70)}/100 ou plus</li>'
        f'</ul></div>', unsafe_allow_html=True)
    with st.expander("Droits de base de données (Supabase) pour cette section", icon=":material/database:"):
        st.markdown("Si l'interface affiche « Enregistrement impossible », donnez à l'utilisateur de l'interface les droits d'écriture "
                    "sur les deux tables créées par la veille de 18h (éditeur SQL de Supabase) :")
        st.code("GRANT SELECT, INSERT, UPDATE, DELETE ON ui_presse_articles, ui_presse_sujets TO <utilisateur_interface>;", language="sql")


# ------------------------------------------------------------------ Automatisations DM (façon ManyChat)
DM_STAGE = "Automatisations"
DM_NET_COLORS = {"instagram": "#E1306C", "facebook": "#1877F2", "linkedin": "#0A66C2"}
DM_NET_ICON = {"instagram": "photo_camera", "facebook": "thumb_up", "linkedin": "work"}


def _dm():
    from flugia_tracking import dm
    return dm


def dm_link_base() -> str:
    return _dm().link_base(DB_URL, _secret("DM_LINK_BASE"))


@st.cache_data(ttl=30, show_spinner=False)
def load_dm(db_url: str, since: str | None) -> dict:
    from flugia_tracking.db import DB

    db = DB(db_url, read_only=True)
    try:
        return {**_dm().load(db, since), "comptes": _dm().list_comptes(db)}
    finally:
        db.close()


def dm_write(action) -> bool:
    """Exécute action(db) avec l'utilisateur d'écriture (crée les tables si besoin), puis rafraîchit les données."""
    try:
        db = _write_db()
        try:
            _dm().init(db)
            action(db)
        finally:
            db.close()
        load_dm.clear()
        return True
    except Exception as e:  # noqa: BLE001
        fl_issue("Le changement n'a pas pu être enregistré", "Rien n'a été modifié dans les messages.",
                 "Vérifiez les droits d'écriture sur les tables ui_dm_*.", e)
        return False


def dm_css():
    st.markdown("""<style>
    .fl-net { display:inline-flex; align-items:center; gap:6px; border-radius:999px; padding:3px 10px; font-size:.75rem; font-weight:700;
        color: var(--c); background: color-mix(in srgb, var(--c) 10%, white); margin: 0 6px 6px 0; }
    .fl-auto h4 { font-family: var(--font); font-size: 1.0625rem; font-weight: 700; margin: 2px 0 6px; color: var(--ink); letter-spacing: -0.01em; }
    .fl-auto .rule { font-size: .875rem; color: var(--ink-2); line-height: 1.55; margin: 0 0 10px; }
    .fl-auto .rule b { color: var(--ink); }
    .fl-auto .stats { display:grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap: 0; border-top: 1px solid var(--line); padding-top: 12px; margin-top: 6px; }
    .fl-auto .stats div { border-left: 1px solid var(--line); padding: 0 14px; } .fl-auto .stats div:first-child { border-left: 0; padding-left: 0; }
    .fl-auto .stats small { display:block; font-size:.6875rem; font-weight:600; text-transform:uppercase; letter-spacing:.06em; color: var(--muted); }
    .fl-auto .stats b { font-size: 1.25rem; font-weight: 700; color: var(--ink); font-variant-numeric: tabular-nums; }
    .fl-off { opacity: .6; }
    .fl-phone { background: #fff; border: 1px solid var(--line); border-radius: 28px; padding: 18px 16px 22px; max-width: 360px; margin: 6px auto 0; }
    .fl-phone .bar { display:flex; align-items:center; gap:10px; padding: 0 4px 14px; border-bottom: 1px solid var(--line); margin-bottom: 14px; }
    .fl-phone .av { width: 34px; height: 34px; border-radius: 50%; background: var(--grad); color:#fff; display:grid; place-items:center; font-weight:800; font-size:.8rem; }
    .fl-phone .bar b { font-size:.875rem; } .fl-phone .bar small { display:block; color: var(--muted); font-size:.75rem; }
    .fl-phone .lbl { font-size:.6875rem; color: var(--muted); text-align:center; margin: 10px 0 8px; }
    .fl-phone .me { margin-left: auto; max-width: 78%; background: #3797F0; color:#fff; border-radius: 18px 18px 4px 18px; padding: 9px 13px; font-size:.875rem; width: fit-content; }
    .fl-phone .them { max-width: 85%; background: #EFEFEF; color: #111; border-radius: 18px 18px 18px 4px; padding: 10px 14px; font-size:.875rem; line-height:1.45; white-space: pre-wrap; }
    .fl-phone .btn { max-width: 85%; margin-top: 4px; background: #fff; border: 1px solid #DBDBDB; border-radius: 12px; padding: 9px 14px; font-size:.875rem;
        font-weight: 600; color: #0095F6; text-align:center; }
    .fl-phone .qr { display:flex; justify-content:flex-end; margin-top: 8px; } .fl-phone .qr span { border: 1px solid #3797F0; color:#3797F0; border-radius:999px; padding:6px 12px; font-size:.8125rem; font-weight:600; }
    .fl-phone .cmt { font-size: .8125rem; color: var(--ink-2); background: var(--softer); border-radius: 12px; padding: 8px 12px; margin-bottom: 4px; }
    .fl-phone .cmt b { color: var(--ink); }
    .fl-phone .reply { font-size: .8125rem; color: var(--ink-2); margin: 0 0 4px 22px; } .fl-phone .reply b { color: var(--ink); }
    .fl-dmflow { background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-card); padding: 26px 28px 22px; margin-top: 8px; }
    .fl-dmflow .row { display: grid; grid-template-columns: minmax(0,1fr) 96px minmax(0,1fr) 96px minmax(0,1fr); align-items: stretch; }
    .fl-dmflow .st { background: var(--softer); border: 1px solid var(--line); border-radius: var(--r-md); padding: 20px 22px 18px; }
    .fl-dmflow .st.last { background: linear-gradient(180deg, #F3F6FF 0%, #FFFFFF 100%); border-color: #C7D2FB; }
    .fl-dmflow .hd { display: flex; align-items: center; gap: 10px; }
    .fl-dmflow .ic { width: 32px; height: 32px; border-radius: 10px; display: grid; place-items: center; font-size: 18px; color: var(--cta);
        background: var(--surface); border: 1px solid var(--line); }
    .fl-dmflow .st.last .ic { color: #fff; background: var(--grad); border: 0; }
    .fl-dmflow .lbl { font-size: .6875rem; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
    .fl-dmflow .v { font-size: clamp(1.75rem, 2.4vw, 2.375rem); font-weight: 800; color: var(--ink); letter-spacing: -0.03em; line-height: 1;
        margin: 16px 0 14px; font-variant-numeric: tabular-nums; }
    .fl-dmflow .bar { height: 6px; background: var(--soft); border-radius: 99px; overflow: hidden; }
    .fl-dmflow .bar i { display: block; height: 100%; border-radius: 99px; background: var(--grad); }
    .fl-dmflow .o { font-size: .75rem; color: var(--muted); margin-top: 8px; } .fl-dmflow .o b { color: var(--ink-2); }
    .fl-dmflow .cv { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 4px; text-align: center; padding: 0 6px; }
    .fl-dmflow .cv .arrow { width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; font-size: 16px; color: var(--cta);
        background: var(--surface); border: 1px solid var(--line); }
    .fl-dmflow .cv b { font-size: 1.125rem; font-weight: 700; color: var(--cta); font-variant-numeric: tabular-nums; }
    .fl-dmflow .cv small { font-size: .6875rem; color: var(--muted); line-height: 1.3; }
    .fl-dmflow .notes { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--line); }
    .fl-dmflow .notes .fl-tag { margin-bottom: 0; }
    @media (max-width: 900px) { .fl-dmflow .row { grid-template-columns: 1fr; } .fl-dmflow .cv { flex-direction: row; padding: 10px 0; }
        .fl-dmflow .cv .arrow { transform: rotate(90deg); } }
    </style>""", unsafe_allow_html=True)


def net_chip(reseau: str) -> str:
    dm = _dm()
    return (f'<span class="fl-net" style="--c:{DM_NET_COLORS.get(reseau, "#6B7280")}"><span class="material-symbols-rounded" style="font-size:14px">'
            f'{DM_NET_ICON.get(reseau, "chat")}</span>{esc(dm.RESEAUX.get(reseau, reseau))}</span>')


def phone_preview_html(a: dict, sample_name: str = "Sophie Dubois", sample_user: str = "sophie.be") -> str:
    dm = _dm()
    kw = next((k for k in (a.get("mots_cles") or "").split(",") if k.strip() and k.strip() != "*"), "GUIDE").strip()
    li = a.get("reseau") == "linkedin"
    net = {"instagram": "Instagram", "facebook": "Messenger", "linkedin": "LinkedIn"}.get(a.get("reseau"), "")
    first = f"@{sample_user}" if a.get("reseau") == "instagram" else sample_name
    who = next((dm.compte_label(c) for c in ss.get("dm_comptes_cache") or [] if c["id"] == a.get("compte_id")), "FLUGIA")
    out = (f'<div class="fl-phone"><div class="bar"><div class="av">{esc(who[:1].upper())}</div><div><b>{esc(who)}</b>'
           f'<small>{esc(net)} · aperçu</small></div></div>'
           f'<div class="cmt"><b>{esc(first)}</b> {esc(kw)} 🙏</div>')
    reply = dm.public_reply(a.get("reponse_publique") or "", random.Random(1))
    if reply and not li:
        out += f'<div class="reply"><b>flugia</b> {esc(dm.render(reply, sample_name, sample_user))}</div>'
    out += '<div class="lbl">Message privé envoyé automatiquement</div>' if not li else '<div class="lbl">Message préparé, envoyé par vous</div>'
    if a.get("reseau") == "instagram" and int(a.get("exiger_abonnement") or 0):
        b_suivre = esc((a.get("bouton_suivre") or "S'abonner")[:20])
        b_fait = esc((a.get("bouton_abonnement") or "C'est fait")[:20])
        out += (f'<div class="lbl">Si la personne n\'est pas encore abonnée</div>'
                f'<div class="them">{esc(dm.render(a.get("message_abonnement") or "", sample_name, sample_user))}</div>'
                f'<div class="btn">{b_suivre}</div><div class="btn">{b_fait}</div>'
                f'<div class="me" style="margin-top:8px">{b_fait}</div>'
                f'<div class="lbl">Toujours pas abonnée : relance</div>'
                f'<div class="them">{esc(dm.render(a.get("message_non_abonne") or "", sample_name, sample_user))}</div>'
                f'<div class="btn">{b_suivre}</div><div class="btn">{b_fait}</div>'
                f'<div class="lbl">Abonnement vérifié ✓ (ou déjà abonnée au commentaire) : message final</div>')
    msg = dm.render(a.get("message") or "", sample_name, sample_user)
    lks = dm.links(a)
    if li:
        urls = "".join(f"\n{dm_link_base()}aB3x9Kq{l['no']}" if l["suivi"] else f"\n{l['url']}" for l in lks)
        out += f'<div class="them">{esc(msg + urls)}</div>'
    else:
        out += f'<div class="them">{esc(msg)}</div>' + "".join(f'<div class="btn">{esc(l["bouton"][:20])}</div>' for l in lks)
    return out + "</div>"


def meta_connect(user_token: str) -> dict:
    import requests

    url = dm_link_base().replace("/r/", "/meta-connect")
    try:
        r = requests.post(url, json={"user_token": user_token.strip()}, timeout=60)
        return r.json()
    except Exception as e:  # noqa: BLE001
        return {"error": f"Connexion impossible ({type(e).__name__})."}


@st.cache_data(ttl=300, show_spinner=False)
def meta_app_id() -> str | None:
    import requests

    try:
        return requests.get(dm_link_base().replace("/r/", "/meta-connect"), timeout=10).json().get("app_id")
    except Exception:  # noqa: BLE001
        return None


def comptes_selector(comptes: list[dict], kind: str, vide: str):
    """Liste des comptes accessibles avec une case « Utiliser » (recherche, filtre, enregistrement groupé)."""
    dm = _dm()
    if not comptes:
        empty(vide)
    else:
        f1, f2 = st.columns([2, 1], vertical_alignment="bottom")
        q = f1.text_input("Rechercher", placeholder="Rechercher une page", key=f"dm_cpt_q_{kind}", label_visibility="collapsed")
        vue = f2.segmented_control("Afficher", ["Toutes", "Utilisées", "Non utilisées"], default="Toutes", key=f"dm_cpt_vue_{kind}",
                                   label_visibility="collapsed") or "Toutes"
        qn = dm.normalize(q)
        rows = [c for c in comptes if (not qn or qn in dm.normalize(f"{c.get('nom')} {c.get('ig_username') or ''}"))
                and (vue == "Toutes" or (vue == "Utilisées") == bool(int(c.get("actif") or 0)))]
        rows.sort(key=lambda c: (-int(c.get("actif") or 0), (c.get("nom") or "").lower()))
        n_on = sum(1 for c in comptes if int(c.get("actif") or 0))
        li_ = kind == "linkedin"
        st.caption(f"{n_on} compte{'s' if n_on > 1 else ''} utilisé{'s' if n_on > 1 else ''} sur {len(comptes)} accessibles.")
        df = pd.DataFrame([{"utiliser": bool(int(c.get("actif") or 0)), "page": (c.get("nom") or c["id"]).strip(),
                            "instagram": (f"jusqu'au {str(c.get('token_expire') or '')[:10]}" if li_ else
                                          (f"@{c['ig_username']}" if c.get("ig_username") else "—")),
                            "etat": "OK" if (c.get("statut") or "") == "ok" else "À reconnecter", "id": c["id"]} for c in rows])
        if not df.empty:
            ed = st.data_editor(df, hide_index=True, width="stretch", key=f"dm_cpt_ed_{kind}_{q}_{vue}", disabled=["page", "instagram", "etat", "id"],
                                column_order=["utiliser", "page", "instagram", "etat"], column_config={
                                    "utiliser": st.column_config.CheckboxColumn("Utiliser", width="small"),
                                    "page": st.column_config.TextColumn("Page LinkedIn" if li_ else "Page Facebook", width="large"),
                                    "instagram": st.column_config.TextColumn("Accès valable" if li_ else "Compte Instagram"),
                                    "etat": st.column_config.TextColumn("État", help="« À reconnecter » : Meta a refusé l'abonnement aux "
                                                                        "notifications ; reconnectez-vous avec Facebook.")})
            changes = {r["id"]: bool(r["utiliser"]) for _, r in ed.iterrows() if bool(r["utiliser"]) != bool(df.set_index("id").loc[r["id"], "utiliser"])}
            c1, c2 = st.columns([1.3, 4], vertical_alignment="center")
            if c1.button(f"Enregistrer ({len(changes)} changement{'s' if len(changes) > 1 else ''})", type="primary",
                         icon=":material/save:", disabled=not changes, key=f"dm_cpt_save_{kind}", width="stretch"):
                def save(db):
                    for i, v in changes.items():
                        dm.set_compte_active(db, i, v)
                if dm_write(save):
                    st.toast("Sélection enregistrée", icon=":material/check:")
                    st.rerun()
            if changes:
                c2.caption("Modifications non enregistrées.")


def page_dm_comptes():
    dm = _dm()
    dm_css()
    page_header(DM_STAGE, "Comptes connectés", "Les Pages Facebook, comptes Instagram et pages entreprise LinkedIn sur lesquels les "
                "automatisations peuvent tourner.", sup="Facebook · Instagram · LinkedIn", cta=(PG_DM, "Automatisations", ":material/bolt:"))
    data = load_dm(DB_URL, None)
    comptes = data.get("comptes") or []
    meta = [c for c in comptes if (c.get("reseau") or "meta") == "meta"]
    linkedin = [c for c in comptes if c.get("reseau") == "linkedin"]
    section("Facebook et Instagram", "Toutes les Pages auxquelles votre compte Facebook a accès sont listées. Cochez uniquement "
            "celles sur lesquelles les automatisations doivent tourner : les autres sont ignorées.", icon="hub")
    comptes_selector(meta, "meta", "Aucune Page connectée pour l'instant. Cliquez sur « Se connecter avec Facebook » ci-dessous.")
    section("Connecter des Pages", "Un clic : vous autorisez l'accès dans la fenêtre de Facebook, puis vous cochez ci-dessus les "
            "comptes à utiliser. Les nouvelles Pages arrivent décochées. Pour un client, il suffit qu'il soit administrateur de sa Page.",
            icon="add_link")
    qp = st.query_params
    if qp.get("connexion") == "ok":
        st.success(f"{qp.get('pages', '0')} Page(s) accessibles. Cochez ci-dessus celles à utiliser.", icon=":material/check_circle:")
        if qp.get("manque"):
            st.warning("Autorisations non accordées : " + qp["manque"].replace(",", ", ") + ". Reconnectez-vous en les acceptant.",
                       icon=":material/warning:")
        load_dm.clear()
    elif qp.get("connexion") == "annulee":
        st.info("Connexion annulée dans la fenêtre de Facebook.", icon=":material/info:")
    elif qp.get("connexion") == "erreur":
        fl_issue("La connexion Meta a échoué", "Aucun compte n'a été ajouté.", "Relancez la connexion.", qp.get("detail"))
    app_id = meta_app_id()
    if not app_id:
        st.info("L'app Meta n'est pas encore configurée dans Supabase (secrets META_APP_ID et META_APP_SECRET).", icon=":material/info:")
    else:
        retour = (_secret("PILOTAGE_URL") or "https://flugia-pilotage.streamlit.app").rstrip("/") + "/automatisations-comptes"
        go_url = dm_link_base().replace("/r/", "/meta-connect") + "?" + __import__("urllib.parse").parse.urlencode({"start": 1, "retour": retour})
        st.link_button("Se connecter avec Facebook", go_url, type="primary", icon=":material/link:")
        st.caption("Les Pages déjà connectées sont mises à jour. Pour une Page d'un client : le client clique lui-même sur ce bouton "
                   "(ou vous ajoute comme administrateur de sa Page).")
        with st.expander("Autre méthode : coller un jeton d'accès", icon=":material/key:"):
            st.markdown("Explorateur de l'API Graph › app des automatisations › *Obtenir un jeton d'accès utilisateur*, avec les "
                        "autorisations des Pages et d'Instagram, puis collez le jeton ici (il n'est pas conservé).")
            st.link_button("Ouvrir l'explorateur de l'API Graph", f"https://developers.facebook.com/tools/explorer/{app_id}/",
                           icon=":material/open_in_new:")
            tok = st.text_input("Jeton d'accès utilisateur", type="password", key="dm_cpt_tok")
            if st.button("Connecter les Pages", icon=":material/link:", disabled=not tok, key="dm_cpt_go"):
                with st.spinner("Connexion des Pages…"):
                    res = meta_connect(tok)
                if res.get("error"):
                    fl_issue("La vérification n'a pas abouti", details=res["error"])
                else:
                    pages = res.get("pages") or []
                    st.success(f"{len(pages)} Page(s) connectée(s).", icon=":material/check_circle:")
                    for p_ in pages:
                        if p_["statut"] != "ok":
                            st.warning(f"{p_['nom']} : {p_['statut']}", icon=":material/warning:")
                    load_dm.clear()
    section("Pages entreprise LinkedIn", "Les commentaires des posts de la page sont relevés toutes les 10 minutes ; les personnes qui "
            "écrivent le mot-clé arrivent dans « LinkedIn assisté » avec le message prêt.", icon="work")
    if qp.get("li_connexion") == "ok":
        st.success(f"{qp.get('pages', '0')} page(s) LinkedIn accessibles. Cochez ci-dessous celles à utiliser.", icon=":material/check_circle:")
        load_dm.clear()
    elif qp.get("li_connexion") in ("erreur", "annulee"):
        fl_issue("La connexion LinkedIn a échoué" if qp.get("li_connexion") == "erreur" else "Connexion LinkedIn annulée",
                 "Aucune page n'a été ajoutée.", "Relancez la connexion.", qp.get("detail"), level="warn")
    comptes_selector(linkedin, "linkedin", "Aucune page LinkedIn connectée pour l'instant.")
    li_url = dm_link_base().replace("/r/", "/linkedin-connect")
    if not linkedin_configured():
        st.info("La connexion LinkedIn sera disponible dès que l'app LinkedIn aura reçu l'accès « Community Management » "
                "(en cours de mise en place).", icon=":material/hourglass_top:")
    else:
        retour = (_secret("PILOTAGE_URL") or "https://flugia-pilotage.streamlit.app").rstrip("/") + "/automatisations-comptes"
        st.link_button("Se connecter avec LinkedIn", li_url + "?" + __import__("urllib.parse").parse.urlencode({"start": 1, "retour": retour}),
                       type="primary", icon=":material/link:")
        st.caption("Connectez-vous avec un profil administrateur de la page. L'accès dure 60 jours : la page passe en « À reconnecter » "
                   "si LinkedIn ne le renouvelle pas.")


@st.cache_data(ttl=300, show_spinner=False)
def linkedin_configured() -> bool:
    import requests

    try:
        return bool(requests.get(dm_link_base().replace("/r/", "/linkedin-connect"), timeout=10).json().get("configure"))
    except Exception:  # noqa: BLE001
        return False


def automation_card(a: dict, stats: dict):
    dm = _dm()
    kws = dm.keywords(a.get("mots_cles") or "")
    kw_txt = "n'importe quel commentaire" if "*" in kws else ("un commentaire contenant " + " ou ".join(f"« {k.upper()} »" for k in kws) if kws else "—")
    pub = (a.get("publication") or "").strip()
    cond = []
    if int(a.get("exiger_abonnement") or 0):
        cond.append("être abonné au compte")
    rule = (f"<b>Si</b> {esc(kw_txt)} {'sur ' + ('la publication ' + esc(pub[:60]) if pub else 'n’importe quelle publication')}"
            + (f" <b>et</b> {esc(', '.join(cond))}" if cond else "")
            + f" <b>alors</b> {'préparer' if a['reseau'] == 'linkedin' else 'envoyer'} le message avec "
            + " et ".join(f"<b>{esc(l['url'][:60])}</b>" + ("" if l["suivi"] else " (non suivi)") for l in dm.links(a)) + ".")
    compte_nom = next((dm.compte_label(c) for c in ss.get("dm_comptes_cache") or [] if c["id"] == a.get("compte_id")), None)
    s = stats or {}
    tr = f"{s['taux_clic']:.0f} %" if s.get("taux_clic") is not None else "—"
    state = "" if int(a.get("actif") or 0) else '<span class="fl-tag">En pause</span>'
    st.markdown(f'<div class="fl-auto {"" if int(a.get("actif") or 0) else "fl-off"}"><div>{net_chip(a["reseau"])}{state}'
                f'{chips([compte_nom], "fl-tag") if compte_nom else ""}</div>'
                f'<h4>{esc(a["nom"])}</h4><p class="rule">{rule}</p><div class="stats">'
                f'<div><small>Personnes</small><b>{brand.num(s.get("personnes", 0), 0)}</b></div>'
                f'<div><small>Liens envoyés</small><b>{brand.num(s.get("liens_envoyes", 0), 0)}</b></div>'
                f'<div><small>Cliqueurs</small><b>{brand.num(s.get("cliqueurs", 0), 0)}</b></div>'
                f'<div><small>Taux de clic</small><b>{tr}</b></div></div></div>', unsafe_allow_html=True)


def automation_editor(a: dict | None):
    """Formulaire de création / modification, avec aperçu du DM en direct."""
    dm = _dm()
    a = {**dm.DEFAULTS, **(a or {})}
    k = a.get("id") or "new"
    left, right = st.columns([1.35, 1], gap="large")
    with left:
        nom = st.text_input("Nom de l'automatisation", a["nom"], placeholder="ex. Guide IA pour PME (Reel du 12/12)", key=f"dm_nom_{k}")
        reseaux = list(dm.RESEAUX)
        reseau = st.segmented_control("Réseau", reseaux, default=a["reseau"], format_func=dm.RESEAUX.get, key=f"dm_res_{k}") or a["reseau"]
        compte_id = a.get("compte_id") or ""
        if True:
            opts = dm.comptes_for(ss.get("dm_comptes_cache") or [], reseau)
            ids = [c["id"] for c in opts]
            if compte_id and compte_id not in ids:
                ids.append(compte_id)
            labels = {c["id"]: dm.compte_label(c) + (f" · @{c['ig_username']}" if reseau == "instagram" and c.get("ig_username") else "")
                      for c in opts}
            if reseau == "linkedin":  # page entreprise (relevé automatique) ou saisie manuelle
                ids = [""] + [i for i in ids if i]
                labels[""] = "Aucune page : je colle moi-même les personnes"
            if ids:
                compte_id = st.selectbox("Page LinkedIn" if reseau == "linkedin" else "Compte", ids,
                                         index=ids.index(compte_id) if compte_id in ids else (1 if reseau == "linkedin" and len(ids) > 1 else 0),
                                         key=f"dm_cpt_{k}_{reseau}", format_func=lambda i: labels.get(i, f"Compte {i} (déconnecté)"))
            else:
                st.warning("Aucun compte " + ("Instagram" if reseau == "instagram" else "Facebook") + " sélectionné : cochez-le dans "
                           "Automatisations › Comptes connectés.", icon=":material/link_off:")
        st.markdown("**Déclencheur**")
        mots = st.text_input("Mot(s)-clé(s) dans le commentaire", a["mots_cles"], key=f"dm_kw_{k}",
                             help="Séparés par des virgules. Majuscules et accents ignorés, mot entier. « * » = tout commentaire.")
        pub = st.text_input("Publication", a["publication"] or "", key=f"dm_pub_{k}", placeholder="Vide = toutes les publications",
                            help="Adresse de la publication (ex. https://www.instagram.com/reel/…) ou son identifiant.")
        follow = False
        if reseau == "instagram":
            follow = st.toggle("Exiger d'être abonné au compte avant d'envoyer le lien", bool(int(a["exiger_abonnement"] or 0)), key=f"dm_fol_{k}")
        elif reseau == "facebook":
            st.caption("Facebook ne permet pas de vérifier si une personne suit la Page : le lien est envoyé directement.")
        elif compte_id:
            st.caption("Les commentaires des posts de la page sont relevés toutes les 10 minutes. Les personnes qui écrivent le mot-clé "
                       "arrivent dans « LinkedIn assisté » avec le message prêt : LinkedIn n'autorise pas l'envoi automatique, "
                       "vous l'envoyez vous-même.")
        else:
            st.caption("Sans page connectée, vous collez vous-même les personnes dans « LinkedIn assisté » ; le message et ses liens "
                       "suivis sont prêts, vous l'envoyez depuis LinkedIn.")
        reply = ""
        if reseau == "facebook":
            st.caption("Réponse publique sous le commentaire : pas encore disponible sur Facebook (autorisation Meta à obtenir). "
                       "Le message privé est bien envoyé.")
        if reseau == "instagram" or (reseau == "linkedin" and compte_id):
            reply = st.text_area("Réponse publique au commentaire (facultatif)", a["reponse_publique"] or "", height=90, key=f"dm_rep_{k}",
                                 help="Une variante par ligne, choisie au hasard (évite les réponses identiques, mal vues par l'algorithme).")
        st.markdown("**Message privé**")
        msg_ab, btn_ab = a["message_abonnement"], a["bouton_abonnement"]
        btn_suivre, msg_non = a["bouton_suivre"], a["message_non_abonne"]
        if follow:
            st.caption("Si la personne suit déjà le compte au moment du commentaire, elle reçoit directement le message final. "
                       "Sinon, elle reçoit la demande d'abonnement avec deux boutons : l'un ouvre votre profil Instagram, l'autre "
                       "confirme. L'abonnement est alors vérifié avant d'envoyer le message final.")
            with st.container(border=True, key=f"dm_follow_{k}"):
                msg_ab = st.text_area("Message si la personne n'est pas abonnée", a["message_abonnement"] or dm.DEFAULTS["message_abonnement"],
                                      height=90, key=f"dm_mab_{k}")
                b1_, b2_ = st.columns(2)
                btn_suivre = b1_.text_input("Bouton qui ouvre votre profil", (a["bouton_suivre"] or "S'abonner")[:20], max_chars=20,
                                            key=f"dm_bsu_{k}")
                btn_ab = b2_.text_input("Bouton « c'est fait »", (a["bouton_abonnement"] or "C'est fait ✅")[:20], max_chars=20,
                                        key=f"dm_bab_{k}")
                msg_non = st.text_area("Relance si, après « c'est fait », elle n'est toujours pas abonnée",
                                       a["message_non_abonne"] or dm.DEFAULTS["message_non_abonne"],
                                       height=80, key=f"dm_mna_{k}", help="Envoyée avec les deux mêmes boutons.")
        msg = st.text_area("Message avec le lien" if not follow else "Message final : le lien (abonnement vérifié)", a["message"], height=90,
                           key=f"dm_msg_{k}", help="Variables : {prenom} et {username}.")
        st.markdown("**Liens** <span class='fl-muted'>· 2 au maximum</span>", unsafe_allow_html=True)

        def link_fields(no: int, b_key: str, u_key: str, t_key: str):
            with st.container(border=True, key=f"dm_link_{no}_{k}"):
                c1, c2 = st.columns([1, 1.6])
                b_ = a[b_key] or ""
                if reseau != "linkedin":
                    b_ = c1.text_input(f"Bouton {no}", a[b_key] or "", max_chars=20, key=f"dm_btn{no}_{k}",
                                       placeholder="ex. Réserver une démo" if no == 2 else "")
                u_ = (c2 if reseau != "linkedin" else st).text_input(f"Lien {no}", a[u_key] or "", key=f"dm_lien{no}_{k}",
                                                                     placeholder="https://…")
                t_ = st.toggle("Suivre les clics de ce lien dans le rapport", bool(int(a[t_key] if a[t_key] is not None else 1)),
                               key=f"dm_suivi{no}_{k}", help="Suivi : chaque personne reçoit une adresse unique, chaque clic est compté. "
                               "Non suivi : l'adresse d'origine est envoyée telle quelle et n'apparaît pas dans les statistiques.")
            return b_, u_, t_

        btn, lien, suivi1 = link_fields(1, "bouton", "lien", "lien_suivi")
        two = st.toggle("Ajouter un 2e lien", bool((a.get("lien2") or "").strip()), key=f"dm_two_{k}")
        btn2, lien2, suivi2 = link_fields(2, "bouton2", "lien2", "lien2_suivi") if two else ("", "", True)
        actif = st.toggle("Active", bool(int(a["actif"] or 0)), key=f"dm_act_{k}")
    draft = {**a, "nom": nom, "reseau": reseau, "compte_id": compte_id, "mots_cles": mots, "publication": pub, "exiger_abonnement": int(follow),
             "reponse_publique": reply, "message_abonnement": msg_ab, "bouton_abonnement": btn_ab, "bouton_suivre": btn_suivre,
             "message_non_abonne": msg_non, "message": msg, "bouton": btn,
             "lien": lien, "lien_suivi": int(suivi1), "bouton2": btn2 if two else "", "lien2": lien2 if two else "",
             "lien2_suivi": int(suivi2), "actif": int(actif)}
    with right:
        st.markdown(phone_preview_html(draft), unsafe_allow_html=True)
        test = st.text_input("Tester un commentaire", placeholder="ex. Je veux le guide svp !", key=f"dm_test_{k}")
        if test:
            hit = dm.keyword_hit(test, mots)
            (st.success if hit else st.warning)(f"Déclenche l'automatisation (mot-clé « {hit} »)." if hit else "Ne déclenche pas l'automatisation.",
                                                icon=":material/check_circle:" if hit else ":material/block:")
    errs = [m for ok, m in [(nom.strip(), "un nom"), (dm.keywords(mots), "au moins un mot-clé"), (msg.strip(), "un message"),
                            (re.match(r"https?://", lien or ""), "un lien 1 qui commence par https://"),
                            (not two or re.match(r"https?://", lien2 or ""), "un lien 2 qui commence par https://"),
                            (not two or reseau == "linkedin" or (btn2 or "").strip(), "le texte du bouton 2")] if not ok]
    b1, b2, _ = st.columns([1, 1, 3])
    if b1.button("Enregistrer", type="primary", icon=":material/save:", key=f"dm_save_{k}", disabled=bool(errs), width="stretch"):
        if dm_write(lambda db: dm.save_automation(db, draft)):
            ss.pop("dm_edit", None)
            st.toast("Automatisation enregistrée", icon=":material/check:")
            st.rerun()
    if b2.button("Annuler", key=f"dm_cancel_{k}", width="stretch"):
        ss.pop("dm_edit", None)
        st.rerun()
    if errs:
        st.caption("Il manque : " + ", ".join(errs) + ".")


def page_dm_automations():
    dm = _dm()
    dm_css()
    page_header(DM_STAGE, "Automatisations", "Un commentaire avec le bon mot-clé déclenche un message privé avec un lien suivi.",
                sup="Instagram · Facebook · LinkedIn (assisté)", cta=(PG_DM_RAPPORT, "Rapport des clics", ":material/insights:"))
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    data = load_dm(DB_URL, since)
    autos, contacts, clics = data["automations"], data["contacts"], data["clics"]
    rows = dm.summary(autos, contacts, clics)
    by = {r["id"]: r for r in rows}
    sent = sum(r["liens_envoyes"] for r in rows)
    clickers = sum(r["cliqueurs"] for r in rows)
    kpi_cards(hero=True, hero_label="30 derniers jours", items=[
        {"titre": "Automatisations actives", "valeur": brand.num(sum(1 for a in autos if int(a.get("actif") or 0)), 0), "aide": f"{len(autos)} au total"},
        {"titre": "Personnes touchées", "valeur": brand.num(len(contacts), 0), "aide": "commentaires avec un mot-clé"},
        {"titre": "Liens envoyés", "valeur": brand.num(sent, 0),
         "aide": f"{sum(r['attente_abonnement'] for r in rows)} en attente d'abonnement"},
        {"titre": "Personnes qui ont cliqué", "valeur": brand.num(clickers, 0),
         "aide": f"taux de clic {100 * clickers / sent:.0f} %" if sent else "aucun lien envoyé"},
    ])
    last = next((e for e in data["evenements"] if e["type"] in ("commentaire", "lien_envoye", "erreur")), None)
    errs = [e for e in data["evenements"][:50] if e["type"] == "erreur"]
    if errs:
        fl_issue(f"Dernière erreur le {brand.day(str(errs[0]['le'])[:10])}", details=errs[0]["detail"], level="warn")
    nc = sum(1 for c in data.get("comptes") or [] if int(c.get("actif") or 0))
    if not nc:
        st.info("Aucun compte Facebook ou Instagram sélectionné : cochez les comptes à utiliser dans « Comptes connectés ».",
                icon=":material/link_off:")
    st.page_link(PG_DM_CPT, label=f"{nc} compte{'s' if nc > 1 else ''} utilisé{'s' if nc > 1 else ''} · gérer" if nc else "Choisir les comptes",
                 icon=":material/hub:")

    ss["dm_comptes_cache"] = data.get("comptes") or []
    edit = ss.get("dm_edit")
    if edit:
        section("Modifier l'automatisation" if edit != "new" else "Nouvelle automatisation",
                "L'aperçu à droite montre ce que reçoit la personne.", icon="edit")
        with st.container(border=True):
            automation_editor(next((a for a in autos if a["id"] == edit), None) if edit != "new" else None)
        return
    head, btn = st.columns([4, 1.3], vertical_alignment="bottom")
    with head:
        section("Vos automatisations", "Chiffres des 30 derniers jours. Une personne ne reçoit le message qu'une fois par automatisation.",
                icon="bolt")
    if btn.button("Nouvelle automatisation", type="primary", icon=":material/add:", width="stretch", key="dm_new"):
        ss["dm_edit"] = "new"
        st.rerun()
    if not autos:
        empty("Aucune automatisation pour l'instant. Créez la première : un mot-clé, un message, un lien.")
        return
    for a in autos:
        with st.container(border=True, key=f"dm_card_{a['id']}"):
            automation_card(a, by.get(a["id"], {}))
            c = st.columns([1, 1, 1, 3])
            if c[0].button("Modifier", icon=":material/edit:", key=f"dm_e_{a['id']}", width="stretch"):
                ss["dm_edit"] = a["id"]
                st.rerun()
            on = int(a.get("actif") or 0)
            if c[1].button("Mettre en pause" if on else "Activer", icon=":material/pause:" if on else ":material/play_arrow:",
                           key=f"dm_p_{a['id']}", width="stretch"):
                if dm_write(lambda db, i=a["id"], v=not on: dm.set_active(db, i, v)):
                    st.rerun()
            with c[2].popover("Supprimer", icon=":material/delete:", width="stretch"):
                st.caption("L'historique (personnes, clics) reste dans le rapport.")
                if st.button("Confirmer la suppression", type="primary", key=f"dm_d_{a['id']}"):
                    if dm_write(lambda db, i=a["id"]: dm.delete_automation(db, i)):
                        st.rerun()
            if a["reseau"] == "linkedin":
                n = by.get(a["id"], {}).get("a_envoyer", 0)
                c[3].page_link(PG_DM_LI, label=f"{n} message{'s' if n > 1 else ''} à envoyer" if n else "Ajouter des personnes",
                               icon=":material/send:")


def page_dm_linkedin():
    dm = _dm()
    dm_css()
    page_header(DM_STAGE, "LinkedIn assisté", "Les personnes qui ont commenté votre mot-clé : le message et son lien suivi sont prêts, "
                "vous l'envoyez depuis LinkedIn.", sup="LinkedIn n'autorise pas l'envoi automatique", cta="none")
    data = load_dm(DB_URL, None)
    autos = [a for a in data["automations"] if a["reseau"] == "linkedin"]
    if not autos:
        empty("Créez d'abord une automatisation LinkedIn (menu Automatisations › Nouvelle automatisation › LinkedIn).")
        st.page_link(PG_DM, label="Créer une automatisation", icon=":material/add:")
        return
    pick = st.selectbox("Automatisation", autos, format_func=lambda a: a["nom"], key="dm_li_auto")
    contacts = [c for c in data["contacts"] if c["automation_id"] == pick["id"]]
    clicks = dm.per_person(contacts, data["clics"])
    todo = [c for c in clicks if c.get("statut") == "a_envoyer"]
    done = [c for c in clicks if c.get("statut") == "lien_envoye"]
    kpi_cards(items=[
        {"titre": "À envoyer", "valeur": brand.num(len(todo), 0)},
        {"titre": "Envoyés", "valeur": brand.num(len(done), 0)},
        {"titre": "Ont cliqué", "valeur": brand.num(sum(1 for c in done if c["clics"]), 0),
         "aide": f"taux de clic {100 * sum(1 for c in done if c['clics']) / len(done):.0f} %" if done else ""},
    ])
    section("Ajouter les personnes qui ont commenté", "Copiez-les depuis les commentaires du post : une personne par ligne, "
            "« Nom | adresse du profil | commentaire » (adresse et commentaire facultatifs).", icon="person_add")
    raw = st.text_area("Personnes", height=110, key="dm_li_raw", label_visibility="collapsed",
                       placeholder="Sophie Dubois | https://www.linkedin.com/in/sophie-dubois | AIACT\nThomas Peeters | https://www.linkedin.com/in/tpeeters")
    people = dm.parse_people(raw)
    if st.button(f"Préparer {len(people)} message{'s' if len(people) > 1 else ''}" if people else "Préparer les messages",
                 type="primary", icon=":material/auto_fix_high:", disabled=not people, key="dm_li_add"):
        added = []
        base = dm_link_base()
        if dm_write(lambda db: added.extend(r for p in people if (r := dm.add_linkedin_person(db, pick, p["nom"], p["profil_url"],
                                                                                                 p["commentaire"], base)))):
            st.toast(f"{len(added)} message(s) préparé(s)" + (f", {len(people) - len(added)} déjà dans la liste" if len(added) < len(people) else ""),
                     icon=":material/check:")
            ss.pop("dm_li_raw", None)
            st.rerun()

    section(f"À envoyer · {len(todo)}", "Copiez le message (icône en haut à droite du cadre), ouvrez le profil, envoyez, puis marquez-le comme envoyé.",
            icon="send")
    if not todo:
        empty("Rien à envoyer pour l'instant.")
    for c in todo:
        with st.container(border=True, key=f"dm_li_{c['id']}"):
            h, b1, b2, b3 = st.columns([3, 1.2, 1.3, .5], vertical_alignment="center")
            h.markdown(f"**{esc(c['nom'] or 'Membre LinkedIn (relevé automatique)')}**" + (f"  \n<span class='fl-muted'>a commenté : {esc(c['commentaire'])}</span>" if c.get("commentaire") else ""),
                       unsafe_allow_html=True)
            if c.get("profil_url"):
                b1.link_button("Voir le commentaire" if "/feed/update/" in c["profil_url"] else "Ouvrir le profil", c["profil_url"],
                               icon=":material/open_in_new:", width="stretch",
                               help="Ouvrez le commentaire, puis le profil de la personne pour lui écrire." if "/feed/update/" in c["profil_url"] else None)
            if b2.button("Marquer envoyé", type="primary", icon=":material/done:", key=f"dm_li_s_{c['id']}", width="stretch"):
                if dm_write(lambda db, i=c["id"]: dm.mark_sent(db, i)):
                    st.rerun()
            if b3.button("", icon=":material/delete:", key=f"dm_li_x_{c['id']}", help="Retirer de la liste"):
                if dm_write(lambda db, i=c["id"]: dm.delete_contact(db, i)):
                    st.rerun()
            st.code(c.get("message") or "", language=None, wrap_lines=True)
    if done:
        section(f"Déjà envoyés · {len(done)}", "Les clics arrivent ici dès que la personne ouvre le lien.", icon="history")
        fl_table(pd.DataFrame([{"nom": c["nom"], "envoye": str(c.get("envoye_le") or "")[:10], "clics": c["clics"],
                                    "dernier": str(c.get("dernier_clic") or "")[:16].replace("T", " "), "profil": c.get("profil_url")} for c in done]),
                     hide_index=True, width="stretch", column_config={
                         "nom": "Nom", "envoye": "Envoyé le", "clics": st.column_config.NumberColumn("Clics"),
                         "dernier": "Dernier clic", "profil": st.column_config.LinkColumn("Profil", display_text="Ouvrir")})


def dm_flow_html(steps: list[tuple], convs: list[str], notes: list[str | None]) -> str:
    """Parcours en étapes : cartes avec chiffre, barre en % de la 1re étape, et taux de passage entre deux étapes."""
    top = steps[0][2] or 0
    parts = []
    for i, (ico, lbl, val, sub) in enumerate(steps):
        share = 100 * val / top if top else 0
        parts.append(f'<div class="st{" last" if i == len(steps) - 1 else ""}"><div class="hd"><span class="ic material-symbols-rounded">{ico}</span>'
                     f'<span class="lbl">{esc(lbl)}</span></div><div class="v">{brand.num(val, 0)}</div>'
                     f'<div class="bar"><i style="width:{min(share, 100):.0f}%"></i></div>'
                     f'<div class="o"><b>{share:.0f} %</b> des commentaires · {esc(sub)}</div></div>')
        if i < len(steps) - 1:
            nxt = steps[i + 1][2]
            rate = f"{100 * nxt / val:.0f} %" if val else "—"
            parts.append(f'<div class="cv"><span class="arrow material-symbols-rounded">arrow_forward</span><b>{rate}</b>'
                         f'<small>{esc(convs[i])}</small></div>')
    foot = "".join(f'<span class="fl-tag">{esc(n)}</span>' for n in notes if n)
    return f'<div class="fl-dmflow"><div class="row">{"".join(parts)}</div>' + (f'<div class="notes">{foot}</div>' if foot else "") + "</div>"


def page_dm_rapport():
    dm = _dm()
    dm_css()
    page_header(DM_STAGE, "Rapport des clics", "Qui a reçu le lien, qui a cliqué, et quelles automatisations rapportent le plus de visites.",
                sup="Clics humains uniquement (aperçus des réseaux exclus)", cta=(PG_DM, "Automatisations", ":material/bolt:"))
    with st.container(key="fl_pr_toolbar"):
        f1, f2, f3 = st.columns([1.2, 2, 1.4])
        days = f1.segmented_control("Période", [7, 30, 90, 0], default=30, key="dm_r_days",
                                    format_func=lambda d: f"{d} j" if d else "Tout") 
        days = 30 if days is None else days
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds") if days else None
        data = load_dm(DB_URL, since)
        autos = data["automations"]
        names = {a["id"]: a["nom"] for a in autos}
        sel = f2.multiselect("Automatisations", list(names), format_func=names.get, placeholder="Toutes", key="dm_r_autos")
        nets = f3.multiselect("Réseaux", list(dm.RESEAUX), format_func=lambda r: dm.RESEAUX[r].split(" ")[0], placeholder="Tous", key="dm_r_nets")
    keep = lambda r: (not sel or r.get("automation_id", r.get("id")) in sel) and (not nets or r.get("reseau") in nets)  # noqa: E731
    contacts = [c for c in data["contacts"] if keep(c)]
    cids = {c["id"] for c in contacts}
    clics_all = [c for c in data["clics"] if (not sel or c["automation_id"] in sel)]
    robots = sum(1 for c in clics_all if int(c.get("robot") or 0))
    human = [c for c in clics_all if not int(c.get("robot") or 0) and (not nets or c.get("contact_id") in cids)]
    rows = [r for r in dm.summary(autos, contacts, human) if (not sel or r["id"] in sel) and (not nets or r["reseau"] in nets) and r["personnes"]]
    sent = sum(r["liens_envoyes"] for r in rows)
    clickers = len({c["contact_id"] for c in human})
    kpi_cards(hero=True, hero_label=("Tout l'historique" if not days else f"{days} derniers jours"), items=[
        {"titre": "Commentaires déclencheurs", "valeur": brand.num(len(contacts), 0)},
        {"titre": "Liens envoyés", "valeur": brand.num(sent, 0), "aide": f"{100 * sent / len(contacts):.0f} % des personnes" if contacts else ""},
        {"titre": "Clics", "valeur": brand.num(len(human), 0), "aide": f"{robots} aperçus de réseau exclus"},
        {"titre": "Personnes qui ont cliqué", "valeur": brand.num(clickers, 0)},
        {"titre": "Taux de clic", "valeur": f"{100 * clickers / sent:.0f} %" if sent else "—", "aide": "cliqueurs / liens envoyés"},
    ])
    if not contacts:
        empty("Pas encore de données sur la période. Les chiffres arrivent dès le premier commentaire avec un mot-clé.")
        return
    att = sum(r["attente_abonnement"] for r in rows)
    errs = sum(r["erreurs"] for r in rows)
    section("Parcours", "Du commentaire au clic : combien de personnes passent chaque étape.", icon="conversion_path")
    st.markdown(dm_flow_html([
        ("forum", "Commentaires", len(contacts), "avec le mot-clé"),
        ("send", "Liens envoyés", sent, "message privé reçu"),
        ("ads_click", "Ont cliqué", clickers, "au moins un lien suivi ouvert"),
    ], ["reçoivent le lien", "cliquent"],
        [f"{att} en attente d'abonnement" if att else None, f"{errs} erreur{'s' if errs > 1 else ''} d'envoi" if errs else None,
         f"{robots} aperçu{'s' if robots > 1 else ''} de réseau exclu{'s' if robots > 1 else ''}" if robots else None]),
        unsafe_allow_html=True)
    section("Évolution", "Liens envoyés et clics par jour.", icon="show_chart")
    ev = pd.DataFrame([{"jour": str(c.get("envoye_le") or "")[:10], "serie": "Liens envoyés"} for c in contacts if c.get("envoye_le")]
                      + [{"jour": str(c["clique_le"])[:10], "serie": "Clics"} for c in human])
    if not ev.empty:
        ev = ev.groupby(["jour", "serie"]).size().reset_index(name="n")
        ev["jour"] = pd.to_datetime(ev["jour"])
        fig = px.line(ev, x="jour", y="n", color="serie", markers=False,
                      color_discrete_map={"Liens envoyés": "#C9D3DF", "Clics": C["cta"]})
        st.plotly_chart(style(fig, height=280), width="stretch", config={"displayModeBar": False})
    section("Par automatisation", "Classées par nombre de personnes qui ont cliqué.", icon="leaderboard")
    fl_table(pd.DataFrame(sorted(rows, key=lambda r: -r["cliqueurs"])), hide_index=True, width="stretch",
                 column_order=["nom", "reseau", "personnes", "attente_abonnement", "liens_envoyes", "erreurs", "clics", "cliqueurs", "taux_clic"],
                 column_config={"nom": "Automatisation", "reseau": st.column_config.TextColumn("Réseau"),
                                "personnes": st.column_config.NumberColumn("Personnes"),
                                "attente_abonnement": st.column_config.NumberColumn("Attente abonnement"),
                                "liens_envoyes": st.column_config.NumberColumn("Liens envoyés"),
                                "erreurs": st.column_config.NumberColumn("Erreurs"), "clics": st.column_config.NumberColumn("Clics"),
                                "cliqueurs": st.column_config.NumberColumn("Cliqueurs"),
                                "taux_clic": st.column_config.ProgressColumn("Taux de clic", format="%.0f %%", min_value=0, max_value=100)})
    lk = [r for r in dm.per_link(autos, contacts, human) if (not sel or r["automation_id"] in sel) and (not nets or r["reseau"] in nets)]
    if lk:
        section("Par lien", "Chaque lien du message séparément. Les liens non suivis sont envoyés tels quels et ne sont pas comptés.",
                icon="link")
        df_l = pd.DataFrame([{**r, "suivi": "Suivi" if r["suivi"] else "Non suivi", "bouton": r["bouton"] if r["reseau"] != "linkedin" else "—"}
                             for r in lk])
        for col in ("clics", "cliqueurs"):  # liens non suivis : « — » plutôt que « None »
            df_l[col] = [brand.num(v, 0) if v is not None and v == v else "—" for v in df_l[col]]
        fl_table(df_l, hide_index=True, width="stretch",
                     column_order=["automatisation", "no", "bouton", "url", "suivi", "clics", "cliqueurs", "taux_clic"],
                     column_config={"automatisation": "Automatisation", "no": st.column_config.NumberColumn("N°", width="small"),
                                    "bouton": "Bouton", "url": st.column_config.LinkColumn("Destination"), "suivi": "Statistiques",
                                    "clics": st.column_config.TextColumn("Clics"), "cliqueurs": st.column_config.TextColumn("Cliqueurs"),
                                    "taux_clic": st.column_config.ProgressColumn("Taux de clic", format="%.0f %%", min_value=0, max_value=100)})
    section("Par personne", "Chaque lien est unique : on sait qui a cliqué, combien de fois et quand.", icon="person_search")
    pp = dm.per_person(contacts, human)
    only = st.toggle("Seulement les personnes qui ont cliqué", key="dm_r_only")
    df = pd.DataFrame([{"personne": ("@" + c["username"]) if c.get("username") else (c.get("nom") or c.get("user_id")),
                        "automatisation": names.get(c["automation_id"], "(supprimée)"), "reseau": dm.RESEAUX.get(c["reseau"], c["reseau"]).split(" ")[0],
                        "commentaire": c.get("commentaire"), "statut": dm.STATUTS.get(c.get("statut"), c.get("statut")),
                        "recu": str(c.get("envoye_le") or c.get("cree_le") or "")[:16].replace("T", " "), "clics": c["clics"],
                        "dernier": str(c.get("dernier_clic") or "")[:16].replace("T", " "),
                        "profil": c.get("profil_url") or (f"https://www.instagram.com/{c['username']}" if c.get("username") and c["reseau"] == "instagram" else None)}
                       for c in pp if not only or c["clics"]])
    if df.empty:
        empty("Personne n'a encore cliqué sur la période.")
        return
    fl_table(df, hide_index=True, width="stretch", column_config={
        "personne": "Personne", "automatisation": "Automatisation", "reseau": "Réseau", "commentaire": "Commentaire", "statut": "Statut",
        "recu": "Reçu le", "clics": st.column_config.NumberColumn("Clics"), "dernier": "Dernier clic",
        "profil": st.column_config.LinkColumn("Profil", display_text="Ouvrir")})
    st.download_button("Télécharger (CSV)", df.to_csv(index=False).encode("utf-8-sig"), "rapport-automatisations-dm.csv", "text/csv",
                       icon=":material/download:", key="dm_r_csv")


# ================================================================== CRÉATION VIDÉO
# Studio vidéo adapté de video-shotcraft (https://github.com/Vincentwei1021/video-shotcraft, Apache-2.0) :
# brief → storyboard composé par Claude selon la méthode shotcraft → rendu MP4 (Remotion, GitHub Actions) → lecture.
# Logique métier : flugia_tracking/video.py ; moteur de rendu : dossier video/ ; rendu : .github/workflows/video.yml.
VID_STAGE = "Création vidéo"
OBJECTIFS_VIDEO = ["Présenter FLUGIA", "Lancer une fonctionnalité", "Témoignage client", "Annonce ou événement", "Recrutement", "Autre"]
TONS_VIDEO = ["Professionnel et chaleureux", "Énergique et moderne", "Sobre et premium", "Pédagogique", "Décalé"]
LANGUES_VIDEO = {"français": "Français", "néerlandais": "Néerlandais", "anglais": "Anglais"}
SCENE_ICONS = {"title": "title", "screenshot": "devices", "stat": "pin", "list": "format_list_numbered", "quote": "format_quote",
               "outro": "flag", "brand": "auto_awesome", "prompt": "keyboard", "bars": "bar_chart", "compare": "compare",
               "cards": "style", "hub": "hub"}
AGENT_RUNNING = ("agent_storyboard", "agent_realisation")


def _va():
    from flugia_tracking import video_agent as va

    return va


def _vd():
    from flugia_tracking import video as vd

    return vd


def video_storage():
    return _vd().Storage.from_secrets(_secret)


@st.cache_data(ttl=15, show_spinner=False)
def load_videos(db_url: str) -> list[dict]:
    from flugia_tracking.db import DB

    try:
        db = DB(db_url, read_only=True)
    except Exception:  # noqa: BLE001
        return []
    try:
        return _vd().listing(db)
    except Exception:  # noqa: BLE001  (table pas encore créée)
        db.conn.rollback()
        return []
    finally:
        db.close()


def video_write(action):
    """Exécute action(db) avec l'utilisateur d'écriture ; renvoie le résultat (True s'il n'y en a pas), False en cas d'échec."""
    try:
        db = _write_db()
        try:
            _vd().init(db)
            res = action(db) if action else None
            return True if res is None else res
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001
        fl_issue("La vidéo n'a pas pu être enregistrée", "Rien n'a été modifié.",
                 "Vérifiez la table ui_videos et les droits d'écriture de la base.", e)
        return False
    finally:
        load_videos.clear()


def mode_chip(v: dict) -> str:
    return ' <span class="fl-chip" style="--c:#7A3FD1">Sur mesure</span>' if v.get("mode") == "sur_mesure" else ""


def video_chip(statut: str) -> str:
    color = {"brouillon": "#6B7280", "en_file": "#B87700", "rendu": "#008CFC", "pret": "#0A7D1E", "erreur": "#C62F30",
             "agent_storyboard": "#7A3FD1", "a_valider": "#B87700", "agent_realisation": "#7A3FD1"}.get(statut, "#6B7280")
    return f'<span class="fl-chip" style="--c:{color}">{esc(_vd().STATUTS.get(statut, statut))}</span>'


def video_by_id(vid: str | None) -> dict | None:
    return next((v for v in load_videos(DB_URL) if v["id"] == vid), None) if vid else None


def launch_render(v: dict) -> None:
    """Met la vidéo en file d'attente et déclenche le workflow de rendu."""
    vd = _vd()
    if not video_write(lambda db: vd.queue(db, v["id"])):
        return
    try:
        sent = vd.dispatch(_secret("GITHUB_DISPATCH_TOKEN"), _secret("GITHUB_REPOSITORY") or "pierrevansteen/FLUGIA",
                           _secret("GITHUB_REF") or "claude/laughing-bell-bxh91i", v["id"])
    except Exception as e:  # noqa: BLE001
        fl_issue("Le rendu n'a pas pu être lancé", "La vidéo n'est pas en cours de fabrication.", "Réessayez dans un instant.", e)
        return
    if sent:
        st.session_state["vid_flash"] = "Rendu lancé : la vidéo sera prête dans 3 à 6 minutes, dans « Mes vidéos »."
    else:
        st.session_state["vid_flash"] = ("Vidéo mise en file d'attente. Pour lancer le rendu, ouvrez GitHub › Actions › « Création vidéo (rendu) » "
                                         "› Run workflow (ou ajoutez le secret GITHUB_DISPATCH_TOKEN pour un lancement automatique).")


def launch_agent(v: dict, phase: str, retours: str | None = None) -> None:
    """Réalisation sur mesure : prépare la phase (storyboard ou réalisation) et déclenche le workflow video-agent.yml."""
    va = _va()
    if not video_write(lambda db: va.request(db, v["id"], phase, retours) and None):
        return
    try:
        sent = _vd().dispatch(_secret("GITHUB_DISPATCH_TOKEN"), _secret("GITHUB_REPOSITORY") or "pierrevansteen/FLUGIA",
                              _secret("GITHUB_REF") or "claude/laughing-bell-bxh91i", v["id"], workflow="video-agent.yml",
                              extra={"phase": phase})
    except Exception as e:  # noqa: BLE001
        video_write(lambda db: _vd().save(db, v["id"], statut="erreur", erreur=f"Lancement impossible : {str(e)[:300]}"))
        fl_issue("Le réalisateur IA n'a pas pu être lancé", "Rien n'est en cours.", "Réessayez dans un instant.", e)
        return
    what = "écrit le storyboard (5 à 10 minutes)" if phase == "storyboard" else "réalise le film (20 à 60 minutes)"
    st.session_state["vid_flash"] = (f"Le réalisateur IA {what}. Suivez son journal ici." if sent else
                                     f"Phase « {phase} » prête. Pour la lancer : GitHub › Actions › « Création vidéo (réalisateur IA) » › Run "
                                     f"workflow, identifiant {v['id']}, phase {phase} (ou ajoutez le secret GITHUB_DISPATCH_TOKEN).")


def storyboard_strip(sb: dict) -> str:
    """Frise du storyboard : une case par scène, largeur proportionnelle à la durée."""
    vd = _vd()
    scenes = sb.get("scenes") or []
    if not scenes:
        return ""
    total = sum(s["duration"] for s in scenes) or 1
    cells = []
    for i, s in enumerate(scenes):
        lbl = vd.SCENES[s["type"]][0]
        txt = s.get("text") or s.get("title") or s.get("label") or s.get("tagline") or (s.get("items") or [""])[0] or ""
        txt = re.sub(r"\*", "", str(txt))
        cells.append(f'<div class="cell" style="flex:{s["duration"] / total:.4f}"><span class="ico material-symbols-rounded">'
                     f'{SCENE_ICONS.get(s["type"], "movie")}</span><b>{i + 1}. {esc(lbl)}</b><small>{esc(short(txt, 34))}</small>'
                     f'<i>{brand.num(s["duration"], 1)} s</i></div>')
    return ('<style>.fl-sb{display:flex;gap:6px;margin:6px 0 10px}.fl-sb .cell{min-width:92px;background:var(--surface);border:1px solid var(--line);'
            'border-radius:12px;padding:10px 12px;display:flex;flex-direction:column;gap:2px;position:relative;overflow:hidden}'
            '.fl-sb .cell::before{content:"";position:absolute;left:0;top:0;right:0;height:3px;background:var(--grad)}'
            '.fl-sb b{font-size:.8rem;font-weight:650}.fl-sb small{font-size:.72rem;color:var(--muted);line-height:1.3}'
            '.fl-sb i{font-style:normal;font-size:.72rem;color:var(--cta);font-weight:600;margin-top:auto}'
            '.fl-sb .ico{font-size:18px;color:var(--cta)}</style><div class="fl-sb">' + "".join(cells) + "</div>")


def capture_preview(storage, path: str | None):
    if not path:
        return None
    if storage.remote:
        return storage.signed_url(path, 3600)
    try:
        return storage.download(path)
    except Exception:  # noqa: BLE001
        return None


# ---------- page : nouvelle vidéo (brief puis storyboard)
def page_video_new():
    vd = _vd()
    page_header(VID_STAGE, "Nouvelle vidéo", "Décrivez la vidéo : Claude compose le storyboard, vous l'ajustez, puis vous lancez le rendu.",
                sup="Studio vidéo", cta=(PG_VID_LIST, "Mes vidéos", ":material/video_library:"))
    if st.session_state.get("vid_flash"):
        st.toast(st.session_state.pop("vid_flash"), icon=":material/movie:")
    v = video_by_id(st.session_state.get("vid_current"))
    if v is None:
        mode = video_mode_choice()
        video_brief_form(mode)
    elif v.get("mode") == "sur_mesure":
        video_agent_view(v)
    else:
        video_editor(v)


def video_mode_choice() -> str:
    """Deux façons de créer : le studio (scènes prêtes, quelques minutes) ou le réalisateur IA (skill shotcraft complet)."""
    basket = st.session_state.get("vid_basket") or []
    if not st.session_state.get("vid_mode"):
        st.session_state["vid_mode"] = "sur_mesure" if basket else "studio"
    st.markdown(
        '<style>.fl-modes{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:4px 0 8px}'
        '.fl-mode{border:1px solid var(--line);border-radius:16px;padding:16px 18px;background:var(--surface);position:relative}'
        '.fl-mode.on{border-color:var(--cta);box-shadow:0 0 0 3px color-mix(in srgb,var(--cta) 18%,transparent)}'
        '.fl-mode .t{margin:0 0 8px;font-size:1.02rem;font-weight:700;color:var(--ink);display:flex;gap:12px;align-items:center;line-height:1.25}'
        '.fl-mode p{margin:0 0 8px;color:var(--muted);font-size:.86rem;line-height:1.45}'
        '.fl-mode ul{margin:0;padding-left:18px;font-size:.82rem;line-height:1.55}'
        '.fl-mode .ico{font-size:22px;color:var(--cta);line-height:1;display:inline-flex;align-items:center;flex:none}'
        '@media (max-width:760px){.fl-modes{grid-template-columns:1fr}}</style>', unsafe_allow_html=True)
    mode = st.segmented_control("Mode de création", ["studio", "sur_mesure"], key="vid_mode",
                                format_func=lambda m: _vd().MODES[m]) or "studio"
    cards = {
        "studio": ("bolt", "Studio rapide", "Claude compose un storyboard avec les scènes du studio, vous l'ajustez scène par scène, "
                   "le rendu prend 3 à 6 minutes.",
                   ["12 scènes prêtes, dont 6 animations signature shotcraft", "Modifiable à volonté, rendu illimité",
                    "Coût : quelques centimes de Claude par storyboard"]),
        "sur_mesure": ("movie_filter", "Réalisation sur mesure", "Un réalisateur IA (Claude Code + skill video-shotcraft complet) "
                       "propose un storyboard que vous validez, puis écrit et rend un film unique.",
                       ["Les 150 plans de la bibliothèque, adaptés à FLUGIA", "Storyboard à valider avant toute réalisation",
                        "20 à 60 minutes · budget plafonné (12 $ ou 30 $)"]),
    }
    html = "".join(f'<div class="fl-mode{" on" if k == mode else ""}"><div class="t"><span class="ico material-symbols-rounded">{ico}</span>{esc(t)}</div>'
                   f'<p>{esc(d)}</p><ul>{"".join(f"<li>{esc(x)}</li>" for x in pts)}</ul></div>'
                   for k, (ico, t, d, pts) in cards.items())
    st.markdown(f'<div class="fl-modes">{html}</div>', unsafe_allow_html=True)
    return mode


FMT_ICON = {"16:9": "crop_16_9", "9:16": "crop_9_16", "1:1": "crop_square"}


def fmt_label(k: str) -> str:
    """Libellé de format précédé d'un mini picto de cadre aux bonnes proportions."""
    return f":material/{FMT_ICON[k]}: {k}" if k in FMT_ICON else k


def video_brief_form(mode: str = "studio"):
    vd = _vd()
    va = _va()
    key = _anthropic_key()
    custom = mode == "sur_mesure"
    if not custom:
        st.markdown('<div class="fl-focus">Méthode <b>video-shotcraft</b> : une idée par scène, ouverture calme, démonstrations '
                    'qui alternent avec des respirations, clôture sur le logo. Les chiffres et citations ne sont jamais inventés : '
                    'seuls ceux que vous fournissez sont utilisés.</div>', unsafe_allow_html=True)
    plans_all = video_plans()["plans"]
    plan_keys = [p["cle"] for p in plans_all]
    plan_lbl = {p["cle"]: f"{p['cle']} · {p['categorie']}" for p in plans_all}
    with st.form(f"vid_brief_{mode}", border=True):
        section("Le brief", "Plus il est précis, meilleur sera le premier storyboard.", icon="edit_note")
        c1, c2 = st.columns(2, gap="medium")
        titre = c1.text_input("Nom de la vidéo", placeholder="Ex. Présentation Co-Worker Marketing")
        objectif = c2.selectbox("Objectif", OBJECTIFS_VIDEO)
        public = c1.text_input("Public visé", placeholder="Ex. gérants de PME en Belgique, 5 à 50 salariés")
        message = c2.text_input("Message principal", placeholder="Ex. vos réseaux sociaux tournent sans y passer vos soirées")
        points = st.text_area("Points à montrer", height=90, placeholder="Un point par ligne : fonctionnalités, bénéfices, étapes…")
        c3, c4 = st.columns(2, gap="medium")
        chiffres = c3.text_area("Chiffres à utiliser (facultatif)", height=70, placeholder="Ex. 12 h gagnées par semaine ; 15 jours d'essai")
        citation = c4.text_area("Citation client (facultatif)", height=70, placeholder="« … » — Prénom N., fonction, entreprise")
        cta = st.text_input("Appel à l'action", value="Essai gratuit 15 jours · flugia.com")
        section("Format et ambiance", icon="tune")
        f1, f2, f3 = st.columns([1.4, 1, 1], gap="medium")
        fmt = f1.segmented_control("Format", list(vd.FORMATS), default="16:9", format_func=fmt_label,
                                   help=" · ".join(f"{k} : {v}" for k, v in vd.FORMATS.items())) or "16:9"
        duree = f2.slider("Durée visée", 10, 90 if custom else 60, 30, step=5, format="%d s")
        ton = f3.selectbox("Ton", TONS_VIDEO)
        f4, f5 = st.columns(2, gap="medium")
        langue = f4.selectbox("Langue des textes", list(LANGUES_VIDEO), format_func=lambda k: LANGUES_VIDEO[k])
        musique = f5.selectbox("Musique", list(vd.MUSIQUES), index=1, format_func=lambda k: vd.MUSIQUES[k][0])
        section("Captures du produit", "Captures d'écran nettes (PNG ou JPG), idéalement en 2× ; jusqu'à 6. Sans capture, la vidéo est "
                "composée de titres, chiffres et listes.", icon="add_photo_alternate")
        files = st.file_uploader("Captures", type=["png", "jpg", "jpeg", "webp"], accept_multiple_files=True, label_visibility="collapsed")
        descs = st.text_area("Ce que montre chaque capture (une ligne par capture, dans l'ordre)", height=70,
                             placeholder="Ex. tableau de bord des publications\nvalidation d'un post avant envoi")
        plans, budget, intentions = [], "essentiel", ""
        if custom:
            section("Réalisation", "Choisissez des plans dans la bibliothèque (ou ajoutez-les depuis « Bibliothèque de plans ») et "
                    "décrivez l'ambiance. Le réalisateur IA peut en écarter s'ils ne servent pas le propos.", icon="movie_filter")
            basket = [k for k in st.session_state.get("vid_basket") or [] if k in plan_keys]
            plans = st.multiselect("Plans souhaités", plan_keys, default=basket, format_func=lambda k: plan_lbl[k],
                                   placeholder="Ex. brand-ink-open, deck-deal-flyin, logo-shrink-wordmark-lockup…")
            intentions = st.text_area("Intentions de réalisation", height=80,
                                      placeholder="Ex. vidéo de lancement très rythmée, ambiance nuit et néons bleus, "
                                                  "ouverture sur le logo, montée en puissance jusqu'à l'offre d'essai")
            budget = st.radio("Formule", list(va.BUDGETS), format_func=lambda b: va.BUDGETS[b][0], horizontal=True)
        label = "Demander un storyboard au réalisateur IA" if custom else "Composer le storyboard"
        go = st.form_submit_button(label, icon=":material/movie_filter:" if custom else ":material/auto_awesome:", type="primary",
                                   disabled=not key and not custom)
    if not key and not custom:
        st.caption("Ajoutez ANTHROPIC_API_KEY aux secrets de l'application pour composer les storyboards.")
    if custom:
        st.caption("Le réalisateur IA tourne sur GitHub Actions avec le secret ANTHROPIC_API_KEY du dépôt (workflow "
                   "« Création vidéo (réalisateur IA) ») ; il ne reçoit ni la base de données ni les accès Supabase.")
    if not go:
        video_recent_strip()
        return
    files = (files or [])[:6]
    if not titre.strip():
        st.warning("Donnez un nom à la vidéo.", icon=":material/warning:")
        return
    storage = video_storage()
    lines = [x.strip() for x in (descs or "").splitlines()]
    brief = {"titre": titre.strip(), "objectif": objectif, "public": public, "message": message, "points": points, "chiffres": chiffres,
             "citation": citation, "cta": cta, "format": fmt, "duree": duree, "ton": ton, "langue": langue, "musique": musique, "captures": []}
    agent = va.new_agent(plans, budget, intentions) if custom else None
    vid = video_write(lambda db: vd.create(db, titre.strip(), brief, None, viewer(), mode=mode, agent=agent))
    if not vid or vid is True:
        return
    try:
        for i, f in enumerate(files):
            ext = (f.name.rsplit(".", 1)[-1] or "png").lower()
            path = storage.upload(f"inputs/{vid}/{i + 1}.{ext}", f.getvalue(), f.type)
            brief["captures"].append({"ref": f"capture-{i + 1}", "path": path, "nom": f.name,
                                      "description": lines[i] if i < len(lines) else ""})
    except Exception as e:  # noqa: BLE001
        fl_issue("Les captures n'ont pas pu être envoyées", "La vidéo n'a pas été créée.",
                 "Vérifiez les secrets SUPABASE_URL et SUPABASE_SERVICE_ROLE_KEY.", e)
        return
    video_write(lambda db: vd.save(db, vid, brief=brief))
    st.session_state["vid_current"] = vid
    if custom:
        st.session_state.pop("vid_basket", None)
        launch_agent({"id": vid}, "storyboard")
    else:
        start_storyboard_job(vid, brief)
    st.rerun()


def start_storyboard_job(vid: str, brief: dict):
    vd = _vd()
    key = _anthropic_key()

    def work(job, vid=vid, brief=brief):
        sb = vd.generate_storyboard(brief, api_key=key, log=job.log)
        bg_write(lambda db: vd.save(db, vid, storyboard=sb, statut="brouillon"))
        return True

    start_job(f"video:sb:{vid}", f"Storyboard · {short(brief.get('titre', 'vidéo'))}", work, page=PG_VID_NEW, refresh=(load_videos,))


def video_recent_strip():
    vids = load_videos(DB_URL)[:3]
    if not vids:
        return
    section("Reprendre une vidéo", icon="history")
    cols = st.columns(len(vids), gap="medium")
    for c, v in zip(cols, vids):
        with c.container(border=True):
            st.markdown(f"**{esc(v['titre'])}**  \n{video_chip(v['statut'])}{mode_chip(v)}", unsafe_allow_html=True)
            if st.button("Ouvrir", key=f"vid_open_{v['id']}", icon=":material/edit:", width="stretch"):
                st.session_state["vid_current"] = v["id"]
                st.rerun()


def video_editor(v: dict):
    vd = _vd()
    storage = video_storage()
    brief = v.get("brief") or {}
    sb = v.get("storyboard")
    caps = brief.get("captures") or []
    top1, top2 = st.columns([4, 1.4], vertical_alignment="center", gap="medium")
    dur = vd.total_seconds(sb) if sb else 0
    top1.markdown(f'<div class="fl-head-mini"><b style="font-size:1.15rem">{esc(v["titre"])}</b> &nbsp; {video_chip(v["statut"])}'
                  f'<span style="color:var(--muted);font-size:.85rem"> &nbsp;· {esc(v["format"])}'
                  + (f" · {brand.num(dur, 1)} s · {len(sb['scenes'])} scènes" if sb else "") + "</span></div>", unsafe_allow_html=True)
    if top2.button("Nouvelle vidéo", icon=":material/add:", type="tertiary", width="stretch"):
        st.session_state.pop("vid_current", None)
        st.rerun()
    job = busy_job(f"video:sb:{v['id']}")
    job_error(f"video:sb:{v['id']}")
    if job:
        job_live(job.id, "Claude compose le storyboard")
        return
    if not sb:
        empty("Le storyboard n'a pas encore été composé.")
        if st.button("Composer le storyboard", icon=":material/auto_awesome:", type="primary", disabled=not _anthropic_key()):
            start_storyboard_job(v["id"], brief)
            st.rerun()
        return
    if sb.get("notes"):
        st.markdown(f'<div class="fl-focus">{esc(sb["notes"])}</div>', unsafe_allow_html=True)
    st.markdown(storyboard_strip(sb), unsafe_allow_html=True)

    # ---- réglages globaux
    k = f"vid_{v['id']}"
    g1, g2, g3 = st.columns([1.3, 1.6, 1], gap="medium")
    fmt = g1.segmented_control("Format", list(vd.FORMATS), default=sb.get("format", "16:9"), format_func=fmt_label, key=f"{k}_fmt") or sb.get("format", "16:9")
    music = g2.selectbox("Musique", list(vd.MUSIQUES), index=list(vd.MUSIQUES).index(sb.get("music", "none")),
                         format_func=lambda m: vd.MUSIQUES[m][0], key=f"{k}_music")
    vol = g3.slider("Volume", 0.0, 1.0, float(sb.get("musicVolume", 0.55)), 0.05, key=f"{k}_vol")

    # ---- scènes
    section("Scènes", "Modifiez les textes, durées et transitions ; réordonnez ou supprimez des scènes. *mot* = mot mis en couleur.", icon="view_timeline")
    scenes = [dict(s) for s in sb["scenes"]]
    cap_refs = {c["ref"]: c for c in caps}
    action = None
    for i, s in enumerate(scenes):
        label, fields = vd.SCENES[s["type"]]
        title = s.get("text") or s.get("title") or s.get("label") or s.get("tagline") or ""
        with st.expander(f"{i + 1}. {label} — {short(re.sub(r'[*]', '', str(title)), 48)}", icon=f":material/{SCENE_ICONS.get(s['type'], 'movie')}:",
                         expanded=False):
            r1, r2, r3, r4, r5 = st.columns([1.2, 1.2, 0.5, 0.5, 0.5], vertical_alignment="bottom")
            s["duration"] = r1.number_input("Durée (s)", 1.5, 10.0, float(s["duration"]), 0.5, key=f"{k}_{i}_dur")
            s["transition"] = r2.selectbox("Transition suivante", list(vd.TRANSITIONS), index=list(vd.TRANSITIONS).index(s.get("transition", "fade")),
                                           format_func=lambda t: vd.TRANSITIONS[t], key=f"{k}_{i}_tr")
            if r3.button("", key=f"{k}_{i}_up", icon=":material/arrow_upward:", help="Monter", disabled=i == 0):
                action = ("up", i)
            if r4.button("", key=f"{k}_{i}_down", icon=":material/arrow_downward:", help="Descendre", disabled=i == len(scenes) - 1):
                action = ("down", i)
            if r5.button("", key=f"{k}_{i}_del", icon=":material/delete:", help="Supprimer la scène"):
                action = ("del", i)
            if s["type"] in vd.SIGNATURE:
                st.caption(f"Animation signature adaptée du plan « {vd.SIGNATURE[s['type']]} » de video-shotcraft.")
            for fkey, flabel, ftype in fields:
                wkey = f"{k}_{i}_{fkey}"
                if ftype == "text":
                    s[fkey] = st.text_input(flabel, s.get(fkey, ""), key=wkey)
                elif ftype == "lines":
                    s[fkey] = [x for x in st.text_area(flabel, "\n".join(s.get(fkey, [])), height=110, key=wkey).splitlines() if x.strip()]
                elif ftype in vd.CHOICES:
                    opts = list(vd.CHOICES[ftype])
                    cur = s.get(fkey) if s.get(fkey) in opts else opts[0]
                    s[fkey] = st.segmented_control(flabel, opts, default=cur, format_func=lambda o, ft=ftype: vd.CHOICES[ft][o], key=wkey) or cur
                elif ftype == "image":
                    if not caps:
                        st.caption("Aucune capture dans le brief : ajoutez-en dans une nouvelle vidéo, ou supprimez cette scène.")
                        continue
                    refs = list(cap_refs)
                    cur = s.get(fkey) if s.get(fkey) in refs else refs[0]
                    s[fkey] = st.selectbox(flabel, refs, index=refs.index(cur), key=wkey,
                                           format_func=lambda r: f"{r} · {cap_refs[r].get('description') or cap_refs[r].get('nom')}")
                    img = capture_preview(storage, cap_refs[s[fkey]].get("path"))
                    if img:
                        st.image(img, width=360)
    a1, a2 = st.columns([1.6, 3], vertical_alignment="bottom", gap="medium")
    new_type = a1.selectbox("Ajouter une scène", [t for t in vd.SCENES if caps or not vd.image_fields(t)],
                            format_func=lambda t: vd.SCENES[t][0] + (" ✦" if t in vd.SIGNATURE else ""), key=f"{k}_newtype",
                            help="✦ = animation signature portée de la bibliothèque video-shotcraft")
    if a2.button("Ajouter", icon=":material/add:", key=f"{k}_add"):
        action = ("add", new_type)

    def new_sb(sc):
        return vd.validate({**sb, "format": fmt, "music": music, "musicVolume": vol, "scenes": sc}) | {"notes": sb.get("notes", "")}

    if action:
        kind, arg = action
        if kind in ("up", "down"):
            j = arg - 1 if kind == "up" else arg + 1
            scenes[arg], scenes[j] = scenes[j], scenes[arg]
        elif kind == "del":
            scenes.pop(arg)
        elif kind == "add":
            default = {"title": {"text": "Nouveau *titre*"}, "screenshot": {"image": caps[0]["ref"] if caps else ""},
                       "stat": {"value": "10", "label": "Libellé"}, "list": {"title": "Titre", "items": ["Élément 1", "Élément 2", "Élément 3"]},
                       "quote": {"text": "Citation"}, "outro": {"tagline": "Vos collaborateurs IA", "cta": brief.get("cta", "flugia.com")},
                       "brand": {"kicker": "Vos AI Co-Workers"},
                       "prompt": {"text": "Réponds aux avis Google de la semaine", "label": "AI Co-Worker Marketing"},
                       "bars": {"title": "Titre", "items": ["Libellé A : 10", "Libellé B : 20", "Libellé C : 15"]},
                       "compare": {"before": caps[0]["ref"] if caps else "", "after": caps[-1]["ref"] if caps else ""},
                       "cards": {"title": "Titre", "items": ["Marketing — posts et avis", "Service client — réponses 24/7", "Ventes — relances"]},
                       "hub": {"title": "Branché sur vos outils", "items": ["Gmail", "Outlook", "Google Agenda"]}}[arg]
            pos = len(scenes) - 1 if scenes and scenes[-1]["type"] == "outro" and arg != "outro" else len(scenes)
            scenes.insert(pos, {"type": arg, "duration": 3.5, "transition": "fade", **default})
        for key_ in [x for x in st.session_state if str(x).startswith(f"{k}_") and x not in (f"{k}_fmt", f"{k}_music", f"{k}_vol")]:
            del st.session_state[key_]  # les champs se recalent sur le nouvel ordre
        video_write(lambda db: vd.save(db, v["id"], storyboard=new_sb(scenes), format=fmt))
        st.rerun()

    # ---- actions
    st.write("")
    b1, b2, b3 = st.columns([1.2, 1.2, 1.6], gap="medium")
    if b1.button("Enregistrer", icon=":material/save:", width="stretch", key=f"{k}_save"):
        if video_write(lambda db: vd.save(db, v["id"], storyboard=new_sb(scenes), format=fmt)):
            st.toast("Storyboard enregistré.", icon=":material/check_circle:")
    with b2.popover("Recomposer", icon=":material/auto_awesome:", use_container_width=True):
        st.caption("Claude recompose tout le storyboard à partir du brief ; vos modifications actuelles seront remplacées.")
        if st.button("Recomposer le storyboard", key=f"{k}_regen", type="primary", disabled=not _anthropic_key()):
            start_storyboard_job(v["id"], {**brief, "format": fmt, "musique": music})
            st.rerun()
    rendering = v["statut"] in ("en_file", "rendu")
    if b3.button("Rendu en cours…" if rendering else "Lancer le rendu", icon=":material/movie:", type="primary", width="stretch",
                 disabled=rendering or not scenes, key=f"{k}_render"):
        video_write(lambda db: vd.save(db, v["id"], storyboard=new_sb(scenes), format=fmt))
        launch_render(v)
        st.rerun()
    if v["statut"] == "erreur" and v.get("erreur"):
        fl_issue("Le dernier rendu a échoué", "La vidéo précédente reste disponible si elle existait.", "Relancez le rendu.", v["erreur"])
    if v["statut"] == "pret":
        st.success("La vidéo est prête : retrouvez-la dans « Mes vidéos ». Relancez le rendu après vos modifications.", icon=":material/check_circle:")


# ---------- réalisation sur mesure (réalisateur IA)
AGENT_STEPS = [("brief", "Brief"), ("agent_storyboard", "Storyboard IA"), ("a_valider", "Votre validation"),
               ("agent_realisation", "Réalisation"), ("pret", "Film prêt")]


def agent_steps_html(v: dict) -> str:
    order = [k for k, _ in AGENT_STEPS]
    agent = v.get("agent") or {}
    cur = v["statut"]
    if cur == "erreur":
        cur = "agent_realisation" if agent.get("phase") == "realisation" else "agent_storyboard"
    if cur not in order:
        cur = "brief"
    at = order.index(cur)
    cells = []
    for i, (k, lbl) in enumerate(AGENT_STEPS):
        state = "done" if i < at or (k == "pret" and cur == "pret") else ("now" if i == at else "")
        if v["statut"] == "erreur" and i == at:
            state = "err"
        cells.append(f'<div class="st {state}"><i>{i + 1}</i><span>{esc(lbl)}</span></div>')
    return ('<style>.fl-steps{display:flex;gap:6px;margin:4px 0 12px;flex-wrap:wrap}.fl-steps .st{flex:1;min-width:120px;display:flex;'
            'gap:8px;align-items:center;padding:9px 12px;border-radius:12px;border:1px solid var(--line);background:var(--surface);'
            'font-size:.84rem;color:var(--muted)}.fl-steps i{font-style:normal;width:22px;height:22px;border-radius:11px;display:flex;'
            'align-items:center;justify-content:center;background:var(--line);font-size:.75rem;font-weight:700;color:var(--ink)}'
            '.fl-steps .done i{background:#0A7D1E;color:#fff}.fl-steps .now{border-color:var(--cta);color:var(--ink);font-weight:600}'
            '.fl-steps .now i{background:var(--cta);color:#fff}.fl-steps .err{border-color:#C62F30}.fl-steps .err i{background:#C62F30;'
            'color:#fff}</style><div class="fl-steps">' + "".join(cells) + "</div>")


@st.fragment(run_every=12)
def agent_journal(vid: str, statut: str):
    """Journal en direct du réalisateur IA ; recharge la page quand la phase change d'état."""
    load_videos.clear()
    v = video_by_id(vid)
    if not v:
        return
    if v["statut"] != statut:
        st.rerun(scope="app")
    lines = (v.get("agent") or {}).get("journal") or []
    st.markdown(f'<div class="fl-journal">{"<br>".join(esc(x) for x in lines[-40:]) or "En attente du démarrage sur GitHub Actions…"}</div>',
                unsafe_allow_html=True)


def video_agent_view(v: dict):
    vd, va = _vd(), _va()
    storage = video_storage()
    agent = v.get("agent") or {}
    brief = v.get("brief") or {}
    st.markdown('<style>.fl-journal{font:12.5px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;background:#0B1020;color:#D6DEFF;'
                'border-radius:14px;padding:14px 16px;max-height:360px;overflow:auto;white-space:pre-wrap}</style>', unsafe_allow_html=True)
    top1, top2 = st.columns([4, 1.4], vertical_alignment="center", gap="medium")
    cost = float(agent.get("cout") or 0)
    top1.markdown(f'<div class="fl-head-mini"><b style="font-size:1.15rem">{esc(v["titre"])}</b> &nbsp; {video_chip(v["statut"])}{mode_chip(v)}'
                  f'<span style="color:var(--muted);font-size:.85rem"> &nbsp;· {esc(v["format"])} · {esc(va.BUDGETS.get(agent.get("budget"), ("",))[0])}'
                  f' · coût à ce jour {cost:.2f} $</span></div>', unsafe_allow_html=True)
    if top2.button("Nouvelle vidéo", icon=":material/add:", type="tertiary", width="stretch"):
        st.session_state.pop("vid_current", None)
        st.rerun()
    st.markdown(agent_steps_html(v), unsafe_allow_html=True)
    statut = v["statut"]

    if statut in AGENT_RUNNING:
        what = "écrit le storyboard" if statut == "agent_storyboard" else "réalise le film"
        section(f"Le réalisateur IA {what}", "Journal en direct (mis à jour toutes les 12 s). Vous pouvez quitter la page : "
                "le travail continue sur GitHub Actions.", icon="smart_toy")
        agent_journal(v["id"], statut)
    if statut == "erreur":
        fl_issue("Le réalisateur IA s'est arrêté", "Le travail en cours n'a pas été terminé.", "Relancez-le ci-dessous.",
                 v.get("erreur") or "erreur inconnue")
        phase = agent.get("phase") or "storyboard"
        c1, c2 = st.columns(2, gap="medium")
        if c1.button(f"Relancer la phase « {phase} »", icon=":material/replay:", type="primary", width="stretch"):
            launch_agent(v, phase)
            st.rerun()
        if agent.get("proposition") and c2.button("Revenir au storyboard proposé", icon=":material/undo:", width="stretch"):
            video_write(lambda db: vd.save(db, v["id"], statut="a_valider", erreur=None))
            st.rerun()

    if agent.get("proposition") and statut in ("a_valider", "erreur", "agent_realisation", "pret"):
        when_ = str(agent.get("propose_le") or "")[:16].replace("T", " ")
        section("Storyboard proposé", (f"Proposé le {esc(when_)} UTC · " if when_ else "")
                + ("relisez-le : rien n'est réalisé avant votre validation." if statut == "a_valider" else "version validée."),
                icon="description")
        with st.container(border=True, height=520 if statut == "a_valider" else 320):
            st.markdown(agent["proposition"])
    if statut == "a_valider":
        with st.form(f"agent_ok_{v['id']}", border=True):
            retours = st.text_area("Vos retours (facultatif)", height=90,
                                   placeholder="Ex. raccourcir l'ouverture, garder le plan des cartes, finir sur l'essai gratuit")
            c1, c2 = st.columns(2, gap="medium")
            ok = c1.form_submit_button("Valider et réaliser le film", icon=":material/movie:", type="primary", width="stretch")
            again = c2.form_submit_button("Demander une nouvelle proposition", icon=":material/refresh:", width="stretch")
        st.caption(f"La réalisation est plafonnée à {va.BUDGETS.get(agent.get('budget'), va.BUDGETS['essentiel'])[1]:.0f} $ "
                   "de Claude et dure 20 à 60 minutes.")
        if ok:
            launch_agent(v, "realisation", retours)
            st.rerun()
        if again:
            if not (retours or "").strip():
                st.warning("Indiquez ce qui doit changer pour la nouvelle proposition.", icon=":material/warning:")
            else:
                launch_agent(v, "storyboard", retours)
                st.rerun()

    if statut == "pret" and v.get("fichier"):
        section("Le film", icon="movie")
        url = storage.signed_url(v["fichier"], 3600)
        if url:
            st.video(url)
        d1, d2 = st.columns(2, gap="medium")
        name = re.sub(r"[^a-zA-Z0-9-]+", "-", v["titre"]).strip("-").lower() or "video"
        if url and storage.remote:
            d1.link_button("Télécharger le MP4", f"{url}&download={name}.mp4", icon=":material/download:", width="stretch")
        elif url:
            d1.download_button("Télécharger le MP4", storage.download(v["fichier"]), f"{name}.mp4", mime="video/mp4",
                               icon=":material/download:", width="stretch")
        if agent.get("projet"):
            purl = storage.signed_url(agent["projet"], 3600)
            if purl and storage.remote:
                d2.link_button("Projet Remotion (zip)", f"{purl}&download={name}-projet.zip", icon=":material/folder_zip:", width="stretch")
            elif purl:
                d2.download_button("Projet Remotion (zip)", storage.download(agent["projet"]), f"{name}-projet.zip",
                                   mime="application/zip", icon=":material/folder_zip:", width="stretch")
        if agent.get("resume"):
            with st.expander("Notes du réalisateur IA", icon=":material/notes:"):
                st.markdown(agent["resume"])
        with st.form(f"agent_again_{v['id']}", border=True):
            retours = st.text_area("Une retouche ?", height=80, placeholder="Ex. ralentir la fin, changer la musique, plan 3 plus court")
            if st.form_submit_button("Relancer la réalisation avec ces retours", icon=":material/replay:"):
                if (retours or "").strip():
                    launch_agent(v, "realisation", retours)
                    st.rerun()
                st.warning("Décrivez la retouche souhaitée.", icon=":material/warning:")

    with st.expander("Brief et plans demandés", icon=":material/assignment:"):
        st.markdown(f"**Objectif** : {esc(brief.get('objectif') or '—')}  \n**Message** : {esc(brief.get('message') or '—')}  \n"
                    f"**Durée visée** : {brief.get('duree', '—')} s · **Langue** : {esc(brief.get('langue') or '—')}")
        if agent.get("plans"):
            st.markdown("**Plans** : " + ", ".join(f"`{p}`" for p in agent["plans"]))
        if agent.get("intentions"):
            st.markdown(f"**Intentions** : {esc(agent['intentions'])}")
        for r in agent.get("retours") or []:
            st.caption(f"Retour ({r.get('phase')}, {str(r.get('le', ''))[:16].replace('T', ' ')}) : {r['texte']}")
    if statut not in AGENT_RUNNING and statut != "pret" and not agent.get("proposition") and statut != "erreur":
        if st.button("Demander le storyboard au réalisateur IA", icon=":material/movie_filter:", type="primary"):
            launch_agent(v, "storyboard")
            st.rerun()


# ---------- page : mes vidéos
@st.fragment(run_every=15)
def video_status_watch(pending: tuple):
    """Recharge la page quand une vidéo en cours de rendu change d'état."""
    load_videos.clear()
    now_ = tuple((v["id"], v["statut"]) for v in load_videos(DB_URL) if v["id"] in {p[0] for p in pending})
    if now_ != pending:
        st.rerun(scope="app")
    st.caption("Travail en cours : cette page se mettra à jour d'elle-même (3 à 6 minutes par rendu studio, "
               "davantage pour une réalisation sur mesure).")


def page_video_list():
    vd = _vd()
    page_header(VID_STAGE, "Mes vidéos", "Regardez, téléchargez, déclinez ou relancez vos vidéos.", sup="Studio vidéo",
                cta=(PG_VID_NEW, "Nouvelle vidéo", ":material/add_circle:"))
    if st.session_state.get("vid_flash"):
        st.toast(st.session_state.pop("vid_flash"), icon=":material/movie:")
    vids = load_videos(DB_URL)
    if not vids:
        empty("Aucune vidéo pour l'instant. Créez-en une dans « Nouvelle vidéo ».")
        return
    pending = tuple((v["id"], v["statut"]) for v in vids if v["statut"] in ("en_file", "rendu", *AGENT_RUNNING))
    if pending:
        video_status_watch(pending)
    storage = video_storage()
    for row in range(0, len(vids), 2):
        cols = st.columns(2, gap="medium")
        for c, v in zip(cols, vids[row:row + 2]):
            with c.container(border=True):
                sb = v.get("storyboard") or {}
                meta = f"{esc(v['format'])}" + (f" · {brand.num(v['duree'] or vd.total_seconds(sb), 1)} s" if sb else "")
                when = pd.to_datetime(v["cree_le"], utc=True).tz_convert("Europe/Brussels")
                custom = v.get("mode") == "sur_mesure"
                st.markdown(f"**{esc(v['titre'])}** &nbsp; {video_chip(v['statut'])}{mode_chip(v)}  \n"
                            f"<span style='color:var(--muted);font-size:.82rem'>{meta} · créée le {esc(brand.day(when.date(), True))}"
                            f"{(' par ' + esc(v['cree_par'].split('@')[0])) if v.get('cree_par') else ''}</span>", unsafe_allow_html=True)
                if v["statut"] == "pret" and v.get("fichier"):
                    url = storage.signed_url(v["fichier"], 3600)
                    if url:
                        st.video(url)
                        name = re.sub(r"[^a-zA-Z0-9-]+", "-", v["titre"]).strip("-").lower() or "video"
                        if storage.remote:
                            st.link_button("Télécharger le MP4", f"{url}&download={name}-{v['format'].replace(':', 'x')}.mp4",
                                           icon=":material/download:", width="stretch")
                        else:
                            st.download_button("Télécharger le MP4", storage.download(v["fichier"]), f"{name}.mp4", mime="video/mp4",
                                               icon=":material/download:", width="stretch", key=f"vid_dl_{v['id']}")
                elif v["statut"] == "erreur":
                    fl_issue("Le rendu a échoué", details=v.get("erreur") or "Erreur inconnue")
                elif v["statut"] in ("en_file", "rendu"):
                    st.info("Rendu en cours…" if v["statut"] == "rendu" else "En attente de rendu…", icon=":material/hourglass_top:")
                elif v["statut"] in AGENT_RUNNING:
                    st.info(_vd().STATUTS[v["statut"]] + "…", icon=":material/smart_toy:")
                elif v["statut"] == "a_valider":
                    st.warning("Le storyboard du réalisateur IA attend votre validation.", icon=":material/rate_review:")
                else:
                    st.caption("Brouillon : ouvrez-la pour ajuster le storyboard et lancer le rendu.")
                b1, b2, b3, b4 = st.columns(4)
                if b1.button("Ouvrir", key=f"vid_edit_{v['id']}", icon=":material/edit:", width="stretch"):
                    st.session_state["vid_current"] = v["id"]
                    st.switch_page(PG_VID_NEW)
                if custom:
                    projet = (v.get("agent") or {}).get("projet")
                    purl = storage.signed_url(projet, 3600) if projet and storage.remote else None
                    if purl:
                        b2.link_button("Projet", f"{purl}&download=projet-{v['id']}.zip", icon=":material/folder_zip:", width="stretch")
                    b3.markdown(f"<span style='color:var(--muted);font-size:.8rem'>Coût IA {float((v.get('agent') or {}).get('cout') or 0):.2f} $</span>",
                                unsafe_allow_html=True)
                elif b2.button("Relancer" if v.get("rendu_le") else "Rendu", key=f"vid_rerender_{v['id']}", icon=":material/replay:" if v.get("rendu_le") else ":material/movie:",
                             width="stretch", disabled=not sb or v["statut"] in ("en_file", "rendu"),
                             help="Relancer le rendu" if v.get("rendu_le") else "Lancer le rendu"):
                    launch_render(v)
                    st.rerun()
                if not custom:
                    with b3.popover("Décliner", icon=":material/aspect_ratio:", use_container_width=True):
                        st.caption("Crée une copie dans un autre format (les textes et scènes sont conservés).")
                        for f_ in [x for x in vd.FORMATS if x != v["format"]]:
                            if st.button(f"Format {f_}", key=f"vid_dup_{v['id']}_{f_}", width="stretch"):
                                nb = {**(v.get("brief") or {}), "format": f_}
                                ns = vd.validate({**sb, "format": f_}) | {"notes": sb.get("notes", "")} if sb else None
                                nid = video_write(lambda db: vd.create(db, f"{v['titre']} ({f_})", nb, ns, viewer()))
                                if nid and nid is not True:
                                    st.session_state["vid_current"] = nid
                                    st.switch_page(PG_VID_NEW)
                with b4.popover("", icon=":material/delete:", use_container_width=True, help="Supprimer"):
                    st.caption("Supprimer la vidéo, ses captures et le fichier rendu ?")
                    if st.button("Supprimer définitivement", key=f"vid_del_{v['id']}", type="primary"):
                        video_write(lambda db: vd.delete(db, storage, v["id"]))
                        if st.session_state.get("vid_current") == v["id"]:
                            st.session_state.pop("vid_current", None)
                        st.rerun()


# ---------- page : bibliothèque de plans (galerie video-shotcraft)
@st.cache_data(show_spinner=False)
def video_plans() -> dict:
    return json.loads((ROOT / "config" / "video_plans.json").read_text(encoding="utf-8"))


def page_video_library():
    data = video_plans()
    plans = data["plans"]
    page_header(VID_STAGE, "Bibliothèque de plans", "150 animations de référence de video-shotcraft, pour trouver l'inspiration et "
                "briefer une vidéo sur mesure.", sup="Studio vidéo", cta=(PG_VID_NEW, "Nouvelle vidéo", ":material/add_circle:"))
    st.markdown('<div class="fl-focus">Deux façons de les utiliser : les plans marqués <b>Dans le studio</b> existent comme scènes du '
                '<b>Studio rapide</b> (dont 6 animations signature) ; <b>tous</b> les plans peuvent être ajoutés à votre sélection '
                'pour une <b>Réalisation sur mesure</b> par le réalisateur IA.</div>', unsafe_allow_html=True)
    basket = st.session_state.setdefault("vid_basket", [])
    if basket:
        k1, k2, k3 = st.columns([3, 1.6, 0.9], vertical_alignment="center", gap="small")
        k1.markdown(f"**Ma sélection · {len(basket)} plan(s)** : " + ", ".join(f"`{esc(b)}`" for b in basket[:8])
                    + (" …" if len(basket) > 8 else ""))
        if k2.button("Réaliser sur mesure", icon=":material/movie_filter:", type="primary", width="stretch", key="vlib_go"):
            st.session_state["vid_mode"] = "sur_mesure"
            st.session_state.pop("vid_current", None)
            st.switch_page(PG_VID_NEW)
        if k3.button("Vider", icon=":material/clear_all:", type="tertiary", width="stretch", key="vlib_clear"):
            st.session_state["vid_basket"] = []
            st.rerun()
    f1, f2, f3 = st.columns([2.2, 1.2, 1], vertical_alignment="bottom", gap="medium")
    q = f1.text_input("Rechercher", placeholder="Ex. logo, chart, typewriter, phone…", key="vlib_q")
    energies = f2.pills("Énergie", ["basse", "moyenne", "haute"], selection_mode="multi", key="vlib_en")
    only = f3.toggle("Dans le studio", key="vlib_studio")
    cats = sorted({p["categorie"] for p in plans})
    chosen = st.pills("Catégories", cats, selection_mode="multi", key="vlib_cats", label_visibility="collapsed")
    rows = [p for p in plans
            if (not chosen or p["categorie"] in chosen) and (not energies or p["energie"] in energies) and (not only or p.get("studio"))
            and (not q or q.lower() in (p["cle"] + " " + p["carte"] + " " + p["description"]).lower())]
    per = 12
    pages = max(1, -(-len(rows) // per))
    pg = min(st.session_state.get("vlib_page", 1), pages)
    st.caption(f"{len(rows)} plan(s)" + (f" · page {pg}/{pages}" if pages > 1 else "") + " · aperçus hébergés par la galerie video-shotcraft")
    for row in range(0, min(per, len(rows) - (pg - 1) * per), 3):
        cols = st.columns(3, gap="medium")
        for c, p in zip(cols, rows[(pg - 1) * per + row:(pg - 1) * per + row + 3]):
            with c.container(border=True):
                st.video(p["video"], loop=True, autoplay=True, muted=True)
                badge = f' <span class="fl-chip" style="--c:#0A7D1E">Dans le studio · {esc(p["studio"])}</span>' if p.get("studio") else ""
                st.markdown(f"**{esc(p['cle'])}**{badge}  \n<span style='color:var(--muted);font-size:.78rem'>{esc(p['categorie'])} · énergie "
                            f"{esc(p['energie'])}{(' · ' + brand.num(p['duree'], 1) + ' s') if p.get('duree') else ''}</span>",
                            unsafe_allow_html=True)
                st.caption(p["description"])
                inside = p["cle"] in basket
                if st.button("Retirer de ma sélection" if inside else "Ajouter à ma sélection", key=f"vlib_add_{p['cle']}",
                             icon=":material/remove_circle:" if inside else ":material/add_circle:", type="tertiary"):
                    st.session_state["vid_basket"] = [b for b in basket if b != p["cle"]] if inside else [*basket, p["cle"]][:24]
                    st.rerun()
    if pages > 1:
        n1, n2, n3 = st.columns([1, 2, 1])
        if n1.button("Précédent", disabled=pg <= 1, icon=":material/chevron_left:", key="vlib_prev"):
            st.session_state["vlib_page"] = pg - 1
            st.rerun()
        if n3.button("Suivant", disabled=pg >= pages, icon=":material/chevron_right:", icon_position="right", key="vlib_next"):
            st.session_state["vlib_page"] = pg + 1
            st.rerun()


# ================================================================== PUBLICITÉ (méthode claude-ads, MIT)
# Une vue d'ensemble, puis une page par plateforme (Meta, Google Ads ; TikTok… plus tard). Les décisions et propositions sont
# calculées par flugia_tracking/pubs_*.py avec garde-fous ; une action n'est appliquée qu'après validation ici.
PUB_STAGE = "Publicité"
PUB_LOGO = {"meta": "campaign", "google": "travel_explore"}


def _pubs():
    from flugia_tracking import pubs

    return pubs


def _peng():
    from flugia_tracking import pubs_engine

    return pubs_engine


def _patelier():
    from flugia_tracking import pubs_atelier

    return pubs_atelier


@st.cache_data(ttl=60, show_spinner=False)
def load_pub(db_url: str) -> dict:
    """Dernier rapport, actions et réglages de chaque plateforme."""
    from flugia_tracking.db import DB

    P = _pubs()
    out = {"rapports": {}, "actions": [], "reglages": {k: dict(P.platform(k).DEFAULTS) for k in P.PLATFORMS}, "audits": {},
           "atelier": [], "params": {}, "verifications": {}, "recos": {}}
    try:
        db = DB(db_url, read_only=True)
    except Exception:  # noqa: BLE001
        return out
    try:
        try:
            out["rapports"] = {k: P.latest_report(db, k) for k in P.PLATFORMS}
            out["actions"] = P.actions(db)
        except Exception:  # noqa: BLE001  (tables pas encore créées)
            db.conn.rollback()
        out["reglages"] = {k: P.settings(db, k) for k in P.PLATFORMS}
        try:  # atelier et audits complets (table ui_pubs_atelier)
            out["audits"] = {k: (P.works(db, "audit", k, limit=1) or [None])[0] for k in P.PLATFORMS}
            out["atelier"] = [w for w in P.works(db, limit=200) if w["outil"] not in ("audit", "verification")]
            out["verifications"] = {k: (P.works(db, "verification", k, limit=1) or [None])[0] for k in P.PLATFORMS}
        except Exception:  # noqa: BLE001
            db.conn.rollback()
        from flugia_tracking import pubs_reco

        out["recos"] = pubs_reco.all_states(db)
        out["params"] = {k: P.param(db, k) for k in ("pubs.atelier.marque", "pubs.atelier.images.fournisseur",
                                                     "pubs.atelier.images.modele")}
        return out
    finally:
        db.close()


def pub_write(action):
    try:
        db = _write_db()
        try:
            _pubs().init(db)
            res = action(db)
            return True if res is None else res
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001
        fl_issue("Le changement n'a pas pu être enregistré", "Rien n'a été modifié sur les comptes publicitaires.",
                 "Vérifiez les tables ui_pubs_* et les droits d'écriture de la base.", e)
        return False
    finally:
        load_pub.clear()


@st.cache_data(show_spinner=False)
def pub_demo(key: str) -> dict:
    mod = _pubs().platform(key)
    a = mod.analyze(mod.demo_raw(), mod.DEMO_SETTINGS)
    if hasattr(mod, "demo_classifier"):
        mod.enrich(a, classifier=mod.demo_classifier)
    return a


def pub_state(key: str) -> tuple[dict, dict | None, list, bool, str | None]:
    """(analyse, synthèse, actions de la plateforme, exemple ?, erreur du dernier rapport)."""
    data = load_pub(DB_URL)
    rep = data["rapports"].get(key)
    acts = [x for x in data["actions"] if x.get("source") == key]
    if rep and rep.get("analyse"):
        return rep["analyse"], rep.get("synthese"), acts, False, rep.get("erreur")
    return pub_demo(key), None, [], True, None


def pub_launch(mode: str, key: str) -> None:
    """Applique les actions validées ou refait le rapport : ici si l'accès à la plateforme est dans les secrets de
    l'interface, sinon par le workflow publicite.yml."""
    P = _pubs()
    mod = P.platform(key)
    client = mod.client_from_env(_secret)
    if client is not None:
        def job(j):
            if mode == "appliquer":
                return bg_write(lambda db: P.apply_validated(db, key, client, log=j.log))
            if mode == "verifier":
                return bg_write(lambda db: P.check_access(db, key, client, log=j.log))
            j.set_progress(0, "Connexion au compte")
            return bg_write(lambda db: P.run_report(db, key, client, _anthropic_key(), log=j.log, progress=j.set_progress))
        start_job(f"pub_{mode}_{key}", f"{mod.LABEL} : " + PUB_MODE_LABEL[mode], job,
                  page=PG_PUB_SET if mode == "verifier" else PUB_PAGES[key], refresh=(load_pub,))
        return
    try:
        sent = P.dispatch(_secret("GITHUB_DISPATCH_TOKEN"), _secret("GITHUB_REPOSITORY") or "pierrevansteen/FLUGIA",
                          _secret("GITHUB_REF") or "claude/laughing-bell-bxh91i", mode, key)
    except Exception as e:  # noqa: BLE001
        fl_issue("Le lancement n'a pas abouti", "Rien n'est en cours.", "Réessayez dans un instant.", e)
        return
    st.session_state["pub_flash"] = (
        (f"{mod.LABEL} : actions envoyées, appliquées puis vérifiées d'ici une à deux minutes." if mode == "appliquer" else
         f"{mod.LABEL} : test d'écriture lancé, résultat d'ici une à deux minutes." if mode == "verifier" else
         f"{mod.LABEL} : rapport demandé, prêt d'ici deux à trois minutes.") if sent else
        "Pour lancer maintenant : GitHub › Actions › « Publicité (Meta, Google Ads) » › Run workflow (ou ajoutez le secret "
        "GITHUB_DISPATCH_TOKEN). Sinon, le passage automatique de 6h40 s'en chargera.")


PUB_MODE_LABEL = {"appliquer": "application des actions", "rapport": "rapport", "verifier": "test d'écriture"}


def pub_money(v, cur: str = "EUR") -> str:
    return "—" if v is None else f"{brand.num(v, 2)} {'€' if cur == 'EUR' else cur}"


def pub_chip(text: str, color: str) -> str:
    return f'<span class="fl-chip" style="--c:{color}">{esc(text)}</span>'


def pub_decision(mod, d: str) -> str:
    lbl, color = mod.DECISIONS.get(d, (d, "#6B7280"))
    return pub_chip(lbl, color)


PUB_STATUS_COLOR = {"proposee": "#B87700", "validee": "#008CFC", "appliquee": "#0A7D1E", "refusee": "#6B7280", "erreur": "#C62F30",
                    "annulee": "#7A3FD1"}


def pub_status_chip(s: str) -> str:
    return pub_chip(_pubs().STATUTS.get(s, s), PUB_STATUS_COLOR.get(s, "#6B7280"))


def pub_flash():
    if st.session_state.get("pub_flash"):
        st.toast(st.session_state.pop("pub_flash"), icon=":material/campaign:")


def pub_budget_line(a: dict, cur: str) -> str:
    for k, div in (("daily_budget", 100), ("amount_micros", 1_000_000)):
        if k in (a.get("apres") or {}):
            return (f"Budget quotidien : {pub_money((a['avant'].get(k) or 0) / div, cur)} → "
                    f"{pub_money((a['apres'].get(k) or 0) / div, cur)}")
    return ""


def pub_action_card(key: str, a: dict, cur: str, demo: bool, show_platform: bool = False) -> None:
    P = _pubs()
    mod = P.platform(key)
    why = a.get("raison") or {}
    with st.container(border=True):
        plat = f"{pub_chip(mod.LABEL, '#4361EE')} " if show_platform else ""
        st.markdown(f"{plat}**{esc(mod.ACTIONS.get(a['type'], a['type']))}** · {esc(a.get('cible_nom') or a.get('cible_id') or '')} &nbsp; "
                    f"{pub_status_chip(a.get('statut', 'proposee'))}", unsafe_allow_html=True)
        if line := pub_budget_line(a, cur):
            st.caption(line)
        st.write(why.get("raison") or "")
        gates = why.get("garde_fous") or []
        if gates:
            with st.expander(f"Garde-fous : {sum(g['ok'] for g in gates)}/{len(gates)} vérifiés", icon=":material/verified_user:"):
                for g in gates:
                    st.markdown(f"{'✅' if g['ok'] else '⚠️'} **{esc(g['nom'])}** · {esc(g['detail'])}")
        if a.get("statut") != "proposee":
            pub_action_followup(key, a)
            return
        c2, c1 = st.columns(2)  # Refuser à gauche, Appliquer à droite
        if demo:
            c1.button(f"Appliquer sur {mod.LABEL}", key=f"pub_demo_{key}_{a['id']}", icon=":material/check_circle:",
                      type="primary", width="stretch", disabled=True,
                      help="Exemple : lancez le premier rapport pour obtenir de vraies actions à appliquer.")
            c2.button("Refuser", key=f"pub_demo_no_{key}_{a['id']}", icon=":material/close:", width="stretch", disabled=True)
            return
        with c1.popover(f"Appliquer sur {mod.LABEL}", icon=":material/check_circle:", type="primary", use_container_width=True):
            st.caption(f"L'action sera appliquée sur {mod.LABEL}, après une dernière vérification que rien n'a changé depuis la "
                       "proposition. Vous pourrez revenir en arrière depuis l'historique.")
            if st.button("Confirmer et appliquer", key=f"pub_ok_{a['id']}", type="primary", width="stretch"):
                if pub_write(lambda db: P.decide(db, a["id"], True, viewer())):
                    pub_launch("appliquer", key)
                    st.rerun()
        if c2.button("Refuser", key=f"pub_no_{a['id']}", icon=":material/close:", width="stretch"):
            pub_write(lambda db: P.decide(db, a["id"], False, viewer()))
            st.rerun()


def pub_action_followup(key: str, a: dict) -> None:
    """Ce qui se passe après « Appliquer » : en cours de modification, modifié (et relu sur la plateforme), ou échec."""
    P = _pubs()
    mod = P.platform(key)
    res = a.get("resultat") or {}
    s = a.get("statut")
    if s == "validee":
        st.caption(f"{mod.LABEL} applique la modification : comptez une à deux minutes.")
    elif s == "appliquee":
        st.caption(f"Modification faite sur {mod.LABEL}" + (" et vérifiée : la plateforme affiche bien le nouvel état." if res.get("verifie")
                                                       else ".") + " Retour arrière possible depuis Historique et réglages.")
    elif s == "erreur":
        st.markdown(f"<span style='color:#C62F30;font-size:.85rem'>{esc(short(a.get('erreur') or 'Erreur inconnue.', 300))}</span>",
                    unsafe_allow_html=True)
        if st.button("Réessayer", key=f"pub_retry_{a['id']}", icon=":material/replay:"):
            pub_write(lambda db: P.retry(db, a["id"]))
            pub_launch("appliquer", key)
            st.rerun()


def pub_recent_decided(acts: list, hours: int = 24) -> list:
    """Actions approuvées récemment (en cours, faites ou en échec), pour les laisser visibles après le clic."""
    lim = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=hours)
    out = []
    for x in acts:
        if x["statut"] not in ("validee", "appliquee", "erreur"):
            continue
        t = pd.to_datetime(x.get("decide_le") or x.get("applique_le"), utc=True, errors="coerce")
        if x["statut"] == "validee" or (t is not pd.NaT and t >= lim):
            out.append(x)
    return out


def pub_pending(key: str, a: dict, acts: list, demo: bool) -> list:
    if demo:
        return [{**p, "id": f"demo{i}", "statut": "proposee", "raison": {"raison": p["raison"], "garde_fous": p["garde_fous"]}}
                for i, p in enumerate(a["propositions"])]
    return [x for x in acts if x["statut"] == "proposee"]


def pub_kpis(a: dict, n_pending: int, label: str):
    cur, t7, t28 = a.get("devise", "EUR"), a["totaux"]["7j"], a["totaux"]["28j"]
    kpi_cards([
        {"titre": "Dépense 7 jours", "valeur": pub_money(t7["depense"], cur), "aide": f"28 jours : {pub_money(t28['depense'], cur)}"},
        {"titre": a.get("evenement_libelle") or "Conversions", "valeur": brand.num(t7["conversions"] or 0, 0),
         "aide": f"28 jours : {brand.num(t28['conversions'] or 0, 0)}"},
        {"titre": "Coût par conversion", "valeur": pub_money(t7["cpa"], cur),
         "aide": "Cible : " + (pub_money(a["seuils"]["cpa_cible"], cur) if a["seuils"].get("cpa_cible") else "à fixer")},
        {"titre": "Taux de clic", "valeur": "—" if t7["ctr"] is None else f"{brand.num(t7['ctr'], 2)} %",
         "aide": "28 jours : " + ("—" if t28["ctr"] is None else f"{brand.num(t28['ctr'], 2)} %")},
        {"titre": "Actions à valider", "valeur": str(n_pending), "aide": "jamais de suppression"},
    ], hero=True, hero_label=f"{label} · 7 derniers jours")


def _preco():
    from flugia_tracking import pubs_reco

    return pubs_reco


def reco_cta(key: str, reco: dict, demo: bool) -> None:
    """Bouton « Appliquer sur … » d'une recommandation : Claude traduit la recommandation en modifications du compte, tout est
    essayé à blanc puis appliqué et relu ; progression en direct, puis bouton grisé « Modifié »."""
    P, R = _pubs(), _preco()
    mod = P.platform(key)
    rk = R.reco_key(key, reco)
    data = load_pub(DB_URL)
    stt = data.get("recos", {}).get(rk) or {}
    jk = f"pub_reco_{rk}"
    if job := busy_job(jk):
        job_live(job.id, "Modification en cours")
        return
    statut = stt.get("statut")
    rows = [x for x in data["actions"] if (x.get("raison") or {}).get("reco") == rk]
    done = [f"{mod.ACTIONS.get(x['type'], x['type'])} · {x.get('cible_nom') or x.get('cible_id') or ''}"
            for x in rows if x.get("statut") == "appliquee"] + list(stt.get("deja_fait") or [])
    manual = [str(m) for m in stt.get("manuel") or []]

    def items(ok, todo):
        lis = "".join(f"<li>{esc(t)}</li>" for t in ok) + "".join(f'<li class="m">À faire à la main : {esc(t)}</li>' for t in todo)
        return f'<ul class="fl-reco-done">{lis}</ul>' if lis else ""

    if statut == "fait":
        st.button("Modifié", icon=":material/check_circle:", disabled=True, width="stretch", key=f"reco_ok_{rk}")
        if lst := items(done, manual):
            st.markdown(lst, unsafe_allow_html=True)
        return
    if statut == "manuel":
        st.button("À faire à la main", icon=":material/back_hand:", disabled=True, width="stretch", key=f"reco_man_{rk}")
        st.markdown(items([], manual or [stt.get("resume") or "Aucune modification automatique possible pour ce point."]),
                    unsafe_allow_html=True)
        return
    retry = statut in ("erreur", "partiel", "en_cours")
    if statut == "partiel":
        st.markdown(items(done, []), unsafe_allow_html=True)
    if retry:
        fl_issue("Modification partielle" if statut == "partiel" else "La modification n'a pas abouti",
                 "Les modifications listées au-dessus sont faites ; les autres n'ont pas été appliquées." if statut == "partiel"
                 else "Rien n'a été modifié sur le compte.", "Réessayez dans un instant.",
                 stt.get("erreur") or "La tâche s'est interrompue.", level="warn")
    label = ("Réessayer sur " if retry else "Appliquer sur ") + mod.LABEL
    if demo:
        st.button(label, icon=":material/bolt:", disabled=True, width="stretch", key=f"reco_demo_{rk}",
                  help="Disponible avec un vrai rapport.")
        return
    client = mod.client_from_env(_secret)
    if client is None:
        st.button(label, icon=":material/bolt:", disabled=True, width="stretch", key=f"reco_na_{rk}",
                  help=f"L'accès à {mod.LABEL} n'est pas disponible dans l'interface.")
        return
    with st.container(key=f"reco_cta_{rk}"), st.popover(label, icon=":material/bolt:", type="primary", width="stretch"):
        st.markdown(f"**{esc(reco.get('titre') or 'Recommandation')}**")
        st.caption(f"Claude traduit ce point en modifications de votre compte {mod.LABEL}. Chacune est d'abord essayée à blanc : "
                   "si l'une est refusée, rien n'est modifié. Les hausses de budget restent plafonnées, et chaque modification "
                   "peut être annulée depuis l'historique.")
        if st.button("Confirmer et appliquer", type="primary", icon=":material/check:", width="stretch", key=f"reco_go_{rk}"):
            by, api, cur = viewer(), _anthropic_key(), (pub_state(key)[0] or {}).get("devise", "EUR")

            def job(j):
                j.set_progress(0, "Connexion au compte")
                res = bg_write(lambda db: (P.init(db), R.run(db, key, client, reco, api, by, progress=j.set_progress, log=j.log,
                                                             devise=cur))[1])
                if res.get("statut") == "erreur":
                    raise RuntimeError(res.get("erreur") or "échec")
                return res
            start_job(jk, f"{mod.LABEL} : {short(reco.get('titre') or 'recommandation', 60)}", job, page=PUB_PAGES[key],
                      refresh=(load_pub,))
            st.rerun()


def reco_grid(key: str | None, cards: list[tuple[str, dict]], demo: bool, ncols: int = 2, title: str = "", hint: str = "") -> None:
    """Cartes de recommandations, chacune avec son bouton d'application (sans plateforme : cartes simples)."""
    if not cards:
        return
    if key is None:
        st.markdown(fl_cards([h for h, _ in cards], title=title, hint=hint), unsafe_allow_html=True)
        return
    if title or hint:
        st.markdown((f'<div class="fl-ckhead">{esc(title)} <span>{len(cards)}</span></div>' if title else "")
                    + (f'<div class="fl-ckhint">{esc(hint)}</div>' if hint else ""), unsafe_allow_html=True)
    for i in range(0, len(cards), ncols):
        cols = st.columns(ncols, gap="small")
        for c, (card, reco) in zip(cols, cards[i:i + ncols]):
            with c.container(border=True):
                st.markdown(card.replace('class="fl-check', 'class="fl-check plain', 1), unsafe_allow_html=True)
                reco_cta(key, reco, demo)


def pub_synthesis(syn: dict | None, err: str | None, key: str | None = None):
    if err:
        fl_issue("La synthèse de Claude n'a pas pu être rédigée", "Les chiffres et les actions ci-dessous restent à jour.",
                 details=err, level="warn")
    if not syn:
        return
    section("Synthèse", "Rédigée par Claude à partir des chiffres du compte.", icon="summarize")
    st.markdown(f'<div class="fl-focus">{esc(syn.get("resume", ""))}</div>', unsafe_allow_html=True)
    pts = as_items(syn.get("points"), "detail")
    if pts:
        reco_grid(key, [(fl_card(p.get("titre", ""), p.get("detail", ""),
                                 tags=[(f"Priorité {p['priorite']}", PRIO_COLOR.get(p["priorite"]))] if p.get("priorite") else []),
                         {"titre": p.get("titre", ""), "detail": p.get("detail", "")})
                        for p in sorted(pts, key=lambda p: PRIO_ORDER.get(p.get("priorite"), 9))], demo=False, ncols=3)


PRIO_COLOR = {"haute": "#C62F30", "moyenne": "#B87700", "basse": None}
PRIO_ORDER = {"haute": 0, "moyenne": 1, "basse": 2}
PUB_GRAV_COLOR = {"critical": "#C62F30", "high": "#D9480F", "medium": "#B87700", "informational": "#6B7280"}
PUB_STATUT_COLOR = {"fail": "#C62F30", "unknown": "#6B7280", "pass": "#0A7D1E", "not_applicable": "#9CA3AF"}


def pub_score_color(v) -> str:
    return "#6B7280" if v is None else "#0A7D1E" if v >= 75 else "#B87700" if v >= 50 else "#C62F30"


def pub_health_html(sc: dict | None, compact: bool = False) -> str:
    """Score de santé du moteur claude-ads : note sur 100, couverture, barres par catégorie."""
    if not sc or sc.get("note") is None:
        return ("<div style='font-size:.82rem;color:var(--muted)'>Score de santé : pas assez de données pour le calculer.</div>")
    color = pub_score_color(sc["note"])
    head = (f"<div style='display:flex;align-items:baseline;gap:10px'><span style='font-size:{'1.6' if compact else '2.4'}rem;"
            f"font-weight:800;color:{color}'>{brand.num(sc['note'], 0)}</span><span style='color:var(--muted)'>/ 100</span>"
            f"<span style='font-size:.78rem;color:var(--muted)'>{esc(sc.get('statut_libelle') or '')} · couverture "
            f"{brand.num(sc.get('couverture') or 0, 0)} %</span></div>")
    bars = []
    for c in sc.get("categories") or []:
        n = c.get("note")
        w = 0 if n is None else max(2, min(100, n))
        bars.append(f"<div style='font-size:.76rem;margin-top:6px'><div style='display:flex;justify-content:space-between'>"
                    f"<span>{esc(c['categorie'])} <span style='color:var(--muted)'>· poids {brand.num(c['poids'], 0)}</span></span>"
                    f"<b style='color:{pub_score_color(n)}'>{'—' if n is None else brand.num(n, 0)}</b></div>"
                    f"<div style='height:6px;border-radius:4px;background:var(--soft);overflow:hidden'><div style='height:6px;width:{w}%;"
                    f"background:{pub_score_color(n)}'></div></div>"
                    + ("" if compact else f"<span style='color:var(--muted)'>{c['conformes']} conforme(s), {c['a_corriger']} à corriger, "
                                          f"{c['inconnus']} sans information</span>") + "</div>")
    return f"<div>{head}{''.join(bars)}</div>"


PUB_GRAV_ORDER = {"critical": 0, "high": 1, "medium": 2, "informational": 3}


def pub_check_card(c: dict) -> str:
    """Carte d'un contrôle : gravité, titre, explication, catégorie (le statut est donné par le titre du groupe)."""
    E = _peng()
    grav = c.get("gravite")
    sev = (f'<span class="sev {esc(grav)}">Gravité {esc(E.GRAVITE.get(grav, grav))}</span>') if grav else ""
    cat = E.CATEGORIES.get(c.get("categorie"), c.get("categorie") or "") if c.get("categorie") else ""
    return (f'<div class="fl-check"><div class="top">{sev}'
            f'<span class="id">{esc(c.get("id", ""))}</span></div><div class="ttl">{esc(c.get("titre", ""))}</div>'
            f'<p>{esc(pub_check_detail(c.get("detail", "")))}</p>' + (f'<div class="cat">{esc(cat)}</div>' if cat else "") + "</div>")


def pub_check_reco(c: dict) -> dict:
    return {"id": c.get("id", ""), "titre": c.get("titre", ""), "detail": pub_check_detail(c.get("detail", ""))}


def pub_check_detail(d: str) -> str:
    """Retire le préfixe « Information manquante : » et la mention « Le contrôle n'est pas noté. », déjà portés par le groupe."""
    d = re.sub(r"^\s*information manquante\s*:\s*", "", d or "", flags=re.I).replace(" Le contrôle n'est pas noté.", "")
    return d[:1].upper() + d[1:]


def pub_check_group(title: str, items: list, hint: str = "") -> str:
    items = sorted(items, key=lambda c: PUB_GRAV_ORDER.get(c.get("gravite"), 9))
    head = (f'<div class="fl-ckhead">{esc(title)} <span>{len(items)}</span></div>' if title else "") + \
        (f'<div class="fl-ckhint">{esc(hint)}</div>' if hint else "")
    return f'{head}<div class="fl-ckgrid">{"".join(pub_check_card(c) for c in items)}</div>'


def pub_checks(a: dict, source: str, key: str | None = None, demo: bool = True):
    """Contrôles notés par le moteur claude-ads (à corriger, information manquante, conformes) et contrôles complémentaires."""
    allc = a.get("controles", [])
    scored = [c for c in allc if not c.get("hors_score")]
    extra = [c for c in allc if c.get("hors_score") and not c["ok"]]
    section("Score de santé", f"Calculé par le moteur claude-ads sur les contrôles notés {source} ; les autres contrôles n'entrent pas "
            "dans la note.", icon="health_and_safety")
    left, right = st.columns([1.1, 2], gap="large")
    with left.container(border=True):
        st.markdown(pub_health_html(a.get("score")), unsafe_allow_html=True)
    with right:
        bad = [c for c in scored if c.get("statut") == "fail"]
        unk = [c for c in scored if c.get("statut") == "unknown"]
        ok = [c for c in scored if c.get("statut") in ("pass", "not_applicable")]
        if bad:
            reco_grid(key, [(pub_check_card(c), pub_check_reco(c)) for c in sorted(bad, key=lambda c: PUB_GRAV_ORDER.get(c.get("gravite"), 9))],
                      demo, title="À corriger")
        if unk:
            st.markdown(pub_check_group("Information manquante", unk,
                                        "Déclarez ces points dans Historique et réglages, ou donnez l'accès qui manque."),
                        unsafe_allow_html=True)
        if ok:
            with st.expander(f"{len(ok)} contrôle(s) conforme(s)", icon=":material/check_circle:"):
                for c in ok:
                    st.markdown(f"✅ **{c['id']}** · {esc(c['titre'])} · {esc(c['detail'])}")
        if not scored:
            empty("Aucun contrôle noté pour l'instant.")
    if extra:
        st.markdown("**Contrôles complémentaires** <span style='color:var(--muted);font-size:.8rem'>(hors score)</span>",
                    unsafe_allow_html=True)
        reco_grid(key, [(pub_check_card(c), pub_check_reco(c)) for c in sorted(extra, key=lambda c: PUB_GRAV_ORDER.get(c.get("gravite"), 9))],
                  demo, ncols=3)
    warns = a.get("avertissements") or []
    if warns:
        labels = getattr(_pubs().platform(a.get("plateforme") or ("google" if "customer_id" in a else "meta")), "EXTRA_LABELS", {})
        names = [labels.get(w.split(" : ", 1)[0], w.split(" : ", 1)[0]) for w in warns]
        fl_issue(f"{len(warns)} donnée{'s' if len(warns) > 1 else ''} non lue{'s' if len(warns) > 1 else ''} : " + ", ".join(dict.fromkeys(names)),
                 "Le reste du rapport est complet ; les contrôles qui en dépendent sont marqués « information manquante ».",
                 "Rien à faire de votre côté : la lecture sera retentée au prochain rapport.", warns, level="warn")


def pub_in_progress(key: str, acts: list, cur: str):
    """Actions validées pas encore confirmées, et échecs récents : ce qui s'est passé après « Valider »."""
    P = _pubs()
    mod = P.platform(key)
    wait = [x for x in acts if x["statut"] == "validee"]
    fail = [x for x in acts if x["statut"] == "erreur"][:5]
    done = [x for x in acts if x["statut"] == "appliquee"][:5]
    if not (wait or fail or done):
        return
    section("Suivi des actions validées", "Chaque action est d'abord testée à blanc par la plateforme, puis appliquée, puis relue : "
            "« vérifié » veut dire que la plateforme affiche bien le nouvel état.", icon="published_with_changes")
    cards = []
    for x in wait + fail + done:
        res = x.get("resultat") or {}
        tag = (("Modifié · vérifié", "#0A7D1E") if x["statut"] == "appliquee" and res.get("verifie") else
               (P.STATUTS.get(x["statut"], x["statut"]), PUB_STATUS_COLOR.get(x["statut"], "#6B7280")))
        cards.append(fl_card(mod.ACTIONS.get(x["type"], x["type"]), tags=[tag],
                             kv=[("Élément", x.get("cible_nom") or x["cible_id"]), ("Changement", pub_budget_line(x, cur))],
                             body=(short(x["erreur"], 300) if x.get("erreur") else
                                   "Modification en cours (une à deux minutes)." if x["statut"] == "validee" else "")))
    st.markdown(fl_cards(cards), unsafe_allow_html=True)
    if fail:
        if st.button("Réessayer les actions en échec", icon=":material/replay:", key=f"pub_retry_all_{key}"):
            for x in fail:
                pub_write(lambda db, i=x["id"]: P.retry(db, i))
            pub_launch("appliquer", key)
            st.rerun()


def pub_platform_page(key: str):
    P = _pubs()
    mod = P.platform(key)
    page_header(PUB_STAGE, mod.LABEL, {"meta": "Quelles pubs Facebook et Instagram couper, lesquelles pousser, et quoi tester ensuite ?",
                                       "google": "Quels budgets monter, quels mots-clés couper, quelles recherches exclure ?"}[key],
                sup="Rapport du matin", cta=(PG_PUB_HOME, "Vue d'ensemble", ":material/dashboard:"))
    pub_flash()
    for mode in ("rapport", "appliquer"):
        job_error(f"pub_{mode}_{key}")
        if (j := busy_job(f"pub_{mode}_{key}")) is not None:
            job_live(j.id, f"{mod.LABEL} : " + ("rapport en cours" if mode == "rapport" else "application des actions"))
    a, syn, acts, demo, err = pub_state(key)
    cur = a.get("devise", "EUR")
    if demo:
        d_l, d_r = st.columns([4, 1.3], vertical_alignment="center")
        d_l.markdown(f'<div class="fl-focus"><b>Exemple sur un compte fictif.</b> Aucun rapport {esc(mod.LABEL)} pour l\'instant : '
                     'les actions à valider apparaîtront avec le premier vrai rapport.</div>', unsafe_allow_html=True)
        if d_r.button("Lancer le premier rapport", icon=":material/play_arrow:", type="primary", width="stretch",
                      key=f"pub_first_{key}", disabled=busy_job(f"pub_rapport_{key}") is not None):
            pub_launch("rapport", key)
            st.rerun()
    head_l, head_r = st.columns([4, 1.3], vertical_alignment="center")
    when = pd.to_datetime(a["genere_le"], utc=True).tz_convert("Europe/Brussels")
    head_l.caption(f"{esc(a['compte'].get('name') or 'Compte publicitaire')} · analyse du {brand.day(when.date(), True)} à {when:%H:%M}"
                   + (f" · conversion suivie : {esc(a['evenement_libelle'])}" if key == "meta" else ""))
    if head_r.button("Refaire le rapport", icon=":material/refresh:", width="stretch", key=f"pub_redo_{key}",
                     disabled=busy_job(f"pub_rapport_{key}") is not None):
        pub_launch("rapport", key)
        st.rerun()
    pending = pub_pending(key, a, acts, demo)
    pub_kpis(a, len(pending), mod.LABEL)
    pub_synthesis(syn, err, key)

    section("Actions à valider", "Calculées par les règles de claude-ads : une action n'est proposée que si ses cinq garde-fous passent.",
            icon="task_alt")
    if not pending:
        empty("Rien à valider aujourd'hui." + ("" if a["seuils"].get("cpa_cible") else
                                                " Fixez un coût par conversion cible dans les réglages pour recevoir des propositions."))
    for row in range(0, len(pending), 2):
        cols = st.columns(2, gap="medium")
        for c, p in zip(cols, pending[row:row + 2]):
            with c:
                pub_action_card(key, p, cur, demo)
    pub_in_progress(key, acts, cur)
    pub_checks(a, mod.LABEL, key, demo)
    (pub_meta_detail if key == "meta" else pub_google_detail)(mod, a, syn, cur)


def pub_metric_table(r: dict, cur: str, extra=()) -> str:
    """Petit tableau 7 jours / 28 jours : dépense, conversions, coût par conversion, taux de clic (+ lignes propres à la plateforme)."""
    w7, w28 = r["7j"], r["28j"]
    pct = lambda v: "—" if v is None else f"{brand.num(v, 2)} %"
    rows = [("Dépense", pub_money(w7["depense"], cur), pub_money(w28["depense"], cur)),
            ("Conversions", brand.num(w7["conversions"] or 0, 0), brand.num(w28["conversions"] or 0, 0)),
            ("Coût / conversion", pub_money(w7["cpa"], cur), pub_money(w28["cpa"], cur)),
            ("Taux de clic", pct(w7["ctr"]), pct(w28["ctr"]))] + list(extra)
    body = "".join(f"<tr><th>{esc(k)}</th><td>{esc(a)}</td><td>{esc(b)}</td></tr>" for k, a, b in rows)
    return f'<table class="fl-mt"><thead><tr><th></th><th>7 jours</th><th>28 jours</th></tr></thead><tbody>{body}</tbody></table>'


def pub_row_card(mod, r: dict, cur: str, sub: str, extra=()) -> str:
    lbl, color = mod.DECISIONS.get(r["decision"], (r["decision"], "#6B7280"))
    return (f'<div class="fl-ad"><div class="l"><div class="top"><span class="tag" style="--c:{color}">{esc(lbl)}</span></div>'
            f'<div class="ttl">{esc(r.get("nom") or "")}</div>' + (f'<div class="sub">{esc(sub)}</div>' if sub else "")
            + f'<p>{esc(r.get("pourquoi") or "")}</p></div><div class="r">{pub_metric_table(r, cur, extra)}</div></div>')


def pub_rows(mod, rows: list, cur: str, key: str, order: list, sub, extra=lambda r: (), group=None):
    """Lignes (pubs, campagnes, mots-clés) en cartes, regroupées par campagne si `group` est donné, avec filtres."""
    labels = [mod.DECISIONS[k][0] for k in order if k in mod.DECISIONS]
    camps = sorted({group(r) or "Sans campagne" for r in rows}) if group else []
    if group and len(camps) > 1:
        f1, f2 = st.columns([2.2, 1], vertical_alignment="bottom")
        filt = f1.segmented_control("Décision", ["Tout"] + labels, default="Tout", key=f"pub_filter_{key}")
        camp = f2.selectbox("Campagne", ["Toutes les campagnes"] + camps, key=f"pub_camp_{key}")
    else:
        filt = st.segmented_control("Décision", ["Tout"] + labels, default="Tout", key=f"pub_filter_{key}",
                                    label_visibility="collapsed")
        camp = "Toutes les campagnes"
    idx = {k: i for i, k in enumerate(order)}
    keep = [r for r in rows if (not filt or filt == "Tout" or mod.DECISIONS.get(r["decision"], ("",))[0] == filt)
            and (camp == "Toutes les campagnes" or (group(r) or "Sans campagne") == camp)]
    if not keep:
        empty("Rien dans cette catégorie.")
        return
    srt = lambda rs: sorted(rs, key=lambda r: (idx.get(r["decision"], 9), -r["7j"]["depense"]))
    if not group:
        st.markdown("".join(pub_row_card(mod, r, cur, sub(r), extra(r)) for r in srt(keep)), unsafe_allow_html=True)
        return
    from collections import defaultdict

    by = defaultdict(list)
    for r in keep:
        by[group(r) or "Sans campagne"].append(r)
    for name, rs in sorted(by.items(), key=lambda kv: -sum(r["7j"]["depense"] or 0 for r in kv[1])):
        dep = sum(r["7j"]["depense"] or 0 for r in rs)
        conv = sum(r["7j"]["conversions"] or 0 for r in rs)
        n_cut = sum(1 for r in rs if r["decision"] in ("couper", "renouveler"))
        st.markdown(f'<div class="fl-adgroup"><div><b>{esc(name)}</b><span>{len(rs)} {"élément" if len(rs) == 1 else "éléments"}'
                    f'{f" · {n_cut} à traiter" if n_cut else ""}</span></div>'
                    f'<span class="k">7 jours : {esc(pub_money(dep, cur))} · {brand.num(conv, 0)} conversion{"s" if conv != 1 else ""}</span></div>'
                    + "".join(pub_row_card(mod, r, cur, sub(r), extra(r)) for r in srt(rs)), unsafe_allow_html=True)


def pub_meta_detail(mod, a: dict, syn: dict | None, cur: str):
    section("Toutes les pubs", "Décision par pub, 7 jours comparés à 28 jours.", icon="table_rows")
    freq = lambda w: "—" if w.get("frequence") is None else brand.num(w["frequence"], 1)
    pub_rows(mod, a["lignes"], cur, "meta", ["couper", "renouveler", "pousser", "surveiller", "garder", "attendre"],
             lambda r: f"Ensemble : {r.get('ensemble') or '—'}" + (" · en pause" if r["statut"] != "ACTIVE" else ""),
             lambda r: [("Fréquence", freq(r["7j"]), freq(r["28j"]))], group=lambda r: r.get("campagne"))
    section("Nouvelle série à tester", "Proposée par Claude à partir de ce qui marche et de ce qui s'use.", icon="auto_awesome")
    serie = as_items((syn or {}).get("serie"), "angle")
    if not serie:
        empty("La nouvelle série apparaît avec le rapport rédigé par Claude (clé ANTHROPIC_API_KEY dans les secrets GitHub).")
    for row in range(0, len(serie), 2):
        cols = st.columns(2, gap="medium")
        for c, s in zip(cols, serie[row:row + 2]):
            with c.container(border=True):
                st.markdown(f'{pub_chip(s.get("format", ""), "#7A3FD1")} **{esc(s.get("angle", ""))}**', unsafe_allow_html=True)
                st.markdown(f"> {esc(s.get('accroche', ''))}")
                st.write(s.get("texte", ""))
                st.caption(f"Titre : {s.get('titre', '')} · Bouton : {s.get('cta', '')}")
                st.caption(f"À l'écran : {s.get('visuel', '')}")
                st.caption(f"Pourquoi : {s.get('pourquoi', '')}")


GADS_MATCH = {"EXACT": "exacte", "PHRASE": "expression", "BROAD": "large"}
GADS_LABELS = {"SEARCH": "Search", "PERFORMANCE_MAX": "Performance Max", "DISPLAY": "Display", "VIDEO": "Vidéo", "DEMAND_GEN": "Demand Gen",
               "SHOPPING": "Shopping", "MAXIMIZE_CONVERSIONS": "Maximiser les conversions", "TARGET_CPA": "CPA cible",
               "MAXIMIZE_CONVERSION_VALUE": "Maximiser la valeur", "TARGET_ROAS": "ROAS cible", "TARGET_SPEND": "Maximiser les clics",
               "MANUAL_CPC": "CPC manuel", "TARGET_IMPRESSION_SHARE": "Part d'impressions cible"}


def pub_google_detail(mod, a: dict, syn: dict | None, cur: str):
    camps = [r for r in a["lignes"] if r["type_ligne"] == "campagne"]
    kws = [r for r in a["lignes"] if r["type_ligne"] == "mot_cle"]
    order = ["couper", "pousser", "surveiller", "garder", "attendre"]
    section("Campagnes", "Part d'impressions perdue faute de budget ou au classement (7 jours) : au-delà de 20 %, la campagne est limitée.",
            icon="table_rows")

    def is_line(r):
        w, w28 = r["7j"], r["28j"]
        if w.get("perte_budget") is None:
            return []
        p_ = lambda v: "—" if v is None else f"{brand.num((v or 0) * 100, 0)} %"
        return [("Perdu (budget)", p_(w.get("perte_budget")), p_(w28.get("perte_budget"))),
                ("Perdu (classement)", p_(w.get("perte_rang")), p_(w28.get("perte_rang")))]
    pub_rows(mod, camps, cur, "google_camp", order,
             lambda r: " · ".join(filter(None, [GADS_LABELS.get(r.get("canal"), r.get("canal")), GADS_LABELS.get(r.get("enchere"), r.get("enchere")),
                                                f"budget {pub_money(r['budget'], cur)} / jour" if r.get("budget") else "",
                                                "en pause" if r["statut"] != "ENABLED" else ""])), is_line)
    section("Mots-clés", "Décision par mot-clé : coût par conversion sur 28 jours confirmé sur 7 jours.", icon="key")
    pub_rows(mod, kws, cur, "google_kw", order,
             lambda r: f"Groupe : {r.get('groupe') or '—'} · correspondance {GADS_MATCH.get(r.get('correspondance'), (r.get('correspondance') or '').lower())}"
                       + (f" · qualité {brand.num(r['qs'], 0)}/10" if r.get("qs") else "") + (" · en pause" if r["statut"] != "ENABLED" else ""),
             group=lambda r: r.get("campagne"))
    tm = a.get("termes") or {}
    section("Termes de recherche sans conversion", f"28 jours : {pub_money(tm.get('sans_conversion'), cur)} sur "
            f"{pub_money(tm.get('depense'), cur)} dépensés sans conversion. Les mots qui gaspillent sur plusieurs requêtes sont "
            "repérés (n-grammes claude-ads), puis chaque exclusion est vérifiée pour ne bloquer aucun de vos mots-clés.",
            icon="search_off")
    ng = [x for x in (a.get("ngrammes") or {}).get("top_wasted_ngrams") or [] if x.get("term_count", 0) >= 2]
    if ng:
        st.markdown("**Mots qui gaspillent sur plusieurs requêtes**")
        fl_table(pd.DataFrame([{"Mot ou expression": x["ngram"], "Requêtes": x["term_count"], "Dépense": x["spend"],
                                    "Dont sans conversion": x["zero_conv_spend"], "Clics": x["clicks"], "Conversions": x["conversions"]}
                                   for x in ng[:15]]),
                     hide_index=True, width="stretch",
                     column_config={"Dépense": st.column_config.NumberColumn(format="%.2f €"),
                                    "Dont sans conversion": st.column_config.NumberColumn(format="%.2f €")})
    cands = tm.get("candidats") or []
    st.markdown("**Exclusions proposées**")
    if not cands:
        empty("Aucun mot ni terme coûteux sans conversion (ou volume encore trop faible pour juger).")
    cards = []
    for c in cands[:25]:
        verdict = (None if c.get("pertinent") is None else
                   ("Pertinent : gardé", "#0A7D1E") if c["pertinent"] else ("Hors sujet : exclusion proposée", "#B87700"))
        kind = ((f"Mot présent dans {c.get('requetes', 0)} requêtes", "#7A3FD1") if c.get("type_cand") == "ngramme"
                else ("Terme exact", "#4361EE"))
        where = c.get("campagne") or ""
        if c.get("groupe"):
            where += f" › {c['groupe']}"
        cards.append(fl_card(f"« {c['terme']} »", tags=[t for t in (verdict, kind) if t],
                             kv=[("Dépense", pub_money(c["depense"], cur)), ("Clics", brand.num(c["clics"], 0)), ("Où", where),
                                 ("Exemples", ", ".join((c.get("exemples") or [])[:4]))],
                             body=c.get("raison_tri") or ""))
    if cards:
        st.markdown(fl_cards(cards), unsafe_allow_html=True)
    if tm.get("ecartes"):
        with st.expander(f"{len(tm['ecartes'])} exclusion(s) écartée(s) par le garde-fou", icon=":material/shield:"):
            for x in tm["ecartes"]:
                st.markdown(f"**« {esc(x['terme'])} »** · {esc(x.get('campagne') or '')} · {esc(x['raison'])}")

    ab = a.get("auto_blocage") or {}
    section("Négatifs qui bloquent vos propres mots-clés", "Détection complète claude-ads : négatifs de groupe, de campagne et listes "
            "partagées, avec leur type de correspondance.", icon="block")
    if ab.get("abstained"):
        empty(f"Vérification impossible : {ab.get('abstain_reason') or 'données incomplètes'}.")
    elif not ab.get("conflicts"):
        empty(f"Aucun conflit : {ab.get('negative_count', 0)} négatif(s) vérifié(s) contre {ab.get('positive_count', 0)} mot(s)-clé(s).")
    cards = []
    for c in ab.get("conflicts") or []:
        lvl = {"ad_group": "groupe d'annonces", "campaign": "campagne", "shared_list": "liste partagée"}.get(c.get("scope"), c.get("scope"))
        where = (c.get("campaign_name") or "") + (f" › {c['ad_group_name']}" if c.get("ad_group_name") else "")
        mt = {"phrase": "expression", "exact": "exact", "broad": "large"}.get(str(c.get("negative_match_type") or "").lower(),
                                                                                c.get("negative_match_type") or "—")
        cards.append(fl_card(title_html=f"« {esc(c['negative_keyword'])} » bloque « {esc(c['positive_keyword'])} »",
                             tags=[("Bloque un mot-clé actif", "#C62F30")],
                             kv=[("Négatif", f"{c['negative_keyword']} (correspondance {mt})"), ("Niveau", lvl),
                                 ("Mot-clé bloqué", c["positive_keyword"]), ("Où", where)],
                             todo=("À corriger à la main dans Google Ads : cette liste partagée sert aussi à d'autres campagnes."
                                   if c.get("scope") == "shared_list" else "")))
    if cards:
        st.markdown(fl_cards(cards), unsafe_allow_html=True)

    pm = a.get("pmax")
    section("Performance Max", "Répartition de la dépense par canal : Display, YouTube et partenaires sans résultat sont signalés.",
            icon="hub")
    if not pm or not pm.get("channels"):
        empty("Pas de campagne Performance Max (ou détail par canal indisponible).")
    else:
        bl = pm.get("non_search_shopping_bleed") or {}
        if bl.get("flagged"):
            st.markdown(f"{pub_chip('fuite', '#C62F30')} {brand.num(bl.get('spend_share_pct') or 0, 0)} % de la dépense Performance Max "
                        f"part en Display, YouTube ou partenaires ({pub_money(bl.get('spend'), cur)}, "
                        f"{brand.num(bl.get('conversions') or 0, 0)} conversions).", unsafe_allow_html=True)
        fl_table(pd.DataFrame([{"Canal": x.get("channel"), "Dépense": x.get("spend"), "Part (%)": x.get("spend_share_pct"),
                                    "Conversions": x.get("conversions"), "Valeur": x.get("conversion_value")} for x in pm["channels"]]),
                     hide_index=True, width="stretch", column_config={"Dépense": st.column_config.NumberColumn(format="%.2f €")})

    sh = a.get("shopping")
    section("Shopping et produits", "Produits qui coûtent sans vendre, produits sans impression, produits refusés.", icon="shopping_bag")
    if not sh or not sh.get("product_count"):
        empty("Pas de campagne Shopping ni de flux produits (normal pour une offre SaaS).")
    else:
        kpi_cards([{"titre": "Produits", "valeur": str(sh["product_count"])},
                   {"titre": "Coûtent sans vendre", "valeur": str(sh.get("bleeder_count", 0)),
                    "aide": f"{brand.num(sh.get('bleeder_spend_share_pct') or 0, 0)} % de la dépense"},
                   {"titre": "Sans impression", "valeur": str(sh.get("zombie_count", 0))},
                   {"titre": "Refusés", "valeur": str(sh.get("disapproved_count", 0))}])
        for x in (sh.get("bleeder_skus") or [])[:10]:
            st.markdown(f"**{esc(str(x.get('title') or x.get('product_id')))}** · {pub_money(x.get('spend'), cur)}, "
                        f"{brand.num(x.get('clicks') or 0, 0)} clics, 0 conversion")
    pub_full_audit("google", a)

    section("Nouvelles annonces à tester", "Annonces responsives proposées par Claude : titres de 30 caractères, descriptions de 90.",
            icon="auto_awesome")
    serie = as_items((syn or {}).get("serie"), "angle")
    if not serie:
        empty("Les nouvelles annonces apparaissent avec le rapport rédigé par Claude (clé ANTHROPIC_API_KEY dans les secrets GitHub).")
    for row in range(0, len(serie), 2):
        cols = st.columns(2, gap="medium")
        for c, s in zip(cols, serie[row:row + 2]):
            with c.container(border=True):
                st.markdown(f'{pub_chip(s.get("campagne") or "Annonce", "#7A3FD1")} **{esc(s.get("angle", ""))}**', unsafe_allow_html=True)
                st.markdown("**Titres**  \n" + "  \n".join(f"{esc(t_)} <span style='color:{'#C62F30' if len(t_) > 30 else 'var(--muted)'};"
                                                             f"font-size:.75rem'>{len(t_)}</span>" for t_ in s.get("titres") or []),
                            unsafe_allow_html=True)
                st.markdown("**Descriptions**  \n" + "  \n".join(f"{esc(d_)} <span style='color:{'#C62F30' if len(d_) > 90 else 'var(--muted)'};"
                                                                   f"font-size:.75rem'>{len(d_)}</span>" for d_ in s.get("descriptions") or []),
                            unsafe_allow_html=True)
                if s.get("mots_cles"):
                    st.caption("Mots-clés à ajouter : " + ", ".join(s["mots_cles"]))
                st.caption(f"Pourquoi : {s.get('pourquoi', '')}")


def pub_full_audit(key: str, a: dict):
    """Audit complet : les ~90 contrôles du catalogue claude-ads évalués par Claude (hors score de santé)."""
    P = _pubs()
    mod = P.platform(key)
    section("Audit complet du compte", "Les quelque 90 contrôles du catalogue claude-ads (structure, extensions, suivi des conversions, "
            "enchères, Performance Max…), évalués par Claude chaque semaine. Il n'entre pas dans le score de santé.", icon="fact_check")
    jk = f"pub_audit_{key}"
    job_error(jk)
    if (j := busy_job(jk)) is not None:
        job_live(j.id, f"{mod.LABEL} : audit complet en cours")
    aud = load_pub(DB_URL)["audits"].get(key)
    c1, c2 = st.columns([4, 1.3], vertical_alignment="center")
    if aud:
        c1.caption(f"Dernier audit : {brand.day(pd.to_datetime(aud['cree_le'], utc=True).date(), True)}. Le suivant arrive avec le "
                   f"rapport du matin, {P.AUDIT_EVERY_DAYS} jours après.")
    else:
        c1.caption("Aucun audit pour l'instant : il est fait automatiquement une fois par semaine avec le rapport du matin.")
    if c2.button("Lancer l'audit complet", icon=":material/fact_check:", width="stretch", key=f"pub_audit_btn_{key}",
                 disabled=busy_job(jk) is not None):
        api = _anthropic_key()
        if not api:
            st.error("Clé ANTHROPIC_API_KEY absente des secrets de l'interface.", icon=":material/key_off:")
        else:
            def job(j):
                j.log("Claude évalue le catalogue de contrôles")
                res = mod.full_audit(a, api)
                return bg_write(lambda db: (P.init(db), P.save_work(db, "audit", f"Audit complet {mod.LABEL}", {"score": a.get("score")},
                                                                   res, source=key, auteur=None)))
            start_job(jk, f"{mod.LABEL} : audit complet", job, page=PUB_PAGES[key], refresh=(load_pub,))
            st.rerun()
    res = (aud or {}).get("resultat")
    if not res:
        return
    cnt = res.get("compte") or {}
    kpi_cards([{"titre": "À corriger", "valeur": str(cnt.get("a_corriger", 0))}, {"titre": "Conformes", "valeur": str(cnt.get("conforme", 0))},
               {"titre": "Sans information", "valeur": str(cnt.get("inconnu", 0))}, {"titre": "Sans objet", "valeur": str(cnt.get("sans_objet", 0))}])
    if res.get("resume"):
        st.markdown(f'<div class="fl-focus">{esc(res["resume"])}</div>', unsafe_allow_html=True)
    rows = as_items(res.get("controles"), "constat")
    order = {"critique": 0, "elevee": 1, "moyenne": 2, "faible": 3}
    labels = {"a_corriger": ("À corriger", "#C62F30"), "inconnu": ("Sans information", "#6B7280"), "conforme": ("Conformes", "#0A7D1E"),
              "sans_objet": ("Sans objet", "#9CA3AF")}
    tabs = st.tabs([f"{labels[k][0]} ({sum(1 for r in rows if r.get('statut') == k)})" for k in labels])
    for tab, k in zip(tabs, labels):
        with tab:
            sel = sorted([r for r in rows if r.get("statut") == k], key=lambda r: (order.get(r.get("gravite"), 9), r.get("categorie", "")))
            if not sel:
                empty("Rien dans cette catégorie.")
            if sel:
                reco_grid(key if k == "a_corriger" else None,
                          [(fl_card(r.get("titre", ""), r.get("constat", ""), ident=r.get("id", ""),
                                    tags=[(f"Gravité {_peng().GRAVITE.get(r.get('gravite'), r.get('gravite') or '')}",
                                           PUB_GRAV_COLOR.get(r.get("gravite")) if r.get("gravite") in ("critical", "high") else None)]
                                    if r.get("gravite") else [],
                                    todo=r.get("action") or "", foot=r.get("categorie", "")),
                            {"id": r.get("id", ""), "titre": r.get("titre", ""),
                             "detail": " ".join(x for x in (r.get("constat"), r.get("action")) if x)}) for r in sel],
                          demo=False, ncols=3)


def page_pub_home():
    P = _pubs()
    page_header(PUB_STAGE, "Vue d'ensemble", "Combien les publicités coûtent, ce qu'elles rapportent, et ce qu'il faut décider ce matin ?",
                sup="Toutes les plateformes", cta=(PG_PUB_SET, "Historique et réglages", ":material/tune:"))
    pub_flash()
    states = {k: pub_state(k) for k in P.PLATFORMS}
    data = load_pub(DB_URL)
    real = {k: v for k, v in states.items() if not v[3]}
    use = real or states
    if not real:
        st.markdown('<div class="fl-focus"><b>Exemple.</b> Aucun rapport pour l\'instant : voici le rendu sur des comptes fictifs. '
                    'Les premiers vrais rapports arrivent demain vers 6h40.</div>', unsafe_allow_html=True)
    tot = {w: {k: sum(v[0]["totaux"][w][k] or 0 for v in use.values()) for k in ("depense", "conversions", "clics", "impressions")}
           for w in ("7j", "28j")}
    pending = {k: len(pub_pending(k, v[0], v[2], v[3])) for k, v in use.items()}
    t7, t28 = tot["7j"], tot["28j"]
    kpi_cards([
        {"titre": "Dépense 7 jours", "valeur": pub_money(t7["depense"]), "aide": f"28 jours : {pub_money(t28['depense'])}"},
        {"titre": "Conversions", "valeur": brand.num(t7["conversions"], 0), "aide": f"28 jours : {brand.num(t28['conversions'], 0)}"},
        {"titre": "Coût par conversion", "valeur": pub_money(t7["depense"] / t7["conversions"] if t7["conversions"] else None),
         "aide": "28 jours : " + pub_money(t28["depense"] / t28["conversions"] if t28["conversions"] else None)},
        {"titre": "Taux de clic", "valeur": f"{brand.num(t7['clics'] / t7['impressions'] * 100, 2)} %" if t7["impressions"] else "—"},
        {"titre": "Actions à valider", "valeur": str(sum(pending.values())), "aide": " · ".join(f"{P.platform(k).LABEL} {n}" for k, n in pending.items())},
    ], hero=True, hero_label="Toutes plateformes · 7 derniers jours")

    section("Par plateforme", "Chiffres des derniers rapports du matin (7 et 28 jours arrêtés à hier) et score de santé du moteur "
            "claude-ads : sur 100, pondéré par catégorie (mesure, mots-clés, enchères…).", icon="compare_arrows")
    cols = st.columns(len(use), gap="medium")
    for c, (k, (a, syn, acts, demo, _err)) in zip(cols, use.items()):
        mod, cur = P.platform(k), a.get("devise", "EUR")
        w7, w28 = a["totaux"]["7j"], a["totaux"]["28j"]
        target = a["seuils"].get("cpa_cible")
        alerts = [x for x in a.get("controles", []) if x.get("statut", "pass" if x["ok"] else "fail") == "fail"]
        with c.container(border=True):
            st.markdown(f"<span class='material-symbols-rounded' style='vertical-align:middle;color:var(--cta)'>{PUB_LOGO.get(k, 'ads_click')}"
                        f"</span> **{esc(mod.LABEL)}**" + (" " + pub_chip("exemple", "#6B7280") if demo else ""), unsafe_allow_html=True)
            share = w7["depense"] / t7["depense"] * 100 if t7["depense"] else 0
            st.markdown(f"<div style='font-size:.85rem;line-height:1.8'>Dépense <b>{pub_money(w7['depense'], cur)}</b> "
                        f"<span style='color:var(--muted)'>({brand.num(share, 0)} % du total)</span><br>"
                        f"Conversions <b>{brand.num(w7['conversions'] or 0, 0)}</b> · coût <b>{pub_money(w7['cpa'], cur)}</b>"
                        + (f" <span style='color:var(--muted)'>cible {pub_money(target, cur)}</span>" if target else "") + "<br>"
                        f"<span style='color:var(--muted)'>28 jours : {pub_money(w28['depense'], cur)} · "
                        f"{brand.num(w28['conversions'] or 0, 0)} conversions · coût {pub_money(w28['cpa'], cur)}</span></div>",
                        unsafe_allow_html=True)
            st.markdown("<div style='margin:8px 0 4px;font-size:.78rem;font-weight:600;color:var(--muted)'>SCORE DE SANTÉ</div>"
                        + pub_health_html(a.get("score"), compact=True), unsafe_allow_html=True)
            aud = data["audits"].get(k)
            if aud and aud.get("resultat"):
                cnt = aud["resultat"].get("compte") or {}
                st.caption(f"Audit complet du {brand.day(pd.to_datetime(aud['cree_le'], utc=True).date(), True)} : "
                           f"{cnt.get('a_corriger', 0)} à corriger, {cnt.get('conforme', 0)} conformes, {cnt.get('inconnu', 0)} sans information.")
            st.markdown(f"{pub_chip(f'{pending[k]} à valider', '#B87700' if pending[k] else '#6B7280')} "
                        f"{pub_chip(f'{len(alerts)} point(s) d attention'.replace(' d ', ' d’'), '#C62F30' if alerts else '#0A7D1E')}",
                        unsafe_allow_html=True)
            if syn and syn.get("resume"):
                st.caption(short(syn["resume"], 320))
            st.page_link(PUB_PAGES[k], label=f"Ouvrir {mod.LABEL}", icon=":material/arrow_forward:")

    ads = m_all[(m_all["metric"] == "spend") & (m_all["channel"].isin(["meta_ads", "google_ads"]))]
    ads = ads[ads["day"] > pd.Timestamp(last_day) - pd.Timedelta(days=28)]
    if not ads.empty:
        section("Dépense par jour", "28 derniers jours, d'après la collecte quotidienne.", icon="bar_chart")
        fig = px.bar(ads.groupby(["day", "canal"], as_index=False)["value"].sum(), x="day", y="value", color="canal",
                     color_discrete_map=AD_COLORS, labels={"canal": ""})
        st.plotly_chart(style(fig, 280, money=True), width="stretch")

    section("À décider ce matin", "Toutes les actions en attente, par plateforme.", icon="task_alt")
    any_ = False
    for k, (a, _s, acts, demo, _e) in use.items():
        if (j := busy_job(f"pub_appliquer_{k}")) is not None:
            job_live(j.id, f"{P.platform(k).LABEL} : modification en cours")
        for p in pub_pending(k, a, acts, demo)[:6] + ([] if demo else pub_recent_decided(acts)):
            any_ = True
            pub_action_card(k, p, a.get("devise", "EUR"), demo, show_platform=True)
    if not any_:
        empty("Rien à décider aujourd'hui.")


def page_pub_settings():
    P = _pubs()
    page_header(PUB_STAGE, "Historique et réglages", "Ce qui a été appliqué, comment revenir en arrière, et les seuils des règles.",
                sup="Toutes les plateformes", cta=(PG_PUB_HOME, "Vue d'ensemble", ":material/dashboard:"))
    pub_flash()
    data = load_pub(DB_URL)
    section("Historique des actions", "Chaque action garde l'état d'avant : un clic suffit pour revenir en arrière.", icon="history")
    hist = [x for x in data["actions"] if x["statut"] != "proposee"]
    if not hist:
        empty("Aucune action pour l'instant.")
    for x in hist[:80]:
        key = x.get("source") or "meta"
        mod = P.platform(key)
        rep = data["rapports"].get(key) or {}
        cur = (rep.get("analyse") or {}).get("devise", "EUR")
        when = pd.to_datetime(x.get("applique_le") or x.get("decide_le") or x["cree_le"], utc=True).tz_convert("Europe/Brussels")
        with st.container(border=True):
            c1, c2 = st.columns([4, 1.3], vertical_alignment="center")
            line = pub_budget_line(x, cur)
            ok_chip = " " + pub_chip("vérifiée sur la plateforme", "#0A7D1E") if (x.get("resultat") or {}).get("verifie") else ""
            c1.markdown(f"{pub_chip(mod.LABEL, '#4361EE')} **{esc(mod.ACTIONS.get(x['type'], x['type']))}** · "
                        f"{esc(x.get('cible_nom') or x['cible_id'])}{(' · ' + esc(line)) if line else ''} &nbsp; {pub_status_chip(x['statut'])}{ok_chip}"
                        f"  \n<span style='color:var(--muted);font-size:.8rem'>{brand.day(when.date(), True)} {when:%H:%M}"
                        f"{(' · ' + esc(str(x['decide_par']).split('@')[0])) if x.get('decide_par') else ''}</span>", unsafe_allow_html=True)
            if x.get("erreur"):
                c1.caption("Erreur : " + short(x["erreur"], 240))
            if x["statut"] == "appliquee" and not x.get("annule_action"):
                with c2.popover("Revenir en arrière", icon=":material/undo:", use_container_width=True):
                    st.caption("Remet l'élément dans l'état d'avant cette action.")
                    if st.button("Confirmer le retour arrière", key=f"pub_undo_{x['id']}", type="primary"):
                        if pub_write(lambda db: P.request_rollback(db, x, viewer())):
                            pub_launch("appliquer", key)
                            st.rerun()
            elif x["statut"] in ("erreur", "validee"):
                if c2.button("Réessayer", key=f"pub_retry_{x['id']}", icon=":material/replay:", width="stretch"):
                    pub_write(lambda db: P.retry(db, x["id"]))
                    pub_launch("appliquer", key)
                    st.rerun()

    pub_access_tests(data)
    section("Réglages des règles", "Seuils repris de claude-ads ; le coût cible de chaque plateforme est fixé par vous.", icon="tune")
    tabs = st.tabs([P.platform(k).LABEL for k in P.PLATFORMS])
    for tab, key in zip(tabs, P.PLATFORMS):
        with tab:
            (pub_settings_meta if key == "meta" else pub_settings_google)(data["reglages"][key])
    pub_settings_images(data["params"])
    st.caption("Méthode : claude-ads de Daniel Agrici (licence MIT), moteur claude_ads_core intégré. Score de santé : Meta M01 à M05, "
               "M13, M35 ; Google Ads G-CT1, G14, G16, G37, G39, G42, G43, G45, G54, G-KW1. Contrôles complémentaires hors score "
               "(Meta M25, M26, M37 ; Google G21) et audit complet hebdomadaire du catalogue Google (environ 90 contrôles). Cinq "
               "garde-fous avant toute action : délai de conversion, volume suffisant, hypothèse contraire, conditions limites, retour "
               "arrière exact.")


def pub_access_tests(data: dict):
    """Test de l'accès en écriture : essai à blanc sur des objets réels, sans rien modifier."""
    P = _pubs()
    section("Accès en écriture", "Vérifie, sans rien modifier, que la plateforme accepte les modifications (droits du jeton Meta, "
            "accès Standard Google Ads) et que chaque action en attente serait acceptée.", icon="verified_user")
    st.page_link(PG_SETTINGS, label="Connecter ou déconnecter un compte publicitaire (Paramétrages › Comptes publicitaires)",
                 icon=":material/link:")
    cols = st.columns(len(P.PLATFORMS), gap="medium")
    for c, key in zip(cols, P.PLATFORMS):
        mod = P.platform(key)
        jk = f"pub_verifier_{key}"
        with c.container(border=True):
            job_error(jk)
            if (j := busy_job(jk)) is not None:
                job_live(j.id, f"{mod.LABEL} : test d'écriture en cours")
            v = (data.get("verifications") or {}).get(key)
            res = (v or {}).get("resultat") or {}
            state = res.get("ecriture")
            st.markdown(f"**{esc(mod.LABEL)}** &nbsp; " + (pub_chip("jamais testé", "#6B7280") if not v else
                        pub_chip("écriture autorisée", "#0A7D1E") if state else pub_chip("écriture refusée", "#C62F30") if state is False
                        else pub_chip("rien à tester", "#6B7280")), unsafe_allow_html=True)
            if v:
                when = pd.to_datetime(v["cree_le"], utc=True).tz_convert("Europe/Brussels")
                st.caption(f"Dernier test : {brand.day(when.date(), True)} à {when:%H:%M}")
                for d in res.get("details") or []:
                    st.markdown(f"{'✅' if d['ok'] else '⛔'} **{esc(d['objet'])}** · {esc(d['detail'])}")
            if st.button("Tester l'accès en écriture", key=f"pub_verif_btn_{key}", icon=":material/verified_user:", width="stretch",
                         disabled=busy_job(jk) is not None):
                pub_launch("verifier", key)
                st.rerun()


def pub_settings_images(params: dict):
    A = _patelier()
    section("Génération d'images", "Aucun modèle n'est choisi par défaut (règle claude-ads) : choisissez le fournisseur et le modèle, "
            "puis ajoutez sa clé dans les secrets Streamlit.", icon="image")
    with st.form("pub_settings_images"):
        provs = [""] + list(A.PROVIDERS)
        cur = params.get("pubs.atelier.images.fournisseur") or ""
        c1, c2 = st.columns(2)
        prov = c1.selectbox("Fournisseur", provs, index=provs.index(cur) if cur in provs else 0,
                            format_func=lambda x: "Aucun (briefs seulement)" if not x else f"{A.PROVIDERS[x][0]} · secret {A.PROVIDERS[x][1]}")
        model = c2.text_input("Modèle", params.get("pubs.atelier.images.modele") or "",
                              help="Nom exact du modèle chez le fournisseur choisi (voir sa documentation).")
        if prov and not _secret(A.PROVIDERS[prov][1]):
            st.caption(f"⚠️ Secret {A.PROVIDERS[prov][1]} absent : à ajouter dans les secrets Streamlit (jamais dans un chat).")
        if st.form_submit_button("Enregistrer", icon=":material/save:", type="primary"):
            if pub_write(lambda db: (_pubs().set_param(db, "pubs.atelier.images.fournisseur", prov),
                                     _pubs().set_param(db, "pubs.atelier.images.modele", model.strip()))):
                st.success("Fournisseur d'images enregistré.", icon=":material/check:")


PUB_SIGNAL_CHOICES = {"inconnu": "Je ne sais pas", "oui": "Oui", "non": "Non", "sans_objet": "Sans objet"}


def pub_signal_inputs(key: str, signals: dict, p: dict) -> dict:
    """Points que l'API ne donne pas : déclarés ici, ils entrent dans le score de santé (sinon « information manquante »)."""
    st.markdown("**Points à déclarer** <span style='color:var(--muted);font-size:.8rem'>(l'API ne les donne pas ; « Je ne sais pas » "
                "laisse le contrôle en information manquante)</span>", unsafe_allow_html=True)
    out, cols = {}, st.columns(len(signals))
    opts = list(PUB_SIGNAL_CHOICES)
    for c, (sk, sig_label) in zip(cols, signals.items()):
        k = f"pubs.{key}.signal.{sk}"
        cur = p.get(k) if p.get(k) in opts else "inconnu"
        out[k] = c.selectbox(sig_label, opts, index=opts.index(cur), format_func=PUB_SIGNAL_CHOICES.get, key=f"pub_sig_{key}_{sk}")
    return out


def _cpa_ok(v: str) -> bool:
    if v and _pubs().f(v) is None:
        st.error("Le coût cible doit être un nombre.")
        return False
    return True


def pub_settings_meta(p: dict):
    P, pm = _pubs(), _pubs().platform("meta")
    with st.form("pub_settings_meta"):
        c1, c2, c3 = st.columns(3)
        cpa = c1.text_input("Coût par conversion cible (€)", p.get("pubs.meta.cpa_cible", ""),
                            help="Sans cible, aucune proposition de coupe ou de hausse de budget n'est faite.")
        events = [""] + pm.EVENTS
        ev = c2.selectbox("Conversion suivie", events, index=events.index(p["pubs.meta.evenement"]) if p.get("pubs.meta.evenement") in events else 0,
                          format_func=lambda e: "Détection automatique" if not e else pm.EVENT_LABELS.get(e, e))
        hausse = c3.slider("Hausse de budget proposée (%)", 5, int(P.MAX_HAUSSE), int(float(p.get("pubs.meta.hausse_pct") or 15)),
                           help="Plafond 20 % : au-delà, Meta relance souvent la phase d'apprentissage.")
        d1, d2, d3 = st.columns(3)
        mind = d1.number_input("Dépense minimale sur 7 jours (€)", 0.0, 10000.0, float(p.get("pubs.meta.min_depense") or 50), 10.0)
        mini = d2.number_input("Impressions minimales sur 7 jours", 0, 1_000_000, int(float(p.get("pubs.meta.min_impressions") or 1000)), 500)
        minc = d3.number_input("Conversions minimales pour pousser (7 j)", 1, 1000, int(float(p.get("pubs.meta.min_conversions") or 10)), 1)
        sig = pub_signal_inputs("meta", pm.SIGNALS, p)
        emq = st.text_input("Qualité de correspondance des événements (note sur 10, Events Manager)",
                            p.get("pubs.meta.signal.event_match_quality", ""), help="Vide : inconnue. Contrôle M04 : 6 ou plus.")
        if st.form_submit_button("Enregistrer", icon=":material/save:", type="primary") and _cpa_ok(cpa) and _cpa_ok(emq):
            if pub_write(lambda db: P.save_settings(db, "meta", {"pubs.meta.cpa_cible": cpa.strip(), "pubs.meta.evenement": ev,
                                                                 "pubs.meta.hausse_pct": str(hausse), "pubs.meta.min_depense": str(mind),
                                                                 "pubs.meta.min_impressions": str(mini), "pubs.meta.min_conversions": str(minc),
                                                                 "pubs.meta.signal.event_match_quality": emq.strip(), **sig})):
                st.success("Réglages Meta enregistrés : ils s'appliquent au prochain rapport.", icon=":material/check:")


def pub_settings_google(p: dict):
    P = _pubs()
    with st.form("pub_settings_google"):
        c1, c2, c3 = st.columns(3)
        cpa = c1.text_input("Coût par conversion cible (€)", p.get("pubs.google.cpa_cible", ""),
                            help="Sans cible, aucune proposition de coupe ou de hausse de budget n'est faite.")
        hausse = c2.slider("Hausse de budget proposée (%)", 5, int(P.MAX_HAUSSE), int(float(p.get("pubs.google.hausse_pct") or 15)),
                           key="pub_g_hausse")
        term = c3.text_input("Dépense minimale d'un terme sans conversion (€)", p.get("pubs.google.min_depense_terme", ""),
                             help="À partir de ce montant sur 28 jours, le terme est trié par Claude. Vide : le coût cible.")
        d1, d2, d3 = st.columns(3)
        minc = d1.number_input("Clics minimum pour juger (28 j)", 1, 10000, int(float(p.get("pubs.google.min_clics") or 30)), 5)
        minv = d2.number_input("Conversions minimales pour monter un budget (28 j)", 1, 1000,
                               int(float(p.get("pubs.google.min_conversions") or 15)), 1)
        minn = d3.number_input("Clics minimum avant d'exclure un mot (28 j)", 1, 1000,
                               int(float(p.get("pubs.google.min_clics_negatif") or 10)), 1,
                               help="Seuil claude-ads : 10 clics sans conversion avant de proposer un mot-clé négatif.")
        sig = pub_signal_inputs("google", _pubs().platform("google").SIGNALS, p)
        if st.form_submit_button("Enregistrer", icon=":material/save:", type="primary") and _cpa_ok(cpa) and _cpa_ok(term):
            if pub_write(lambda db: P.save_settings(db, "google", {"pubs.google.cpa_cible": cpa.strip(), "pubs.google.hausse_pct": str(hausse),
                                                                   "pubs.google.min_depense_terme": term.strip(),
                                                                   "pubs.google.min_clics": str(minc), "pubs.google.min_conversions": str(minv),
                                                                   "pubs.google.min_clics_negatif": str(minn), **sig})):
                st.success("Réglages Google Ads enregistrés : ils s'appliquent au prochain rapport.", icon=":material/check:")


# ------------------------------------------------------------------ atelier publicité (compétences claude-ads hors optimisation)
ATL_GROUP_META = {
    "creation": ("Création", "Profil de marque, annonces, visuels : ce qu'on met en ligne, et pourquoi.", "palette"),
    "strategie": ("Stratégie", "Plan de campagne, budget entre plateformes, concurrents, lancement, tests A/B.", "strategy"),
    "landing": ("Pages d'arrivée", "Ce que voit la personne qui clique : vitesse, mobile, formulaire, confiance, cohérence avec l'annonce.",
                "web"),
    "mesure": ("Mesure et attribution", "Ce que les plateformes s'attribuent, ce que vous mesurez vraiment, et le suivi côté serveur.",
               "conversion_path"),
}
ATL_GRADE = {"PASS": "conforme", "WARNING": "à surveiller", "FAIL": "à corriger"}
ATL_PLATFORMS = ["Google Ads", "Meta (Facebook, Instagram)", "LinkedIn", "TikTok"]


def atl_fields(tool: str, data: dict) -> list[tuple]:
    """Champs du formulaire de chaque outil : (clé, type, libellé, défaut, options)."""
    A = _patelier()
    pages = list(((pub_state("google")[0].get("inventaire") or {}).get("pages_arrivee") or {}).keys()) or ["https://flugia.com/"]
    return {
        "marque": [("urls", "lines", "Pages à lire (une par ligne, 4 au plus)", "https://flugia.com/", None)],
        "redaction": [("objectif", "text", "Objectif de la campagne", "Inscriptions à l'essai gratuit", None),
                      ("public", "text", "Public visé", "Dirigeants de PME belges", None),
                      ("angle", "area", "Offre, angle ou contrainte (facultatif)", "", None),
                      ("plateformes", "multi", "Plateformes", ATL_PLATFORMS[:2], ATL_PLATFORMS)],
        "audit_creatif": [("notes", "area", "Ce que vous voulez savoir (facultatif)", "", None)],
        "images": [("brief", "area", "Sujet de l'image", "", None), ("format", "select", "Format", "1:1", list(A.RATIOS)),
                   ("variantes", "int", "Nombre de variantes", 2, (1, 4)), ("plateforme", "select", "Plateforme", ATL_PLATFORMS[1], ATL_PLATFORMS)],
        "photoshoot": [("produit", "area", "Produit à mettre en scène", "", None), ("reference", "image", "Photo du produit (PNG)", None, None),
                       ("styles", "multi", "Styles", ["Studio", "Mise en situation"],
                        ["Studio", "Mise en situation", "Lifestyle", "À plat", "Gros plan"]),
                       ("format", "select", "Format", "1:1", list(A.RATIOS)), ("variantes", "int", "Nombre de variantes", 2, (1, 4))],
        "plan": [("objectif", "text", "Objectif", "", None), ("budget_mensuel", "num", "Budget mensuel (€)", 1500.0, None),
                 ("horizon", "select", "Horizon", "3 mois", ["1 mois", "3 mois", "6 mois", "12 mois"]),
                 ("modele", "select", "Modèle de plan claude-ads", "saas" if "saas" in _peng().assets("ads-plan") else "",
                  [""] + _peng().assets("ads-plan")), ("notes", "area", "Contexte (facultatif)", "", None)],
        "budget": [("budget_mensuel", "num", "Budget mensuel total (€)", 1500.0, None), ("marge_pct", "num", "Marge brute (%)", 80.0, None),
                   ("valeur_client", "num", "Valeur d'un client sur sa durée de vie (€)", 0.0, None),
                   ("objectif", "text", "Objectif", "Inscriptions à l'essai gratuit", None)],
        "concurrents": [("concurrents", "table", "Concurrents (nom et page à lire)", [{"nom": "", "url": ""}], None),
                        ("notes", "area", "Ce que vous cherchez (facultatif)", "", None)],
        "lancement": [("quoi", "area", "Ce qui est lancé", "", None), ("date", "text", "Date visée", "", None),
                      ("plateformes", "multi", "Plateformes", ATL_PLATFORMS[:2], ATL_PLATFORMS),
                      ("budget", "num", "Budget de lancement (€)", 1000.0, None)],
        "test_ab": [("sujet", "text", "Ce qu'on teste", "", None), ("taux_base_pct", "num", "Taux de conversion actuel (%)", 3.0, None),
                    ("effet_minimal_pct", "num", "Hausse minimale à détecter (% relatif)", 20.0, None),
                    ("visiteurs_jour", "num", "Visiteurs par jour sur la page testée", 400.0, None),
                    ("variantes", "int", "Nombre de versions (dont l'actuelle)", 2, (2, 4))],
        "landing": [("url", "select_free", "Page à auditer", pages[0], pages), ("notes", "area", "Contexte (facultatif)", "", None)],
        "attribution": [("notes", "area", "Question ou contexte (facultatif)", "", None)],
        "suivi_serveur": [("outils", "text", "Site et outils (ex. Webflow, Stripe, HubSpot)", "", None),
                          ("notes", "area", "Contexte (facultatif)", "", None)],
    }[tool]


def atl_form(tool: str, data: dict) -> dict | None:
    """Formulaire de l'outil ; retourne les entrées à l'envoi."""
    vals: dict = {}
    with st.form(f"atl_form_{tool}"):
        for k, kind, flabel, default, opts in atl_fields(tool, data):
            fk = f"atl_{tool}_{k}"
            if kind == "text":
                vals[k] = st.text_input(flabel, default, key=fk)
            elif kind == "area":
                vals[k] = st.text_area(flabel, default, key=fk, height=90)
            elif kind == "lines":
                vals[k] = [u.strip() for u in st.text_area(flabel, default, key=fk, height=90).splitlines() if u.strip()]
            elif kind == "num":
                vals[k] = st.number_input(flabel, value=float(default), min_value=0.0, key=fk)
            elif kind == "int":
                vals[k] = st.number_input(flabel, value=int(default), min_value=opts[0], max_value=opts[1], step=1, key=fk)
            elif kind == "select":
                vals[k] = st.selectbox(flabel, opts, index=opts.index(default) if default in opts else 0, key=fk,
                                       format_func=lambda x: x or "Aucun")
            elif kind == "select_free":
                pick = st.selectbox(flabel, opts, key=fk, help="Pages vers lesquelles pointent vos annonces Google.")
                other = st.text_input("Ou une autre adresse", "", key=fk + "_autre")
                vals[k] = other.strip() or pick
            elif kind == "multi":
                vals[k] = st.multiselect(flabel, opts, default=default, key=fk)
            elif kind == "image":
                up = st.file_uploader(flabel, type=["png", "jpg", "jpeg", "webp"], key=fk)
                vals[k] = up.getvalue() if up else None
            elif kind == "table":  # champs simples (le tableau éditable dessine sa sélection hors de la charte)
                st.markdown(f'<div class="fl-filterlabel">{esc(flabel)}</div>', unsafe_allow_html=True)
                rows = []
                for i in range(5):
                    c_n, c_u = st.columns([1, 2], gap="small")
                    d = default[i] if i < len(default) else {}
                    nom = c_n.text_input("Nom", d.get("nom", ""), key=f"{fk}_nom_{i}", placeholder=f"Concurrent {i + 1}",
                                         label_visibility="visible" if i == 0 else "collapsed")
                    url = c_u.text_input("Page (https://…)", d.get("url", ""), key=f"{fk}_url_{i}", placeholder="https://…",
                                         label_visibility="visible" if i == 0 else "collapsed")
                    rows.append({"nom": nom.strip(), "url": url.strip()})
                vals[k] = [r for r in rows if r["nom"]]
        go = st.form_submit_button("Lancer", icon=":material/play_arrow:", type="primary")
    return vals if go else None


def atl_internal() -> dict:
    """Mesure interne (collecte FLUGIA) sur 28 jours : inscriptions, démos, par canal."""
    keep = ["web_signups", "web_demo_requests", "demos_booked", "demos_held", "ad_conversions", "sessions"]
    m28 = m_all[(m_all["metric"].isin(keep)) & (m_all["day"] > pd.Timestamp(last_day) - pd.Timedelta(days=28))]
    if m28.empty:
        return {}
    out = {"fenetre": "28 jours arrêtés au " + str(last_day),
           "totaux": {k: float(v) for k, v in m28.groupby("metric")["value"].sum().items()}}
    if "channel" in m28:
        by = m28[m28["metric"].isin(["web_signups", "ad_conversions"])].groupby(["metric", "channel"])["value"].sum()
        out["par_canal"] = {f"{a}·{b}": float(v) for (a, b), v in by.items() if v}
    return out


def atl_ctx(data: dict) -> dict:
    """Contexte donné aux outils : profil de marque, comptes (analyses compactes), mesure."""
    P = _pubs()
    try:
        marque = json.loads(data["params"].get("pubs.atelier.marque") or "null")
    except ValueError:
        marque = None
    analyses, totaux, mesure = {}, {}, {}
    for k in P.PLATFORMS:
        a, syn, _acts, demo, _err = pub_state(k)
        if demo:
            continue
        mod = P.platform(k)
        t28 = a["totaux"]["28j"]
        totaux[mod.LABEL] = {"depense": t28.get("depense"), "conversions": t28.get("conversions"), "valeur": t28.get("valeur"),
                             "clics": t28.get("clics"), "impressions": t28.get("impressions")}
        analyses[mod.LABEL] = {
            "totaux": a["totaux"], "score": a.get("score"), "seuils": a.get("seuils"),
            "controles_a_corriger": [{"id": c["id"], "titre": c["titre"], "detail": c["detail"]} for c in a.get("controles", [])
                                     if c.get("statut") == "fail"],
            "lignes": [{"nom": r.get("nom"), "decision": r.get("decision"), "7j": r.get("7j"), "28j": r.get("28j"),
                        "pourquoi": r.get("pourquoi")} for r in sorted(a.get("lignes", []), key=lambda r: -r["28j"]["depense"])[:25]],
            "annonces": ((a.get("inventaire") or {}).get("annonces_rsa") or [])[:10], "synthese": (syn or {}).get("resume")}
        sig = {kk.split(".")[-1]: v for kk, v in data["reglages"][k].items() if ".signal." in kk}
        mesure[mod.LABEL] = {"signaux_declares": sig,
                             "controles_mesure": [{"id": c["id"], "titre": c["titre"], "statut": c.get("statut"), "detail": c["detail"]}
                                                  for c in a.get("controles", []) if c.get("categorie") in
                                                  ("measurement", "attribution", "conversion-tracking", None) or c["id"].startswith(("M0", "G4", "G-CT"))],
                             "suivi_conversions": (a.get("inventaire") or {}).get("suivi_conversions"),
                             "conversions_annoncees_28j": t28.get("conversions"), "evenement": a.get("evenement_libelle")}
    ga = pub_state("google")[0]
    prov = data["params"].get("pubs.atelier.images.fournisseur") or None
    return {"marque": marque, "analyses": analyses or None, "totaux": totaux, "mesure": mesure or None, "interne": atl_internal(),
            "annonces_page": ((ga.get("inventaire") or {}).get("annonces_rsa") or [])[:10],
            "fournisseur_images": (prov, data["params"].get("pubs.atelier.images.modele") or None)}


def atl_launch(tool: str, inputs: dict, data: dict, page) -> None:
    A, P = _patelier(), _pubs()
    api = _anthropic_key()
    if not api:
        st.error("Clé ANTHROPIC_API_KEY absente des secrets de l'interface.", icon=":material/key_off:")
        return
    ctx = atl_ctx(data)
    spec = A.TOOLS[tool]
    storage = video_storage()
    prefix = f"pubs/atelier/{uuid.uuid4().hex[:12]}/"
    who = viewer()
    title = {"landing": inputs.get("url"), "concurrents": ", ".join(c["nom"] for c in inputs.get("concurrents") or []),
             "test_ab": inputs.get("sujet"), "redaction": inputs.get("objectif"), "plan": inputs.get("objectif"),
             "images": short(inputs.get("brief") or "", 60), "photoshoot": short(inputs.get("produit") or "", 60)}.get(tool) or spec["label"]
    saved_inputs = {k: v for k, v in inputs.items() if not isinstance(v, (bytes, bytearray))}

    def job(j):
        try:
            out, files = A.run(tool, inputs, ctx, api, log=j.log, storage=storage, secrets=_secret, prefix=prefix)
        except Exception as e:  # noqa: BLE001
            msg = f"{type(e).__name__}: {str(e)[:400]}"
            bg_write(lambda db: (P.init(db), P.save_work(db, tool, title, saved_inputs, None, source=spec["groupe"], auteur=who,
                                                          erreur=msg)))
            raise
        return bg_write(lambda db: (P.init(db), P.save_work(db, tool, title, saved_inputs, out, source=spec["groupe"], fichiers=files,
                                                             auteur=who)))
    start_job(f"pub_atl_{tool}", f"{spec['label']} : {short(title, 50)}", job, page=page, refresh=(load_pub,))


def atl_file_url(path: str) -> str | None:
    try:
        return video_storage().signed_url(path, 3600)
    except Exception:  # noqa: BLE001
        return None


def atl_render(w: dict) -> None:
    """Affiche le résultat d'un outil de l'atelier."""
    A = _patelier()
    r = w.get("resultat") or {}
    tool = w["outil"]
    if w.get("erreur"):
        fl_issue("Ce travail n'a pas abouti", "Aucun résultat n'a été enregistré.", "Relancez l'outil.", w["erreur"])
        return
    if r.get("resume"):
        st.markdown(f'<div class="fl-focus">{esc(r["resume"])}</div>', unsafe_allow_html=True)
    if tool == "marque":
        sw = "".join(f"<span style='display:inline-block;width:26px;height:26px;border-radius:6px;background:{esc(x)};"
                     f"border:1px solid var(--line);margin-right:6px' title='{esc(x)}'></span>" for x in (r.get("couleurs") or [])[:8])
        cards = [fl_card(r.get("nom", ""), r.get("offre", ""),
                         kv=[("Promesse", r.get("promesse")), ("Publics", ", ".join(r.get("publics") or [])),
                             ("Ton", ", ".join(r.get("ton") or [])), ("Style visuel", r.get("style_visuel"))])]
        cards += [fl_card(lbl, bullets=r[k]) for lbl, k in (("Preuves", "preuves"), ("Mots à utiliser", "mots_a_utiliser"),
                                                             ("Mots à éviter", "mots_a_eviter"), ("Mentions obligatoires", "mentions_obligatoires"),
                                                             ("À confirmer", "a_confirmer")) if r.get(k)]
        if sw:
            cards.append(f'<div class="fl-check fl-ic"><div class="ttl">Couleurs</div><div>{sw}</div></div>')
        st.markdown(fl_cards(cards, min_w=300), unsafe_allow_html=True)
        return
    if tool == "redaction":
        for d in r.get("depassements") or []:
            st.caption(f"⚠️ {d}")
        for c in as_items(r.get("concepts"), "accroche"):
            with st.container(border=True):
                st.markdown(f"{pub_chip(c.get('nom', ''), '#7A3FD1')} **{esc(c.get('accroche', ''))}**", unsafe_allow_html=True)
                st.markdown(fl_card(kv=[("Idée", c.get("idee")), ("Promesse", c.get("promesse")), ("Preuve", c.get("preuve") or "—"),
                                        ("Test", c.get("hypothese_test"))]).replace("fl-check fl-ic", "fl-ic plain"),
                            unsafe_allow_html=True)
                g, m, li = c.get("google") or {}, c.get("meta") or {}, c.get("linkedin") or {}
                cols = st.columns(3)
                if g:
                    cols[0].markdown("**Google**  \n" + "  \n".join(
                        f"{esc(t)} <span style='color:{'#C62F30' if len(t) > 30 else 'var(--muted)'};font-size:.72rem'>{len(t)}</span>"
                        for t in g.get("titres") or []) + "  \n" + "  \n".join(
                        f"<i>{esc(t)}</i> <span style='color:{'#C62F30' if len(t) > 90 else 'var(--muted)'};font-size:.72rem'>{len(t)}</span>"
                        for t in g.get("descriptions") or []), unsafe_allow_html=True)
                if m:
                    cols[1].markdown(f"**Meta**  \n{esc(m.get('texte_principal', ''))}  \n**{esc(m.get('titre', ''))}** · "
                                     f"{esc(m.get('description', ''))}  \nBouton : {esc(m.get('appel_action', ''))}")
                if li:
                    cols[2].markdown(f"**LinkedIn**  \n{esc(li.get('texte', ''))}  \n**{esc(li.get('titre', ''))}**")
        if r.get("affirmations_a_valider"):
            st.markdown(fl_card("Affirmations à valider avant diffusion", bullets=r["affirmations_a_valider"]), unsafe_allow_html=True)
        return
    if tool in ("images", "photoshoot"):
        if r.get("statut") == "a_configurer":
            st.info(r.get("message", ""), icon=":material/settings:")
        files = w.get("fichiers") or []
        if files:
            cols = st.columns(min(3, len(files)))
            for i, f_ in enumerate(files):
                url = atl_file_url(f_["chemin"])
                if url:
                    cols[i % len(cols)].image(url, caption=f_.get("nom"))
        if r.get("fournisseur"):
            st.caption(f"Généré avec {r['fournisseur']['nom']} · {r['fournisseur']['modele']}")
        for v in r.get("variantes") or []:
            with st.expander(f"{v.get('nom', '')} · {short(v.get('hypothese', ''), 80)}"):
                st.code(v.get("prompt", ""), language=None)
                if v.get("texte_dans_image"):
                    st.caption(f"Texte à incruster : {v['texte_dans_image']}")
                if v.get("verifications"):
                    st.caption("À vérifier : " + " · ".join(v["verifications"]))
                if v.get("erreur"):
                    fl_issue("Cette image n'a pas pu être générée", details=v["erreur"], level="warn")
        return
    if tool == "test_ab" and r.get("calcul"):
        c = r["calcul"]
        kpi_cards([{"titre": "Visiteurs par version", "valeur": brand.num(c.get("par_variante") or 0, 0)},
                   {"titre": "Visiteurs au total", "valeur": brand.num(c.get("total") or 0, 0)},
                   {"titre": "Durée minimale", "valeur": f"{c.get('jours', '—')} jours"}])
    if tool == "landing":
        ms = r.get("mesures") or {}
        grades = ms.get("note") if isinstance(ms.get("note"), dict) else {}
        if grades:
            names = {"G59_mobile_speed": "Vitesse mobile (G59)", "G60_relevance": "Titre principal (G60)", "G61_schema": "Données structurées (G61)",
                     "cta_above_fold": "Bouton visible sans défiler", "mobile_responsive": "Adapté au mobile", "form_friction": "Formulaire court",
                     "trust_signals": "Signaux de confiance"}
            colors = {"PASS": "#0A7D1E", "WARNING": "#B87700", "FAIL": "#C62F30"}
            st.markdown(" ".join(pub_chip(f"{names.get(k, k)} · {ATL_GRADE.get(v, v)}", colors.get(v, "#6B7280")) for k, v in grades.items()),
                        unsafe_allow_html=True)
        perf = ms.get("performance") or {}
        if perf.get("lcp_ms"):
            st.caption(f"Affichage du contenu principal : {brand.num(perf['lcp_ms'] / 1000, 1)} s")
        files = w.get("fichiers") or []
        if files:
            cols = st.columns([2, 1])
            for f_ in files:
                url = atl_file_url(f_["chemin"])
                if not url:
                    continue
                if f_["nom"] == "mobile":
                    cols[1].image(url, caption="Mobile")
                elif f_["nom"] == "ordinateur":
                    cols[0].image(url, caption="Ordinateur (premier écran)")
            full = next((f_ for f_ in files if f_["nom"] == "page_entiere"), None)
            if full and (u := atl_file_url(full["chemin"])):
                with st.expander("Page entière", icon=":material/fullscreen:"):
                    st.image(u)
        if ms:
            with st.expander("Mesures brutes", icon=":material/data_object:"):
                st.json(ms, expanded=False)
    if tool == "concurrents" and r.get("bibliotheques"):
        for nom, links in r["bibliotheques"].items():
            st.markdown(f"**{esc(nom)}** · " + " · ".join(f"[{esc(k)}]({v})" for k, v in links.items()))
    secs = as_items(r.get("sections"))
    if secs:
        st.markdown(fl_cards([fl_card(s_.get("titre", ""), bullets=[str(b) for b in as_list(s_.get("points"))]) for s_ in secs], min_w=340),
                    unsafe_allow_html=True)
    tab = r.get("tableau")
    if tab and tab.get("colonnes"):
        st.markdown(f"**{esc(tab.get('titre', ''))}**")
        n = len(tab["colonnes"])
        fl_table(pd.DataFrame([(row + [""] * n)[:n] for row in tab.get("lignes") or []], columns=tab["colonnes"]),
                     hide_index=True, width="stretch")
    acts = r.get("actions") or []
    if acts:
        st.markdown(fl_cards([fl_card(x.get("action", ""),
                                      tags=[(f"Priorité {x['priorite']}" if x.get("priorite") else "", PRIO_COLOR.get(x.get("priorite"))),
                                            (A.PREUVE.get(x.get("preuve"), ""), None)],
                                      kv=[("Qui", x.get("responsable")), ("Quand", x.get("echeance")),
                                          ("Réussi si", x.get("mesure_succes")), ("Sinon", x.get("retour_arriere"))])
                              for x in sorted(as_items(acts, "action"), key=lambda x: PRIO_ORDER.get(x.get("priorite"), 9))], min_w=340, title="Actions"),
                    unsafe_allow_html=True)
    extra = [fl_card(lbl, bullets=r[k]) for lbl, k in (("Hypothèses à confirmer", "hypotheses_a_confirmer"),
                                                        ("Données manquantes", "donnees_manquantes")) if r.get(k)]
    if extra:
        st.markdown(fl_cards(extra, min_w=340), unsafe_allow_html=True)


def page_pub_atelier(group: str):
    A, P = _patelier(), _pubs()
    title, question, icon = ATL_GROUP_META[group]
    page = ATL_PAGES[group]
    page_header(PUB_STAGE, title, question, sup="Atelier", cta=(PG_PUB_HOME, "Vue d'ensemble", ":material/dashboard:"))
    pub_flash()
    data = load_pub(DB_URL)
    tools = [k for k, v in A.TOOLS.items() if v["groupe"] == group]
    if group == "creation":
        try:
            prof = json.loads(data["params"].get("pubs.atelier.marque") or "null")
        except ValueError:
            prof = None
        st.markdown('<div class="fl-focus">' + (f"<b>Profil de marque utilisé</b> : {esc(prof.get('nom', ''))} · "
                                                f"{esc(prof.get('promesse', ''))} · ton {esc(', '.join(prof.get('ton') or []))}"
                                                if prof else "<b>Aucun profil de marque validé.</b> Commencez par « Profil de marque » : "
                                                "tous les autres outils s'en servent.") + "</div>", unsafe_allow_html=True)
    tool = st.segmented_control("Outil", tools, format_func=lambda k: A.TOOLS[k]["label"], default=tools[0],
                                key=f"atl_tool_{group}", label_visibility="collapsed") or tools[0]
    spec = A.TOOLS[tool]
    jk = f"pub_atl_{tool}"
    job_error(jk)
    if (j := busy_job(jk)) is not None:
        job_live(j.id, f"{spec['label']} en cours")
    section(spec["label"], f"{spec['aide']} Compétence claude-ads : {spec['skill']}.", icon=icon)
    if tool in ("images", "photoshoot"):
        prov = data["params"].get("pubs.atelier.images.fournisseur")
        st.caption(f"Fournisseur d'images : {A.PROVIDERS[prov][0]} · {data['params'].get('pubs.atelier.images.modele') or 'modèle à choisir'}"
                   if prov in A.PROVIDERS else "Aucun fournisseur d'images choisi : vous recevrez les briefs et prompts, sans les "
                   "images (réglage dans Historique et réglages).")
    if tool in ("audit_creatif", "attribution", "suivi_serveur", "budget") and not any(not pub_state(k)[3] for k in P.PLATFORMS):
        st.caption("⚠️ Aucun rapport Meta ou Google réel pour l'instant : l'outil travaillera sans les chiffres des comptes.")
    inputs = atl_form(tool, data)
    if inputs is not None:
        if busy_job(jk) is not None:
            st.warning("Une analyse de ce type est déjà en cours.", icon=":material/hourglass_top:")
        elif tool == "landing" and not str(inputs.get("url", "")).startswith(("http://", "https://")):
            st.error("Adresse invalide : elle doit commencer par https://", icon=":material/link_off:")
        elif tool == "concurrents" and not inputs.get("concurrents"):
            st.error("Indiquez au moins un concurrent.", icon=":material/group_off:")
        elif tool == "marque" and not inputs.get("urls"):
            st.error("Indiquez au moins une page.", icon=":material/link_off:")
        else:
            atl_launch(tool, inputs, data, page)
            st.rerun()

    hist = [w for w in data["atelier"] if w["outil"] == tool]
    section("Résultats", "Le plus récent en premier ; chaque résultat est conservé.", icon="history")
    if not hist:
        empty("Aucun résultat pour l'instant.")
    for i, w in enumerate(hist[:12]):
        when = pd.to_datetime(w["cree_le"], utc=True).tz_convert("Europe/Brussels")
        label = f"{w.get('titre') or spec['label']} · {brand.day(when.date(), True)} {when:%H:%M}" + (" · échec" if w.get("erreur") else "")
        with st.expander(label, expanded=i == 0, icon=":material/description:"):
            atl_render(w)
            c1, c2 = st.columns(2)
            if tool == "marque" and w.get("resultat"):
                if c1.button("Utiliser comme profil de marque", key=f"atl_use_{w['id']}", icon=":material/verified:", width="stretch"):
                    if pub_write(lambda db: P.set_param(db, "pubs.atelier.marque", json.dumps(w["resultat"], ensure_ascii=False))):
                        st.rerun()
            if c2.button("Supprimer", key=f"atl_del_{w['id']}", icon=":material/delete:", width="stretch"):
                if pub_write(lambda db: P.delete_work(db, w["id"])):
                    st.rerun()


# ------------------------------------------------------------------ menu latéral
def sources_card_html() -> str:
    """Carte « Sources connectées » : nombre de sources à jour et date de la dernière collecte."""
    if runs.empty:
        return ""
    last_runs = runs.sort_values("run_at").groupby("collector").tail(1)
    ok_n, all_n = int((last_runs["status"] == "ok").sum()), len(last_runs)
    last_run = pd.to_datetime(runs["run_at"].max(), utc=True)
    state = "à jour" if ok_n == all_n else f"{all_n - ok_n} en erreur"
    when = brand.day(last_run.date(), True) if last_run is not None else "—"
    return (f'<div class="fl-side-card fl-src-card"><div class="row"><span>Sources connectées</span><span>{ok_n}/{all_n}</span></div>'
            f'<div class="track"><i style="width:{100 * ok_n / all_n:.0f}%"></i></div>'
            f'<small>Collecte {esc(state)} · {esc(when)}</small></div>')


def sidebar():
    who = viewer()
    name = (who or "Équipe FLUGIA").split("@")[0].replace(".", " ").title() if who else "Équipe FLUGIA"
    initials = "".join(p_[0] for p_ in name.split()[:2]).upper() or "F"
    with st.sidebar:
        for i_, item in enumerate(MENU):
            if isinstance(item, tuple):  # section avec sous-menu, ouverte si la page affichée en fait partie
                title_, icon_, pages_ = item
                inside = any(pg.url_path == nav.url_path for pg in pages_)
                with st.container(key=f"fl_group_{i_}"):
                    with st.expander(title_, icon=icon_, expanded=inside or ss.get(f"menu_open_{i_}", False)):
                        for j_, pg in enumerate(pages_):
                            with st.container(key="fl_nav_on" if pg.url_path == nav.url_path else f"fl_nav_{i_}_{j_}"):
                                st.page_link(pg)
            else:
                with st.container(key="fl_nav_on" if item.url_path == nav.url_path else f"fl_nav_{i_}"):
                    st.page_link(item)
        jobs_panel()
        with st.container(key="fl_side_bottom"):
            with st.container(key="fl_nav_on" if nav.url_path == PG_SETTINGS.url_path else "fl_nav_settings"):
                st.page_link(PG_SETTINGS)
            st.markdown(f'<div class="fl-user"><div class="av">{esc(initials)}</div><div class="who"><b>{esc(name)}</b>'
                        f'<span>{esc(who or "Accès au tableau de bord")}</span></div></div>', unsafe_allow_html=True)


sidebar()
nav.run()
