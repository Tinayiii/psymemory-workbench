"""DSH-side durable dispatcher for explicitly requested archive extraction."""
from __future__ import annotations

import threading
from typing import Any

from src.dsh_write_workflow import bind_dsh_write_workflow


class DshExtractionQueue:
    """Dispatch saved source tasks into the shared two-slot model executor.

    SQLite rows are the queue. This thread holds no private in-memory work
    items, so a sidecar restart resumes sources that were not dispatched.
    """

    def __init__(self, server: Any, user_id: str, safe01_gate: Any) -> None:
        self.server = server
        self.user_id = user_id
        self.safe01_gate = safe01_gate
        self._event = threading.Event()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="dsh-extraction-queue", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._event.set()

    def close(self) -> None:
        self._stopping.set()
        self._event.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                self.tick()
            except Exception:
                # A transient catalog/database failure must not kill the
                # dispatcher. The next tick rereads durable task rows.
                pass
            self._event.wait(1.0)
            self._event.clear()

    def tick(self) -> None:
        if not self.safe01_gate.is_ready() or self._stopping.is_set():
            return
        catalog = self.server.application_resolver.catalog
        versions = catalog.snapshot(self.user_id)["versions"]
        for version in versions:
            store_id = version["id"]
            resolved = self.server.resolve_application(self.user_id, store_id)
            application = resolved.application
            tasks = application.repository.list_dsh_extraction_tasks(
                user_id=self.user_id, store_id=store_id, queued_only=True,
            )
            if not tasks:
                continue
            workflow = bind_dsh_write_workflow(application)
            for task in tasks:
                if self._stopping.is_set():
                    return
                try:
                    receipt = workflow.start_queued_task(
                        task["id"], user_id=self.user_id, store_id=store_id,
                    )
                except Exception:
                    # Invalidated source revisions are reported by the task
                    # workflow; unexpected errors remain visible on next tick.
                    continue
                if receipt["task"].get("queued"):
                    # All model slots are occupied. Retry after the next
                    # completion/poll, without blocking an HTTP request.
                    return
