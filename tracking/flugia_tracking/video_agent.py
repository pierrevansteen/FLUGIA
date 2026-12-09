"""Réalisation sur mesure : un « réalisateur IA » (Claude Code + skill video-shotcraft complet) réalise la vidéo.

Contrairement au studio (scènes prédéfinies, rendu en 3 à 6 minutes), ce mode donne à Claude Code l'intégralité du skill
video-shotcraft (https://github.com/Vincentwei1021/video-shotcraft, Apache-2.0 : 124 cartes / 150 plans, démos, modèle
Ink Press, méthode en six étapes) et le laisse écrire un projet Remotion dédié. Deux phases, chacune lancée par le workflow
GitHub Actions video-agent.yml :

  1. storyboard  : Claude lit le brief, les plans choisis dans la bibliothèque et la charte FLUGIA, puis rédige un
                   storyboard détaillé (storyboard.md) — sans rien produire. La vidéo passe « à valider » ;
  2. réalisation : une fois le storyboard validé (avec d'éventuels retours), Claude écrit le projet, contrôle des images
                   fixes, rend le MP4 final, qui est déposé dans Supabase Storage avec le projet source (zip).

Garde-fous :
  - budget plafonné par phase (claude --max-budget-usd) et coût réel enregistré ;
  - Claude travaille dans un dossier temporaire hors du dépôt, avec un environnement réduit au strict nécessaire
    (clé Anthropic, PATH, HOME) : il ne voit ni la base de données, ni Supabase, ni GitHub ;
  - seuls les chiffres, citations et captures du brief peuvent apparaître à l'écran (consigne explicite).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Callable

from . import video as vd

SHOTCRAFT_REPO = "https://github.com/Vincentwei1021/video-shotcraft"
SHOTCRAFT_REF = "24243efc76d8b73f5d21345f3bd077eb68ad7777"  # version épinglée (mise à jour : changer ce commit et video-agent.yml)
SKILL_DIR = Path(os.environ.get("SHOTCRAFT_SKILL_DIR", Path.home() / ".claude" / "skills" / "video-shotcraft"))
MODEL = os.environ.get("VIDEO_AGENT_MODEL", vd.MODEL)

# Formules de budget (dollars US, plafond de la phase de réalisation ; la phase storyboard est plafonnée à part)
BUDGETS = {
    "essentiel": ("Essentiel · 6 à 10 plans, plafond 12 $", 12.0),
    "spectaculaire": ("Spectaculaire · film de lancement, plafond 30 $", 30.0),
}
BUDGET_STORYBOARD = 4.0
PHASES = {"storyboard": "agent_storyboard", "realisation": "agent_realisation"}
JOURNAL_MAX = 160

CHARTE = """# Charte FLUGIA (à respecter dans tout le film)

- Nom : toujours « FLUGIA » en capitales. Signature : « Vos AI Co-Workers ». Site : flugia.com.
- Police : Inter (Google Fonts, @remotion/google-fonts/Inter), graisses 400 à 800, titres serrés (letter-spacing -0.03em).
- Couleurs : encre #0F0F0F, bleu d'action #4361EE, bleu profond #1334CB, bleu principal #008CFC, cyan #4CC9F0,
  nuit #0B1020, fond clair #FFFFFF / #F4F7FB. Dégradé de marque : linear-gradient(90deg, #4361EE 0%, #4CC9F0 100%).
- Logo : assets/logo-flugia.svg (ne pas le déformer, ni le recolorer sauf en blanc sur fond sombre).
- Ton : professionnel et chaleureux, concret, bénéfice client ; FLUGIA est une entreprise belge (Bruxelles) qui propose des
  AI Co-Workers pour PME, commerces et indépendants, sous contrôle humain, conformes RGPD et AI Act, essai gratuit 15 jours.
- Interdits : chiffres, citations, logos de clients ou de partenaires qui ne figurent pas dans le brief ; fausses captures
  présentées comme réelles ; musique ou sons sans licence d'usage commercial.
