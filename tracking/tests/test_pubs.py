"""Publicité (méthode claude-ads) : analyses Meta et Google Ads, garde-fous, validation et application (plateformes simulées)."""
import copy

from flugia_tracking import pubs
from flugia_tracking import pubs_google as pg
from flugia_tracking import pubs_meta as pm
from flugia_tracking.db import DB


def _db(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    pubs.init(db)
    return db


# ------------------------------------------------------------------ Meta
def test_meta_demo_decisions_and_proposals():
    a = pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS)
    dec = {r["id"]: r["decision"] for r in a["lignes"]}
    assert dec == {"a1": "pousser", "a2": "renouveler", "a3": "surveiller", "a4": "couper", "a5": "attendre", "a6": "attendre"}
    kinds = {(p["type"], p["cible_id"]): p for p in a["propositions"]}
    assert set(kinds) == {("pause_ad", "a4"), ("set_budget", "s1")}
    assert kinds[("set_budget", "s1")]["apres"] == {"daily_budget": 4600}
    assert all(g["ok"] for p in a["propositions"] for g in p["garde_fous"])
    m13 = next(c for c in a["controles"] if c["id"] == "M13")  # moteur claude-ads : 39 % de la dépense 28 j, sous le seuil de 40 %
    assert m13["statut"] == "pass" and m13["preuves"][0]["learning_limited_share_pct"] == 38.83
    ctl = {c["id"]: c["statut"] for c in a["controles"]}
    assert ctl["M01"] == "pass" and ctl["M02"] == "fail" and ctl["M03"] == "unknown" and ctl["M35"] == "fail"
    assert a["score"]["statut"] == "provisional" and a["score"]["note"] == 56.67


def test_meta_learning_limited_share_fails_engine_control():
    raw = pm.demo_raw()
    raw["ensembles"][0]["learning_stage_info"] = {"status": "FAIL"}
    assert next(c for c in pm.analyze(raw, pm.DEMO_SETTINGS)["controles"] if c["id"] == "M13")["statut"] == "fail"


def test_meta_declared_signals_complete_the_score():
    full = {**pm.DEMO_SETTINGS, "pubs.meta.signal.event_deduplication": "oui", "pubs.meta.signal.event_match_quality": "7,2"}
    a = pm.analyze(pm.demo_raw(), full)
    ctl = {c["id"]: c["statut"] for c in a["controles"]}
    assert ctl["M03"] == "pass" and ctl["M04"] == "pass" and a["score"]["couverture"] > 65


def test_meta_no_target_no_cost_decision():
    a = pm.analyze(pm.demo_raw(), {})
    assert a["propositions"] == [] and any(c["id"] == "CIBLE" for c in a["controles"])


def test_meta_cold_start_blocks_cost_decisions():
    raw = pm.demo_raw()
    for w in ("stats_7j", "stats_28j"):
        for r in raw[w]:
            r["actions"] = []
    a = pm.analyze(raw, pm.DEMO_SETTINGS)
    assert a["demarrage_froid"] and a["propositions"] == []


def test_meta_no_budget_change_during_learning_and_cap():
    raw = pm.demo_raw()
    raw["ensembles"][0]["learning_stage_info"] = {"status": "LEARNING"}
    assert not any(p["type"] == "set_budget" for p in pm.analyze(raw, pm.DEMO_SETTINGS)["propositions"])
    a = pm.analyze(pm.demo_raw(), {**pm.DEMO_SETTINGS, "pubs.meta.hausse_pct": "80"})
    assert next(p for p in a["propositions"] if p["type"] == "set_budget")["apres"]["daily_budget"] == 4800  # plafond 20 %


def test_meta_fatigue_port_matches_claude_ads_rules():
    def row(i, spend7, clicks7, f7, conv7=None, conv28=None):
        w7 = {"depense": spend7, "impressions": 2000, "clics": clicks7, "frequence": f7, "ctr": clicks7 / 20,
              "conversions": conv7, "cpa": spend7 / conv7 if conv7 else None}
        w28 = {"depense": 100.0, "impressions": 10000, "clics": 200, "frequence": 1.5, "ctr": 2.0,
               "conversions": conv28, "cpa": 100 / conv28 if conv28 else None}
        return {"id": i, "visuel_id": i, "7j": w7, "28j": w28}

    f = pm.creative_fatigue([row("ctr", 60, 20, 2.0), row("freq", 60, 20, 1.0), row("vol", 40, 20, 2.0),
                             row("cpa", 60, 40, 2.0, conv7=2, conv28=8)])["pubs"]
    assert f["ctr"]["fatigue"] and not f["freq"]["fatigue"] and not f["vol"]["fatigue"] and f["cpa"]["fatigue"]
    assert round(f["ctr"]["baisse_ctr_pct"]) == 50


