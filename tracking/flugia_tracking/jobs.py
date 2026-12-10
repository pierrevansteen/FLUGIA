"""Tâches de fond de l'interface de pilotage.

Une génération IA (veille, positions, communiqué, post LinkedIn…) peut durer de 20 secondes à 2 minutes. Lancée directement
dans la page Streamlit, elle est interrompue dès qu'on navigue ailleurs (Streamlit relance le script). Ici, elle tourne dans
un fil d'exécution du serveur : on peut changer de page, la tâche continue et écrit son résultat en base.

Règles pour la fonction exécutée en fond : ne jamais appeler `st.*` (pas de contexte Streamlit dans le fil) ; lire les
secrets et l'utilisateur AVANT de lancer la tâche ; écrire la progression avec `job.log("…")`.
"""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

RUNNING, DONE, ERROR = "en_cours", "termine", "erreur"


@dataclass
class Job:
    key: str                      # identifiant métier (ex. « presse:li:<sujet>:fr ») : une seule tâche active par clé
    label: str                    # texte affiché (« Post LinkedIn · Titre du sujet »)
    page: str | None = None       # url_path de la page où voir le résultat
    owner: str | None = None      # e-mail de la personne qui a lancé la tâche
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = RUNNING
    started: float = field(default_factory=time.time)
    finished: float | None = None
    lines: list[str] = field(default_factory=list)
    partial: str = ""             # texte produit au fil de l'eau (assistant)
    result: Any = None
    error: str | None = None
    pct: int | None = None        # avancement réel (0-100), si la tâche le sait
    step: str = ""                # étape en cours

    def set_progress(self, pct: int, step: str = "") -> None:
        self.pct = max(0, min(100, int(pct)))
        if step:
            self.step = step

    @property
    def running(self) -> bool:
        return self.status == RUNNING

    @property
    def elapsed(self) -> float:
        return (self.finished or time.time()) - self.started

    def log(self, msg: Any) -> None:
        self.lines.append(str(msg))
        del self.lines[:-40]

    @property
    def last_line(self) -> str:
        return self.lines[-1] if self.lines else ""


class JobManager:
    """Registre partagé par toutes les sessions du serveur (créé une fois via st.cache_resource)."""

    def __init__(self, workers: int = 4, keep: int = 60, keep_seconds: int = 6 * 3600):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="flugia-job")
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._keep, self._keep_seconds = keep, keep_seconds
        # Sérialise les écritures « lire puis modifier » (ex. deux langues d'un même communiqué générées en parallèle)
        self.write_lock = threading.Lock()

    def submit(self, key: str, label: str, fn: Callable[[Job], Any], *, page: str | None = None, owner: str | None = None,
               on_done: Callable[[Job], None] | None = None) -> Job:
        """Lance fn(job) en fond. Si une tâche de même clé tourne déjà, la renvoie au lieu d'en lancer une seconde."""
        with self._lock:
            cur = self.latest(key, _locked=True)
            if cur and cur.running:
                return cur
            job = Job(key=key, label=label, page=page, owner=owner)
            self._jobs[job.id] = job
            self._prune()
        self._pool.submit(self._run, job, fn, on_done)
        return job

    def _run(self, job: Job, fn, on_done) -> None:
        try:
            job.result = fn(job)
            job.status = DONE
        except Exception as e:  # noqa: BLE001
            job.error = f"{type(e).__name__}: {e}"[:400]
            job.log(traceback.format_exc(limit=3))
            job.status = ERROR
        finally:
            job.finished = time.time()
            if on_done:
                try:
                    on_done(job)
                except Exception:  # noqa: BLE001
                    pass

    def _prune(self) -> None:
        now = time.time()
        done = sorted((j for j in self._jobs.values() if not j.running), key=lambda j: j.finished or 0)
        for j in done:
            if len(self._jobs) > self._keep or now - (j.finished or now) > self._keep_seconds:
                self._jobs.pop(j.id, None)

    # ---------- lecture
    def get(self, job_id: str | None) -> Job | None:
        return self._jobs.get(job_id) if job_id else None

    def latest(self, key: str, _locked: bool = False) -> Job | None:
        same = [j for j in list(self._jobs.values()) if j.key == key]
        return max(same, key=lambda j: j.started) if same else None

    def running(self) -> list[Job]:
        return sorted((j for j in list(self._jobs.values()) if j.running), key=lambda j: j.started)

    def recent(self, seconds: int = 900) -> list[Job]:
        now = time.time()
        return sorted((j for j in list(self._jobs.values()) if not j.running and now - (j.finished or now) <= seconds),
                      key=lambda j: -(j.finished or 0))