"""


def statut_for(phase: str) -> str:
    return PHASES[phase]


def new_agent(plans: list[str], budget: str, intentions: str = "") -> dict:
    return {"plans": plans[:24], "budget": budget if budget in BUDGETS else "essentiel", "intentions": intentions[:2000],
            "phase": None, "proposition": None, "retours": [], "journal": [], "cout": 0.0, "projet": None, "essais": 0}


def request(db, vid: str, phase: str, retours: str | None = None) -> dict:
    """Prépare une phase (statut, retours) avant de déclencher le workflow."""
    v = vd.get(db, vid)
    if not v:
        raise RuntimeError("Vidéo introuvable")
    agent = v.get("agent") or new_agent([], "essentiel")
    if retours and retours.strip():
        agent.setdefault("retours", []).append({"le": vd.now(), "texte": retours.strip()[:3000], "phase": phase})
    agent["phase"] = phase
    agent["demande_le"] = vd.now()
    _journal(agent, f"Phase « {phase} » demandée")
    vd.save(db, vid, agent=agent, statut=statut_for(phase), erreur=None, demande_le=vd.now())
    return agent


def _journal(agent: dict, line: str) -> None:
    j = agent.setdefault("journal", [])
    j.append(f"{time.strftime('%H:%M:%S')} {line[:400]}")
    del j[:-JOURNAL_MAX]


# ------------------------------------------------------------------ espace de travail
def _plans_index() -> dict:
    data = json.loads((vd.ROOT / "config" / "video_plans.json").read_text(encoding="utf-8"))
    return {p["cle"]: p for p in data["plans"]}


def brief_markdown(v: dict) -> str:
    brief = v.get("brief") or {}
    agent = v.get("agent") or {}
    idx = _plans_index()
    lines = [f"# Brief vidéo : {v['titre']}", "", vd.brief_prompt(brief), ""]
    caps = brief.get("captures") or []
    if caps:
        lines += ["## Captures fournies (dossier assets/captures/)", ""]
        lines += [f"- assets/captures/{Path(c['path']).name} — {c.get('description') or c.get('nom') or 'capture du produit'}"
                  for c in caps if c.get("path")]
        lines.append("")
    if agent.get("intentions"):
        lines += ["## Intentions de réalisation", "", agent["intentions"], ""]
    if agent.get("plans"):
        lines += ["## Plans de la bibliothèque video-shotcraft demandés par l'équipe", "",
                  "Utilise ces cartes (references/shots/ et demos/ du skill) en priorité, adaptées à FLUGIA :", ""]
        for k in agent["plans"]:
            p = idx.get(k)
            lines.append(f"- {k}" + (f" ({p['categorie']}, énergie {p['energie']}) : {p['description']}" if p else ""))
        lines.append("")
    if agent.get("retours"):
        lines += ["## Retours de l'équipe (à appliquer en priorité, le plus récent en dernier)", ""]
        lines += [f"- [{r.get('phase')}] {r['texte']}" for r in agent["retours"]]
        lines.append("")
    return "\n".join(lines)


def prepare_workspace(v: dict, storage: vd.Storage, phase: str, root: Path) -> Path:
    ws = root / f"film-{v['id']}"
    (ws / "assets" / "captures").mkdir(parents=True, exist_ok=True)
    (ws / "brief.md").write_text(brief_markdown(v), encoding="utf-8")
    (ws / "charte.md").write_text(CHARTE, encoding="utf-8")
    shutil.copyfile(vd.VIDEO_DIR / "public" / "logo-flugia.svg", ws / "assets" / "logo-flugia.svg")
    for c in (v.get("brief") or {}).get("captures") or []:
        if c.get("path"):
            (ws / "assets" / "captures" / Path(c["path"]).name).write_bytes(storage.download(c["path"]))
    prop = (v.get("agent") or {}).get("proposition")
    if phase == "realisation" and prop:
        (ws / "storyboard.md").write_text(prop, encoding="utf-8")
    return ws


def prompt_for(phase: str, v: dict) -> str:
    fmt = (v.get("brief") or {}).get("format", "16:9")
    size = {"16:9": "1920×1080", "9:16": "1080×1920", "1:1": "1080×1080"}.get(fmt, "1920×1080")
    common = (
        "Tu es le réalisateur vidéo de FLUGIA. Utilise le skill video-shotcraft (lis son SKILL.md puis les références utiles). "
        "Le dossier courant contient brief.md (le brief de l'équipe), charte.md (charte graphique obligatoire) et assets/ "
        "(logo et captures réelles du produit). Il n'y a pas de site à capturer : n'utilise que ces captures, n'ouvre aucun "
        "site externe sauf pour télécharger des polices ou des paquets npm. Tous les textes à l'écran sont dans la langue du "
        "brief. N'invente aucun chiffre, aucune citation, aucun logo de client ou de partenaire. Ne pose aucune question : "
        "personne ne peut te répondre ; décide toi-même et note tes hypothèses. "
    )
    if phase == "storyboard":
        return common + (
            "PHASE 1 — STORYBOARD SEULEMENT. Suis les étapes de cadrage et de storyboard du skill (mode «共同创作 » / "
            "guided-free-creation : produit, direction visuelle, correspondance des plans, storyboard final), mais "
            "n'écris aucun code vidéo et ne rends rien. Écris un seul fichier storyboard.md, en français, destiné à l'équipe "
            "marketing (pas aux développeurs) : 1) l'intention et la direction visuelle en 3 phrases ; 2) un tableau des plans "
            "(n°, début–fin en secondes, carte video-shotcraft utilisée, ce qu'on voit, texte à l'écran exact, son) ; "
            "3) musique et rythme ; 4) les risques ou hypothèses. Durée et format : ceux du brief "
            f"({fmt}, {size}). Si brief.md liste des plans demandés, utilise-les là où ils servent le propos et dis lesquels "
            "tu écartes et pourquoi. Quand storyboard.md est écrit, arrête-toi."
        )
    return common + (
        "PHASE 2 — RÉALISATION. storyboard.md a été validé par l'équipe (les retours éventuels sont dans brief.md et passent "
        "avant le storyboard). Réalise le film en suivant le pipeline du skill (references/pipeline.md) : crée un projet "
        f"Remotion dans le dossier film/ (format {fmt}, {size}, 30 i/s), en adaptant les démos des cartes choisies à la charte "
        "FLUGIA ; contrôle des images fixes clés et corrige ce qui ne va pas ; pour la musique, utilise une piste libre de droits "
        "pour usage commercial (BGM listées par le skill) ou aucune. Rends le film final en H.264 dans film/out/final.mp4. "
        "Garde le projet propre (pas de fichiers temporaires). Termine par un court résumé de ce qui a été réalisé."
    )


# ------------------------------------------------------------------ exécution de Claude Code
def safe_env() -> dict:
    """Environnement minimal pour Claude Code : aucun secret de l'application n'y figure."""
    keep = {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "TERM", "NODE_OPTIONS", "SHELL",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REMOTION_BROWSER"}
    env = {k: v for k, v in os.environ.items() if k in keep}
    env["ANTHROPIC_API_KEY"] = os.environ.get("ANTHROPIC_API_KEY", "")
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


def summarize_event(ev: dict) -> list[str]:
    """Une ligne de journal lisible par action de Claude (texte, outil utilisé, fin de phase)."""
    out: list[str] = []
    if ev.get("type") == "assistant":
        for block in (ev.get("message") or {}).get("content") or []:
            if block.get("type") == "text" and block.get("text", "").strip():
                out.append("💬 " + re.sub(r"\s+", " ", block["text"]).strip()[:300])
            elif block.get("type") == "tool_use":
                inp = block.get("input") or {}
                target = inp.get("file_path") or inp.get("path") or inp.get("pattern") or inp.get("command") or inp.get("description") or ""
                out.append(f"🔧 {block.get('name')} {re.sub(r'\s+', ' ', str(target))[:160]}".rstrip())
    elif ev.get("type") == "result":
        out.append(f"✅ Phase terminée · {ev.get('num_turns', '?')} étapes · {ev.get('total_cost_usd', 0):.2f} $"
                   if not ev.get("is_error") else f"⚠️ Fin en erreur : {str(ev.get('result') or ev.get('subtype'))[:300]}")
    return out


def run_claude(ws: Path, prompt: str, budget: float, on_line: Callable[[str], None], timeout: int = 6600) -> dict:
    """Lance `claude -p` en mode non interactif et retourne l'événement final (coût, erreur, résumé)."""
    claude = shutil.which("claude")
    if not claude:
        raise RuntimeError("Claude Code n'est pas installé (npm i -g @anthropic-ai/claude-code)")
    if not (SKILL_DIR / "SKILL.md").exists():
        raise RuntimeError(f"Skill video-shotcraft introuvable dans {SKILL_DIR}")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY manquant")
    cmd = [claude, "-p", prompt, "--output-format", "stream-json", "--verbose", "--model", MODEL,
           "--max-budget-usd", f"{budget:.2f}", "--dangerously-skip-permissions", "--add-dir", str(SKILL_DIR)]
    final: dict = {}
    proc = subprocess.Popen(cmd, cwd=ws, env=safe_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    start = time.time()
    try:
        for raw in proc.stdout:  # type: ignore[union-attr]
            raw = raw.strip()
            if not raw:
                continue
            try:
                ev = json.loads(raw)
            except ValueError:
                on_line(raw[:300])
                continue
            for line in summarize_event(ev):
                on_line(line)
            if ev.get("type") == "result":
                final = ev
            if time.time() - start > timeout:
                proc.kill()
                raise RuntimeError("Temps maximal dépassé")
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
    if not final:
        raise RuntimeError(f"Claude Code s'est arrêté sans résultat (code {proc.returncode})")
    return final


def _zip_project(src: Path, dest: Path) -> None:
    skip = {"node_modules", "out", ".git", ".cache", "dist", "build"}
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for p in src.rglob("*"):
            rel = p.relative_to(src)
            if any(part in skip for part in rel.parts) or not p.is_file() or p.stat().st_size > 40 * 1024 * 1024:
                continue
            z.write(p, rel.as_posix())


# ------------------------------------------------------------------ orchestration d'une phase
def run_phase(db, storage: vd.Storage, vid: str, phase: str, log: Callable[[str], None] = print,
              runner: Callable[..., dict] = run_claude) -> dict:
    if phase not in PHASES:
        raise ValueError("Phase inconnue")
    if not re.fullmatch(r"[0-9a-f]{12}", vid or ""):
        raise ValueError("Identifiant de vidéo invalide")
    vd.init(db)
    v = vd.get(db, vid)
    if not v or v.get("mode") != "sur_mesure":
        raise RuntimeError("Vidéo sur mesure introuvable")
    agent = v.get("agent") or new_agent([], "essentiel")
    if phase == "realisation" and not agent.get("proposition"):
        raise RuntimeError("Aucun storyboard validé : lancez d'abord la phase storyboard")
    agent["phase"] = phase
    agent["essais"] = int(agent.get("essais") or 0) + 1
    _journal(agent, f"Démarrage de la phase « {phase} » (modèle {MODEL})")
    vd.save(db, vid, agent=agent, statut=statut_for(phase), erreur=None)

    last_flush = [0.0]

    def on_line(line: str) -> None:
        log(line)
        _journal(agent, line)
        if time.time() - last_flush[0] > 8:
            last_flush[0] = time.time()
            vd.save(db, vid, agent=agent)

    budget = BUDGET_STORYBOARD if phase == "storyboard" else BUDGETS.get(agent.get("budget"), BUDGETS["essentiel"])[1]
    root = Path(tempfile.mkdtemp(prefix="flugia-film-"))
    try:
        ws = prepare_workspace(v, storage, phase, root)
        final = runner(ws, prompt_for(phase, v), budget, on_line)
        agent["cout"] = round(float(agent.get("cout") or 0) + float(final.get("total_cost_usd") or 0), 2)
        if final.get("is_error"):
            raise RuntimeError(f"Le réalisateur IA s'est arrêté : {str(final.get('result') or final.get('subtype'))[:500]}")
        if phase == "storyboard":
            sb_file = ws / "storyboard.md"
            if not sb_file.exists():
                raise RuntimeError("Le réalisateur IA n'a pas écrit storyboard.md")
            agent["proposition"] = sb_file.read_text(encoding="utf-8")[:60000]
            agent["propose_le"] = vd.now()
            _journal(agent, "Storyboard proposé : à valider par l'équipe")
            vd.save(db, vid, agent=agent, statut="a_valider")
        else:
            mp4 = ws / "film" / "out" / "final.mp4"
            if not mp4.exists():
                found = sorted((ws / "film").rglob("*.mp4"), key=lambda p: p.stat().st_mtime) if (ws / "film").exists() else []
                if not found:
                    raise RuntimeError("Aucun fichier MP4 produit (film/out/final.mp4 attendu)")
                mp4 = found[-1]
            dest = storage.upload(f"outputs/{vid}.mp4", mp4.read_bytes(), "video/mp4")
            if (ws / "film").exists():
                zpath = root / f"{vid}-projet.zip"
                _zip_project(ws / "film", zpath)
                agent["projet"] = storage.upload(f"outputs/{vid}-projet.zip", zpath.read_bytes(), "application/zip")
            agent["resume"] = str(final.get("result") or "")[:3000]
            _journal(agent, f"Film déposé : {dest}")
            vd.save(db, vid, agent=agent, statut="pret", fichier=dest, rendu_le=vd.now(), duree=_duration(mp4))
        return agent
    except Exception as exc:
        _journal(agent, f"Erreur : {exc}")
        # La proposition éventuelle reste dans agent : l'équipe peut relancer la phase depuis l'interface
        vd.save(db, vid, agent=agent, statut="erreur", erreur=str(exc)[:1500])
        raise
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _duration(mp4: Path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                             capture_output=True, text=True, timeout=60)
        return round(float(out.stdout.strip()), 1)
    except Exception:  # noqa: BLE001
        return None