# ------------------------------------------------------------------ Google Ads
def _google():
    a = pg.analyze(pg.demo_raw(), pg.DEMO_SETTINGS)
    pg.enrich(a, classifier=pg.demo_classifier)
    return a


def test_google_demo_decisions_and_proposals():
    a = _google()
    camps = {r["nom"]: r["decision"] for r in a["lignes"] if r["type_ligne"] == "campagne"}
    assert camps == {"Search · IA pour PME": "pousser", "Search · Automatisation comptable": "surveiller", "Search · Marque FLUGIA": "garder"}
    props = {(p["type"], p["cible_id"]) for p in a["propositions"]}
    assert ("set_campaign_budget", "9001") in props
    assert ("pause_keyword", "101~1003") in props and ("pause_keyword", "103~1005") in props
    negs = sorted(p["cible_id"] for p in a["propositions"] if p["type"] == "add_negative")
    # n-grammes qui gaspillent sur plusieurs requêtes ; « agent ia service client » jugé pertinent, gardé
    assert negs == ["c:1|phrase|gratuit", "c:3|phrase|emploi"]
    assert {"terme": "comptable", "campagne": "Search · Automatisation comptable",
            "raison": "bloquerait le mot-clé « logiciel comptable ia »"} in a["termes"]["ecartes"]  # garde-fou #75
    assert ("remove_negative", "c:3|phrase|robot") in props  # le négatif « robot » bloque « robot comptable » (G14)
    budget = next(p for p in a["propositions"] if p["type"] == "set_campaign_budget")
    assert budget["avant"] == {"amount_micros": 40_000_000} and budget["apres"] == {"amount_micros": 46_000_000}
    checks = {c["id"]: c["statut"] for c in a["controles"]}
    assert checks["G42"] == "pass" and checks["G16"] == "fail" and checks["G39"] == "fail" and checks["G21"] == "fail"
    assert checks["G14"] == "fail" and checks["G-CT1"] == "fail" and checks["G43"] == "fail" and checks["G45"] == "unknown"
    assert a["score"]["note"] == 34.95 and a["score"]["statut"] == "normal"
    assert a["inventaire"]["campagnes"][2]["force_annonces"] == {"POOR": 1}


def test_google_term_negative_from_claude_ads_generator_is_exact_ad_group_level():
    raw = pg.demo_raw()
    raw["termes_28j"].append({"searchTermView": {"searchTerm": "stage marketing", "status": "NONE"}, "campaign": {"id": "1", "name": "Search · IA pour PME"},
                              "adGroup": {"id": "101", "name": "Assistant IA"},
                              "metrics": {"costMicros": str(60 * 1_000_000), "impressions": "300", "clicks": "20", "conversions": 0}})
    a = pg.analyze(raw, pg.DEMO_SETTINGS)
    cand = next(c for c in a["termes"]["candidats"] if c["terme"] == "stage marketing")
    assert cand["id"] == "g:101|exact|stage marketing" and cand["type_cand"] == "terme"
    pg.enrich(a, classifier=pg.demo_classifier)
    assert any(p["cible_id"] == "g:101|exact|stage marketing" for p in a["propositions"])


def test_google_full_audit_uses_catalogue_and_counts():
    a = _google()
    seen = {}

    def caller():
        seen["ok"] = True
        return {"resume": "ok", "controles": [{"id": "G01", "titre": "x", "categorie": "c", "statut": "a_corriger", "gravite": "elevee",
                                               "constat": "y"}, {"id": "G02", "titre": "x", "categorie": "c", "statut": "inconnu",
                                                                  "gravite": "moyenne", "constat": "y"}]}
    out = pg.full_audit(a, caller=caller)
    assert seen and out["compte"] == {"conforme": 0, "a_corriger": 1, "inconnu": 1, "sans_objet": 0}


