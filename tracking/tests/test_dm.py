import random

from flugia_tracking import dm
from flugia_tracking.db import DB


def test_keyword_hit_ignores_case_accents_and_partial_words():
    assert dm.keyword_hit("Je veux le GUIDE svp 🙏", "guide") == "guide"
    assert dm.keyword_hit("démo !", "DEMO") == "demo"
    assert dm.keyword_hit("guidée", "guide") is None  # mot entier seulement
    assert dm.keyword_hit("le guide ia stp", "ebook, guide ia") == "guide ia"
    assert dm.keyword_hit("n'importe quoi", "*") == "*"
    assert dm.keyword_hit("rien", "") is None


def test_post_matches():
    assert dm.post_matches("", "123")
    assert dm.post_matches("123", "123")
    assert dm.post_matches("456", "123_456")  # Facebook : PAGEID_POSTID
    assert dm.post_matches("https://www.instagram.com/reel/AbC12/", "999", "https://www.instagram.com/reel/AbC12/")
    assert not dm.post_matches("https://www.instagram.com/p/XYZ/", "999", "https://www.instagram.com/p/AbC12/")
    assert dm.post_matches("https://www.facebook.com/flugia/posts/456", "123_456")


def test_render_and_utm():
    assert dm.render("Hello {prenom} 👋", nom="Sophie Dubois") == "Hello Sophie 👋"
    assert dm.render("Hello {prenom}, merci", username="@sophie.be") == "Hello sophie.be, merci"
    assert dm.render("Hello {prenom}, merci") == "Hello, merci"
    u = dm.with_utm("https://flugia.com/guide?utm_source=x", "instagram", "guide-ia")
    assert "utm_source=x" in u and "utm_medium=dm" in u and "utm_campaign=guide-ia" in u
    assert dm.public_reply("a\n\nb", random.Random(0)) in ("a", "b")
    assert dm.is_robot("facebookexternalhit/1.1") and not dm.is_robot("Mozilla/5.0 (iPhone)")


def test_link_base_from_database_url():
    assert dm.link_base("postgresql://postgres:x@db.fklqbarlyxyzxvlsnaeu.supabase.co:5432/postgres") == \
        "https://fklqbarlyxyzxvlsnaeu.supabase.co/functions/v1/r/"
    assert dm.link_base("postgresql://postgres.fklqbarlyxyzxvlsnaeu:x@aws-0-eu-west-1.pooler.supabase.com:6543/postgres").startswith(
        "https://fklqbarlyxyzxvlsnaeu.supabase.co")
    assert dm.link_base("postgresql://pilotage_ui.fklqbarlyxyzxvlsnaeu:p%40ss@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=require") == \
        "https://fklqbarlyxyzxvlsnaeu.supabase.co/functions/v1/r/"
    assert dm.link_base("", "https://go.flugia.com/r") == "https://go.flugia.com/r/"


