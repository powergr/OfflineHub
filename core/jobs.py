"""
JobTracker: tracks background download/install progress for the admin UI.

Each job's progress/done callbacks are created per-call via new_job()/
progress_cb(job_id)/done_cb(job_id, ...), so job_id is always a bound
parameter, never a shared loop variable a background thread could see change
out from under it. This is the fix for the old setup wizard's closure bug,
where progress/done callbacks closed over a `for` loop's shared variables.

Cancellation: each job also gets its own threading.Event (cancel_event()).
Downloader.download()/download_set() and map_extract.extract_country() all
accept one and check it periodically, so a long-running background thread
can be asked to stop without anything more forceful than that check - no
thread termination, no socket-level abort. cancel() marks the job
"cancelled" immediately (so the admin UI can show that right away), even
though the background thread's own eventual done_cb() call - acknowledging
it actually stopped - can lag behind by however long its next check
interval is.

DownloadQueue runs jobs one at a time, so two large downloads never compete
and the same item can't be fetched twice at once.
"""

import logging
import queue
import threading
import uuid
from typing import Callable

logger = logging.getLogger(__name__)


class JobTracker:

    def __init__(self):
        self._jobs: dict[str, dict] = {}
        self._events: dict[str, threading.Event] = {}
        self._meta: dict[str, dict] = {}
        self._lock = threading.Lock()

    def new_job(self, key: str | None = None, label: str | None = None) -> str:
        job_id = uuid.uuid4().hex
        with self._lock:
            self._meta[job_id] = {"key": key, "label": label, "state": "queued"}
            self._jobs[job_id] = {
                "pct": 0.0, "speed": 0.0, "done": False,
                "success": None, "error": None, "cancelled": False,
            }
            self._events[job_id] = threading.Event()
        return job_id

    def cancel_event(self, job_id: str) -> threading.Event:
        """The Event a background job should check periodically to see if
        it's been asked to stop. Always returns a real Event, creating one
        if this job_id is somehow unknown, so a caller never needs a None
        check before passing it along."""
        with self._lock:
            event = self._events.get(job_id)
            if event is None:
                event = threading.Event()
                self._events[job_id] = event
            return event

    def cancel(self, job_id: str) -> bool:
        """Requests cancellation of a running job. Returns False if the job
        doesn't exist or has already finished (nothing to cancel)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job["done"]:
                return False
            job["cancelled"] = True
            event = self._events.get(job_id)
        if event is not None:
            event.set()
        return True

    def progress_cb(self, job_id: str) -> Callable[[float, float], None]:
        def cb(pct: float, speed: float):
            with self._lock:
                if job_id in self._jobs:
                    self._jobs[job_id]["pct"] = pct
                    self._jobs[job_id]["speed"] = speed
        return cb

    def done_cb(self, job_id: str, on_success: Callable[[str], None] | None = None
                ) -> Callable[[bool, str, str | None], None]:
        def cb(success: bool, path: str, error: str | None = None):
            if success and on_success:
                try:
                    on_success(path)
                except Exception as e:
                    success = False
                    error = str(e)
            with self._lock:
                if job_id in self._jobs:
                    self._jobs[job_id]["done"] = True
                    self._jobs[job_id]["success"] = success
                    self._jobs[job_id]["error"] = error
                    if success:
                        self._jobs[job_id]["pct"] = 100.0
        return cb

    def set_state(self, job_id: str, state: str):
        with self._lock:
            if job_id in self._meta:
                self._meta[job_id]["state"] = state

    def describe(self, job_id: str) -> dict | None:
        """get() plus what the job is for and whether it is waiting its turn."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            meta = dict(self._meta[job_id])
            if job["done"]:
                meta["state"] = "done"
            return {**job, **meta, "id": job_id}

    def active(self) -> list[dict]:
        """Unfinished, not cancelled jobs, oldest first."""
        with self._lock:
            ids = [i for i, j in self._jobs.items() if not j["done"] and not j["cancelled"]]
        return [self.describe(i) for i in ids]

    def find_active(self, key: str) -> str | None:
        return next((j["id"] for j in self.active() if j["key"] == key), None)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None


class DownloadQueue:
    """
    One background worker. submit() returns at once with a job id; `run(job_id)`
    is called when the job's turn comes and reports through the tracker.
    """

    def __init__(self, tracker: JobTracker):
        self.tracker = tracker
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    def submit(self, key: str, label: str, run: Callable[[str], None]) -> str:
        with self._lock:
            existing = self.tracker.find_active(key)
            if existing:
                return existing
            job_id = self.tracker.new_job(key, label)
            self._queue.put((job_id, run))
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, daemon=True)
                self._worker.start()
        return job_id

    def join(self):
        """Blocks until everything submitted has finished (used by tests)."""
        self._queue.join()

    def _work(self):
        while True:
            job_id, run = self._queue.get()
            try:
                if self.tracker.cancel_event(job_id).is_set():
                    self.tracker.done_cb(job_id)(False, "", "Cancelled")
                    continue
                self.tracker.set_state(job_id, "running")
                run(job_id)
                if not self.tracker.get(job_id)["done"]:
                    self.tracker.done_cb(job_id)(False, "", "Cancelled")
            except Exception as exc:
                logger.exception("Download job %s failed", job_id)
                self.tracker.done_cb(job_id)(False, "", str(exc))
            finally:
                self._queue.task_done()