def test_google_no_negative_without_relevance_or_matching_positive():
    a = pg.analyze(pg.demo_raw(), pg.DEMO_SETTINGS)
    assert not any(p["type"] == "add_negative" for p in a["propositions"])  # pas de tri : aucun négatif proposé
    raw = pg.demo_raw()  # un terme identique à un mot-clé positif n'est jamais candidat (sur-blocage)
    raw["mots_cles"].append({"campaign": {"id": "1", "name": "x"}, "adGroup": {"id": "101", "name": "x"},
                             "adGroupCriterion": {"criterionId": "1009", "keyword": {"text": "chatgpt gratuit"}, "status": "ENABLED"}})
    a = pg.analyze(raw, pg.DEMO_SETTINGS)
    assert "chatgpt gratuit" not in [c["terme"] for c in a["termes"]["candidats"]]


def test_google_loose_target_blocks_budget_increase():
    raw = pg.demo_raw()
    for k in ("campagnes_7j", "campagnes_28j"):
        raw[k][0]["campaign"]["maximizeConversions"] = {"targetCpaMicros": str(80 * 1_000_000)}  # 2 × le coût réel
    a = pg.analyze(raw, pg.DEMO_SETTINGS)
    assert not any(p["type"] == "set_campaign_budget" for p in a["propositions"])
    assert not next(c for c in a["controles"] if c["id"] == "G37")["ok"]


def test_google_cold_start():
    raw = pg.demo_raw()
    for k in ("campagnes_7j", "campagnes_28j", "mots_cles_7j", "mots_cles_28j", "termes_28j"):
        for r in raw[k]:
            r["metrics"]["conversions"] = 0
    a = pg.analyze(raw, pg.DEMO_SETTINGS)
    # aucune décision sur le coût ni négatif ; seul le négatif qui bloque un mot-clé reste proposé (blocage certain)
    assert a["demarrage_froid"] and a["termes"]["candidats"] == []
    assert [p["type"] for p in a["propositions"]] == ["remove_negative"]


# ------------------------------------------------------------------ validation et application
pubs.VERIFY_PAUSE = 0


class FakeMeta:
    """Simule l'API Meta : l'essai à blanc (validate_only) contrôle sans modifier ; refuse=True imite un jeton sans ads_management."""
    def __init__(self, state, refuse=False, ignore_writes=False):
        self.state, self.posts, self.validations = state, [], []
        self.refuse, self.ignore_writes = refuse, ignore_writes

    def get(self, oid, fields):
        return {fields: self.state[oid][fields]}

    def post(self, oid, data, validate_only=False):
        if self.refuse:
            raise RuntimeError("Meta 403 : (#200) Requires ads_management permission")
        if validate_only:
            self.validations.append((oid, data))
            return {"success": True}
        self.posts.append((oid, data))
        if self.ignore_writes:
            return {"success": True}
        for k, v in data.items():
            self.state[oid][k] = v if k == "status" else int(v)


class FakeGoogle:
    customer = "123"

    def __init__(self, refuse=False):
        self.status = {"101~1003": "ENABLED", "103~1005": "ENABLED"}
        self.budget = {"9001": 40_000_000}
        self.negatives = {}
        self.calls, self.validations, self.refuse = [], [], refuse

    def search(self, q):
        if "FROM ad_group_criterion" in q and "negative = TRUE" in q:
            pass
        elif "FROM ad_group_criterion" in q:
            key = q.split("ad_group.id = ")[1].split(" ")[0] + "~" + q.split("criterion_id = ")[1].strip()
            return [{"adGroupCriterion": {"status": self.status[key]}}]
        if "FROM campaign_budget" in q:
            return [{"campaignBudget": {"amountMicros": str(self.budget[q.split("= ")[-1].strip()])}}]
        text = q.split("keyword.text = '")[1].split("' AND")[0]
        key = "adGroupCriterion" if "FROM ad_group_criterion" in q else "campaignCriterion"
        return [{key: {"resourceName": self.negatives[text]}}] if text in self.negatives else []

    def mutate(self, service, ops, validate_only=False):
        if self.refuse:
            raise RuntimeError("Google Ads 403 : USER_PERMISSION_DENIED (accès en lecture seule)")
        if validate_only:
            self.validations.append((service, ops))
            return {}
        self.calls.append((service, ops))
        op = ops[0]
        if "update" in op and service == "adGroupCriteria":
            self.status[op["update"]["resourceName"].rsplit("/", 1)[1]] = op["update"]["status"]
        elif "update" in op:
            self.budget[op["update"]["resourceName"].rsplit("/", 1)[1]] = int(op["update"]["amountMicros"])
        elif "create" in op:
            rn = f"customers/123/{service}/1~{len(self.negatives) + 1}"
            self.created = op["create"]
            self.negatives[op["create"]["keyword"]["text"]] = rn
            return {"results": [{"resourceName": rn}]}
        elif "remove" in op:
            self.negatives = {k: v for k, v in self.negatives.items() if v != op["remove"]}
        return {"results": [{}]}


