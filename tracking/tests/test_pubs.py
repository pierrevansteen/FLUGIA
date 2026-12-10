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
    assert not next(c for c in a["controles"] if c["id"] == "M13")["ok"]  # 40 % en apprentissage limité : seuil claude-ads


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
    assert negs == ["1|chatbot gratuit site web", "1|chatgpt gratuit", "3|emploi comptable bruxelles"]  # « agent ia service client » gardé
    budget = next(p for p in a["propositions"] if p["type"] == "set_campaign_budget")
    assert budget["avant"] == {"amount_micros": 40_000_000} and budget["apres"] == {"amount_micros": 46_000_000}
    checks = {c["id"]: c["ok"] for c in a["controles"]}
    assert checks["G42"] and not checks["G16"] and not checks["G39"] and not checks["G21"] and checks["G14"]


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
    assert a["demarrage_froid"] and a["propositions"] == [] and a["termes"]["candidats"] == []


# ------------------------------------------------------------------ validation et application
class FakeMeta:
    def __init__(self, state):
        self.state, self.posts = state, []

    def get(self, oid, fields):
        return {fields: self.state[oid][fields]}

    def post(self, oid, data):
        self.posts.append((oid, data))
        for k, v in data.items():
            self.state[oid][k] = v if k == "status" else int(v)


class FakeGoogle:
    customer = "123"

    def __init__(self):
        self.status = {"101~1003": "ENABLED", "103~1005": "ENABLED"}
        self.budget = {"9001": 40_000_000}
        self.negatives = {}
        self.calls = []

    def search(self, q):
        if "FROM ad_group_criterion" in q:
            key = q.split("ad_group.id = ")[1].split(" ")[0] + "~" + q.split("criterion_id = ")[1].strip()
            return [{"adGroupCriterion": {"status": self.status[key]}}]
        if "FROM campaign_budget" in q:
            return [{"campaignBudget": {"amountMicros": str(self.budget[q.split("= ")[-1].strip()])}}]
        text = q.split("keyword.text = '")[1].split("' AND")[0]
        return [{"campaignCriterion": {"resourceName": self.negatives[text]}}] if text in self.negatives else []

    def mutate(self, service, ops):
        self.calls.append((service, ops))
        op = ops[0]
        if "update" in op and service == "adGroupCriteria":
            self.status[op["update"]["resourceName"].rsplit("/", 1)[1]] = op["update"]["status"]
        elif "update" in op:
            self.budget[op["update"]["resourceName"].rsplit("/", 1)[1]] = int(op["update"]["amountMicros"])
        elif "create" in op:
            rn = f"customers/123/campaignCriteria/1~{len(self.negatives) + 1}"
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
    neg = next(x for x in acts if x["cible_id"] == "1|chatgpt gratuit")
    bud = next(x for x in acts if x["type"] == "set_campaign_budget")
    kw = next(x for x in acts if x["cible_id"] == "101~1003")
    for x in (neg, bud, kw):
        pubs.decide(db, x["id"], True, "pierre")
    g = FakeGoogle()
    assert pubs.apply_validated(db, "google", g) == 3
    assert g.budget["9001"] == 46_000_000 and g.status["101~1003"] == "PAUSED" and "chatgpt gratuit" in g.negatives
    applied = next(x for x in pubs.actions(db) if x["id"] == neg["id"])
    assert applied["resultat"]["resource_name"].startswith("customers/123/campaignCriteria/")
    pubs.request_rollback(db, applied, "pierre")
    assert pubs.apply_validated(db, "google", g) == 1 and "chatgpt gratuit" not in g.negatives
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
