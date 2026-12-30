"""Cooperative pause/resume/cancel support for long-running desktop jobs."""

from __future__ import annotations

import os
import signal
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator


class JobCancelled(RuntimeError):
    """Raised when the user cancels the active desktop job."""


class DesktopJob:
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self._cond = threading.Condition()
        self._paused = False
        self._cancelled = False
        self._process: Any = None
        self.stage = ""
        self.trace: list[dict[str, Any]] = []
        self.updated_at = time.time()

    @property
    def paused(self) -> bool:
        with self._cond:
            return self._paused

    @property
    def cancelled(self) -> bool:
        with self._cond:
            return self._cancelled

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "job_id": self.job_id,
                "paused": self._paused,
                "cancelled": self._cancelled,
                "stage": self.stage,
                "trace": list(self.trace),
            }

    def set_stage(self, stage: str) -> None:
        with self._cond:
            self.stage = str(stage)
            self.updated_at = time.time()

    def set_trace(self, trace: list[dict[str, Any]]) -> None:
        with self._cond:
            self.trace = list(trace)
            self.updated_at = time.time()

    def pause(self) -> None:
        with self._cond:
            self._paused = True
            self.updated_at = time.time()
            proc = self._process
        self._signal_process(proc, "stop")

    def resume(self) -> None:
        with self._cond:
            self._paused = False
            self.updated_at = time.time()
            self._cond.notify_all()
            proc = self._process
        self._signal_process(proc, "cont")

    def cancel(self) -> None:
        with self._cond:
            self._cancelled = True
            self._paused = False
            self.updated_at = time.time()
            self._cond.notify_all()
            proc = self._process
        self._signal_process(proc, "kill")

    @staticmethod
    def _signal_process(proc: Any, action: str) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is not None:
                return
            if action == "stop" and hasattr(signal, "SIGSTOP"):
                os.kill(proc.pid, signal.SIGSTOP)
            elif action == "cont" and hasattr(signal, "SIGCONT"):
                os.kill(proc.pid, signal.SIGCONT)
            elif action == "kill":
                proc.kill()
        except (OSError, ProcessLookupError):
            pass

    def attach_process(self, proc: Any) -> None:
        with self._cond:
            if self._cancelled:
                cancelled = True
                paused = False
            else:
                cancelled = False
                paused = self._paused
                self._process = proc
        if cancelled:
            try:
                proc.kill()
            except OSError:
                pass
            raise JobCancelled("已取消")
        if paused:
            self._signal_process(proc, "stop")

    def detach_process(self, proc: Any) -> None:
        with self._cond:
            if self._process is proc:
                self._process = None

    def checkpoint(self) -> None:
        with self._cond:
            while self._paused and not self._cancelled:
                self._cond.wait(timeout=0.1)
            if self._cancelled:
                raise JobCancelled("已取消")


_LOCK = threading.Lock()
_JOBS: dict[str, DesktopJob] = {}
_MAX_JOBS = 64
_LOCAL = threading.local()


def find(job_id: str) -> DesktopJob | None:
    with _LOCK:
        return _JOBS.get(job_id)


def _register(job_id: str) -> DesktopJob:
    with _LOCK:
        existing = _JOBS.get(job_id)
        if existing is not None:
            return existing
        job = DesktopJob(job_id)
        _JOBS[job_id] = job
        while len(_JOBS) > _MAX_JOBS:
            oldest = next(iter(_JOBS))
            if oldest == job_id:
                break
            _JOBS.pop(oldest, None)
        return job


def _finish(job: DesktopJob) -> None:
    with _LOCK:
        if _JOBS.get(job.job_id) is job:
            _JOBS.pop(job.job_id, None)


def current_job() -> DesktopJob | None:
    return getattr(_LOCAL, "job", None)


def checkpoint() -> None:
    job = current_job()
    if job is not None:
        job.checkpoint()


def set_stage(stage: str) -> None:
    job = current_job()
    if job is not None:
        job.set_stage(stage)


def set_trace(trace: list[dict[str, Any]]) -> None:
    job = current_job()
    if job is not None:
        job.set_trace(trace)


@contextmanager
def job_scope(job_id: str | None, label: str = "") -> Iterator[DesktopJob | None]:
    key = str(job_id or "").strip()
    job: DesktopJob | None = None
    previous = getattr(_LOCAL, "job", None)
    if key:
        job = _register(key)
        if label:
            job.set_stage(label)
        _LOCAL.job = job
    try:
        yield job
    finally:
        _LOCAL.job = previous
        if job is not None:
            _finish(job)


def status(job_id: str) -> dict[str, Any]:
    job = find(str(job_id or "").strip())
    if job is None:
        return {"ok": False, "error": "任务不存在或已结束。"}
    return {"ok": True, "job": job.snapshot()}


def control(job_id: str, action: str) -> dict[str, Any]:
    job = find(str(job_id or "").strip())
    if job is None:
        return {"ok": False, "error": "任务不存在或已结束。"}
    action = str(action or "").strip().lower()
    if action == "pause":
        job.pause()
    elif action == "resume":
        job.resume()
    elif action == "cancel":
        job.cancel()
    else:
        return {"ok": False, "error": f"不支持的任务操作：{action}。"}
    return {"ok": True, **job.snapshot()}