def test_meta_apply_only_validated_and_rollback(tmp_path):
    db = _db(tmp_path)
    pubs.save_report(db, "meta", pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS), None)
    acts = pubs.actions(db, "meta")
    fake = FakeMeta({"a4": {"status": "ACTIVE"}, "s1": {"daily_budget": 4000}})
    assert pubs.apply_validated(db, "meta", fake) == 0
    pause = next(x for x in acts if x["type"] == "pause_ad")
    pubs.decide(db, pause["id"], True, "pierre")
    pubs.decide(db, next(x for x in acts if x["type"] == "set_budget")["id"], False, "pierre")
    assert pubs.apply_validated(db, "meta", fake) == 1 and fake.state["a4"]["status"] == "PAUSED"
    done = next(x for x in pubs.actions(db, "meta") if x["id"] == pause["id"])
    pubs.request_rollback(db, done, "pierre")
    assert pubs.apply_validated(db, "meta", fake) == 1 and fake.state["a4"]["status"] == "ACTIVE"
    assert next(x for x in pubs.actions(db) if x["id"] == pause["id"])["statut"] == "annulee"


def test_apply_refuses_when_state_changed(tmp_path):
    db = _db(tmp_path)
    pubs.save_report(db, "meta", pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS), None)
    budget = next(x for x in pubs.actions(db, "meta") if x["type"] == "set_budget")
    pubs.decide(db, budget["id"], True, "pierre")
    fake = FakeMeta({"s1": {"daily_budget": 5000}})  # modifié à la main entre-temps
    assert pubs.apply_validated(db, "meta", fake) == 0 and fake.posts == []
    err = next(x for x in pubs.actions(db) if x["id"] == budget["id"])
    assert err["statut"] == "erreur" and "changé" in err["erreur"]


def test_google_apply_negative_keyword_and_budget_then_rollback(tmp_path):
    db = _db(tmp_path)
    pubs.save_report(db, "google", _google(), None)
    acts = pubs.actions(db, "google")
    neg = next(x for x in acts if x["cible_id"] == "c:1|phrase|gratuit")
    bud = next(x for x in acts if x["type"] == "set_campaign_budget")
    kw = next(x for x in acts if x["cible_id"] == "101~1003")
    for x in (neg, bud, kw):
        pubs.decide(db, x["id"], True, "pierre")
    g = FakeGoogle()
    assert pubs.apply_validated(db, "google", g) == 3
    assert g.budget["9001"] == 46_000_000 and g.status["101~1003"] == "PAUSED" and "gratuit" in g.negatives
    assert g.created == {"campaign": "customers/123/campaigns/1", "negative": True, "keyword": {"text": "gratuit", "matchType": "PHRASE"}}
    applied = next(x for x in pubs.actions(db) if x["id"] == neg["id"])
    assert applied["resultat"]["resource_name"].startswith("customers/123/campaignCriteria/")
    pubs.request_rollback(db, applied, "pierre")
    assert pubs.apply_validated(db, "google", g) == 1 and "gratuit" not in g.negatives
    assert g.calls[-1] == ("campaignCriteria", [{"remove": applied["resultat"]["resource_name"]}])


def test_reports_are_per_platform(tmp_path):
    db = _db(tmp_path)
    pubs.save_report(db, "meta", pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS), None)
    pubs.save_report(db, "google", _google(), None)
    pubs.save_report(db, "meta", copy.deepcopy(pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS)), None)
    google_pending = [x for x in pubs.actions(db, "google") if x["statut"] == "proposee"]
    assert len(google_pending) == 6  # le nouveau rapport Meta ne remplace pas les propositions Google
    assert sum(x["statut"] == "proposee" for x in pubs.actions(db, "meta")) == 2
    assert pubs.latest_report(db, "google")["analyse"]["plateforme"] == "google"


def test_settings_roundtrip_per_platform(tmp_path):
    db = _db(tmp_path)
    pubs.save_settings(db, "google", {"pubs.google.cpa_cible": "42,5", "pubs.meta.cpa_cible": "x"})
    assert pubs.settings(db, "google")["pubs.google.cpa_cible"] == "42,5"
    assert pubs.settings(db, "meta")["pubs.meta.cpa_cible"] == ""
    assert pg.thresholds(pubs.settings(db, "google"))["cpa_cible"] == 42.5


