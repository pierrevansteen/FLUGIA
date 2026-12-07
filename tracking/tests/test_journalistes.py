"""Fichier presse : signatures, mise à jour, ciblage, e-mails (IA simulée)."""
import json
from types import SimpleNamespace

import pytest

from flugia_tracking import journalistes as jr
from flugia_tracking import presse
from flugia_tracking.db import DB

GEN = {jr.norm(x) for x in ["Belga", "Le Vif", "Redactie"]}


@pytest.fixture
def db(tmp_path):
    d = DB(f"sqlite:///{tmp_path / 't.db'}")
    presse.init(d)
    jr.init(d)
    return d


def test_split_authors_and_clean():
    assert jr.split_authors("Jean Dupont et Marie Martin", GEN) == ["Jean Dupont", "Marie Martin"]
    assert jr.split_authors("Belga Belga", GEN) == [] and jr.split_authors("Redactie", GEN) == []
    assert presse.clean_author("rtbf.info@rtbf.be (Marc Sirlereau)") == "Marc Sirlereau"
    assert presse.clean_author("Par Jeanne Durand") == "Jeanne Durand"


def test_authors_from_html():
    page = '<script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","author":[{"name":"Vincent Merckx","url":"https://x/a"}]}]}</script>'
    assert jr.authors_from_html(page) == [("Vincent Merckx", "https://x/a")]
    assert jr.authors_from_html('<meta name="author" content="Didier Sanz">') == [("Didier Sanz", None)]


def test_rss_author_is_kept():
    xml = ('<rss><channel><item><title>L\'IA arrive dans les PME</title><link>https://www.lalibre.be/a</link>'
           '<dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">Alexis Buisson</dc:creator></item></channel></rss>')
    assert presse.parse_feed(xml, source="La Libre")[0]["auteur"] == "Alexis Buisson"


def test_update_recommend_and_contacts(db):
    now = presse.now_iso()
    rows = [("a1", "L'IA et l'emploi dans les PME belges", "Le Vif", "Camille Lambert"),
            ("a2", "Les agents IA transforment les métiers de bureau", "Le Vif", "Camille Lambert"),
            ("a3", "Match de football ce soir", "Le Vif", "Camille Lambert"),  # sans lien avec l'IA : ignoré
            ("a4", "OpenAI lance un nouvel agent", "Knack", "Belga")]  # signature d'agence : ignorée
    for i, t, src, au in rows:
        db.execute("INSERT INTO ui_presse_articles (id, url, titre, source, pays, langue, publie_le, collecte_le, auteur) "
                   "VALUES (?, ?, ?, ?, 'BE', 'fr', ?, ?, ?)", (i, f"https://x/{i}", t, src, now, now, au))
    db.commit()
    assert jr.update(db, {"signatures_generiques": ["belga"], "medias": []}, log=lambda *_: None)["journalistes"] == 1
    j = jr.load(db)[0]
    assert j["nom"] == "Camille Lambert" and j["nb_ia"] == 2
    sujet = {"titre": "Agents IA et emploi dans les PME", "resume": "", "details": {"medias_cibles": ["Le Vif"]}}
    reco = jr.recommend(sujet, {"titre": "", "chapo": "", "langue": "fr"}, jr.load(db))
    assert reco[0]["id"] == j["id"] and any("média visé" in r for r in reco[0]["raisons"])
    fake = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(content=[SimpleNamespace(
        type="tool_use", name="rediger_emails", input={"emails": [{"journaliste_id": j["id"], "objet": "o", "message": "m"},
                                                                   {"journaliste_id": "inconnu", "objet": "x", "message": "y"}]})])))
    mails = jr.pitches(sujet, dict(presse.DEMO_CP), [j], dict(presse.DEFAULT_PARAMS), client=fake)
    assert len(mails) == 1
    jr.save_contacts(db, "s1", "fr", mails)
    c = jr.load_contacts(db)[0]
    jr.update_contact(db, c["id"], statut="envoye")
    assert jr.load_contacts(db)[0]["envoye_le"]
    key = jr.save_journalist(db, {"nom": "Anne Martin", "media": "L'Echo", "email": "a@b.be"})
    assert any(x["id"] == key and x["source"] == "manuel" for x in jr.load(db))


