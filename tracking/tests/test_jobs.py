import threading
import time

from flugia_tracking.jobs import DONE, ERROR, JobManager


def wait(job, timeout=3):
    t0 = time.time()
    while job.running and time.time() - t0 < timeout:
        time.sleep(0.01)


def test_job_runs_in_background_and_keeps_result():
    mgr = JobManager(workers=2)
    gate = threading.Event()
    done = []

    def work(job):
        job.log("étape 1")
        gate.wait(2)
        return {"ok": True}

    job = mgr.submit("k1", "Test", work, page="p", on_done=lambda j: done.append(j.id))
    assert job.running and mgr.running() == [job]
    gate.set()
    wait(job)
    assert job.status == DONE and job.result == {"ok": True} and job.last_line == "étape 1"
    assert done == [job.id] and mgr.recent()[0] is job and not mgr.running()


def test_same_key_is_not_launched_twice():
    mgr = JobManager(workers=2)
    gate = threading.Event()
    calls = []

    def work(job):
        calls.append(1)
        gate.wait(2)

    a = mgr.submit("same", "A", work)
    b = mgr.submit("same", "B", work)
    assert a is b
    gate.set()
    wait(a)
    c = mgr.submit("same", "C", lambda j: None)  # terminée : on peut relancer
    wait(c)
    assert c is not a and len(calls) == 1 and mgr.latest("same") is c


def test_error_is_captured():
    mgr = JobManager(workers=1)

    def boom(job):
        raise ValueError("clé refusée")

    job = mgr.submit("e", "Erreur", boom)
    wait(job)
    assert job.status == ERROR and "ValueError" in job.error and "clé refusée" in job.error
