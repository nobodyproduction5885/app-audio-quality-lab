"""One owned analysis process at a time. Cancellation never deletes evidence."""
from __future__ import annotations
import multiprocessing
import threading
import time
from pathlib import Path
from .util import LabError, atomic_json, read_json, sha256


def _worker(root: str, job: dict):
    from .analysis import analyze
    run = Path(root) / "runs" / job["id"]
    try:
        path = Path(root) / "assets" / f"{job['asset_id']}.wav"
        if sha256(path) != job["asset_id"]:
            raise LabError("SOURCE_INTEGRITY: stored audio changed since import.")
        def progress(percent, stage):
            atomic_json(run / "progress.json", {"percent": percent, "stage": stage})
        result = analyze(path, job["profile_id"], progress=progress)
        result["run_id"] = job["id"]
        atomic_json(run / "result.json", result)
    except BaseException as exc:
        safe = str(exc) if isinstance(exc, LabError) else f"Analysis failed ({type(exc).__name__}); no acceptance result was created."
        atomic_json(run / "error.json", {"error": safe})
        raise SystemExit(1) from None

class JobRunner:
    def __init__(self, store):
        self.store = store
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="audio-lab-queue", daemon=True)
        self.process = None
        self.active_id = None
        self.guard = threading.Lock()

    def start(self):
        self.store.recover_jobs()
        self.thread.start()

    def cancel(self, id):
        with self.guard:
            job = self.store.job(id)
            if job["status"] == "queued":
                self.store.set_job(id, "cancelled")
            elif job["status"] == "running":
                self.store.set_job(id, "cancelling")
            elif job["status"] == "cancelling":
                pass
            else:
                raise LabError("Only queued or running analyses can be cancelled.")
        return self.store.job(id)

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=8)
        if self.thread.is_alive():
            raise RuntimeError("Owned analysis runner failed to stop; workspace lease must remain held.")

    @staticmethod
    def _stop_owned(process):
        if process.is_alive():
            process.terminate()
            process.join(timeout=1)
        if process.is_alive():
            process.kill()
            process.join(timeout=2)
        if process.is_alive():
            raise RuntimeError("Owned analysis process still alive.")

    def _loop(self):
        while not self.stop_event.is_set():
            with self.guard:
                job = self.store.next_queued()
                if job:
                    self.store.set_job(job["id"], "running")
            if not job:
                self.stop_event.wait(0.15)
                continue
            process = multiprocessing.get_context("spawn").Process(target=_worker, args=(str(self.store.root), job))
            self.process, self.active_id = process, job["id"]
            status = None
            try:
                process.start()
                began = time.monotonic()
                while process.is_alive():
                    if self.stop_event.is_set():
                        self._stop_owned(process)
                        status = "interrupted"
                        break
                    if self.store.job(job["id"])["status"] == "cancelling":
                        self._stop_owned(process)
                        status = "cancelled"
                        break
                    if time.monotonic() - began > 600:
                        self._stop_owned(process)
                        status = "failed"
                        break
                    process.join(timeout=0.1)
                process.join(timeout=1)
                with self.guard:
                    if status:
                        self.store.set_job(job["id"], status,
                                           error="Analysis exceeded its ten-minute execution bound." if status == "failed" else None)
                    elif self.store.job(job["id"])["status"] == "cancelling":
                        self.store.set_job(job["id"], "cancelled")
                    elif process.exitcode == 0:
                        path = self.store.run_dir(job["id"]) / "result.json"
                        result = read_json(path)
                        if result["asset"]["sha256"] != job["asset_id"]:
                            raise LabError("Worker result identity mismatch.")
                        self.store.set_job(job["id"], "completed", result_hash=sha256(path))
                    else:
                        p = self.store.run_dir(job["id"]) / "error.json"
                        error = read_json(p)["error"] if p.exists() else "Worker ended without a completion receipt."
                        self.store.set_job(job["id"], "failed", error=error)
            except Exception as exc:
                if process.pid:
                    self._stop_owned(process)
                self.store.set_job(job["id"], "failed", error=str(exc) if isinstance(exc, LabError) else "Analysis worker failed; retained files were not deleted.")
            finally:
                if process.pid and not process.is_alive():
                    process.close()
                self.process, self.active_id = None, None
