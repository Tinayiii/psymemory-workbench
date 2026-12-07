"""Durable extraction-operation primitives shared by the local workflows.

The operation row and source claims live in SQLite; this module owns only the
stable revision identity, public error vocabulary, and the fixed in-process
executor used by the HTTP adapter.
"""

from __future__ import annotations

import hashlib
import json
import queue
import threading
import unicodedata
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_for_futures
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, TypedDict
from uuid import uuid4

from .models import EventMemory


SOURCE_REVISION_VERSION = "safe01-source-v1"
OPERATION_INPUT_VERSION = "safe01-extraction-v1"
DEFAULT_OPERATION_LEASE_SECONDS = 60
DEFAULT_OPERATION_CAPACITY = 2
# Batch grouping target only: an individual source is always sent in full.
MAX_CHARS_PER_EXTRACTION_REQUEST = 5_000
MAX_OPERATION_EVENTS_PER_SUBSCRIBER = 128
DEFAULT_OPERATION_SHUTDOWN_TIMEOUT_SECONDS = 5.0


class ExtractionOperationGuard(TypedDict):
    operation_id: str
    claim_token: str
    user_id: str
    store_id: str
    source_revisions: dict[str, str]


class ExtractionOperationError(RuntimeError):
    """Base error with a stable API-facing error code."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class SourceBusyError(ExtractionOperationError):
    def __init__(
        self,
        message: str = "原始档案正在提取，请稍后重试",
        *,
        operation_id: str | None = None,
        store_id: str | None = None,
        lease_expires_at: str | None = None,
    ) -> None:
        super().__init__(message, error_code="source_busy")
        self.operation_id = operation_id
        self.store_id = store_id
        self.lease_expires_at = lease_expires_at

    def public_details(self) -> dict[str, str]:
        return {
            key: value
            for key, value in {
                "operation_id": self.operation_id,
                "store_id": self.store_id,
                "lease_expires_at": self.lease_expires_at,
            }.items()
            if value
        }


class StaleSourceError(ExtractionOperationError):
    def __init__(self, message: str = "原始档案已发生变化，请重新生成提取草稿") -> None:
        super().__init__(message, error_code="stale_source")


class StaleOperationError(ExtractionOperationError):
    def __init__(self, message: str = "提取操作已失效，结果不会写入当前记忆库") -> None:
        super().__init__(message, error_code="stale_operation")


class OperationCapacityError(ExtractionOperationError):
    def __init__(self, message: str = "提取执行容量已满，请稍后重试") -> None:
        super().__init__(message, error_code="operation_capacity")


class OperationDispatchError(ExtractionOperationError):
    def __init__(self, message: str = "提取任务未能启动") -> None:
        super().__init__(message, error_code="dispatch_failed")


class OperationNotFoundError(ExtractionOperationError):
    def __init__(self, message: str = "提取操作不存在") -> None:
        super().__init__(message, error_code="not_found")


@dataclass(frozen=True, slots=True)
class SourceRevisionSnapshot:
    source_id: str
    revision: str

    def as_dict(self) -> dict[str, str]:
        return {"source_id": self.source_id, "revision": self.revision}


def _canonical_text(value: Any) -> str:
    return unicodedata.normalize("NFC", str(value or ""))


def _canonical_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _canonical_value(value[key])
            for key in sorted(value, key=lambda item: str(item))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _canonical_text(value)


def _prompt_text(node: EventMemory) -> str:
    text = node.summary or node.fact.what or ""
    return _canonical_text(text).strip()


def source_revision_payload(node: EventMemory) -> dict[str, Any]:
    """Return the prompt-relevant canonical source snapshot."""

    return {
        "id": _canonical_text(node.id),
        "title": _canonical_text(node.title or "未命名片段"),
        "raw_ref": _canonical_text(node.raw_ref or node.id),
        "source": _canonical_text(node.source.value),
        "prompt_text": _prompt_text(node),
        "sensitivity": _canonical_text(node.sensitivity.value),
        "verification_status": _canonical_text(node.verification_status.value),
        "review_reasons": sorted(_canonical_text(item) for item in node.review_reasons),
        "status": _canonical_text(node.status.value),
        "origin": _canonical_text(node.origin.value),
    }


def source_revision(node: EventMemory) -> str:
    payload = _canonical_value(source_revision_payload(node))
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def source_revision_snapshot(node: EventMemory) -> SourceRevisionSnapshot:
    return SourceRevisionSnapshot(node.id, source_revision(node))


def utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def lease_expiry(seconds: int = DEFAULT_OPERATION_LEASE_SECONDS) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def new_operation_id() -> str:
    return f"extract-{uuid4()}"


def new_claim_token() -> str:
    return str(uuid4())


def operation_public_payload(
    operation: dict[str, Any],
    *,
    include_sources: bool = False,
) -> dict[str, Any]:
    """Serialize an operation without the claim token or raw model input."""

    allowed = {
        "id",
        "operation_id",
        "user_id",
        "store_id",
        "draft_id",
        "status",
        "progress",
        "error",
        "created_at",
        "updated_at",
        "completed_at",
    }
    result = {key: operation[key] for key in allowed if key in operation}
    mode = str((operation.get("progress") or {}).get("mode") or "").strip()
    if mode:
        result["mode"] = mode
    if include_sources:
        result["sources"] = list(operation.get("sources") or [])
    return result


_END = object()


class OperationSubscription:
    def __init__(self, broker: "OperationBroker", operation_id: str) -> None:
        self._broker = broker
        self.operation_id = operation_id
        self._queue: queue.Queue[Any] = queue.Queue(MAX_OPERATION_EVENTS_PER_SUBSCRIBER)
        self._lock = threading.Lock()
        self._closed = False

    def push(self, event: tuple[str, dict[str, Any]]) -> None:
        remove = False
        with self._lock:
            if self._closed:
                return
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                self._drain_queue()
                self._queue.put_nowait(_END)
                self._closed = True
                remove = True
        if remove:
            self._broker.unsubscribe(self)

    def finish(self) -> None:
        remove = False
        with self._lock:
            if self._closed:
                return
            if self._queue.full():
                self._drain_queue()
            self._queue.put_nowait(_END)
            self._closed = True
            remove = True
        if remove:
            self._broker.unsubscribe(self)

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def __iter__(self) -> Iterator[tuple[str, dict[str, Any]]]:
        while True:
            item = self._queue.get()
            if item is _END:
                return
            yield item

    def close(self) -> None:
        remove = False
        with self._lock:
            if self._closed:
                return
            self._drain_queue()
            self._queue.put_nowait(_END)
            self._closed = True
            remove = True
        if remove:
            self._broker.unsubscribe(self)


class OperationBroker:
    """Fan out worker events to zero or more request-local subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[OperationSubscription]] = {}

    def subscribe(self, operation_id: str) -> OperationSubscription:
        subscription = OperationSubscription(self, operation_id)
        with self._lock:
            self._subscribers.setdefault(operation_id, set()).add(subscription)
        return subscription

    def unsubscribe(self, subscription: OperationSubscription) -> None:
        with self._lock:
            subscriptions = self._subscribers.get(subscription.operation_id)
            if not subscriptions:
                return
            subscriptions.discard(subscription)
            if not subscriptions:
                self._subscribers.pop(subscription.operation_id, None)

    def publish(self, operation_id: str, event_name: str, payload: dict[str, Any]) -> None:
        with self._lock:
            subscriptions = list(self._subscribers.get(operation_id, ()))
        for subscription in subscriptions:
            subscription.push((event_name, dict(payload)))

    def finish(self, operation_id: str) -> None:
        with self._lock:
            subscriptions = list(self._subscribers.get(operation_id, ()))
        for subscription in subscriptions:
            subscription.finish()