def test_save_linkedin_flow_and_report(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    dm.init(db)
    aid = dm.save_automation(db, {"nom": "Livre blanc", "reseau": "linkedin", "mots_cles": "AIACT", "exiger_abonnement": 1,
                                  "message": "Bonjour {prenom}, voici le lien :", "lien": "https://flugia.com/lb"})
    auto = dm.list_automations(db)[0]
    assert auto["exiger_abonnement"] == 0  # seulement possible sur Instagram
    people = dm.parse_people("Sophie Dubois | https://www.linkedin.com/in/sophie | AIACT\n\nThomas")
    assert [p["nom"] for p in people] == ["Sophie Dubois", "Thomas"] and people[0]["commentaire"] == "AIACT"
    base = "https://x.supabase.co/functions/v1/r/"
    r = dm.add_linkedin_person(db, auto, "Sophie Dubois", "https://www.linkedin.com/in/sophie", "AIACT", base)
    assert r["message"].startswith("Bonjour Sophie, voici le lien :\n" + base)
    assert dm.add_linkedin_person(db, auto, "Sophie Dubois", "https://www.linkedin.com/in/sophie/", "", base) is None  # doublon
    dm.mark_sent(db, r["id"])
    code = r["message"].rsplit("/", 1)[-1]
    for robot in (1, 0, 0):
        db.execute("INSERT INTO ui_dm_clics (id, code, automation_id, contact_id, clique_le, robot) VALUES (?, ?, ?, ?, ?, ?)",
                   (f"c{robot}{random.random()}", code, aid, r["id"], "2026-12-06T10:00:00+00:00", robot))
    data = dm.load(db)
    row = dm.summary(data["automations"], data["contacts"], data["clics"])[0]
    assert (row["personnes"], row["liens_envoyes"], row["clics"], row["cliqueurs"], row["taux_clic"]) == (1, 1, 2, 1, 100.0)
    assert dm.per_person(data["contacts"], data["clics"])[0]["clics"] == 2


def test_seed_demo(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    dm.seed_demo(db)
    data = dm.load(db)
    assert len(data["automations"]) == 3 and len(data["contacts"]) > 100


def test_two_links_tracked_or_not(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    dm.init(db)
    dm.save_automation(db, {"nom": "Deux liens", "reseau": "linkedin", "mots_cles": "X", "message": "Bonjour {prenom}",
                            "lien": "https://flugia.com/guide", "lien2": "https://flugia.com", "bouton2": "Site", "lien2_suivi": 0})
    auto = dm.list_automations(db)[0]
    assert [(l["no"], l["suivi"]) for l in dm.links(auto)] == [(1, 1), (2, 0)]
    base = "https://x.supabase.co/functions/v1/r/"
    r = dm.add_linkedin_person(db, auto, "Jan Maes", "", "", base)
    lines = r["message"].split("\n")
    assert lines[1].startswith(base) and lines[2] == "https://flugia.com"  # seul le 1er lien est suivi
    assert len(db.query("SELECT * FROM ui_dm_liens")) == 1
    dm.mark_sent(db, r["id"])
    code = lines[1].rsplit("/", 1)[-1]
    db.execute("INSERT INTO ui_dm_clics (id, code, automation_id, contact_id, clique_le, robot, no) VALUES ('c', ?, ?, ?, '2026-12-06', 0, 1)",
               (code, auto["id"], r["id"]))
    data = dm.load(db)
    pl = dm.per_link(data["automations"], data["contacts"], data["clics"])
    assert [(x["no"], x["clics"], x["taux_clic"]) for x in pl] == [(1, 1, 100.0), (2, None, None)]


def test_upgrade_adds_columns_to_old_tables(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 't.db'}")
    db.execute("CREATE TABLE ui_dm_liens (code TEXT PRIMARY KEY, automation_id TEXT, contact_id TEXT, url TEXT NOT NULL, cree_le TEXT)")
    db.commit()
    dm.init(db)
    db.execute("INSERT INTO ui_dm_liens (code, url, no) VALUES ('a', 'u', 2)")


def test_linkedin_post_urn_and_comptes():
    assert dm.linkedin_post_urn("https://www.linkedin.com/feed/update/urn:li:activity:7401234567890123456/") == \
        "urn:li:activity:7401234567890123456"
    assert dm.linkedin_post_urn("https://www.linkedin.com/posts/flugia_ia-activity-7401234567890123456-AbCd") == \
        "urn:li:activity:7401234567890123456"
    assert dm.linkedin_post_urn("") is None
    comptes = [{"id": "1", "reseau": "meta", "actif": 1, "ig_id": "9"}, {"id": "2", "reseau": "meta", "actif": 1},
               {"id": "li:3", "reseau": "linkedin", "actif": 1}, {"id": "li:4", "reseau": "linkedin", "actif": 0}]
    assert [c["id"] for c in dm.comptes_for(comptes, "instagram")] == ["1"]
    assert [c["id"] for c in dm.comptes_for(comptes, "facebook")] == ["1", "2"]
    assert [c["id"] for c in dm.comptes_for(comptes, "linkedin")] == ["li:3"]
