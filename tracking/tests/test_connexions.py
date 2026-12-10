import time

import pytest

from flugia_tracking import connexions as C
from flugia_tracking import pubs_meta as pm
from flugia_tracking.collectors.meta import MetaCollector
from flugia_tracking.db import DB

KEY = "cle-de-test"


@pytest.fixture
def db(tmp_path):
    d = DB(f"sqlite:///{tmp_path / 'c.db'}")
    C.init(d)
    yield d
    d.close()


def test_chiffrement_et_etat_signe():
    enc = C.encrypt(KEY, "secret")
    assert "secret" not in enc and C.decrypt(KEY, enc) == "secret"
    with pytest.raises(C.ConnexionError):
        C.decrypt("autre-cle", enc)
    st = C.make_state(KEY, "google")
    assert C.check_state(KEY, st) == "google"
    with pytest.raises(C.ConnexionError):
        C.check_state("autre-cle", st)
    with pytest.raises(C.ConnexionError):
        C.check_state(KEY, st.replace("google", "meta", 1))
    with pytest.raises(C.ConnexionError):
        C.check_state(KEY, C.make_state(KEY, "meta", ts=int(time.time()) - C.STATE_TTL - 5))


def test_parcours_google_choix_puis_deconnexion(db, monkeypatch):
    comptes = [{"id": "1112223333", "nom": "FLUGIA", "gestionnaire": "9998887777", "detail": "x"},
               {"id": "4445556666", "nom": "Test", "gestionnaire": None, "detail": "y"}]
    C.store_authorization(db, KEY, "google", "refresh-1", comptes, None, "pierre")
    assert C.get(db, "google")["statut"] == "a_choisir"
    assert C.overrides(db, KEY) == {}  # rien d'imposé tant que le compte n'est pas choisi
    C.choose(db, "google", "1112223333")
    env = {"GOOGLE_ADS_CUSTOMER_ID": "ancien", "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "ancien"}
    C.apply_env(db, env, KEY)
    assert env == {"GOOGLE_ADS_CUSTOMER_ID": "1112223333", "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "9998887777",
                   "GOOGLE_ADS_REFRESH_TOKEN": "refresh-1"}
    revoked = []
    monkeypatch.setattr(C.requests, "post", lambda url, **kw: revoked.append((url, kw.get("params"))))
    assert C.disconnect(db, KEY, "google") is None
    assert revoked == [("https://oauth2.googleapis.com/revoke", {"token": "refresh-1"})]
    row = C.get(db, "google")
    assert row["statut"] == "deconnecte" and row["jeton"] is None
    env = {"GOOGLE_ADS_CUSTOMER_ID": "secret-github", "GOOGLE_SERVICE_ACCOUNT_JSON": "{}"}
    C.apply_env(db, env, KEY)
    assert "GOOGLE_ADS_CUSTOMER_ID" not in env  # déconnecté : la plateforme est ignorée malgré les secrets GitHub
    C.reset(db, "google")
    assert C.get(db, "google") is None and C.overrides(db, KEY) == {}


def test_meta_un_seul_compte_connecte_d_office(db):
    C.store_authorization(db, KEY, "meta", "jeton-long", [{"id": "act_42", "nom": "FLUGIA", "gestionnaire": None, "detail": ""}],
                          "2027-02-01T00:00:00+00:00", None)
    assert C.get(db, "meta")["statut"] == "connecte"
    env = {"META_ACCESS_TOKEN": "organique"}
    C.apply_env(db, env, KEY)
    assert env["META_ADS_ACCESS_TOKEN"] == "jeton-long" and env["META_AD_ACCOUNT_ID"] == "act_42"
    assert env["META_ACCESS_TOKEN"] == "organique"  # le jeton Instagram / page n'est pas touché
    client = pm.client_from_env(env.get)
    assert client.token == "jeton-long" and client.account == "act_42"


def test_sans_cle_les_secrets_github_restent(db):
    C.store_authorization(db, KEY, "meta", "t", [{"id": "act_1", "nom": "A", "gestionnaire": None, "detail": ""}], None, None)
    env = {"META_AD_ACCOUNT_ID": "act_github"}
    C.apply_env(db, env, key=None)
    assert env == {"META_AD_ACCOUNT_ID": "act_github"}


def test_collecteur_meta_avec_seul_acces_pub(monkeypatch):
    for k in ("META_ACCESS_TOKEN", "META_IG_USER_ID", "META_PAGE_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("META_ADS_ACCESS_TOKEN", "t")
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "act_1")
    assert MetaCollector().enabled()
    monkeypatch.delenv("META_AD_ACCOUNT_ID")
    assert not MetaCollector().enabled()


def test_liste_des_comptes_google(monkeypatch):
    class R:
        def __init__(self, data, code=200):
            self._d, self.status_code, self.text = data, code, ""

        def json(self):
            return self._d

    monkeypatch.setattr(C.requests, "get", lambda url, **kw: R({"resourceNames": ["customers/9998887777"]}))
    rows = [{"customerClient": {"id": "9998887777", "descriptiveName": "MCC", "manager": True, "status": "ENABLED"}},
            {"customerClient": {"id": "1112223333", "descriptiveName": "FLUGIA", "manager": False, "status": "ENABLED"}},
            {"customerClient": {"id": "5556667777", "descriptiveName": "Fermé", "manager": False, "status": "CANCELED"}}]
    monkeypatch.setattr(C.requests, "post", lambda url, **kw: R({"results": rows}))
    accs = C.google_accounts("at", None)
    assert accs == [{"id": "1112223333", "nom": "FLUGIA", "gestionnaire": "9998887777",
                     "detail": "111-222-3333 · via 999-888-7777"}]


def test_meta_passe_a_la_version_indiquee(monkeypatch):
    calls = []

    class R:
        def __init__(self, code, data):
            self.status_code, self._d, self.text, self.content = code, data, "", b"x"

        def json(self):
            return self._d

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        if "/v26.0/" in url:
            return R(400, {"error": {"message": "(#2635) You are calling a deprecated version of the Ads API. "
                                                "Please upgrade to the latest version: v27.0."}})
        return R(200, {"data": [{"id": "1"}]})

    monkeypatch.setattr(pm.requests, "get", fake_get)
    client = pm.MetaAds("t", "act_1", "v26.0")
    assert client._req("GET", "act_1/ads") == {"data": [{"id": "1"}]}
    assert calls == ["https://graph.facebook.com/v26.0/act_1/ads", "https://graph.facebook.com/v27.0/act_1/ads"]
    assert client.base.endswith("/v27.0")