# ------------------------------------------------------------------ moteur claude-ads, audit complet et atelier
def test_engine_scores_both_platforms():
    for mod in (pm, pg):
        a = mod.analyze(mod.demo_raw(), mod.DEMO_SETTINGS)
        sc = a["score"]
        assert 0 <= sc["note"] <= 100 and sc["categories"]
        assert all(c.get("statut") in ("pass", "fail", "unknown", "not_applicable") for c in a["controles"])


def test_atelier_works_and_audit_due(tmp_path):
    db = _db(tmp_path)
    assert pubs.audit_due(db, "google")
    wid = pubs.save_work(db, "audit", "Audit", {}, {"compte": {"a_corriger": 2}}, source="google")
    assert not pubs.audit_due(db, "google")
    assert pubs.works(db, "audit", "google")[0]["resultat"]["compte"]["a_corriger"] == 2
    pubs.delete_work(db, wid)
    assert pubs.works(db, "audit") == []
    pubs.set_param(db, "pubs.atelier.marque", '{"nom": "FLUGIA"}')
    assert pubs.param(db, "pubs.atelier.marque") == '{"nom": "FLUGIA"}'
    try:
        pubs.set_param(db, "autre.cle", "x")
        raise AssertionError("clé hors publicité acceptée")
    except ValueError:
        pass


def test_atelier_calculations():
    from flugia_tracking import pubs_atelier as A

    d = A.test_design(3, 20, 400)
    assert d["par_variante"] == 13914 and d["jours"] == 70
    over = A.check_limits({"concepts": [{"nom": "x", "google": {"titres": ["a" * 31, "ok"], "descriptions": ["b" * 80]},
                                         "meta": {"titre": "c" * 41}}]})
    assert len(over) == 2


def test_atelier_run_with_fake_claude():
    from flugia_tracking import pubs_atelier as A

    seen = {}

    def fake(system, prompt, schema):
        seen["system"], seen["prompt"] = system, prompt
        return {"resume": "ok", "sections": [], "actions": []}

    out, files = A.run("test_ab", {"taux_base_pct": 3, "effet_minimal_pct": 20, "visiteurs_jour": 400}, {}, caller=fake)
    assert out["calcul"]["jours"] == 70 and files == []
    assert "ads-test" in seen["system"] and "13914" in seen["prompt"]
    out, _ = A.run("images", {"brief": "x", "variantes": 1}, {}, caller=lambda s, p, sc: {"resume": "r", "variantes": [{"nom": "a", "hypothese": "h", "prompt": "p"}]})
    assert out["statut"] == "a_configurer"  # aucun modèle d'image par défaut



# ------------------------------------------------------------------ application vérifiée (essai à blanc, écriture, relecture)
def _meta_validated(tmp_path):
    db = _db(tmp_path)
    pubs.save_report(db, "meta", pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS), None)
    for x in pubs.actions(db, "meta"):
        pubs.decide(db, x["id"], True, "pierre")
    return db


def test_apply_is_dry_run_then_written_then_verified(tmp_path):
    db = _meta_validated(tmp_path)
    meta = FakeMeta({"a4": {"status": "ACTIVE"}, "s1": {"daily_budget": 4000}})
    assert pubs.apply_validated(db, "meta", meta) == 2
    assert [o for o, _ in meta.validations] == [o for o, _ in meta.posts]  # chaque écriture précédée de son essai à blanc
    assert meta.state == {"a4": {"status": "PAUSED"}, "s1": {"daily_budget": 4600}}
    done = pubs.actions(db, "meta")
    assert all(x["statut"] == "appliquee" and x["resultat"]["verifie"] for x in done)


def test_refused_write_changes_nothing(tmp_path):
    db = _meta_validated(tmp_path)
    meta = FakeMeta({"a4": {"status": "ACTIVE"}, "s1": {"daily_budget": 4000}}, refuse=True)
    assert pubs.apply_validated(db, "meta", meta) == 0
    assert meta.posts == [] and meta.state["s1"]["daily_budget"] == 4000
    errs = [x for x in pubs.actions(db, "meta") if x["statut"] == "erreur"]
    assert len(errs) == 2 and "ads_management" in errs[0]["erreur"]


