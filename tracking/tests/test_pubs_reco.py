"""Recommandation validée → modifications appliquées (compte Google Ads simulé, plan de Claude remplacé)."""
import re

from flugia_tracking import pubs as P
from flugia_tracking import pubs_reco as R
from flugia_tracking.db import DB


class FakeGoogle:
    customer = "111"

    def __init__(self):
        self.conv = {"1": {"name": "Appels à partir des annonces", "primary": True, "count": "ONE_PER_CLICK"},
                     "2": {"name": "Appel (+32 2 886 02 89)", "primary": True, "count": "ONE_PER_CLICK"},
                     "3": {"name": "Envoi de formulaire pour leads", "primary": True, "count": "MANY_PER_CLICK"}}
        self.writes, self.dry = [], []

    def search(self, q):
        if "FROM conversion_action WHERE conversion_action.id" in q:
            c = self.conv[re.search(r"id = (\d+)", q).group(1)]
            row = {"conversionAction": {"countingType": c["count"]}}
            if c["primary"]:
                row["conversionAction"]["primaryForGoal"] = True  # l'API omet les booléens à false
            return [row]
        if "FROM conversion_action" in q:
            return [{"conversionAction": {"id": k, "name": c["name"], "status": "ENABLED", "primaryForGoal": c["primary"],
                                          "countingType": c["count"]}} for k, c in self.conv.items()]
        return []

    def mutate(self, service, ops, validate_only=False):
        (self.dry if validate_only else self.writes).append((service, ops))
        if not validate_only:
            for op in ops:
                u = op["update"]
                c = self.conv[u["resourceName"].rsplit("/", 1)[1]]
                if "primaryForGoal" in u:
                    c["primary"] = u["primaryForGoal"]
                if "countingType" in u:
                    c["count"] = u["countingType"]
        return {"results": [{}]}


RECO = {"id": "G-CT1", "titre": "Corriger le double comptage des conversions",
        "detail": "Deux actions principales comptent le même appel : gardez-en une seule en principale. « Envoi de formulaire "
                  "pour leads » compte plusieurs conversions par clic : réglez-la sur une seule."}


def test_recommandation_appliquee_puis_verifiee(tmp_path, monkeypatch):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    P.init(db)
    g = FakeGoogle()
    monkeypatch.setattr(P, "VERIFY_PAUSE", 0)
    monkeypatch.setattr(R, "plan", lambda *a, **k: {"resume": "Une seule conversion d'appel principale, formulaire compté une fois.",
                                                  "operations": [
                                                      {"type": "set_conversion_primary", "cible_id": "2", "valeur": False,
                                                       "explication": "Doublon de l'appel"},
                                                      {"type": "set_conversion_counting", "cible_id": "3", "valeur": "ONE_PER_CLICK",
                                                       "explication": "Un lead par clic"},
                                                      {"type": "delete_everything", "cible_id": "1", "explication": "hors catalogue"},
                                                      {"type": "pause_campaign", "cible_id": "999", "explication": "objet inconnu"}],
                                                  "a_faire_a_la_main": ["Vérifier la balise d'appel sur le site"]})
    steps = []
    st = R.run(db, "google", g, RECO, api_key=None, progress=lambda p, s: steps.append(p))
    assert st["statut"] == "fait", st
    assert g.conv["2"]["primary"] is False and g.conv["3"]["count"] == "ONE_PER_CLICK" and g.conv["1"]["primary"] is True
    assert len(g.dry) >= 2 and len(g.writes) == 2           # essai à blanc de tout, puis écriture
    assert len(st["rejets"]) == 2 and st["manuel"] == ["Vérifier la balise d'appel sur le site"]
    assert steps[0] < steps[-1] == 100
    rows = [x for x in P.actions(db, "google") if (x.get("raison") or {}).get("reco")]
    assert {x["statut"] for x in rows} == {"appliquee"} and all((x.get("resultat") or {}).get("verifie") for x in rows)
    assert R.state(db, R.reco_key("google", RECO))["statut"] == "fait"
    # rien de ce qui vient d'une recommandation n'est réappliqué par la tâche « appliquer » habituelle
    assert P.apply_validated(db, "google", g) == 0


def test_rien_applique_si_un_essai_a_blanc_echoue(tmp_path, monkeypatch):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    P.init(db)
    g = FakeGoogle()

    def refuse(service, ops, validate_only=False):
        if validate_only and ops[0]["update"]["resourceName"].endswith("/3"):
            raise RuntimeError("Google Ads 400 : PERMISSION_DENIED")
        return FakeGoogle.mutate(g, service, ops, validate_only)
    g.mutate = refuse
    monkeypatch.setattr(R, "plan", lambda *a, **k: {"resume": "", "a_faire_a_la_main": [], "operations": [
        {"type": "set_conversion_primary", "cible_id": "2", "valeur": False, "explication": ""},
        {"type": "set_conversion_counting", "cible_id": "3", "valeur": "ONE_PER_CLICK", "explication": ""}]})
    st = R.run(db, "google", g, RECO, api_key=None)
    assert st["statut"] == "erreur" and "PERMISSION_DENIED" in st["erreur"]
    assert not g.writes and g.conv["2"]["primary"] is True