class ExtractionOperationRunner:
    """Fixed-capacity executor shared by one local HTTP server."""

    def __init__(
        self,
        *,
        max_workers: int = DEFAULT_OPERATION_CAPACITY,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be positive")
        self.max_workers = max_workers
        self._capacity = threading.BoundedSemaphore(max_workers)
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="psy-extraction",
        )
        self.broker = OperationBroker()
        self._state_lock = threading.Lock()
        self._accepting = True
        self._futures: set[Future[Any]] = set()

    def reserve(self) -> None:
        with self._state_lock:
            if not self._accepting:
                raise OperationDispatchError("提取执行器正在关闭")
        if not self._capacity.acquire(blocking=False):
            raise OperationCapacityError()
        with self._state_lock:
            if self._accepting:
                return
        self._capacity.release()
        raise OperationDispatchError("提取执行器正在关闭")

    def release(self) -> None:
        self._capacity.release()

    def submit(self, operation_id: str, task: Callable[[], Any]) -> Future[Any]:
        with self._state_lock:
            if not self._accepting:
                self.release()
                raise OperationDispatchError("提取执行器正在关闭")
        try:
            future = self._executor.submit(task)
        except Exception as exc:
            self.release()
            raise OperationDispatchError(str(exc)) from exc

        with self._state_lock:
            self._futures.add(future)

        def _release(done: Future[Any]) -> None:
            with self._state_lock:
                self._futures.discard(done)
            self.release()
            self.broker.finish(operation_id)

        future.add_done_callback(_release)
        return future

    def subscribe(self, operation_id: str) -> OperationSubscription:
        return self.broker.subscribe(operation_id)

    def publish(self, operation_id: str, event_name: str, payload: dict[str, Any]) -> None:
        self.broker.publish(operation_id, event_name, payload)

    @contextmanager
    def capacity(self) -> Iterator[None]:
        self.reserve()
        try:
            yield
        finally:
            self.release()

    def is_shutting_down(self) -> bool:
        with self._state_lock:
            return not self._accepting

    def shutdown(
        self,
        *,
        wait: bool = True,
        timeout: float = DEFAULT_OPERATION_SHUTDOWN_TIMEOUT_SECONDS,
    ) -> None:
        with self._state_lock:
            self._accepting = False
            futures = list(self._futures)
        if wait and futures:
            wait_for_futures(futures, timeout=max(0.0, timeout))
        self._executor.shutdown(wait=False, cancel_futures=True)
