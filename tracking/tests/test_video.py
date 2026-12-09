"""Création vidéo : validation du storyboard, base, stockage local, génération (Claude simulé)."""
from types import SimpleNamespace

import pytest

from flugia_tracking import video
from flugia_tracking.db import DB


def test_validate_cleans_and_bounds():
    sb = video.validate({
        "format": "4:3", "music": "inconnue",
        "scenes": [
            {"type": "title", "duration": 99, "text": "Bonjour   *FLUGIA*", "tone": "fluo", "transition": "zoom"},
            {"type": "screenshot", "duration": 4},                      # sans image : retirée
            {"type": "stat", "duration": 3, "value": "12 h", "label": "gagnées"},
            {"type": "list", "duration": 3, "title": "Étapes", "items": "Un\nDeux\n\nTrois"},
            {"type": "inconnu", "duration": 3},
            {"type": "outro", "duration": 0.2, "tagline": "x" * 500},
        ],
    })
    assert sb["format"] == "16:9" and sb["music"] == "none"
    kinds = [s["type"] for s in sb["scenes"]]
    assert kinds == ["title", "stat", "list", "outro"]
    title, stat, lst, outro = sb["scenes"]
    assert title["duration"] == 10 and "tone" not in title and title["transition"] == "fade"
    assert stat["value"] == "12"
    assert lst["items"] == ["Un", "Deux", "Trois"]
    assert outro["duration"] == 1.5 and len(outro["tagline"]) == 220


def test_total_seconds_counts_transition_overlap():
    sb = {"scenes": [{"duration": 3, "transition": "fade"}, {"duration": 3, "transition": "cut"}, {"duration": 3}]}
    assert video.total_seconds(sb) == 8.5


def test_crud_and_local_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "LOCAL_STORE", tmp_path / "store")
    db = DB(f"sqlite:///{tmp_path / 'v.db'}")
    video.init(db)
    st = video.Storage()
    assert not st.remote
    st.upload("inputs/x/1.png", b"png")
    vid = video.create(db, "Essai", {"format": "9:16", "captures": [{"ref": "capture-1", "path": "inputs/x/1.png"}]},
                       {"format": "9:16", "scenes": []}, "a@b.c")
    v = video.get(db, vid)
    assert v["statut"] == "brouillon" and v["brief"]["format"] == "9:16"
    video.queue(db, vid)
    assert video.get(db, vid)["statut"] == "en_file" and video.get(db, vid)["demande_le"]
    video.delete(db, st, vid)
    assert video.get(db, vid) is None and not (tmp_path / "store" / "inputs/x/1.png").exists()


def test_generate_storyboard_keeps_only_known_captures(monkeypatch):
    from flugia_tracking import presse

    answer = {"title": "Démo", "music": "cat-walk", "notes": "Ouverture calme.", "scenes": [
        {"type": "title", "duration": 3, "text": "Vos tâches, *déléguées*"},
        {"type": "screenshot", "duration": 4, "image": "capture-1", "title": "Le tableau"},
        {"type": "screenshot", "duration": 4, "image": "capture-inventee"},
        {"type": "outro", "duration": 3, "tagline": "FLUGIA"},
    ]}
    monkeypatch.setattr(presse, "_client", lambda key=None: SimpleNamespace())
    monkeypatch.setattr(presse, "_tool_call", lambda *a, **k: dict(answer))
    brief = {"format": "1:1", "duree": 15, "captures": [{"ref": "capture-1", "path": "inputs/v/1.png"}]}
    sb = video.generate_storyboard(brief, log=lambda m: None)
    assert [s["type"] for s in sb["scenes"]] == ["title", "screenshot", "outro"]
    assert sb["format"] == "1:1" and sb["music"] == "cat-walk" and sb["notes"]


def test_brief_prompt_lists_captures():
    p = video.brief_prompt({"objectif": "Lancer", "captures": [{"ref": "capture-1", "description": "écran d'accueil"}]})
    assert "capture-1" in p and "écran d'accueil" in p


@pytest.mark.skipif(not (video.VIDEO_DIR / "node_modules").exists(), reason="moteur vidéo non installé (npm ci dans video/)")
def test_render_one_locally(tmp_path, monkeypatch):
    import os

    browser = "/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None
    monkeypatch.setattr(video, "LOCAL_STORE", tmp_path / "store")
    db = DB(f"sqlite:///{tmp_path / 'v.db'}")
    video.init(db)
    st = video.Storage()
    sb = {"format": "1:1", "music": "none", "scenes": [
        {"type": "title", "duration": 1.5, "text": "Test *FLUGIA*", "transition": "cut"},
        {"type": "outro", "duration": 1.5, "tagline": "Fin"}]}
    vid = video.create(db, "Rendu test", {"format": "1:1"}, sb, None)
    path = video.render_one(db, st, vid, log=lambda m: None, browser=browser)
    v = video.get(db, vid)
    assert v["statut"] == "pret" and (tmp_path / "store" / path).stat().st_size > 10_000
