"""Réalisation sur mesure : scènes signature, migration des colonnes, orchestration du réalisateur IA (Claude Code simulé)."""
import json

import pytest

from flugia_tracking import video, video_agent
from flugia_tracking.db import DB


def test_signature_scenes_validation():
    sb = video.validate({"scenes": [
        {"type": "brand", "duration": 3},
        {"type": "prompt", "duration": 3, "text": "x" * 200},
        {"type": "bars", "duration": 4, "items": ["Marketing : 6", "Ventes : 4 h", "pas un chiffre"]},
        {"type": "bars", "duration": 4, "items": ["Seul : 3"]},                      # une seule barre : retirée
        {"type": "compare", "duration": 4, "before": "capture-1"},                     # sans « après » : retirée
        {"type": "compare", "duration": 4, "before": "capture-1", "after": "capture-2"},
        {"type": "cards", "duration": 4, "items": [f"Carte {i} — texte" for i in range(9)]},
        {"type": "hub", "duration": 4, "items": ["Gmail", "Odoo", "Shopify"]},
    ]})
    kinds = [s["type"] for s in sb["scenes"]]
    assert kinds == ["brand", "prompt", "bars", "compare", "cards", "hub"]
    by = {s["type"]: s for s in sb["scenes"]}
    assert len(by["prompt"]["text"]) == 90
    assert by["bars"]["items"] == ["Marketing : 6", "Ventes : 4 h"]
    assert len(by["cards"]["items"]) == 6 and by["cards"]["tone"] == "dark"
    assert video.image_fields("compare") == ["before", "after"]


def test_init_adds_columns_to_existing_table(tmp_path):
    db = DB(f"sqlite:///{tmp_path / 'old.db'}")
    db.execute(video.SCHEMA[0])  # table d'avant la réalisation sur mesure
    db.execute("INSERT INTO ui_videos (id, cree_le, maj_le, titre) VALUES ('aaaaaaaaaaaa', 't', 't', 'Ancienne')")
    db.commit()
    video.init(db)
    v = video.get(db, "aaaaaaaaaaaa")
    assert v["mode"] == "studio" and v["agent"] == {}


def _custom_video(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "LOCAL_STORE", tmp_path / "store")
    db = DB(f"sqlite:///{tmp_path / 'v.db'}")
    video.init(db)
    st = video.Storage()
    st.upload("inputs/x/1.png", b"png")
    brief = {"format": "9:16", "duree": 30, "objectif": "Lancement",
             "captures": [{"ref": "capture-1", "path": "inputs/x/1.png", "description": "accueil"}]}
    agent = video_agent.new_agent(["brand-ink-open", "deck-deal-flyin"], "spectaculaire", "nuit et néons")
    vid = video.create(db, "Lancement", brief, None, "a@b.c", mode="sur_mesure", agent=agent)
    return db, st, vid


def test_storyboard_then_realisation(tmp_path, monkeypatch):
    db, st, vid = _custom_video(tmp_path, monkeypatch)
    seen = {}

    def fake_runner(ws, prompt, budget, on_line):
        seen.setdefault("budgets", []).append(budget)
        seen["brief"] = (ws / "brief.md").read_text()
        assert (ws / "charte.md").exists() and (ws / "assets" / "logo-flugia.svg").exists()
        assert (ws / "assets" / "captures" / "1.png").read_bytes() == b"png"
        if "PHASE 1" in prompt:
            (ws / "storyboard.md").write_text("# Storyboard\n| 1 | 0–3 s | brand-ink-open |")
        else:
            assert (ws / "storyboard.md").read_text().startswith("# Storyboard")
            (ws / "film" / "out").mkdir(parents=True)
            (ws / "film" / "src.tsx").write_text("export {}")
            (ws / "film" / "out" / "final.mp4").write_bytes(b"mp4")
        for ev in ({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "x"}}]}},
                   {"type": "result", "total_cost_usd": 1.25, "num_turns": 3}):
            for line in video_agent.summarize_event(ev):
                on_line(line)
        return {"type": "result", "total_cost_usd": 1.25, "result": "Film réalisé."}

    video_agent.request(db, vid, "storyboard")
    assert video.get(db, vid)["statut"] == "agent_storyboard"
    video_agent.run_phase(db, st, vid, "storyboard", log=lambda m: None, runner=fake_runner)
    v = video.get(db, vid)
    assert v["statut"] == "a_valider" and v["agent"]["proposition"].startswith("# Storyboard")
    assert "brand-ink-open" in seen["brief"] and "nuit et néons" in seen["brief"] and "accueil" in seen["brief"]

    video_agent.request(db, vid, "realisation", "Finir sur l'essai gratuit")
    video_agent.run_phase(db, st, vid, "realisation", log=lambda m: None, runner=fake_runner)
    v = video.get(db, vid)
    assert v["statut"] == "pret" and v["fichier"] == f"outputs/{vid}.mp4"
    assert v["agent"]["projet"] == f"outputs/{vid}-projet.zip" and v["agent"]["cout"] == 2.5
    assert "Finir sur l'essai gratuit" in seen["brief"]
    assert seen["budgets"] == [video_agent.BUDGET_STORYBOARD, video_agent.BUDGETS["spectaculaire"][1]]
    assert any("Write" in line for line in v["agent"]["journal"])
    video.delete(db, st, vid)
    assert not (tmp_path / "store" / f"outputs/{vid}-projet.zip").exists()


def test_failure_is_recorded(tmp_path, monkeypatch):
    db, st, vid = _custom_video(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError):
        video_agent.run_phase(db, st, vid, "realisation", log=lambda m: None, runner=lambda *a: {})
    with pytest.raises(RuntimeError, match="storyboard.md"):
        video_agent.run_phase(db, st, vid, "storyboard", log=lambda m: None, runner=lambda *a: {"total_cost_usd": 0.4})
    v = video.get(db, vid)
    assert v["statut"] == "erreur" and "storyboard.md" in v["erreur"] and v["agent"]["cout"] == 0.4
    with pytest.raises(ValueError):
        video_agent.run_phase(db, st, "../etc", "storyboard")


def test_safe_env_hides_application_secrets(monkeypatch):
    for k in ("DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GITHUB_TOKEN"):
        monkeypatch.setenv(k, "secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    env = video_agent.safe_env()
    assert env["ANTHROPIC_API_KEY"] == "sk-test"
    assert not {"DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GITHUB_TOKEN"} & set(env)
    assert json.dumps(env).count("secret") == 0


def test_run_claude_streams_events(tmp_path, monkeypatch):
    """Plomberie du sous-processus avec un faux binaire `claude` qui émet du stream-json."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "claude"
    fake.write_text("#!/bin/sh\n"
                    "test -z \"$DATABASE_URL\" || exit 3\n"
                    "echo '{\"type\":\"assistant\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"Je lis le brief\"}]}}'\n"
                    "echo 'ligne libre'\n"
                    "echo '{\"type\":\"result\",\"total_cost_usd\":0.5,\"num_turns\":2,\"result\":\"ok\"}'\n")
    fake.chmod(0o755)
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("skill")
    monkeypatch.setattr(video_agent, "SKILL_DIR", skill)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("DATABASE_URL", "postgres://secret")
    lines = []
    final = video_agent.run_claude(tmp_path, "prompt", 1.0, lines.append)
    assert final["total_cost_usd"] == 0.5
    assert lines[0] == "💬 Je lis le brief" and "ligne libre" in lines and lines[-1].startswith("✅")
