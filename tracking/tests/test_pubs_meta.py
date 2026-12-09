"""Pubs Meta : analyse (méthode claude-ads), garde-fous, application des actions validées (Meta simulé)."""
import copy

from flugia_tracking import pubs_meta as pm
from flugia_tracking.db import DB


def _db(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    pm.init(db)
    return db


def test_demo_decisions_and_proposals():
    a = pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS)
    dec = {r["id"]: r["decision"] for r in a["pubs"]}
    assert dec == {"a1": "pousser", "a2": "renouveler", "a3": "surveiller", "a4": "couper", "a5": "attendre", "a6": "attendre"}
    kinds = {(p["type"], p["cible_id"]): p for p in a["propositions"]}
    assert set(kinds) == {("pause_ad", "a4"), ("set_budget", "s1")}
    budget = kinds[("set_budget", "s1")]
    assert budget["avant"] == {"daily_budget": 4000} and budget["apres"] == {"daily_budget": 4600}
    assert all(g["ok"] for p in a["propositions"] for g in p["garde_fous"])
    assert a["evenement"] == "lead" and not a["demarrage_froid"]
    m13 = next(c for c in a["controles"] if c["id"] == "M13")
    assert not m13["ok"]  # ensemble s2 en apprentissage limité : 40 % des dépenses


def test_no_target_means_no_cost_decision():
    a = pm.analyze(pm.demo_raw(), {})
    assert a["propositions"] == []
    assert any(c["id"] == "CIBLE" for c in a["controles"])
    assert "couper" not in {r["decision"] for r in a["pubs"]}


def test_cold_start_blocks_cost_decisions():
    raw = pm.demo_raw()
    for w in ("stats_7j", "stats_28j"):
        for r in raw[w]:
            r["actions"] = []
    a = pm.analyze(raw, pm.DEMO_SETTINGS)
    assert a["demarrage_froid"] and a["propositions"] == []
    assert any(c["id"] == "FROID" for c in a["controles"])


def test_no_budget_change_during_learning():
    raw = pm.demo_raw()
    raw["ensembles"][0]["learning_stage_info"] = {"status": "LEARNING"}
    a = pm.analyze(raw, pm.DEMO_SETTINGS)
    assert not any(p["type"] == "set_budget" for p in a["propositions"])
    assert {r["decision"] for r in a["pubs"] if r["ensemble_id"] == "s1"} >= {"surveiller"}


def test_budget_increase_is_capped():
    a = pm.analyze(pm.demo_raw(), {**pm.DEMO_SETTINGS, "pubs.hausse_pct": "80"})
    p = next(p for p in a["propositions"] if p["type"] == "set_budget")
    assert p["apres"]["daily_budget"] == 4800  # plafond 20 %


def test_fatigue_port_matches_claude_ads_rules():
    def row(i, spend7, impr7, clicks7, f7, f28, ctr28_clicks, conv7=None, conv28=None, spend28=100.0):
        w7 = {"depense": spend7, "impressions": impr7, "clics": clicks7, "frequence": f7, "ctr": clicks7 / impr7 * 100,
              "conversions": conv7, "cpa": spend7 / conv7 if conv7 else None}
        w28 = {"depense": spend28, "impressions": 10000, "clics": ctr28_clicks, "frequence": f28, "ctr": ctr28_clicks / 100,
               "conversions": conv28, "cpa": spend28 / conv28 if conv28 else None}
        return {"id": i, "visuel_id": i, "7j": w7, "28j": w28}

    rows = [row("ctr", 60, 2000, 20, 2.0, 1.5, 200),      # CTR 1 % contre 2 % : -50 %, fréquence en hausse -> fatigue
            row("freq", 60, 2000, 20, 1.0, 1.5, 200),     # fréquence en baisse -> pas de fatigue
            row("vol", 40, 2000, 20, 2.0, 1.5, 200),      # dépense < 50 -> volume insuffisant
            row("cpa", 60, 2000, 40, 2.0, 1.5, 200, conv7=2, conv28=8)]  # CPA 30 contre 12,5 : +140 %
    f = pm.creative_fatigue(rows)["pubs"]
    assert f["ctr"]["fatigue"] and not f["freq"]["fatigue"] and not f["vol"]["fatigue"] and f["cpa"]["fatigue"]
    assert round(f["ctr"]["baisse_ctr_pct"]) == 50


class FakeMeta:
    def __init__(self, state):
        self.state = state
        self.posts = []

    def get(self, oid, fields):
        return {fields: self.state[oid][fields]}

    def post(self, oid, data):
        self.posts.append((oid, data))
        for k, v in data.items():
            self.state[oid][k] = v if k == "status" else int(v)
        return {"success": True}


def test_apply_only_validated_and_rollback(tmp_path):
    db = _db(tmp_path)
    a = pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS)
    pm.save_report(db, a, {"resume": "ok", "points": [], "serie": []})
    acts = pm.actions(db)
    assert {x["statut"] for x in acts} == {"proposee"}
    fake = FakeMeta({"a4": {"status": "ACTIVE"}, "s1": {"daily_budget": 4000}})
    assert pm.apply_validated(db, fake) == 0  # rien de validé : rien n'est écrit
    pause = next(x for x in acts if x["type"] == "pause_ad")
    budget = next(x for x in acts if x["type"] == "set_budget")
    pm.decide(db, pause["id"], True, "pierre")
    pm.decide(db, budget["id"], False, "pierre")
    assert pm.apply_validated(db, fake) == 1
    assert fake.posts == [("a4", {"status": "PAUSED"})] and fake.state["a4"]["status"] == "PAUSED"
    done = next(x for x in pm.actions(db) if x["id"] == pause["id"])
    assert done["statut"] == "appliquee"
    pm.request_rollback(db, done, "pierre")
    assert pm.apply_validated(db, fake) == 1
    assert fake.state["a4"]["status"] == "ACTIVE"
    assert next(x for x in pm.actions(db) if x["id"] == pause["id"])["statut"] == "annulee"


def test_apply_refuses_when_state_changed(tmp_path):
    db = _db(tmp_path)
    a = pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS)
    pm.save_report(db, a, None)
    budget = next(x for x in pm.actions(db) if x["type"] == "set_budget")
    pm.decide(db, budget["id"], True, "pierre")
    fake = FakeMeta({"s1": {"daily_budget": 5000}})  # modifié à la main entre-temps
    assert pm.apply_validated(db, fake) == 0 and fake.posts == []
    err = next(x for x in pm.actions(db) if x["id"] == budget["id"])
    assert err["statut"] == "erreur" and "changé" in err["erreur"]


def test_new_report_replaces_pending_proposals(tmp_path):
    db = _db(tmp_path)
    a = pm.analyze(pm.demo_raw(), pm.DEMO_SETTINGS)
    pm.save_report(db, a, None)
    pm.save_report(db, copy.deepcopy(a), None)
    acts = pm.actions(db)
    assert sum(x["statut"] == "proposee" for x in acts) == 2 and sum(x["statut"] == "refusee" for x in acts) == 2
    assert pm.latest_report(db)["analyse"]["devise"] == "EUR"


def test_settings_roundtrip(tmp_path):
    db = _db(tmp_path)
    pm.save_settings(db, {"pubs.cpa_cible": "22,5", "pubs.inconnu": "x"})
    s = pm.settings(db)
    assert s["pubs.cpa_cible"] == "22,5" and pm.thresholds(s)["cpa_cible"] == 22.5