def test_mail_links():
    assert jr.gmail_url("a@b.be", "Objet é", "Ligne 1\nLigne 2").startswith("https://mail.google.com/mail/?view=cm&fs=1&to=a%40b.be&su=Objet%20%C3%A9")
    assert jr.mailto_url(None, "o", "m") == "mailto:?subject=o&body=m"


def test_fiche_edit_delete(db):
    jr.init(db)
    key = jr.save_journalist(db, {"nom": "Anne Martin", "media": "L'Echo", "email": "anne@lecho.be", "email_source": "publie"})
    j = next(x for x in jr.load(db) if x["id"] == key)
    assert j["email_source"] == "publie"
    jr.save_journalist(db, {**j, "nom": "Anne Martin-Dupont", "notes": "rubrique tech"})
    j = next(x for x in jr.load(db) if x["id"] == key)
    assert j["nom"] == "Anne Martin-Dupont" and j["email_source"] == "publie" and j["notes"] == "rubrique tech"
    jr.save_journalist(db, {**j, "email": "autre@lecho.be", "email_source": None})
    assert next(x for x in jr.load(db) if x["id"] == key)["email_source"] == "manuel"
    jr.save_contacts(db, "s1", "fr", [{"journaliste_id": key, "objet": "o", "message": "m"}])
    jr.delete_journalist(db, key)
    assert all(x["id"] != key for x in jr.load(db))
    assert not jr.load_contacts(db)
    # la collecte de nuit ne recrée pas une fiche supprimée
    db.execute("UPDATE ui_presse_journalistes SET source = 'auto' WHERE id = ?", (key,))
    db.commit()
    assert all(x["id"] != key for x in jr.load(db))


def test_smtp_send_with_attachment():
    cfg = jr.smtp_config({"SMTP_USER": "pierre@flugia.com", "SMTP_PASSWORD": "abcd efgh ijkl mnop", "SMTP_FROM_NAME": "Pierre"}.get)
    assert cfg["host"] == "smtp.gmail.com" and cfg["port"] == 465 and cfg["password"] == "abcdefghijklmnop"
    assert jr.smtp_config({}.get) is None
    sent = {}

    class FakeSMTP:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): sent["login"] = (u, p)
        def send_message(self, m): sent["msg"] = m

    jr.send_email(cfg, "anne@lecho.be", "Objet", "Bonjour", b"%PDF-1.4 test", "2026-12-05 - Titre.pdf", smtp_factory=lambda c: FakeSMTP())
    msg = sent["msg"]
    att = [part for part in msg.iter_attachments()]
    assert sent["login"][0] == "pierre@flugia.com" and msg["To"] == "anne@lecho.be"
    assert len(att) == 1 and att[0].get_filename() == "2026-12-05 - Titre.pdf" and att[0].get_content_type() == "application/pdf"
    assert att[0].get_content() == b"%PDF-1.4 test"
    with pytest.raises(ValueError):
        jr.send_email(cfg, "pas-une-adresse", "o", "m", smtp_factory=lambda c: FakeSMTP())


def test_delete_draft_only_removes_unsent(tmp_path):
    from flugia_tracking import journalistes as jr
    from flugia_tracking.db import DB
    db = DB(f"sqlite:///{tmp_path / 'd.db'}")
    jr.init(db)
    db.execute("INSERT INTO ui_presse_contacts (id, journaliste_id, sujet_id, langue, objet, message, statut, cree_le, maj_le) "
               "VALUES ('a', 'j1', 's1', 'fr', 'o', 'm', 'brouillon', 'x', 'x'), ('b', 'j2', 's1', 'fr', 'o', 'm', 'envoye', 'x', 'x')")
    db.commit()
    assert jr.delete_draft(db, "a") and not jr.delete_draft(db, "b")
    assert [r["id"] for r in db.query("SELECT id FROM ui_presse_contacts")] == ["b"]
