"""Adapter contract only. No CLI is registered or started by the service."""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal, Protocol

from .archive import clean, event
from .store import connect, reject, remember
from .layers import annotate


@dataclass(frozen=True, slots=True)
class Brief:
    """The only data passed to an adapter. Paths refer to explicitly staged inputs."""

    task: str
    objective: str
    files: tuple[str, ...] = ()
    timeout: int = 300

    def __post_init__(self):
        if (
            not self.task
            or not 1 <= len(self.objective.strip()) <= 4096
            or not 1 <= self.timeout <= 1800
        ):
            raise ValueError("Invalid delegation brief")
        if clean(self.objective) != self.objective or len(self.files) > 32:
            raise ValueError("Review private content or file count")
        for name in self.files:
            p = PurePosixPath(name)
            if not p.parts or p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name:
                raise ValueError("Use only relative staged paths")


@dataclass(frozen=True, slots=True)
class Report:
    status: Literal["running", "returned", "failed", "cancelled"]
    text: str


class Executor(Protocol):
    """Host integrations implement isolation, resource limits and handle ownership."""

    async def submit(self, brief: Brief) -> str: ...
    async def progress(self, handle: str) -> Report: ...
    async def result(self, handle: str) -> Report: ...
    async def cancel(self, handle: str) -> None: ...


def record_return(root, owner, brief: Brief, report: Report):
    """Trusted host hook. External answers are attributed, never verified artifacts."""
    if report.status not in ("returned", "failed", "cancelled"):
        reject(422, "Expected terminal report")
    with connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT thread FROM agent_task WHERE id=? AND owner=?", (brief.task, owner)
        ).fetchone()
        if not row:
            reject(404, "Unknown task")
        ref = event(
            db,
            owner,
            "delegation",
            report.text,
            task=brief.task,
            thread=row[0],
            state=report.status,
            source="external",
            key="delegation:" + brief.task,
        )
        body = f"外部执行器返回状态 {report.status}，原文见 #{ref}。"
        mid = remember(
            db,
            owner,
            "episodic",
            "delegate:" + brief.task,
            body,
            "task_event",
            actor="system",
            task_id=brief.task,
        )
        annotate(db, mid, 1, category="task", refs=[ref], importance=55)
        return ref
