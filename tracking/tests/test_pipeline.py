from flugia_tracking import alerts, dashboard, kpis
from flugia_tracking.db import DB
from flugia_tracking.demo import seed


def test_demo_pipeline(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    assert snap["visibilite"]["total"]["cur"] > 0
    assert snap["acquisition"]["branche"] and snap["acquisition"]["taux_conversion"]["cur"] is not None
    al = alerts.evaluate(snap)
    assert any(a.key.startswith("visibilite_baisse:meta_ads") for a in al)  # chute Meta simulée
    refs = {r["site"]: r for r in snap["interet"]["sites_referents"]}
    assert refs["lecho.be"]["nouveau"] and not refs["ucm.be"]["nouveau"]
    assert any(a.key == "nouveau_referent:lecho.be" for a in al)  # article de presse simulé
    # les visites par site ne doivent pas gonfler le total des visites
    assert snap["interet"]["visites"]["cur"] == sum(c["cur"] for c in snap["interet"]["visites_par_canal"])
    beh = snap["comportement"]
    assert beh["branche"] and beh["jours_mesures"] == 7
    rows = {r["indicateur"]: r for r in beh["lignes"]}
    assert rows["Sessions"]["cur"] > 1000 and not rows["Sessions avec rage clicks"]["hausse_bien"]
    first = alerts.only_new(db, al)
    assert first and alerts.only_new(db, al) == []  # pas de doublon le lendemain
    out = dashboard.build(snap, al, output=tmp_path / "index.html")
    assert "Pilotage commercial Flugia" in out.read_text()


def test_attribution_utm():
    assert kpis.family_from_utm("chatgpt.com", "referral") == "GEO"
    assert kpis.family_from_utm("google", "cpc") == "Google Ads"
    assert kpis.family_from_utm("google", "organic") == "SEO"
    assert kpis.family_from_utm("partenaire-ucm", "referral") == "Referral"
    assert kpis.family_from_utm(None, None) == "Direct / autre"


def test_replace_metrics_drops_renamed_channels(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 'r.db'}")
    db.upsert_metrics([("2026-11-01", "ga4", "site:ai_assistant", "sessions", 3, "t")])
    db.replace_metrics("ga4", [("2026-11-01", "ga4", "site:geo_ia", "sessions", 3, "t")])
    db.commit()
    rows = db.query("SELECT channel FROM metrics_daily")
    assert [r["channel"] for r in rows] == ["site:geo_ia"]


def test_only_major_changes_are_urgent():
    from flugia_tracking.alerts import Alert, _severity, urgent

    rule = {"variation": -30, "severite": "moyenne"}
    ncfg = {"escalade_variation": 2, "volume_minimum_urgent": 100}
    assert _severity(rule, -35, 500, ncfg) == "moyenne"     # baisse notable : rapport du lundi
    assert _severity(rule, -65, 500, ncfg) == "haute"       # chute majeure : alerte immédiate
    assert _severity(rule, -90, 40, ncfg) == "moyenne"      # petit volume : jamais urgent
    assert _severity({"variation": -30, "severite": "haute"}, -40, 40, ncfg) == "moyenne"
    al = [Alert("a", "Intérêt", "haute", "t", "d", "x"), Alert("b", "Intérêt", "moyenne", "t", "d", "x")]
    assert [a.key for a in urgent(al)] == ["a"]


def test_read_only_db_does_not_create_tables(tmp_path):
    path = tmp_path / "ro.db"
    DB(f"sqlite:///{path}").close()  # crée le schéma
    ro = DB(f"sqlite:///{path}", read_only=True)
    assert ro.query("SELECT COUNT(*) AS n FROM metrics_daily")[0]["n"] == 0
    empty = DB(f"sqlite:///{tmp_path / 'vide.db'}", read_only=True)
    assert empty.query("SELECT name FROM sqlite_master WHERE type='table'") == []


def test_objectives_saved_and_used_by_alerts(tmp_path):
    from flugia_tracking import objectives

    db = DB(f"sqlite:///{tmp_path / 'o.db'}")
    as_of = seed(db)
    assert objectives.load(db) == objectives.defaults()  # rien d'enregistré : valeurs de config/alerts.yaml
    objectives.save(db, {"sessions": 1_000_000, "signups": None, "budget_pub": 1})
    saved = objectives.load(db)
    assert saved == {"sessions": 1_000_000, "budget_pub": 1}
    al = alerts.evaluate(kpis.compute(db, as_of), saved)
    keys = [a.key for a in al]
    assert any(k.startswith("objectif:sessions:") for k in keys)
    assert any(k.startswith("budget:") for k in keys)
    assert not any(k.startswith("objectif:signups:") for k in keys)
    stages = {objectives.stage_of(a.__dict__) for a in al}
    assert stages <= set(objectives.STAGES) | {"Système"}


def test_crunchbase_watch_and_alerts(tmp_path):
    from datetime import date as d_, datetime as dt, timezone as tz

    from flugia_tracking import crunchbase

    home = ('<title>AI co-workers | FLUGIA</title><meta name="description" content="Agents IA pour PME">'
            '<h1>Put AI to work</h1><a href="/ai-sales-manager/">x</a><a href="https://www.linkedin.com/company/flugia_ai">in</a>')
    pages = {"/": home, "/pricing-flugia/": "<p>From 59 € / month</p><p>999 €</p>"}
    fetch = lambda url: pages[url.replace(crunchbase.SITE, "")]  # noqa: E731
    db = DB(f"sqlite:///{tmp_path / 'c.db'}")
    as_of = seed(db)
    assert crunchbase.watch_site(db, fetch) == []  # premier relevé : référence
    assert crunchbase.snapshot_site(fetch)["tarifs.prix"] == "59€, 999€"
    pages["/"] = home.replace('/ai-sales-manager/">x</a>', '/ai-sales-manager/">x</a><a href="/ai-legal-manager/">y</a>')
    changes = crunchbase.watch_site(db, fetch, now=dt.combine(as_of, dt.min.time(), tz.utc))
    assert [c["champ"] for c in changes] == ["offre.co_workers"]

    crunchbase.add_event(db, "Levée de fonds", "Seed de 1 M€")
    snap = kpis.compute(db, as_of)
    keys = [a.key for a in alerts.evaluate(snap, None, db)]
    assert any(k.startswith("crunchbase_revue:") for k in keys)  # date jamais renseignée
    assert any(k.startswith("crunchbase_site:offre.co_workers:") for k in keys)
    assert any(k.startswith("crunchbase_evenement:") for k in keys)

    crunchbase.set_param(db, "crunchbase_maj", d_.today().isoformat())
    for e in crunchbase.events(db):
        crunchbase.mark_event(db, e["id"])
    keys = [a.key for a in alerts.evaluate(snap, None, db)]
    assert not any(k.startswith(("crunchbase_revue:", "crunchbase_evenement:")) for k in keys)


def test_crunchbase_missing_profile_fields(tmp_path):
    from flugia_tracking import crunchbase

    db = DB(f"sqlite:///{tmp_path / 'f.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    crunchbase.set_param(db, "crunchbase_url", "https://www.crunchbase.com/organization/flugia")
    keys = [a.key for a in alerts.evaluate(snap, None, db)]
    assert "crunchbase_fiche:liste" in keys  # liste jamais remplie
    crunchbase.set_param(db, "crunchbase_fiche", ",".join(k for k in crunchbase.PROFILE_FIELDS if k not in ("logo", "x")))
    keys = [a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("crunchbase_fiche:")]
    assert sorted(keys) == ["crunchbase_fiche:logo", "crunchbase_fiche:x"]
    crunchbase.mark_field(db, "logo")
    keys = [a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("crunchbase_fiche:")]
    assert keys == ["crunchbase_fiche:x"]


def test_alternativeto_alerts(tmp_path):
    from flugia_tracking import crunchbase

    db = DB(f"sqlite:///{tmp_path / 'a.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    keys = [a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("alternativeto_")]
    assert keys == []  # fiche non déclarée : aucune alerte AlternativeTo
    crunchbase.set_param(db, "alternativeto_url", "https://alternativeto.net/software/flugia/about/")
    crunchbase.set_param(db, "alternativeto_maj", as_of.isoformat())
    crunchbase.set_param(db, "alternativeto_fiche", ",".join(k for k in crunchbase.AT_FIELDS if k not in ("captures", "alternatives")))
    crunchbase.add_event(db, "Nouvelle offre ou nouveau produit", "Co-Worker juridique")
    crunchbase.add_event(db, "Levée de fonds", "Seed")
    al = {a.key: a for a in alerts.evaluate(snap, None, db) if a.key.startswith("alternativeto_")}
    assert {k.split(":")[0] + ":" + k.split(":")[1] for k in al if "fiche" in k} == {"alternativeto_fiche:captures", "alternativeto_fiche:alternatives"}
    assert "Sintra" in al["alternativeto_fiche:alternatives"].action
    assert sum(k.startswith("alternativeto_evenement:") for k in al) == 1  # la levée de fonds ne concerne pas AlternativeTo
    assert not any(k.startswith("alternativeto_revue:") for k in al)


def test_aiagentsdirectory_badge_status_and_reviews(tmp_path):
    from datetime import datetime as dt, timezone as tz

    from flugia_tracking import crunchbase

    home = '<title>FLUGIA</title><meta name="description" content="x"><h1>y</h1>'
    listing = {"page": "<title>Page Not Found - AI Agents Directory</title>"}
    pages = {"/": home, "/pricing-flugia/": "<p>59 €</p>"}
    url = "https://aiagentsdirectory.com/agent/flugia"
    fetch = lambda u: listing["page"] if u == url else pages[u.replace(crunchbase.SITE, "")]  # noqa: E731
    db = DB(f"sqlite:///{tmp_path / 'd.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    crunchbase.set_param(db, "aiagentsdirectory_url", url)
    crunchbase.watch_site(db, fetch)
    keys = {a.key: a for a in alerts.evaluate(snap, None, db) if a.key.startswith("aiagentsdirectory_")}
    assert keys["aiagentsdirectory_badge:attente"].severite == "haute"
    assert "aiagentsdirectory_statut:attente" in keys

    pages["/"] = home + f'<a href="{url}"><img src="https://aiagentsdirectory.com/featured-badge.svg"></a>'
    listing["page"] = '<script>{"@type":"SoftwareApplication","aggregateRating":{"ratingValue":4.5,"reviewCount":1}}</script>'
    crunchbase.watch_site(db, fetch, now=dt.combine(as_of, dt.min.time(), tz.utc))
    keys = [a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("aiagentsdirectory_")]
    assert not any(k.startswith(("aiagentsdirectory_badge", "aiagentsdirectory_statut")) for k in keys)
    assert "aiagentsdirectory_avis:1" in keys


def test_producthunt_launch_alerts(tmp_path):
    from datetime import timedelta as td

    from flugia_tracking import crunchbase

    db = DB(f"sqlite:///{tmp_path / 'p.db'}")
    as_of = seed(db)  # 27/11/2026 (vendredi)
    snap = kpis.compute(db, as_of)
    ph = lambda: {a.key: a for a in alerts.evaluate(snap, None, db) if a.key.startswith("producthunt_")}  # noqa: E731
    keys = ph()
    attente = [a for k, a in keys.items() if k.startswith("producthunt_lancement:attente:")]
    assert len(attente) == 1 and "G2 : 0 avis sur 5" in attente[0].detail and "mardi" in attente[0].action + attente[0].detail

    crunchbase.set_param(db, "producthunt_g2", "6")
    crunchbase.set_param(db, "producthunt_compte", (as_of - td(days=10)).isoformat())
    crunchbase.set_param(db, "producthunt_prepa", ",".join(crunchbase.PH_PREP))
    keys = ph()
    assert "producthunt_lancement:pret" in keys
    assert "mardi 1 déc. à 09:01" in keys["producthunt_lancement:pret"].detail

    crunchbase.set_param(db, "producthunt_lancement", (as_of + td(days=1)).isoformat())  # un samedi
    keys = ph()
    assert any(k.startswith("producthunt_lancement:jour:") for k in keys)
    assert any(k.startswith("producthunt_lancement:J-1:") and a.severite == "haute" for k, a in keys.items())

    crunchbase.set_param(db, "producthunt_lancement", (as_of - td(days=1)).isoformat())
    crunchbase.set_param(db, "producthunt_url", "https://www.producthunt.com/products/flugia")
    keys = ph()
    assert any(k.startswith("producthunt_lancement:suite:") for k in keys)
    assert any(k.startswith("producthunt_revue:") or k.startswith("producthunt_fiche:") for k in keys)


def test_aiagentsinfo_listing_alerts(tmp_path):
    from flugia_tracking import crunchbase

    listing = ('<title>FLUGIA · AI Agents Info</title><p>Community submitted</p><h2>Complete your listing</h2>'
               '<p>Screenshots<span>Missing</span></p><p>Demo video<span>Missing</span></p><p>Pricing<span>On file</span></p>'
               '<p>Use cases<span>Missing</span></p><p>Links<span>On file</span></p><p>Free trial · starting at €49/mo</p>')
    url = "https://www.aiagentsinfo.com/directory/flugia"
    pages = {"/": "<title>FLUGIA</title>", "/pricing-flugia/": "<p>59 €</p><p>99 €</p>"}
    fetch = lambda u: listing if u == url else pages[u.replace(crunchbase.SITE, "")]  # noqa: E731
    db = DB(f"sqlite:///{tmp_path / 'i.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    crunchbase.set_param(db, "aiagentsinfo_url", url)
    crunchbase.set_param(db, "aiagentsinfo_maj", as_of.isoformat())
    crunchbase.watch_site(db, fetch)
    keys = sorted(a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("aiagentsinfo_"))
    assert keys == ["aiagentsinfo_manque:captures", "aiagentsinfo_manque:cas_usage", "aiagentsinfo_manque:logo",
                    "aiagentsinfo_manque:video", "aiagentsinfo_prix:49"]


def test_europeanalternatives_alerts(tmp_path):
    from datetime import datetime as dt, timezone as tz

    from flugia_tracking import crunchbase

    url = "https://european-alternatives.eu/product/flugia"
    listing = {"page": "<title> | European Alternatives</title>"}
    pages = {"/": "<title>FLUGIA</title>", "/pricing-flugia/": "<p>59 €</p><p>99 €</p><p>999 €</p>"}
    fetch = lambda u: listing["page"] if u == url else pages[u.replace(crunchbase.SITE, "")]  # noqa: E731
    db = DB(f"sqlite:///{tmp_path / 'e.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    crunchbase.set_param(db, "europeanalternatives_url", url)
    crunchbase.set_param(db, "europeanalternatives_maj", as_of.isoformat())
    crunchbase.watch_site(db, fetch)
    keys = [a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("europeanalternatives_")]
    assert keys == ["europeanalternatives_statut:attente"]

    listing["page"] = ("<title>FLUGIA | European Alternatives</title><p>FLUGIA Belgium EU</p><h2>Pricing</h2>"
                       "<p>Standard from EUR 49 per month and Business from EUR 99 per month.</p><h2>Hosting</h2>")
    crunchbase.watch_site(db, fetch, now=dt.combine(as_of, dt.min.time(), tz.utc))
    keys = sorted(a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("europeanalternatives_"))
    assert keys == ["europeanalternatives_label:eu", "europeanalternatives_prix:49"]


def test_saashub_alerts(tmp_path):
    from flugia_tracking import crunchbase

    db = DB(f"sqlite:///{tmp_path / 's.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    assert not [a for a in alerts.evaluate(snap, None, db) if a.key.startswith("saashub_")]  # fiche non déclarée
    crunchbase.set_param(db, "saashub_url", "https://www.saashub.com/flugia")
    crunchbase.set_param(db, "saashub_maj", as_of.isoformat())
    crunchbase.set_param(db, "saashub_fiche", ",".join(k for k in crunchbase.SH_FIELDS if k not in ("publiee", "concurrents")))
    al = {a.key: a for a in alerts.evaluate(snap, None, db) if a.key.startswith("saashub_")}
    assert set(al) == {"saashub_fiche:publiee", "saashub_fiche:concurrents"}
    assert al["saashub_fiche:publiee"].titre == "SaaSHub : fiche en attente de validation"
    assert "saashub.com/manage/flugia > Competitors" in al["saashub_fiche:concurrents"].action
    assert "Sintra" in al["saashub_fiche:concurrents"].action


def test_agenthivex_alerts(tmp_path):
    from datetime import datetime as dt, timedelta as td, timezone as tz

    from flugia_tracking import crunchbase

    url = "https://agenthivex.com/agent/flugia"
    listing = {"page": "<title>AI Tools Directory 2026</title><p>Not found</p>"}
    pages = {"/": "<title>FLUGIA</title>", "/pricing-flugia/": "<p>59 €</p>"}
    fetch = lambda u: listing["page"] if u == url else pages[u.replace(crunchbase.SITE, "")]  # noqa: E731
    db = DB(f"sqlite:///{tmp_path / 'h.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    crunchbase.set_param(db, "agenthivex_url", url)
    crunchbase.set_param(db, "agenthivex_maj", (as_of - td(days=2)).isoformat())
    crunchbase.watch_site(db, fetch)
    ahx = lambda: {a.key: a for a in alerts.evaluate(snap, None, db) if a.key.startswith("agenthivex_")}  # noqa: E731
    assert list(ahx()) == ["agenthivex_statut:attente"]
    crunchbase.set_param(db, "agenthivex_maj", (as_of - td(days=10)).isoformat())
    assert ahx()["agenthivex_statut:retard"].severite == "moyenne"

    listing["page"] = "<h1>FLUGIA</h1><h3>Quick Facts</h3><p>Category AI Platform Pricing Paid Reviews 2 Rating 4.5 Launch</p>"
    crunchbase.watch_site(db, fetch, now=dt.combine(as_of, dt.min.time(), tz.utc))
    keys = list(ahx())
    assert "agenthivex_avis:2" in keys and not any(k.startswith("agenthivex_statut") for k in keys)


def test_startupage_alerts(tmp_path):
    from flugia_tracking import crunchbase

    url = "https://startupa.ge/startups/flugia"
    listing = ('<title>FLUGIA: Startup Profile | StartuPage</title><img alt="FLUGIA logo" src="x">'
               '<p>Pricing Standard from EUR 49/month, Business from EUR 99/month. Value proposition x</p>'
               '<h2>Team</h2><p>Team 1 PIERRE</p>')
    pages = {"/": "<title>FLUGIA</title>", "/pricing-flugia/": "<p>59 €</p><p>99 €</p>"}
    fetch = lambda u: listing if u == url else pages[u.replace(crunchbase.SITE, "")]  # noqa: E731
    db = DB(f"sqlite:///{tmp_path / 'sp.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    crunchbase.set_param(db, "startupage_url", url)
    crunchbase.set_param(db, "startupage_maj", as_of.isoformat())
    crunchbase.watch_site(db, fetch)
    keys = sorted(a.key for a in alerts.evaluate(snap, None, db) if a.key.startswith("startupage_"))
    assert keys == ["startupage_manque:captures", "startupage_manque:equipe", "startupage_manque:video", "startupage_prix:49"]


def test_uneed_launch_alerts(tmp_path):
    from datetime import timedelta as td

    from flugia_tracking import crunchbase

    db = DB(f"sqlite:///{tmp_path / 'u.db'}")
    as_of = seed(db)
    snap = kpis.compute(db, as_of)
    un = lambda: {a.key: a for a in alerts.evaluate(snap, None, db) if a.key.startswith("uneed_")}  # noqa: E731
    crunchbase.set_param(db, "uneed_url", "https://www.uneed.best/tool/flugia")
    assert list(un()) == ["uneed_lancement:date"]
    crunchbase.set_param(db, "uneed_lancement", (as_of + td(days=200)).isoformat())
    assert un() == {}  # lancement lointain : rien à faire
    crunchbase.set_param(db, "uneed_lancement", (as_of + td(days=5)).isoformat())
    keys = un()
    assert keys[f"uneed_lancement:prepa:{as_of + td(days=5)}"].severite == "haute"
    assert f"uneed_lancement:J-7:{as_of + td(days=5)}" in keys
    crunchbase.set_param(db, "uneed_fiche", ",".join(crunchbase.UNEED_PREP))
    crunchbase.set_param(db, "uneed_lancement", (as_of - td(days=1)).isoformat())
    assert any(k.startswith("uneed_lancement:suite:") for k in un())


def test_assistant_tools_and_loop():
    """L'assistant interroge les données via ses outils puis rédige la réponse."""
    from types import SimpleNamespace

    import pandas as pd

    from flugia_tracking import assistant

    days = pd.date_range("2026-10-01", "2026-11-27")
    rows = []
    for d in days:
        rows.append({"day": d, "channel": "site:seo", "metric": "sessions", "value": 100.0 if d < pd.Timestamp("2026-11-01") else 60.0,
                     "canal": "SEO", "famille": "SEO"})
        rows.append({"day": d, "channel": "site:direct", "metric": "sessions", "value": 50.0, "canal": "Direct", "famille": None})
    m = pd.DataFrame(rows)
    tools = assistant.DataTools(m, pd.DataFrame(), {"sessions": "Visites du site"}, {"sessions": "Intérêt"}, set())
    lst = tools.lister_indicateurs()
    assert lst["indicateurs"][0]["code"] == "sessions" and lst["comptes_clients_disponibles"] is False
    cmp_ = tools.run("comparer", {"indicateur": "sessions", "debut": "2026-11-01", "fin": "2026-11-27",
                                  "debut_ref": "2026-10-05", "fin_ref": "2026-10-31", "group_by": "famille"})
    assert cmp_["evolution_pct"] < 0
    assert cmp_["detail"][0]["famille"] == "SEO" and cmp_["detail"][0]["ecart"] < 0  # la plus forte baisse en premier
    ser = tools.run("serie", {"indicateur": "sessions", "debut": "2026-10-01", "fin": "2026-11-27", "granularite": "mois",
                              "group_by": "famille"})
    assert len(ser["lignes"]) == 2
    assert "erreur" in tools.run("clients", {"debut": "2026-11-01", "fin": "2026-11-27"})
    assert "erreur" in tools.run("serie", {"indicateur": "inconnu", "debut": "2026-11-01", "fin": "2026-11-27"})

    calls = []

    class Stream:
        def __init__(self, msg, texts):
            self.msg, self.text_stream = msg, texts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return self.msg

    class Client:
        def __init__(self):
            self.n = 0
            self.messages = self

        def stream(self, **kw):
            calls.append(kw)
            self.n += 1
            if self.n == 1:
                block = SimpleNamespace(type="tool_use", id="t1", name="comparer",
                                        input={"indicateur": "sessions", "debut": "2026-11-01", "fin": "2026-11-27",
                                               "debut_ref": "2026-10-05", "fin_ref": "2026-10-31", "group_by": "famille"})
                return Stream(SimpleNamespace(stop_reason="tool_use", content=[block]), [])
            return Stream(SimpleNamespace(stop_reason="end_turn", content=[]), ["Les visites baissent ", "à cause du SEO."])

    seen = []
    out = "".join(assistant.answer(Client(), [{"role": "user", "content": "Pourquoi ?"}], tools, "Date du jour : 2026-11-27.",
                                   lambda n, a: seen.append(n)))
    assert "SEO" in out and seen == ["comparer"]
    assert calls[1]["messages"][-1]["content"][0]["type"] == "tool_result"
    assert "Date du jour" in calls[0]["system"]
