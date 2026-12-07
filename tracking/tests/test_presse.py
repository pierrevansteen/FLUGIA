"""Relations presse : collecte, dédoublonnage, notation (IA simulée), communiqué A4."""
from types import SimpleNamespace

import pytest

from flugia_tracking import presse
from flugia_tracking.db import DB

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>L'AI Act reporté pour les PME - Le Soir</title><link>https://www.lesoir.be/a?utm_source=x</link>
<pubDate>Fri, 04 Dec 2026 10:00:00 GMT</pubDate><source url="https://lesoir.be">Le Soir</source><description>&lt;b&gt;Bruxelles&lt;/b&gt; recule</description></item>
<item><title>OpenAI lance un agent</title><link>https://techcrunch.com/b</link><pubDate>Fri, 04 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><title>EU AI rules</title>
<link rel="alternate" href="https://sifted.eu/c"/><published>2026-12-04T08:00:00Z</published><summary>Summary</summary></entry></feed>"""


class FakeClient:
    """Imite anthropic.Anthropic : renvoie un bloc tool_use avec les données fournies."""

    def __init__(self, data):
        self.data, self.calls = data, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input=self.data(kw) if callable(self.data) else self.data)])


@pytest.fixture
def db(tmp_path):
    d = DB(f"sqlite:///{tmp_path / 't.db'}")
    presse.init(d)
    return d


def test_parse_rss_and_atom():
    items = presse.parse_feed(RSS, origine="google_news", langue="fr", pays="BE")
    assert items[0]["titre"] == "L'AI Act reporté pour les PME"  # nom du média retiré
    assert items[0]["source"] == "Le Soir" and items[0]["extrait"] == "Bruxelles recule"
    assert items[0]["publie_le"].startswith("2026-12-04T10:00")
    atom = presse.parse_feed(ATOM, source="Sifted")
    assert atom[0]["url"] == "https://sifted.eu/c" and atom[0]["source"] == "Sifted"
    assert presse.parse_feed("pas du xml") == []


def test_clean_url_ignores_tracking():
    assert presse.clean_url("https://www.Lesoir.be/a/?utm_source=x&id=2#top") == "https://lesoir.be/a?id=2"


def test_collect_dedup_and_keywords(db, monkeypatch):
    cfg = {"gdelt": {"requetes": []}, "google_news": [{"q": "ia"}], "rss": [{"nom": "TC", "url": "u"}], "mots_cles": ["PME"]}
    monkeypatch.setattr(presse, "fetch_feed", lambda url, **kw: presse.parse_feed(RSS, **kw))
    # les dates de démonstration sont « anciennes » : on neutralise le filtre de fraîcheur
    monkeypatch.setattr(presse, "_date", lambda v: None)
    out = presse.collect(db, cfg, log=lambda *_: None)
    assert out["nouveaux"] == 2  # le même flux lu deux fois n'est enregistré qu'une fois
    assert presse.collect(db, cfg, log=lambda *_: None)["nouveaux"] == 0
    kw = {r["titre"]: r["mots_cles"] for r in db.query("SELECT titre, mots_cles FROM ui_presse_articles")}
    assert kw["L'AI Act reporté pour les PME"] == "PME"


def _seed_articles(db):
    now = presse.now_iso()
    for i, t in enumerate(["AI Act delayed", "Brussels pauses AI rules", "Celebrity gossip"]):
        db.execute("INSERT INTO ui_presse_articles (id, url, titre, source, publie_le, collecte_le, mots_cles) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (f"a{i}", f"https://x/{i}", t, "Src", now, now, "AI Act" if i == 0 else ""))
    db.commit()


def test_score_creates_subject_and_marks_articles(db):
    _seed_articles(db)
    client = FakeClient({"sujets": [{"titre": "Report de l'AI Act", "resume": "r", "pourquoi_maintenant": "p", "angle_belge": "a",
                                     "question_debat": "q ?", "notes": {"actualite": 20, "interet_belge": 20, "potentiel_debat": 22, "legitimite": 18},
                                     "format": "commentaire court", "urgence": "72 h", "medias_cibles": ["L'Echo"], "article_ids": ["a0", "a1", "inconnu"]}]})
    saved = presse.score(db, client=client, cfg={"mots_cles": ["AI Act"]}, log=lambda *_: None)
    assert saved[0]["score"] == 85  # 80 + 5 de bonus (mot-clé suivi)
    subs = presse.load_subjects(db)
    assert subs[0]["titre"] == "Report de l'AI Act" and subs[0]["details"]["mots_cles"] == ["AI Act"]
    states = {r["id"]: r["sujet_id"] for r in db.query("SELECT id, sujet_id FROM ui_presse_articles")}
    assert states["a0"] == states["a1"] == subs[0]["id"] and states["a2"] == "-"
    assert client.calls[0]["tools"][0]["name"] == "enregistrer_sujets" and client.calls[0]["tool_choice"] == {"type": "auto"}
    # second passage : plus rien à analyser
    assert presse.score(db, client=client, cfg={}, log=lambda *_: None) == []


def test_positions_and_press_release(db):
    p = dict(presse.DEFAULT_PARAMS, **{"presse.porte_parole": "Alex Martin", "presse.contact_email": "presse@exemple.be"})
    sujet = {"titre": "T", "resume": "R", "details": {"angle_belge": "A", "question_debat": "Q ?"}}
    pos = FakeClient({"positions": presse.DEMO_POSITIONS})
    assert len(presse.positions(sujet, [], p, client=pos)) == 2
    cp = presse.communique(sujet, presse.DEMO_POSITIONS[0], [], p, "fr", client=FakeClient(dict(presse.DEMO_CP)))
    assert cp["langue"] == "fr" and presse.word_count(cp) <= presse.MAX_MOTS
    page = presse.to_html(cp, p)
    for must in ("Communiqué de presse", "Pour diffusion immédiate", "Bruxelles, le", 'class="quote"', "À propos de Alex Martin",
                 'href="mailto:presse@exemple.be"', 'href="https://flugia.com"'):
        assert must in page
    assert "À propos de FLUGIA" in presse.to_html(dict(cp, flugia=True), p)  # option « Mettre en avant FLUGIA »
    txt = presse.to_text(dict(cp, langue="nl"), p)
    assert txt.startswith("PERSBERICHT") and "Brussel," in txt and "zegt Alex Martin" in txt
    assert presse.to_docx(cp, p)[:2] == b"PK"  # fichier Word (zip)


def test_alert_text_threshold():
    sujets = [{"titre": "Fort", "score": 82, "nouveau": True, "urgence": "24 h", "angle_belge": "x"},
              {"titre": "Faible", "score": 40, "nouveau": True}, {"titre": "Ancien", "score": 90, "nouveau": False}]
    txt = presse.alert_text(sujets, 70)
    assert "Fort" in txt and "Faible" not in txt and "Ancien" not in txt
    assert presse.alert_text(sujets[1:2], 70) is None


def test_press_release_not_promotional_by_default():
    p = dict(presse.DEFAULT_PARAMS)
    sujet = {"titre": "T", "resume": "R", "details": {}}
    client = FakeClient(dict(presse.DEMO_CP))
    cp = presse.communique(sujet, presse.DEMO_POSITIONS[0], [], p, "fr", client=client)
    prompt = client.calls[0]["messages"][0]["content"]
    assert "Ne pas faire la promotion de FLUGIA" in prompt and "Pierre van Steenberghe, CEO FLUGIA" in prompt
    assert cp["flugia"] is False and presse.flugia_mentions(presse.DEMO_CP) <= 1
    client_on = FakeClient(dict(presse.DEMO_CP))
    presse.communique(sujet, presse.DEMO_POSITIONS[0], [], p, "fr", client=client_on, mettre_en_avant=True)
    assert "FLUGIA peut être évoquée" in client_on.calls[0]["messages"][0]["content"]


def test_linkedin_post():
    p = dict(presse.DEFAULT_PARAMS)
    li = presse.linkedin({"titre": "T"}, presse.DEMO_CP, p, "fr", client=FakeClient(dict(presse.DEMO_LI)))
    assert li["texte"].startswith(presse.DEMO_LI["accroches"][0]) and li["texte"].endswith("#FuturDuTravail")
    checks = dict((t.split(" ")[0], ok) for ok, t in presse.li_checks(li["texte"]))
    assert all(ok for ok, _t in presse.li_checks(li["texte"]))
    assert not presse.li_checks(li["texte"] + "\n\nhttps://flugia.com")[3][0]  # lien interdit dans le post
    assert presse.li_share_url("a b").endswith("text=a+b")


def test_unsourced_references_are_flagged():
    assert presse.unsourced_refs("Une étude publiée cette semaine montre que l'IA progresse.")
    assert presse.unsourced_refs("Des experts estiment que la bulle va éclater.")
    assert not presse.unsourced_refs("Une étude de l'OCDE montre que l'IA progresse.")
    assert not presse.unsourced_refs("Selon un article du Financial Times, l'IA progresse.")
    assert not presse.unsourced_refs("Une étude relayée cette semaine par Reuters estime que l'IA progresse.")
    assert not presse.unsourced_refs("Volgens een studie van de KU Leuven groeit AI.")
    assert not presse.cp_unsourced(presse.DEMO_CP)
    assert "TOUJOURS sa source nommée" in presse.CP_RULES


def test_tool_call_retries_then_reads_json():
    """Sans appel d'outil, une relance est faite ; un JSON renvoyé en texte est accepté."""
    calls = []

    class TextClient:
        def __init__(self):
            self.messages = SimpleNamespace(create=self._create)

        def _create(self, **kw):
            calls.append(kw)
            text = "Voici ma réponse." if len(calls) == 1 else 'Réponse : ```json\n{"positions": [1, 2]}\n```'
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])

    out = presse._tool_call(TextClient(), "sys", "prompt", presse.POSITIONS_TOOL)
    assert out == {"positions": [1, 2]} and len(calls) == 2


