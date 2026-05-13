"""Простой in-process job-runner для UI.

Запускает CLI-команды (crawl/resolve/ct-poll/rkn-check/dns-check) как
background-таски FastAPI, ведёт лог выполнения в памяти.

Для прод-нагрузки этого недостаточно (хочется dramatiq/arq + redis-broker),
но для админ-UI single-user — на старте достаточно: один процесс,
ограниченное число одновременных задач, лог в памяти + последний результат
сохраняется на диск (`data/runtime/jobs.json`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# Тип job-функции: принимает callback(progress_line) для стриминга прогресса.
ProgressCallback = Callable[[str], None]
JobFunc = Callable[[ProgressCallback], Awaitable[dict]]


@dataclass
class JobRecord:
    id: str
    name: str
    status: str = "pending"  # pending | running | ok | error
    started_at: float | None = None
    finished_at: float | None = None
    duration_sec: float | None = None
    progress: list[str] = field(default_factory=list)
    result: dict | None = None
    error: str | None = None


class JobRunner:
    """In-memory + persisted к диску джоб-стор."""

    def __init__(self, persist_path: Path | None = None, max_concurrent: int = 1):
        self._jobs: dict[str, JobRecord] = {}
        self._lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._persist_path = persist_path
        self._restore()

    def _restore(self) -> None:
        if self._persist_path and self._persist_path.exists():
            try:
                data = json.loads(self._persist_path.read_text())
                for j in data:
                    rec = JobRecord(**j)
                    if rec.status in ("pending", "running"):
                        # На перезапуске зависшие задачи помечаем как сломанные.
                        rec.status = "error"
                        rec.error = "interrupted by service restart"
                    self._jobs[rec.id] = rec
                log.info("Restored %d job records from %s", len(self._jobs), self._persist_path)
            except Exception as e:
                log.warning("Could not restore jobs: %s", e)

    def _persist(self) -> None:
        if not self._persist_path:
            return
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            recent = sorted(self._jobs.values(), key=lambda j: j.started_at or 0)[-50:]
            self._persist_path.write_text(
                json.dumps([asdict(j) for j in recent], ensure_ascii=False, indent=2)
            )
        except Exception as e:
            log.warning("Persist jobs failed: %s", e)

    def list(self) -> list[JobRecord]:
        return sorted(
            self._jobs.values(),
            key=lambda j: j.started_at or 0,
            reverse=True,
        )

    def get(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    async def run(self, name: str, func: JobFunc) -> JobRecord:
        """Зарегистрировать и запустить задачу. Возвращает запись сразу;
        выполнение идёт в background.
        """
        rec = JobRecord(id=uuid.uuid4().hex[:12], name=name)
        async with self._lock:
            self._jobs[rec.id] = rec
        asyncio.create_task(self._execute(rec, func))
        return rec

    async def _execute(self, rec: JobRecord, func: JobFunc) -> None:
        async with self._semaphore:
            rec.status = "running"
            rec.started_at = time.time()

            def progress(line: str) -> None:
                rec.progress.append(line)
                if len(rec.progress) > 200:
                    rec.progress = rec.progress[-200:]

            try:
                result = await func(progress)
                rec.result = result
                rec.status = "ok"
                log.info("Job %s (%s) ok", rec.id, rec.name)
            except Exception as e:
                rec.error = f"{type(e).__name__}: {e}\n{traceback.format_exc()}"
                rec.status = "error"
                log.exception("Job %s (%s) failed", rec.id, rec.name)
            finally:
                rec.finished_at = time.time()
                rec.duration_sec = (
                    rec.finished_at - (rec.started_at or rec.finished_at)
                )
                self._persist()


# Глобальный синглтон — инициализируется на старте приложения.
_runner: JobRunner | None = None


def init_runner(persist_path: Path) -> JobRunner:
    global _runner
    _runner = JobRunner(persist_path=persist_path)
    return _runner


def get_runner() -> JobRunner:
    assert _runner is not None, "JobRunner not initialized"
    return _runner