def test_unconfirmed_write_is_flagged(tmp_path):
    db = _meta_validated(tmp_path)
    meta = FakeMeta({"a4": {"status": "ACTIVE"}, "s1": {"daily_budget": 4000}}, ignore_writes=True)
    assert pubs.apply_validated(db, "meta", meta) == 0
    errs = [x for x in pubs.actions(db, "meta") if x["statut"] == "erreur"]
    assert len(errs) == 2 and "état relu" in errs[0]["erreur"] and errs[0]["resultat"]["verifie"] is False


def test_google_dry_run_uses_validate_only_and_access_check(tmp_path):
    db = _db(tmp_path)
    pubs.save_report(db, "google", _google(), None)
    g = FakeGoogle()
    g.negatives["robot"] = "customers/123/campaignCriteria/3~77"
    res = pubs.check_access(db, "google", _GoogleCheck(g))
    assert res["ecriture"] is True and len(g.validations) >= 3 and g.calls == []  # rien n'a été modifié
    assert pubs.works(db, "verification", "google")[0]["resultat"]["ecriture"] is True
    res = pubs.check_access(db, "google", _GoogleCheck(FakeGoogle(refuse=True)))
    assert res["ecriture"] is False


class _GoogleCheck(FakeGoogle):
    """FakeGoogle + les lectures du test d'écriture."""
    def __init__(self, inner):
        self.__dict__ = inner.__dict__

    def search(self, q):
        if "LIMIT 1" in q and "ad_group_criterion" in q:
            return [{"adGroup": {"id": "101"}, "adGroupCriterion": {"criterionId": "1003", "status": "ENABLED", "keyword": {"text": "x"}}}]
        if "LIMIT 1" in q:
            return [{"campaignBudget": {"id": "9001", "name": "Budget", "amountMicros": "40000000"}}]
        return FakeGoogle.search(self, q)


def test_rapport_avancement_reel(tmp_path):
    """Le pourcentage suit les étapes réelles : il ne recule jamais et finit à 100 %."""
    class EmptyMeta:
        account = "act_1"

        def account_info(self):
            return {"name": "FLUGIA", "currency": "EUR"}

        def campaigns(self):
            return []

        adsets = ads = campaigns

        def insights(self, _preset):
            return []

        def _all(self, _path, _params):
            return []

        def _req(self, *_a, **_k):
            return {"data": []}

    db = DB(f"sqlite:///{tmp_path / 'p.db'}")
    seen = []
    pubs.run_report(db, "meta", EmptyMeta(), ai=False, progress=lambda p, s: seen.append((p, s)))
    pcts = [p for p, _ in seen]
    assert pcts == sorted(pcts) and pcts[-1] == 100 and len(seen) >= pm.FETCH_STEPS + 2
    assert seen[0][1] == "Lecture du compte"
    db.close()


def test_synthese_en_texte_reparee():
    """Claude renvoie parfois ses points en texte JSON mal formé : on retrouve titre, détail et priorité."""
    from flugia_tracking.pubs import clean_report, coerce_items

    bad = ('[{"titre":"Mettre en pause","detail":"Aucun prospect."},"priorite":"haute"},'
           '{"titre":"Relance","detail":"0 impression","priorite":"moyenne"}]')
    pts = coerce_items(bad)
    assert [p["titre"] for p in pts] == ["Mettre en pause", "Relance"]
    assert [p["priorite"] for p in pts] == ["haute", "moyenne"]
    assert clean_report({"points": '[{"titre": "a"}]', "resume": "texte"}) == {"points": [{"titre": "a"}], "resume": "texte"}


def test_google_lecture_simplifiee_si_requete_refusee():
    """Une lecture complémentaire refusée par Google (champ retiré d'une version de l'API) est retentée en version simplifiée."""
    from flugia_tracking import pubs_google as G

    class Fake:
        customer = "123"

        def search(self, q):
            if "url_expansion_opt_out" in q or ("campaign_asset" in q and "asset.type" in q):
                raise RuntimeError("Google Ads 400 : Unrecognized field · UNRECOGNIZED_FIELD")
            if q.startswith("SELECT campaign.id, campaign.name, campaign.status") and "FROM campaign WHERE" in q:
                return [{"campaign": {"id": "1", "name": "Search"}}]
            if "FROM campaign_asset" in q:
                return [{"campaign": {"id": "1"}, "campaignAsset": {"fieldType": "CALL"}}]
            return []

    raw = G.fetch(Fake(), lambda *_: None)
    assert raw["parametres_campagnes"] and raw["elements_campagne"]
    assert not [w for w in raw["avertissements"] if w.startswith(("parametres_campagnes", "elements_campagne"))]