def test_word_count_rule_and_export_name():
    from datetime import date
    p = dict(presse.DEFAULT_PARAMS)
    cp = dict(presse.DEMO_CP, langue="fr")
    base = presse.word_count(cp, p)
    # le titre (et ce qui le précède) ne compte pas
    assert presse.word_count(dict(cp, titre=cp["titre"] + " avec beaucoup plus de mots dans le titre"), p) == base
    # le sous-titre, le chapô et la citation comptent
    assert presse.word_count(dict(cp, sous_titre=cp["sous_titre"] + " deux mots"), p) == base + 2
    name = presse.export_name({"titre": "Agents IA : la pénurie menace les PME belges ?"}, "pdf", date(2026, 12, 5))
    assert name == "2026-12-05 - Agents IA la pénurie menace les PME belges.pdf"
    assert presse.export_name({"titre": "AI-agents: personeelstekort"}, "docx", date(2026, 12, 5)) == "2026-12-05 - AI-agents personeelstekort.docx"


def test_translate_and_fit_page():
    p = dict(presse.DEFAULT_PARAMS)
    nl = dict(presse.DEMO_CP, titre="AI-agents: het personeelstekort bedreigt Belgische kmo's meer dan AI")
    tr = presse.translate(dict(presse.DEMO_CP, langue="fr", valide_le="x"), "nl", p, client=FakeClient(nl))
    assert tr["langue"] == "nl" and tr["traduit_de"] == "fr" and tr["titre"].startswith("AI-agents")
    assert presse.export_name(tr, "pdf").endswith("AI-agents het personeelstekort bedreigt Belgische kmo s meer dan AI.pdf")
    # texte trop long : raccourci automatiquement
    long_cp = dict(presse.DEMO_CP, langue="fr", paragraphes=[x + " mot" * 200 for x in presse.DEMO_CP["paragraphes"]])
    fake = FakeClient(dict(presse.DEMO_CP))
    out = presse._fit_page(fake, "s", long_cp, p)
    assert presse.word_count(out, p) <= presse.MAX_MOTS and len(fake.calls) == 1


