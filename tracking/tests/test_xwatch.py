"""Veille X : lecture limitée de l'API (simulée), formats, statistiques, analyse (IA simulée)."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from flugia_tracking import xwatch as xw
from flugia_tracking.db import DB

CFG = {"max_posts_par_compte": 10, "relecture_hebdomadaire": True,
       "comptes": [{"compte": "OpenAI", "categorie": "Laboratoire"}, {"compte": "Inexistant", "categorie": "Outil"}]}


@pytest.fixture
def db(tmp_path):
    d = DB(f"sqlite:///{tmp_path / 't.db'}")
    xw.init(d)
    return d


def tweet(i, text="Hello", created="2026-12-01T10:00:00Z", **kw):
    return {"id": str(i), "text": text, "created_at": created, "lang": "en",
            "public_metrics": {"like_count": 100 * i, "retweet_count": 10, "reply_count": 5, "quote_count": 1,
                               "bookmark_count": 2, "impression_count": 10000}, **kw}


class FakeX:
    def __init__(self, status=200):
        self.calls, self.status = [], status

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url.removeprefix(xw.API), dict(params or {})))
        path = url.removeprefix(xw.API)
        if path == "/users/by":
            body = {"data": [{"id": "42", "username": "OpenAI", "name": "OpenAI", "public_metrics": {"followers_count": 4_000_000}}]}
        elif path == "/users/42/tweets":
            body = {"data": [tweet(1, attachments={"media_keys": ["m1"]}), tweet(2, entities={"urls": [{"expanded_url": "https://openai.com/x"}]}),
                             tweet(3, in_reply_to_user_id="999")],
                    "includes": {"media": [{"media_key": "m1", "type": "video"}]}}
            if params.get("since_id"):
                body = {"meta": {"result_count": 0}}
        elif path == "/tweets":
            body = {"data": [tweet(1, attachments={"media_keys": ["m1"]}) | {"public_metrics": {"like_count": 999, "impression_count": 50000}}],
                    "includes": {"media": [{"media_key": "m1", "type": "video"}]}}
        else:
            body = {}
        return SimpleNamespace(status_code=self.status, json=lambda: body, raise_for_status=lambda: None)


def test_no_token_skips(db):
    assert xw.run(db, None, CFG, session=FakeX(), log=lambda *_: None) == {"ignore": "jeton manquant"}


def test_run_reads_new_posts_only_and_classifies(db):
    fx = FakeX()
    tue = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)  # mardi
    out = xw.run(db, "tok", CFG, session=fx, now=tue, log=lambda *_: None)
    assert out["nouveaux"] == 2 and out["introuvables"] == ["Inexistant"]  # la réponse à un autre compte est écartée
    posts = {p["id"]: p for p in xw.load_posts(db, days=3650)}
    assert posts["1"]["format"] == "video" and posts["2"]["format"] == "lien"
    assert posts["1"]["engagement"] == 100 + 10 + 5 + 1 and posts["1"]["taux"] == 1.16
    assert {c["compte"]: c["statut"] for c in xw.load_comptes(db)} == {"OpenAI": "ok", "Inexistant": "introuvable"}
    # second passage le lendemain : profil déjà connu (pas relu), et seuls les posts plus récents sont demandés
    fx2 = FakeX()
    xw.run(db, "tok", CFG, session=fx2, now=datetime(2026, 12, 2, 18, tzinfo=timezone.utc), log=lambda *_: None)
    paths = [c[0] for c in fx2.calls]
    assert "/users/by" in paths  # le compte introuvable est retenté
    tl = [c[1] for c in fx2.calls if c[0] == "/users/42/tweets"][0]
    assert tl["since_id"] in ("1", "2") and tl["max_results"] == 10


def test_monday_refreshes_week_metrics(db):
    xw.run(db, "tok", CFG, session=FakeX(), now=datetime(2026, 12, 4, 18, tzinfo=timezone.utc), log=lambda *_: None)
    fx = FakeX()
    out = xw.run(db, "tok", CFG, session=fx, now=datetime(2026, 12, 7, 18, tzinfo=timezone.utc), log=lambda *_: None)  # lundi
    assert out["relus"] == 1
    assert {p["id"]: p["likes"] for p in xw.load_posts(db, days=3650)}["1"] == 999


def test_out_of_credits_is_reported(db):
    out = xw.run(db, "tok", CFG, session=FakeX(status=402), log=lambda *_: None)
    assert "Crédits X épuisés" in out["erreur"]


def test_classify_thread_and_quote():
    assert xw.classify({"referenced_tweets": [{"type": "replied_to"}]}, {}) == "fil"
    assert xw.classify({"referenced_tweets": [{"type": "quoted"}]}, {}) == "citation"
    assert xw.classify({"entities": {"urls": [{"expanded_url": "https://x.com/a/status/1/photo/1"}]}}, {}) == "texte"


def test_stats_and_analyse():
    posts = [{"compte": "A", "format": "video", "engagement": 100, "taux": 1.0, "texte": "a", "impressions": 1},
             {"compte": "A", "format": "texte", "engagement": 10, "taux": None, "texte": "b", "impressions": 0},
             {"compte": "B", "format": "video", "engagement": 300, "taux": 2.0, "texte": "c", "impressions": 1}]
    f = xw.by_format(posts)
    assert f[0]["format"] == "Vidéo" and f[0]["posts"] == 2
    a = xw.by_account(posts, [{"compte": "B", "abonnes": 5, "categorie": "Outil"}])
    assert a[0]["compte"] == "B" and a[0]["abonnes"] == 5

    seen = {}

    def create(**kw):
        seen["prompt"] = kw["messages"][0]["content"]
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name="analyse_veille_x",
                                                        input={"constats": ["x"], "a_eviter": [], "idees": []})])

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    assert xw.analyse(posts, client=client)["constats"] == ["x"]
    assert "FLUGIA" in seen["prompt"] and "@B" in seen["prompt"]


def test_config_lists_major_ai_accounts():
    names = {c["compte"] for c in xw.config()["comptes"]}
    assert {"OpenAI", "AnthropicAI", "GoogleDeepMind", "MistralAI"} <= names
