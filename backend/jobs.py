"""Background jobs on plain threads.

Office documents have a lane of their own with a single worker, because each
LibreOffice takes about 200 MB and a free host has 512. Other conversions share
the second lane, so they don't wait behind a long batch of documents.

Jobs live in memory: they need a single server process and are lost when it
restarts.
"""

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

LANES = {"office": 1, "general": 2}  # lane -> conversions at the same time
MAX_WAITING = int(os.environ.get("MAX_WAITING_JOBS", 30))
KEEP_SECONDS = int(os.environ.get("OUTPUT_TTL_SECONDS", 3600))


class Full(Exception):
    """Too many jobs are waiting already."""


class Job:
    def __init__(self, lane):
        self.id = uuid.uuid4().hex
        self.lane = lane
        self.status = "queued"  # then "running", then "done" or "failed"
        self.done = self.total = None  # files finished and files in all, for a batch
        self.payload = None
        self.code = None
        self.finished = threading.Event()
        self.finished_at = None

    def progress(self, done, total):
        self.done, self.total = done, total


_pools = {lane: ThreadPoolExecutor(size, thread_name_prefix=lane) for lane, size in LANES.items()}
_jobs = {}  # id -> Job, oldest first
_lock = threading.Lock()


def submit(work, lane, on_error) -> Job:
    """Queues `work(job)`, which returns the result as a dict. `on_error(exception)`
    turns a failure into (payload, HTTP status)."""
    with _lock:
        cutoff = time.time() - KEEP_SECONDS
        for old in [j for j in _jobs.values() if j.finished_at and j.finished_at < cutoff]:
            del _jobs[old.id]
        if sum(j.status == "queued" for j in _jobs.values()) >= MAX_WAITING:
            raise Full
        job = Job(lane)
        _jobs[job.id] = job
    _pools[lane].submit(_run, job, work, on_error)
    return job


def _run(job, work, on_error):
    job.status = "running"
    try:
        job.payload, job.code, status = work(job), 200, "done"
    except Exception as e:
        (job.payload, job.code), status = on_error(e), "failed"
    job.finished_at = time.time()
    job.status = status
    job.finished.set()


def get(job_id):
    with _lock:
        return _jobs.get(job_id)


def ahead_of(job) -> int:
    """How many unfinished jobs in the same lane came before this one."""
    with _lock:
        earlier = list(_jobs.values())
    return sum(j.lane == job.lane and not j.finished_at for j in earlier[:earlier.index(job)]) if job in earlier else 0