def test_cp_rules_opinion_and_two_sources_max():
    rules = presse.CP_RULES
    assert "DEUX AU MAXIMUM" in rules and "PRISE DE POSITION" in rules
    assert "sources_citees" in presse.CP_TOOL["input_schema"]["required"]
    cp = {"chapo": "Selon Reuters, X. Pour Jean, c'est une erreur.", "citation": "",
          "paragraphes": ["D'après l'OCDE, 40 % des PME.", "Selon Le Soir, Y. Selon Les Echos, Z."]}
    assert presse.cp_sources(cp) == 4
    ok = {**cp, "paragraphes": ["D'après l'OCDE, 40 % des PME."],
          "sources_citees": [{"source": "Reuters", "role": "actualite"}, {"source": "OCDE", "role": "chiffre"}]}
    assert presse.cp_sources(ok) == 2


def test_closed_subjects_stay_loadable(tmp_path):
    from flugia_tracking.db import DB
    db = DB(f"sqlite:///{tmp_path / 's.db'}")
    presse.init(db)
    db.execute("INSERT INTO ui_presse_sujets (id, cree_le, maj_le, titre, statut) VALUES ('s1', '2020-01-01', '2020-01-01', 'Vieux', 'archive')")
    db.commit()
    assert [s["statut"] for s in presse.load_subjects(db)] == ["archive"] and "archive" in presse.CLOS
