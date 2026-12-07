"""HTTP adapter for the local application.

This module owns HTTP parsing, routing, response serialization, and static
asset delivery. Workflow policy stays behind the application object passed to
the handler.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import traceback
from contextlib import nullcontext
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .application_contracts import (
    ApiValidationError,
    required_text,
    serialize_node,
)
from .domain_commands import DomainCommandError
from .embeddings import EmbeddingOperationConflict
from .extraction_operations import (
    ExtractionOperationError,
    ExtractionOperationRunner,
)
from .local_app import (
    DEFAULT_DATABASE,
    DEFAULT_USER_ID,
    STATIC_ROOT,
    build_local_application_service,
)
from .local_application import LocalApplicationPort
from .local_database import SQLiteMemoryStore
from .library_scope import (
    ApplicationResolver,
    InvalidStoreError,
    LegacyWriteGuard,
    LibraryScope,
    ResolvedApplication,
    ScopedApplicationResolver,
    StaticApplicationResolver,
    StoreHandle,
    StoreSwitchConflict,
)
from .memory_store_versions import MemoryStoreVersionCatalog
from .memory_port.management import PortManagementService
from .memory_port.storage import PortConflict, PortDenied, port_error_http_status, port_error_message
from .model_config import load_model_config
from .people01_migration import (
    People01ServiceBlockedError,
    People01ServiceGate,
)
from .safe01_migration import (
    Safe01MigrationError,
    Safe01Migrator,
    Safe01ServiceBlockedError,
    Safe01ServiceGate,
)
from .safe02_schema import database_has_safe02_schema
from .dsh_schema import database_has_dsh_schema
from .update01_state import database_has_update01_schema
from .update02_state import database_has_update02_schema
from .understanding_update import UnderstandingUpdateError
from .simulation_workflow import ChatCompletionPort
from .source02_migration import (
    Source02Migrator,
    Source02ServiceBlockedError,
    Source02ServiceGate,
)


_READ_ONLY_POST_PATHS = frozenset(
    {
        "/api/simulation/preview",
        "/api/simulation/chat",
        "/api/simulation/rules/preview",
    }
)


def create_server(
    database_path: str | Path = DEFAULT_DATABASE,
    host: str = "127.0.0.1",
    port: int = 8765,
    seed_demo: bool = False,
    *,
    application: LocalApplicationPort | None = None,
    application_resolver: ApplicationResolver | None = None,
    service_factory: Any | None = None,
    chat_completion: ChatCompletionPort | None = None,
    port_control_root: str | Path | None = None,
) -> ThreadingHTTPServer:
    reviewed_preview_env = os.environ.get("PSY_REVIEWED_PREVIEW_JSON", "").strip()
    reviewed_preview_path = (
        Path(reviewed_preview_env).expanduser().resolve()
        if reviewed_preview_env and host in {"127.0.0.1", "localhost", "::1"}
        else None
    )
    supplied = sum(
        value is not None
        for value in (application, application_resolver, service_factory, chat_completion)
    )
    if application is not None and supplied > 1:
        raise ValueError("application 不能与其他装配入口同时使用")
    if application_resolver is not None and supplied > 1:
        raise ValueError("application_resolver 不能与其他装配入口同时使用")

    server_operation_runner: ExtractionOperationRunner | None = None
    if application is not None:
        application_resolver = StaticApplicationResolver(application)
        safe01_gate = Safe01ServiceGate.from_database(database_path)
        people01_gate = People01ServiceGate.from_database(database_path)
        source02_gate = Source02ServiceGate.from_database(database_path)
        candidate_runner = getattr(application, "operation_runner", None)
        if isinstance(candidate_runner, ExtractionOperationRunner):
            server_operation_runner = candidate_runner
    elif application_resolver is None:
        root_database_path = Path(database_path).expanduser().resolve()
        manifest_path = root_database_path.with_name(
            f"{root_database_path.stem}.versions.json"
        )
        fresh_database = not root_database_path.exists() and not manifest_path.exists()
        safe01_gate = Safe01ServiceGate(manifest_path)
        people01_gate = People01ServiceGate(manifest_path)
        source02_gate = Source02ServiceGate(manifest_path)
        root_repository = SQLiteMemoryStore(
            root_database_path,
            initialize=(
                not safe01_gate.blocks_writes()
                and not people01_gate.blocks_writes()
                and (fresh_database or source02_gate.is_ready())
                and (root_database_path.is_file() or not manifest_path.is_file())
            ),
            manifest_path=manifest_path,
        )
        catalog = MemoryStoreVersionCatalog(root_repository)
        migrator = Safe01Migrator(
            root_database_path,
            manifest_path=catalog.manifest_path,
        )
        if fresh_database:
            backup_parent = root_database_path.parent.with_name(
                f"{root_database_path.parent.name}.safe01-backups"
            )
            backup_root = backup_parent / root_database_path.stem
            with migrator.freeze_writes():
                migrator.apply(backup_root=backup_root)
        safe01_gate = Safe01ServiceGate(catalog.manifest_path)
        if safe01_gate.is_ready():
            report = migrator.dry_run().require_valid()
            if any(
                not database_has_safe02_schema(store.database_path)
                or not database_has_update01_schema(store.database_path)
                or not database_has_update02_schema(store.database_path)
                or not database_has_dsh_schema(store.database_path)
                for store in report.stores
            ):
                state = safe01_gate.state() or {}
                backup_root = state.get("backup_root")
                if not isinstance(backup_root, str) or not backup_root.strip():
                    raise Safe01MigrationError(
                        "SAFE01已就绪但缺少可复用的原始备份，无法安全安装SAFE02结构"
                    )
                with migrator.freeze_writes():
                    migrator.apply(backup_root=backup_root)
        source02_migrator = Source02Migrator(
            root_database_path,
            manifest_path=catalog.manifest_path,
        )
        source02_gate = Source02ServiceGate(catalog.manifest_path)
        if (
            safe01_gate.is_ready()
            and not people01_gate.blocks_writes()
            and not source02_gate.is_ready()
        ):
            backup_parent = root_database_path.parent.with_name(
                f"{root_database_path.parent.name}.source02-backups"
            )
            backup_root = backup_parent / root_database_path.stem
            with source02_migrator.freeze_writes():
                source02_migrator.apply(backup_root=backup_root)
        source02_gate = Source02ServiceGate(catalog.manifest_path)
        operation_runner = ExtractionOperationRunner()
        server_operation_runner = operation_runner

        def default_factory(handle: StoreHandle) -> LocalApplicationPort:
            if safe01_gate.is_ready():
                repository = SQLiteMemoryStore(
                    handle.database_path,
                    store_handle=handle,
                )
            else:
                # Preserve the pre-migration compatibility path.  The
                # immutable StoreHandle becomes a write authorization only
                # after every manifest store has an installed SAFE01 fence.
                repository = SQLiteMemoryStore(
                    handle.database_path,
                    initialize=(
                        not safe01_gate.blocks_writes()
                        and not people01_gate.blocks_writes()
                        and not source02_gate.blocks_writes()
                    ),
                    manifest_path=catalog.manifest_path,
                )
                repository.store_version_id = handle.store_id
            if service_factory is not None:
                return service_factory(handle, chat_completion)
            return build_local_application_service(
                repository,
                memory_store_version_catalog=catalog,
                chat_completion=chat_completion,
                operation_runner=operation_runner,
            )

        def stale_read_only_application(application: Any) -> bool:
            repository = getattr(application, "repository", None)
            return (
                isinstance(repository, SQLiteMemoryStore)
                and repository.read_only
                and safe01_gate.is_ready()
            )

        application_resolver = ScopedApplicationResolver(
            catalog, default_factory, refresh_if=stale_read_only_application
        )
    else:
        manifest_path = getattr(
            getattr(application_resolver, "catalog", None),
            "manifest_path",
            None,
        )
        safe01_gate = (
            Safe01ServiceGate(manifest_path)
            if manifest_path is not None
            else Safe01ServiceGate.from_database(database_path)
        )
        people01_gate = (
            People01ServiceGate(manifest_path)
            if manifest_path is not None
            else People01ServiceGate.from_database(database_path)
        )
        source02_gate = (
            Source02ServiceGate(manifest_path)
            if manifest_path is not None
            else Source02ServiceGate.from_database(database_path)
        )

    assert application_resolver is not None
    legacy_write_guard = LegacyWriteGuard()
    port_root = Path(port_control_root) if port_control_root else Path(database_path).expanduser().resolve().parent / ".psy-memory-port"
    port_management = PortManagementService(port_root)
    port_session_id = secrets.token_urlsafe(32)
    port_csrf_token = secrets.token_urlsafe(32)

    def resolve_application(
        user_id: str,
        store_id: str | None = None,
    ) -> ResolvedApplication:
        try:
            handle = (
                application_resolver.catalog.resolve(store_id)
                if store_id
                else application_resolver.catalog.resolve_active()
            )
        except ValueError as exc:
            raise InvalidStoreError(str(exc)) from exc
        scope = LibraryScope(user_id=user_id, store_id=handle.store_id, handle=handle)
        return ResolvedApplication(
            scope=scope,
            application=application_resolver.resolve(scope),
        )

    if seed_demo:
        safe01_gate.assert_writable()
        people01_gate.assert_writable()
        source02_gate.assert_writable()
        resolve_application(DEFAULT_USER_ID).application.seed_demo()

    class Handler(BaseHTTPRequestHandler):
        server_version = "PsyMemoryLocal/0.1"

        def do_GET(self) -> None:  # noqa: N802
            try:
                self._do_GET()
            except DomainCommandError as exc:
                error_payload = {
                    "error_code": exc.error_code,
                    "message": str(exc),
                    "error": str(exc),
                }
                if exc.receipt is not None:
                    error_payload["receipt"] = exc.receipt.as_dict()
                if exc.details is not None:
                    error_payload["details"] = exc.details
                self._json(self._domain_command_error_status(exc), error_payload)
            except KeyError as exc:
                self._json(
                    404,
                    {"error_code": "not_found", "message": str(exc), "error": str(exc)},
                )
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(
                    400,
                    {"error_code": "invalid_request", "message": str(exc), "error": str(exc)},
                )
            except PortConflict as exc:
                self._json(409, {"error_code": exc.code, "message": "连接状态已变化，请刷新后重试"})
            except PortDenied as exc:
                status = port_error_http_status(exc.code)
                self._json(status, {"error_code": exc.code, "message": port_error_message(exc.code)})
            except Exception as exc:
                traceback.print_exc()
                message = f"本地服务发生错误：{exc}"
                self._json(
                    500,
                    {"error_code": "internal_error", "message": message, "error": message},
                )

        def _do_GET(self) -> None:
            parsed = urlparse(self.path)
            self._response_store_id = None
            if parsed.path == "/api/health":
                model_config = load_model_config()
                self._json(
                    200,
                    {
                        "status": "ok",
                        "local_only": True,
                        "model_connected": model_config.connected,
                        "model": model_config.public_dict(),
                    },
                )
                return
            if not parsed.path.startswith("/api" + "/"):
                self._static(parsed.path)
                return
            query = parse_qs(parsed.query)
            update_operation_match = re.fullmatch(
                r"/api/v1/understanding-update-operations/([^/]+)",
                parsed.path,
            )
            if (
                parsed.path == "/api/understanding-update/status"
                or update_operation_match is not None
            ) and not str(query.get("store_id", [""])[0]).strip():
                self._json(
                    400,
                    {
                        "error_code": "required",
                        "field": "store_id",
                        "message": "理解更新请求必须明确记忆库",
                        "error": "理解更新请求必须明确记忆库",
                    },
                )
                return
            if parsed.path in {"/api/review-queue", "/api/timeline", "/api/source-archive", "/api/dsh/review/pending"} and not str(
                query.get("store_id", [""])[0]
            ).strip():
                scope_name = {
                    "/api/review-queue": "审核队列",
                    "/api/timeline": "时间线",
                    "/api/source-archive": "原始档案",
                    "/api/dsh/review/pending": "待确认内容",
                }[parsed.path]
                self._json(
                    400,
                    {
                        "error_code": "required",
                        "field": "store_id",
                        "message": f"{scope_name}请求必须明确记忆库",
                        "error": f"{scope_name}请求必须明确记忆库",
                    },
                )
                return
            user_id = query.get("user_id", [DEFAULT_USER_ID])[0][:100]
            resolved = self._resolve_request(
                user_id,
                query.get("store_id", [None])[0],
            )
            if resolved is None:
                return
            application = resolved.application
            self._response_store_id = resolved.scope.store_id
            if parsed.path == "/api/dsh/review/pending":
                from .dsh_review import DshReviewService
                self._json(200, DshReviewService(application, user_id, resolved.scope.store_id).pending(
                    limit=int(query.get("limit", [30])[0]), cursor=query.get("cursor", [None])[0],
                    scope=query.get("scope", ["pending"])[0]))
                return
            if parsed.path == "/api/model/settings":
                self._json(200, application.get_model_settings(), headers={"Cache-Control": "no-store"})
                return
            if parsed.path == "/api/privacy/settings":
                self._json(200, application.get_privacy_settings(user_id), headers={"Cache-Control": "no-store"})
                return
            if parsed.path == "/api/experimental/reviewed-extraction":
                if reviewed_preview_path is None or not self._port_bootstrap_allowed():
                    self._json(404, {"error": "预览未启用"})
                    return
                if not reviewed_preview_path.is_file():
                    self._json(503, {"error": "人工复核预览文件不可用"})
                    return
                preview = json.loads(reviewed_preview_path.read_text(encoding="utf-8"))
                if preview.get("schema") != "reviewed-extraction-preview-v1":
                    raise ValueError("人工复核预览格式不匹配")
                self._json(200, preview, headers={"Cache-Control": "no-store"})
                return
            if parsed.path == "/api/port/session":
                if not self._port_bootstrap_allowed():
                    self._port_error("local_session_required")
                    return
                context = port_management.context(port_session_id)
                self._json(
                    200,
                    {
                        "csrf_token": port_csrf_token,
                        "store_id": resolved.scope.store_id,
                        "port": port_management.snapshot(context, resolved.scope),
                    },
                    headers={
                        "Set-Cookie": (
                            f"PsyMemoryPortSession={port_session_id}; Path=/; "
                            "HttpOnly; SameSite=Strict"
                        )
                    },
                )
                return
            if parsed.path.startswith("/api/port/"):
                if not self._port_request_allowed():
                    self._port_error("local_session_required")
                    return
                context = port_management.context(port_session_id)
                if parsed.path == "/api/port/connections":
                    self._json(200, port_management.snapshot(context, resolved.scope))
                    return
                match = re.fullmatch(r"/api/port/connections/([^/]+)/logs", parsed.path)
                if match:
                    raw_cursor = query.get("cursor", [""])[0]
                    cursor = None
                    if raw_cursor:
                        parts = raw_cursor.split(":", 1)
                        if len(parts) != 2:
                            raise ValueError("日志游标无效")
                        cursor = [float(parts[0]), int(parts[1])]
                    self._json(
                        200,
                        port_management.logs(
                            context,
                            resolved.scope,
                            connection_id=unquote(match.group(1)),
                            cursor=cursor,
                            limit=int(query.get("limit", [30])[0]),
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/port/reviews/([^/]+)/snapshot", parsed.path)
                if match:
                    self._json(
                        200,
                        port_management.review_snapshot(
                            application, user_id, unquote(match.group(1)),
                            store_handle=resolved.scope.handle,
                        ),
                    )
                    return
                self._json(404, {"error_code": "not_found", "message": "接口不存在"})
                return
            if parsed.path == "/api/dashboard":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                compact = query.get("compact", [""])[0] in {"1", "true"}
                read_only_dashboard = getattr(application, "dashboard_read_only", None)
                read_only_summary = getattr(application, "dashboard_summary_read_only", None)
                safe01_blocked = safe01_gate.blocks_writes()
                people01_blocked = people01_gate.blocks_writes()
                source02_blocked = source02_gate.blocks_writes()
                if safe01_blocked or people01_blocked or source02_blocked:
                    if compact and callable(read_only_summary):
                        self._json(200, read_only_summary(user_id[:100]))
                    elif callable(read_only_dashboard):
                        self._json(200, read_only_dashboard(user_id[:100]))
                    else:
                        code = (
                            "source02_upgrade_blocked"
                            if source02_blocked
                            else "people01_upgrade_blocked"
                            if people01_blocked
                            else "safe01_upgrade_blocked"
                        )
                        message = (
                            "SOURCE02升级或写入冻结期间暂时无法读取工作台"
                            if source02_blocked
                            else "PEOPLE01升级或写入冻结期间暂时无法读取工作台"
                            if people01_blocked
                            else "SAFE01升级或写入冻结期间暂时无法读取工作台"
                        )
                        self._json(
                            503,
                            {
                                "error_code": code,
                                "message": message,
                                "error": message,
                            },
                        )
                else:
                    dashboard_summary = getattr(application, "dashboard_summary", None)
                    self._json(
                        200,
                        dashboard_summary(user_id[:100])
                        if compact and callable(dashboard_summary)
                        else application.dashboard(user_id[:100]),
                    )
                return
            if parsed.path == "/api/archive":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(200, application.archive_records(user_id[:100]))
                return
            if parsed.path == "/api/review-queue":
                self._json(
                    200,
                    application.review_queue(
                        user_id[:100],
                        stage=query.get("stage", ["event"])[0],
                        limit=int(query.get("limit", ["20"])[0]),
                        cursor=query.get("cursor", [None])[0],
                        generation=query.get("generation", [None])[0],
                    ),
                )
                return
            if parsed.path == "/api/timeline":
                self._json(
                    200,
                    application.timeline_page(
                        user_id[:100],
                        limit=int(query.get("limit", ["30"])[0]),
                        cursor=query.get("cursor", [None])[0],
                        generation=query.get("generation", [None])[0],
                        query=query.get("q", [""])[0],
                    ),
                )
                return
            if parsed.path == "/api/source-archive":
                self._json(
                    200,
                    application.source_archive_page(
                        user_id[:100],
                        limit=int(query.get("limit", ["24"])[0]),
                        cursor=query.get("cursor", [None])[0],
                        generation=query.get("generation", [None])[0],
                        query=query.get("q", [""])[0],
                        review_filter=query.get("review_filter", ["all"])[0],
                        extraction_filter=query.get("extraction_filter", ["all"])[0],
                    ),
                )
                return
            if parsed.path == "/api/resources":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(200, application.resources(user_id[:100]))
                return
            if parsed.path == "/api/patterns":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(200, application.patterns(user_id[:100]))
                return
            match = re.fullmatch(r"/api/patterns/([^/]+)/resources", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(
                    200,
                    application.pattern_resources(unquote(match.group(1)), user_id[:100]),
                )
                return
            match = re.fullmatch(r"/api/patterns/([^/]+)/resources/([^/]+)", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                pattern_id = unquote(match.group(1))
                resource_id = unquote(match.group(2))
                result = application.pattern_resources(pattern_id, user_id[:100])
                relation = next(
                    (
                        item
                        for item in result.get("relations", [])
                        if item.get("resource_id") == resource_id
                    ),
                    None,
                )
                if relation is None:
                    raise KeyError("模式资源关系不存在")
                self._json(200, {**relation, "relation": relation})
                return
            match = re.fullmatch(r"/api/resources/([^/]+)", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(
                    200,
                    application.resource_detail(unquote(match.group(1)), user_id[:100]),
                )
                return
            match = re.fullmatch(r"/api/resources/([^/]+)/patterns", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(
                    200,
                    application.resource_patterns(unquote(match.group(1)), user_id[:100]),
                )
                return
            match = re.fullmatch(r"/api/resources/([^/]+)/patterns/([^/]+)", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                resource_id = unquote(match.group(1))
                pattern_id = unquote(match.group(2))
                result = application.resource_patterns(resource_id, user_id[:100])
                relation = next(
                    (
                        item
                        for item in result.get("relations", [])
                        if item.get("pattern_id") == pattern_id
                    ),
                    None,
                )
                if relation is None:
                    raise KeyError("模式资源关系不存在")
                self._json(200, {**relation, "relation": relation})
                return
            match = re.fullmatch(r"/api/patterns/([^/]+)", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(
                    200,
                    application.pattern_detail(unquote(match.group(1)), user_id[:100]),
                )
                return
            match = re.fullmatch(r"/api/resources/([^/]+)/effects(?:/review)?", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                detail = application.resource_detail(unquote(match.group(1)), user_id[:100])
                self._json(200, {"resource": detail, "effects": detail.get("effects", [])})
                return
            if parsed.path == "/api/answers":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(200, application.answers(user_id[:100]))
                return
            if parsed.path == "/api/graph":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0]
                include_source_archives = query.get(
                    "include_source_archives",
                    query.get("include_sources", query.get("include_archive", ["false"])),
                )[0].lower() == "true"
                layers = [
                    value.strip()
                    for value in query.get("layer", query.get("layers", []))
                    for value in value.split(",")
                    if value.strip()
                ]
                review_states = [
                    value.strip()
                    for value in query.get("review_state", query.get("review_states", []))
                    for value in value.split(",")
                    if value.strip()
                ]
                if include_source_archives or layers or review_states:
                    self._json(
                        200,
                        application.graph(
                            user_id[:100],
                            include_source_archives=include_source_archives,
                            layers=layers or None,
                            review_states=review_states or None,
                        ),
                    )
                else:
                    # Keep the old call shape for small test doubles and
                    # third-party adapters that only implement graph(user_id).
                    self._json(200, application.graph(user_id[:100]))
                return
            if parsed.path == "/api/graph/expand":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0]
                node_id = query.get("node_id", [""])[0].strip()
                if not node_id:
                    self._json(
                        400,
                        {
                            "error_code": "required",
                            "field": "node_id",
                            "message": "node_id不能为空",
                            "error": "node_id不能为空",
                        },
                    )
                    return
                include_source_archives = query.get(
                    "include_source_archives", ["true"]
                )[0].lower() != "false"
                include_history = query.get("include_history", ["true"])[0].lower() != "false"
                try:
                    result = application.graph_expand(
                        unquote(node_id)[:160],
                        user_id[:100],
                        include_source_archives=include_source_archives,
                        include_history=include_history,
                    )
                except KeyError:
                    self._json(404, {"error_code": "not_found", "message": "图谱节点不存在", "error": "图谱节点不存在"})
                    return
                self._json(200, result)
                return
            match = re.fullmatch(r"/api/graph/([^/]+)/expand", parsed.path)
            if match:
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0]
                include_source_archives = query.get(
                    "include_source_archives", ["true"]
                )[0].lower() != "false"
                include_history = query.get("include_history", ["true"])[0].lower() != "false"
                try:
                    result = application.graph_expand(
                        unquote(match.group(1))[:160],
                        user_id[:100],
                        include_source_archives=include_source_archives,
                        include_history=include_history,
                    )
                except KeyError:
                    self._json(404, {"error_code": "not_found", "message": "图谱节点不存在", "error": "图谱节点不存在"})
                    return
                self._json(200, result)
                return
            match = re.fullmatch(r"/api/graph/([^/]+)", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                include_source_archives = parse_qs(parsed.query).get(
                    "include_source_archives", ["true"]
                )[0].lower() != "false"
                include_history = parse_qs(parsed.query).get(
                    "include_history", ["true"]
                )[0].lower() != "false"
                try:
                    result = application.graph_expand(
                        unquote(match.group(1))[:160],
                        user_id[:100],
                        include_source_archives=include_source_archives,
                        include_history=include_history,
                    )
                except KeyError:
                    self._json(404, {"error_code": "not_found", "message": "图谱节点不存在", "error": "图谱节点不存在"})
                    return
                self._json(200, result)
                return
            if parsed.path == "/api/extraction/chunks":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                if safe01_gate.blocks_writes():
                    read_only_chunks = getattr(
                        application,
                        "extraction_chunks_read_only",
                        None,
                    )
                    if not callable(read_only_chunks):
                        self._json(
                            503,
                            {
                                "error_code": "safe01_upgrade_blocked",
                                "message": "SAFE01升级或写入冻结期间无法读取提取候选",
                                "error": "SAFE01升级或写入冻结期间无法读取提取候选",
                            },
                        )
                        return
                    self._json(200, read_only_chunks(user_id[:100]))
                else:
                    self._json(200, application.extraction_chunks(user_id[:100]))
                return
            match = re.fullmatch(r"/api/source-archive/([^/]+)/management", parsed.path)
            if match:
                self._json(
                    200,
                    application.source_archive_management(
                        unquote(match.group(1))[:160],
                        user_id[:100],
                        store_id=self._response_store_id,
                    ),
                )
                return
            if parsed.path == "/api/people":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                include_ignored = parse_qs(parsed.query).get("include_ignored", ["false"])[0].lower() == "true"
                self._json(200, application.people(user_id[:100], include_ignored=include_ignored))
                return
            match = re.fullmatch(r"/api/people/([^/]+)/management", parsed.path)
            if match:
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(
                    200,
                    application.person_management(
                        unquote(match.group(1))[:160],
                        user_id[:100],
                    ),
                )
                return
            if parsed.path == "/api/person-review":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0]
                bucket = query.get("bucket", ["all"])[0]
                search = query.get("search", [""])[0]
                event_id = query.get("event_id", [None])[0]
                try:
                    limit = int(query.get("limit", ["50"])[0])
                except (TypeError, ValueError):
                    limit = 50
                try:
                    offset = int(query.get("offset", ["0"])[0])
                except (TypeError, ValueError):
                    offset = 0
                cursor = query.get("cursor", [None])[0]
                generation = query.get("generation", [None])[0]
                review_kwargs = {
                    "bucket": bucket[:40],
                    "search": search[:120],
                    "event_id": event_id[:120] if event_id else None,
                    "limit": limit,
                    "offset": offset,
                }
                if cursor:
                    review_kwargs["cursor"] = cursor[:500]
                if generation:
                    review_kwargs["generation"] = generation[:80]
                self._json(
                    200,
                    application.person_identity_review(
                        user_id[:100],
                        **review_kwargs,
                    ),
                )
                return
            if parsed.path == "/api/person-review/jobs":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0]
                event_id = query.get("event_id", [None])[0]
                status = query.get("status", [None])[0]
                try:
                    limit = int(query.get("limit", ["100"])[0])
                except (TypeError, ValueError):
                    limit = 100
                self._json(
                    200,
                    application.identity_postprocess_jobs(
                        user_id[:100],
                        event_id=event_id[:120] if event_id else None,
                        status=status[:40] if status else None,
                        limit=limit,
                    ),
                )
                return
            if parsed.path == "/api/profile":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(200, application.profile(user_id[:100]))
                return
            if parsed.path == "/api/runtime-capabilities":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0]
                sensitivity = query.get("sensitivity", ["normal"])[0]
                explicit_consent = query.get("explicit_consent", ["false"])[0].lower() == "true"
                event_ids = [item for item in query.get("event_ids", []) if item]
                self._json(
                    200,
                    application.runtime_capabilities(
                        user_id[:100],
                        sensitivity=sensitivity[:40],
                        explicit_consent=explicit_consent,
                        event_ids=event_ids[:100],
                    ),
                )
                return
            if parsed.path == "/api/memory-store/versions":
                user_id = parse_qs(parsed.query).get("user_id", [DEFAULT_USER_ID])[0]
                self._json(200, application.memory_store_versions(user_id[:100]))
                return
            if parsed.path == "/api/understanding-update/status":
                self._json(
                    200,
                    application.understanding_update_status(
                        user_id[:100],
                        store_id=self._response_store_id,
                    ),
                )
                return
            match = re.fullmatch(
                r"/api/v1/understanding-update-operations/([^/]+)",
                parsed.path,
            )
            if match:
                self._json(
                    200,
                    application.get_understanding_update_operation(
                        unquote(match.group(1)),
                        user_id[:100],
                        store_id=self._response_store_id,
                    ),
                )
                return
            if parsed.path == "/api/v1/extraction-operations":
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0][:100]
                status = query.get("status", [None])[0]
                try:
                    limit = int(query.get("limit", ["100"])[0])
                except (TypeError, ValueError):
                    limit = 100
                self._json(
                    200,
                    application.list_extraction_operations(
                        user_id,
                        store_id=self._response_store_id,
                        status=status[:40] if status else None,
                        limit=limit,
                    ),
                )
                return
            match = re.fullmatch(r"/api/v1/extraction-operations/([^/]+)", parsed.path)
            if match:
                query = parse_qs(parsed.query)
                user_id = query.get("user_id", [DEFAULT_USER_ID])[0][:100]
                try:
                    result = application.get_extraction_operation(
                        unquote(match.group(1)),
                        user_id,
                        store_id=self._response_store_id,
                    )
                except ExtractionOperationError as exc:
                    self._json(
                        self._operation_error_status(exc),
                        {
                            "error_code": exc.error_code,
                            "message": str(exc),
                            "error": str(exc),
                        },
                    )
                    return
                self._json(200, result)
                return
            if parsed.path == "/api/simulation/rules":
                self._json(200, application.simulation_rules())
                return
            self._static(parsed.path)

        def do_POST(self) -> None:  # noqa: N802
            legacy_context = nullcontext()
            write_context = nullcontext()
            write_entered = False
            try:
                self._response_store_id = None
                parsed = urlparse(self.path)
                path = parsed.path
                is_port_request = path.startswith("/api/port/")
                if path not in _READ_ONLY_POST_PATHS and not is_port_request:
                    write_context = safe01_gate.admit_write()
                    write_context.__enter__()
                    write_entered = True
                payload = self._read_json()
                query = parse_qs(parsed.query)
                requested_store_id = str(
                    payload.get("store_id")
                    or query.get("store_id", [""])[0]
                    or ""
                ).strip()
                update_command_match = any(
                    re.fullmatch(pattern, path) is not None
                    for pattern in (
                        r"/api/v1/understanding-update-operations/([^/]+)/retry",
                        r"/api/v1/understanding-update-operations/([^/]+)/retry-stream",
                        r"/api/v1/understanding-update-operations/([^/]+)/cancel",
                    )
                )
                if (
                    path
                    in {
                        "/api/understanding-update/run",
                        "/api/understanding-update/run-stream",
                    }
                    or update_command_match
                ) and not requested_store_id:
                    self._json(
                        400,
                        {
                            "error_code": "required",
                            "field": "store_id",
                            "message": "理解更新请求必须明确记忆库",
                            "error": "理解更新请求必须明确记忆库",
                        },
                    )
                    return
                user_id = str(payload.get("user_id") or DEFAULT_USER_ID)[:100]
                if path not in _READ_ONLY_POST_PATHS and not is_port_request:
                    safe01_gate.assert_writable()
                    people01_gate.assert_writable()
                    source02_gate.assert_writable()
                if (
                    path != "/api/memory-store/switch"
                    and path not in _READ_ONLY_POST_PATHS
                    and not is_port_request
                    and not requested_store_id
                ):
                    legacy_context = legacy_write_guard.write()
                    legacy_context.__enter__()
                resolved = self._resolve_request(
                    user_id,
                    requested_store_id or None,
                )
                if resolved is None:
                    return
                application = resolved.application
                self._response_store_id = resolved.scope.store_id
                if path in {"/api/dsh/review/act", "/api/dsh/review/batch"}:
                    if not requested_store_id:
                        raise ValueError("请指定当前记忆库")
                    from .dsh_review import DshReviewService
                    review = DshReviewService(application, user_id, resolved.scope.store_id)
                    if path.endswith("/act"):
                        result = review.act(str(payload.get("id") or ""), action=str(payload.get("action") or ""),
                            expected_revision=str(payload.get("revision") or ""),
                            command_id=str(payload.get("command_id") or ""), value=payload.get("value"))
                    else:
                        result = review.batch(action=str(payload.get("action") or ""),
                            entries=payload.get("items"), command_id=str(payload.get("command_id") or ""))
                    self._json(200, result)
                    return
                if is_port_request:
                    if not self._port_request_allowed(require_origin=True):
                        self._port_error("local_session_required")
                        return
                    context = port_management.context(port_session_id)
                    if path == "/api/port/grants/preview":
                        self._json(
                            200,
                            port_management.preview_grant(
                                context,
                                resolved.scope,
                                grants=payload.get("grants"),
                                sensitive=payload.get("sensitive", False),
                                name=payload.get("name"),
                                platform=payload.get("platform"),
                                connection_id=payload.get("connection_id"),
                                expected_generation=payload.get("expected_generation", 0),
                            ),
                        )
                        return
                    if path == "/api/port/grants/commit":
                        self._json(
                            200,
                            port_management.commit_grant(
                                context,
                                resolved.scope,
                                str(payload.get("token") or ""),
                                str(payload.get("command_id") or ""),
                            ),
                        )
                        return
                    match = re.fullmatch(r"/api/port/connections/([^/]+)/restrict", path)
                    if match:
                        self._json(200, port_management.restrict(
                            context, resolved.scope, unquote(match.group(1)), payload.get("grants"),
                            payload.get("expected_generation"), str(payload.get("command_id") or ""),
                        ))
                        return
                    match = re.fullmatch(r"/api/port/connections/([^/]+)/state", path)
                    if match:
                        self._json(200, port_management.set_state(
                            context, resolved.scope, unquote(match.group(1)), str(payload.get("status") or ""),
                            payload.get("expected_generation"), str(payload.get("command_id") or ""),
                        ))
                        return
                    match = re.fullmatch(r"/api/port/connections/([^/]+)/diagnose", path)
                    if match:
                        self._json(200, port_management.diagnose(
                            context, resolved.scope, unquote(match.group(1))
                        ))
                        return
                    if path == "/api/port/global-pause":
                        self._json(200, port_management.set_global_pause(
                            context, payload.get("paused"), payload.get("expected_generation"),
                            str(payload.get("command_id") or ""),
                        ))
                        return
                    self._json(404, {"error_code": "not_found", "message": "接口不存在"})
                    return
                if path == "/api/events":
                    event = application.save_event(payload)
                    body = serialize_node(event)
                    self._attach_identity_postprocess_job(application, body, payload)
                    self._json(201, body)
                    return
                if path == "/api/answers":
                    self._json(201, application.create_answer(payload))
                    return
                if path == "/api/answers/manual":
                    self._json(201, application.save_manual_answer(payload))
                    return
                if path in {"/api/answers/aggregate", "/api/answers/summarize"}:
                    self._json(200, application.aggregate_answers(payload))
                    return
                if path == "/api/import":
                    self._json(201, application.import_source(payload))
                    return
                if path == "/api/privacy/preview":
                    self._json(200, application.privacy_preview(payload))
                    return
                if path == "/api/privacy/settings":
                    self._json(200, application.update_privacy_settings(payload))
                    return
                if path == "/api/model/settings":
                    self._json(200, application.update_model_settings(payload))
                    return
                match = re.fullmatch(r"/api/patterns/([^/]+)/resources", path)
                if match:
                    pattern_id = unquote(match.group(1))
                    resource_id = str(payload.get("resource_id") or "").strip()
                    if not resource_id:
                        raise ApiValidationError(
                            "resource_id 不能为空",
                            field="resource_id",
                            code="required",
                        )
                    self._json(
                        200,
                        application.review_pattern_resource(
                            pattern_id,
                            resource_id,
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/patterns/([^/]+)/resources/([^/]+)", path)
                if match:
                    self._json(
                        200,
                        application.review_pattern_resource(
                            unquote(match.group(1)),
                            unquote(match.group(2)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/resources/([^/]+)/patterns", path)
                if match:
                    resource_id = unquote(match.group(1))
                    pattern_id = str(payload.get("pattern_id") or "").strip()
                    if not pattern_id:
                        raise ApiValidationError(
                            "pattern_id 不能为空",
                            field="pattern_id",
                            code="required",
                        )
                    self._json(
                        200,
                        application.review_pattern_resource(
                            pattern_id,
                            resource_id,
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/resources/([^/]+)/patterns/([^/]+)", path)
                if match:
                    self._json(
                        200,
                        application.review_pattern_resource(
                            unquote(match.group(2)),
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                if path == "/api/memory-store/versions":
                    self._json(201, application.create_memory_store_version(payload))
                    return
                if path == "/api/memory-store/switch":
                    with legacy_write_guard.switching():
                        body = application.switch_memory_store_version(payload)
                    self._response_store_id = str(
                        body.get("active_version_id") or self._response_store_id
                    )
                    self._json(200, body)
                    return
                if path == "/api/simulation/preview":
                    self._json(200, application.simulation_preview(payload))
                    return
                if path == "/api/simulation/chat":
                    result = application.simulation_chat(payload)
                    status = 403 if result.get("error_code") in {
                        "policy_confirmation_required",
                        "policy_blocked",
                        "outbound_gateway_required",
                    } else 200
                    self._json(status, result)
                    return
                if path == "/api/simulation/rules/preview":
                    self._json(200, application.simulation_preview(payload))
                    return
                if path == "/api/understanding-update/run":
                    self._json(200, application.run_understanding_update(payload))
                    return
                if path == "/api/understanding-update/run-stream":
                    self._event_stream(
                        application.run_understanding_update_stream,
                        payload,
                    )
                    return
                match = re.fullmatch(
                    r"/api/v1/understanding-update-operations/([^/]+)/retry",
                    path,
                )
                if match:
                    self._json(
                        200,
                        application.retry_understanding_update(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(
                    r"/api/v1/understanding-update-operations/([^/]+)/retry-stream",
                    path,
                )
                if match:
                    operation_id = unquote(match.group(1))
                    self._event_stream(
                        lambda body, emit: application.retry_understanding_update_stream(
                            operation_id,
                            body,
                            emit,
                        ),
                        payload,
                    )
                    return
                match = re.fullmatch(
                    r"/api/v1/understanding-update-operations/([^/]+)/cancel",
                    path,
                )
                if match:
                    self._json(
                        200,
                        application.cancel_understanding_update(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                if path == "/api/extraction/run":
                    self._json(200, application.run_chunk_extraction(payload))
                    return
                if path == "/api/extraction/draft":
                    self._json(200, application.create_extraction_draft(payload))
                    return
                if path == "/api/extraction/commit":
                    self._json(200, application.commit_extraction_draft(payload))
                    return
                if path == "/api/extraction/run-stream":
                    self._event_stream(application.run_chunk_extraction_stream, payload)
                    return
                if path == "/api/extraction/commit-stream":
                    self._event_stream(
                        application.run_chunk_extraction_stream,
                        {**payload, "_require_draft": True},
                    )
                    return
                if path == "/api/graph/insight-links/run":
                    self._json(200, application.propose_insight_links(payload))
                    return
                if path == "/api/graph/insight-links/discard-pending":
                    self._json(200, application.discard_pattern_insight_candidates(payload))
                    return
                if path == "/api/people/merge-preview":
                    self._json(200, application.merge_people_preview(payload))
                    return
                if path == "/api/people/merge":
                    self._json(200, application.merge_people(payload))
                    return
                if path == "/api/people/draft":
                    self._json(200, application.person_network_draft(payload))
                    return
                if path == "/api/people/organize":
                    self._json(200, application.organize_person_network(payload))
                    return
                if path == "/api/people/commit":
                    self._json(200, application.commit_person_network(payload))
                    return
                if path == "/api/person-review/backfill":
                    user_id = required_text(payload, "user_id", 100)
                    self._json(200, application.backfill_person_mentions(user_id))
                    return
                if path == "/api/person-review/batch-resolve":
                    self._json(200, application.resolve_person_identity_candidates(payload))
                    return
                match = re.fullmatch(r"/api/person-mentions/([^/]+)/candidate", path)
                if match:
                    self._json(
                        200,
                        application.ensure_person_identity_candidate(
                            unquote(match.group(1)), payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/person-review/jobs/([^/]+)/retry", path)
                if match:
                    self._json(
                        200,
                        application.retry_identity_postprocess_job(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/person-review/([^/]+)/resolve", path)
                if match:
                    self._json(
                        200,
                        application.resolve_person_identity_candidate(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/person-mentions/([^/]+)/reassign", path)
                if match:
                    self._json(
                        200,
                        application.reassign_person_mention(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/person-mentions/([^/]+)/retire", path)
                if match:
                    self._json(
                        200,
                        application.retire_person_mention(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                if path == "/api/profile/draft":
                    self._json(200, application.profile_draft(payload))
                    return
                if path == "/api/profile/commit":
                    self._json(200, application.profile_commit(payload))
                    return
                if path == "/api/profile/claims/manual":
                    self._json(201, application.save_manual_profile_claim(payload))
                    return
                match = re.fullmatch(r"/api/profile/claims/([^/]+)/update", path)
                if match:
                    self._json(200, application.update_profile_claim(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/profile/claims/([^/]+)/undo", path)
                if match:
                    self._json(200, application.undo_profile_claim(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/profile/claims/([^/]+)/retire", path)
                if match:
                    self._json(200, application.retire_profile_claim(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/profile/claims/([^/]+)/lifecycle", path)
                if match:
                    self._json(
                        200,
                        application.profile_claim_lifecycle(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/answers/([^/]+)/update", path)
                if match:
                    self._json(200, application.update_answer(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/answers/([^/]+)/lifecycle", path)
                if match:
                    self._json(
                        200,
                        application.answer_lifecycle(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/answers/([^/]+)/evidence", path)
                if match:
                    self._json(200, application.link_answer_evidence(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/answers/([^/]+)/retire", path)
                if match:
                    self._json(200, application.retire_answer(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/answers/([^/]+)/delete", path)
                if match:
                    self._json(200, application.delete_answer(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/answers/([^/]+)/(?:confirm|review)", path)
                if match:
                    self._json(200, application.confirm_answer(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/resources/([^/]+)/(?:effect|effect-review|review-effect|effects(?:/review)?)", path)
                if match:
                    self._json(
                        200,
                        application.review_resource_effect(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/resources/([^/]+)/lifecycle", path)
                if match:
                    self._json(
                        200,
                        application.resource_lifecycle(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/patterns/([^/]+)/lifecycle", path)
                if match:
                    self._json(
                        200,
                        application.pattern_lifecycle(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/people/([^/]+)/update", path)
                if match:
                    self._json(200, application.update_person(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/people/([^/]+)/card", path)
                if match:
                    self._json(200, application.save_person_card(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/people/([^/]+)/ignore", path)
                if match:
                    self._json(200, application.ignore_person(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/people/([^/]+)/insight-draft", path)
                if match:
                    self._json(200, application.person_insight_draft(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/people/([^/]+)/events/([^/]+)/unlink", path)
                if match:
                    self._json(
                        200,
                        application.unlink_person_event(
                            unquote(match.group(1)),
                            unquote(match.group(2)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/source-chunks/([^/]+)/review", path)
                if match:
                    self._json(200, application.review_source_chunk(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/source-archive/([^/]+)/correct", path)
                if match:
                    self._json(
                        200,
                        application.correct_source_archive(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/source-archive/([^/]+)/delete", path)
                if match:
                    self._json(200, application.delete_source_archive(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/events/([^/]+)/confirm", path)
                if match:
                    self._json(200, application.confirm_event(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/events/([^/]+)/retire", path)
                if match:
                    self._json(200, application.retire_event(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/events/([^/]+)/restore", path)
                if match:
                    self._json(200, application.restore_event(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/events/([^/]+)/person-mentions", path)
                if match:
                    self._json(
                        200,
                        application.add_person_mention(
                            unquote(match.group(1)),
                            payload,
                        ),
                    )
                    return
                match = re.fullmatch(r"/api/events/([^/]+)/update", path)
                if match:
                    body = application.update_event(unquote(match.group(1)), payload)
                    self._attach_identity_postprocess_job(application, body, payload)
                    self._json(200, body)
                    return
                match = re.fullmatch(r"/api/events/([^/]+)/undo", path)
                if match:
                    body = application.undo_event_update(unquote(match.group(1)), payload)
                    self._attach_identity_postprocess_job(application, body, payload)
                    self._json(200, body)
                    return
                match = re.fullmatch(r"/api/insights/([^/]+)/confirm", path)
                if match:
                    self._json(200, application.confirm_insight(unquote(match.group(1)), payload))
                    return
                match = re.fullmatch(r"/api/insights/([^/]+)/review", path)
                if match:
                    self._json(200, application.confirm_insight(unquote(match.group(1)), payload))
                    return
                self._json(404, {"error": "接口不存在"})
            except DomainCommandError as exc:
                error_payload = {
                    "error_code": exc.error_code,
                    "message": str(exc),
                    "error": str(exc),
                }
                if exc.receipt is not None:
                    error_payload["receipt"] = exc.receipt.as_dict()
                if exc.details is not None:
                    error_payload["details"] = exc.details
                self._json(
                    self._domain_command_error_status(exc),
                    error_payload,
                )
            except PortConflict as exc:
                self._json(409, {"error_code": exc.code, "message": "连接状态已变化，请刷新后重试"})
            except PortDenied as exc:
                status = port_error_http_status(exc.code)
                self._json(status, {"error_code": exc.code, "message": port_error_message(exc.code)})
            except ApiValidationError as exc:
                self._json(
                    self._validation_error_status(exc),
                    {
                        "error_code": exc.code,
                        "field": exc.field,
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except InvalidStoreError as exc:
                self._response_store_id = None
                self._json(
                    400,
                    {
                        "error_code": "invalid_store",
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except Safe01ServiceBlockedError as exc:
                self._json(
                    503,
                    {
                        "error_code": "safe01_upgrade_blocked",
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except People01ServiceBlockedError as exc:
                self._json(
                    503,
                    {
                        "error_code": "people01_upgrade_blocked",
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except Source02ServiceBlockedError as exc:
                self._json(
                    503,
                    {
                        "error_code": "source02_upgrade_blocked",
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except ExtractionOperationError as exc:
                payload = {
                    "error_code": exc.error_code,
                    "message": str(exc),
                    "error": str(exc),
                }
                details = getattr(exc, "public_details", None)
                if callable(details):
                    payload.update(details())
                self._json(
                    self._operation_error_status(exc),
                    payload,
                )
            except EmbeddingOperationConflict as exc:
                payload = {
                    "error_code": exc.error_code,
                    "message": str(exc),
                    "error": str(exc),
                }
                payload.update(exc.public_details())
                self._json(409, payload)
            except UnderstandingUpdateError as exc:
                self._json(
                    self._understanding_update_error_status(exc),
                    {
                        "error_code": exc.error_code,
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except StoreSwitchConflict as exc:
                self._json(
                    409,
                    {
                        "error_code": "legacy_write_in_flight",
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error_code": "invalid_request", "message": str(exc), "error": str(exc)})
            except Exception as exc:
                traceback.print_exc()
                message = f"本地服务发生错误：{exc}"
                self._json(
                    500,
                    {
                        "error_code": "internal_error",
                        "message": message,
                        "error": message,
                    },
                )
            finally:
                legacy_context.__exit__(None, None, None)
                if write_entered:
                    write_context.__exit__(None, None, None)

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            # Importing a real diary can exceed one megabyte once it is wrapped
            # in the JSON request. Keep a bounded request limit, but do not
            # reject ordinary local Markdown files before the import handler
            # can validate and split them.
            if length <= 0 or length > 20_000_000:
                raise ValueError("请求内容为空或过大")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("请求必须是 JSON 对象")
            return payload

        def _resolve_request(
            self,
            user_id: str,
            store_id: str | None,
        ) -> ResolvedApplication | None:
            try:
                return resolve_application(user_id, store_id)
            except InvalidStoreError as exc:
                self._response_store_id = None
                self._json(
                    400,
                    {
                        "error_code": "invalid_store",
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
                return None

        @staticmethod
        def _operation_error_status(exc: ExtractionOperationError) -> int:
            if exc.error_code == "not_found":
                return 404
            if exc.error_code == "operation_capacity":
                return 503
            if exc.error_code in {"source_busy", "stale_source", "stale_operation"}:
                return 409
            return 400

        @staticmethod
        def _domain_command_error_status(exc: DomainCommandError) -> int:
            if exc.error_code == "not_found":
                return 404
            if exc.error_code in {
                "invalid_state",
                "revision_conflict",
                "idempotency_conflict",
                "cursor_stale",
                "profile_evidence_stale",
            }:
                return 409
            return 400

        @staticmethod
        def _validation_error_status(exc: ApiValidationError) -> int:
            if exc.code in {
                "policy_confirmation_required",
                "policy_blocked",
                "outbound_gateway_required",
            }:
                return 403
            return 400

        @staticmethod
        def _understanding_update_error_status(
            exc: UnderstandingUpdateError,
        ) -> int:
            if exc.error_code == "not_found":
                return 404
            if exc.error_code in {
                "idempotency_conflict",
                "operation_busy",
                "operation_cancelled",
                "operation_lease_lost",
                "operation_not_retryable",
                "plan_stale",
            }:
                return 409
            return 400

        def _json(self, status: int, payload: dict[str, Any], *, headers: dict[str, str] | None = None) -> None:
            store_id = getattr(self, "_response_store_id", None)
            if store_id and self.command == "POST" and status < 400:
                payload = {**payload, "store_id": store_id}
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if store_id:
                self.send_header("X-PsyMemory-Store-Id", store_id)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _port_allowed_hosts(self) -> set[str]:
            port = self.server.server_address[1]
            return {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _port_bootstrap_allowed(self) -> bool:
            return self.client_address[0] in {"127.0.0.1", "::1"} and self.headers.get("Host", "").lower() in self._port_allowed_hosts()

        def _port_request_allowed(self, *, require_origin: bool = False) -> bool:
            if not self._port_bootstrap_allowed():
                return False
            cookie = SimpleCookie()
            cookie.load(self.headers.get("Cookie", ""))
            session = cookie.get("PsyMemoryPortSession")
            if session is None or not secrets.compare_digest(session.value, port_session_id):
                return False
            csrf = self.headers.get("X-PsyMemory-CSRF", "")
            if not secrets.compare_digest(csrf, port_csrf_token):
                return False
            if require_origin:
                origin = self.headers.get("Origin", "").lower()
                if origin not in {f"http://{host}" for host in self._port_allowed_hosts()}:
                    return False
            return True

        def _port_error(self, code: str) -> None:
            self._json(403, {"error_code": code, "message": "仅允许当前本机工作台管理 Memory Port"})

        def _attach_identity_postprocess_job(
            self,
            application: LocalApplicationPort,
            body: dict[str, Any],
            payload: dict[str, Any],
        ) -> None:
            """Expose the task projection alongside manual event mutations."""

            event = body if "id" in body else body.get("event")
            if not isinstance(event, dict) or not event.get("id"):
                return
            list_jobs = getattr(application, "identity_postprocess_jobs", None)
            if not callable(list_jobs):
                return
            jobs = list_jobs(
                str(payload.get("user_id") or DEFAULT_USER_ID)[:100],
                event_id=str(event["id"])[:120],
                limit=1,
            ).get("jobs", [])
            body["identity_postprocess_job"] = jobs[0] if jobs else None

        def _event_stream(self, handler: Any, payload: dict[str, Any]) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            store_id = getattr(self, "_response_store_id", None)
            if store_id:
                self.send_header("X-PsyMemory-Store-Id", store_id)
            self._security_headers()
            self.end_headers()
            connected = True

            def emit(event_name: str, data: dict[str, Any]) -> None:
                nonlocal connected
                if not connected:
                    return
                if store_id:
                    data = {**data, "store_id": store_id}
                body = (
                    f"event: {event_name}\n"
                    f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
                ).encode("utf-8")
                try:
                    self.wfile.write(body)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    connected = False

            try:
                handler(payload, emit)
            except ExtractionOperationError as exc:
                emit(
                    "run_error",
                    {
                        "error_code": exc.error_code,
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except ApiValidationError as exc:
                emit("run_error", {"error_code": exc.code, "field": exc.field, "message": str(exc), "error": str(exc)})
            except DomainCommandError as exc:
                error_payload = {
                    "error_code": exc.error_code,
                    "message": str(exc),
                    "error": str(exc),
                }
                if exc.receipt is not None:
                    error_payload["receipt"] = exc.receipt.as_dict()
                if exc.details is not None:
                    error_payload["details"] = exc.details
                emit(
                    "run_error",
                    error_payload,
                )
            except UnderstandingUpdateError as exc:
                emit(
                    "run_error",
                    {
                        "error_code": exc.error_code,
                        "message": str(exc),
                        "error": str(exc),
                    },
                )
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                emit("run_error", {"error_code": "invalid_request", "message": str(exc), "error": str(exc)})
            except Exception as exc:
                traceback.print_exc()
                message = f"本地服务发生错误：{exc}"
                emit(
                    "run_error",
                    {"error_code": "internal_error", "message": message, "error": message},
                )
            finally:
                self.close_connection = True

        def _static(self, path: str) -> None:
            routes = {
                "/": STATIC_ROOT / "index.html",
                "/assets/styles.css": STATIC_ROOT / "assets" / "styles.css",
                "/assets/sticker-components.css": STATIC_ROOT / "assets" / "sticker-components.css",
                "/assets/source_archive.js": STATIC_ROOT / "assets" / "source_archive.js",
                "/assets/event_editor.js": STATIC_ROOT / "assets" / "event_editor.js",
                "/assets/workbench_session.js": STATIC_ROOT / "assets" / "workbench_session.js",
                "/assets/person_card_controller.js": STATIC_ROOT / "assets" / "person_card_controller.js",
                "/assets/paged_list_controller.js": STATIC_ROOT / "assets" / "paged_list_controller.js",
                "/assets/timeline_view.js": STATIC_ROOT / "assets" / "timeline_view.js",
                "/assets/understanding_update.js": STATIC_ROOT / "assets" / "understanding_update.js",
                "/assets/workbench_review.js": STATIC_ROOT / "assets" / "workbench_review.js",
                "/assets/resource_review_ui.js": STATIC_ROOT / "assets" / "resource_review_ui.js",
                "/assets/workbench_components.js": STATIC_ROOT / "assets" / "workbench_components.js",
                "/assets/graph_filter_state.js": STATIC_ROOT / "assets" / "graph_filter_state.js",
                "/assets/graph_filter_ui.js": STATIC_ROOT / "assets" / "graph_filter_ui.js",
                "/assets/workbench_outbound.js": STATIC_ROOT / "assets" / "workbench_outbound.js",
                "/assets/workbench_port.js": STATIC_ROOT / "assets" / "workbench_port.js",
                "/assets/app.js": STATIC_ROOT / "assets" / "app.js",
                "/assets/reviewed_preview.js": STATIC_ROOT / "assets" / "reviewed_preview.js",
                "/assets/mark.svg": STATIC_ROOT / "assets" / "mark.svg",
                "/assets/icons/space-ui-icons.svg": STATIC_ROOT / "assets" / "icons" / "space-ui-icons.svg",
                "/assets/icons/material/MaterialIconsOutlined-Regular.otf": STATIC_ROOT / "assets" / "icons" / "material" / "MaterialIconsOutlined-Regular.otf",
                "/assets/icons/material/MaterialSymbolsOutlined.woff2": STATIC_ROOT / "assets" / "icons" / "material" / "MaterialSymbolsOutlined.woff2",
                "/assets/stickers/sticker-moon-star.png": STATIC_ROOT / "assets" / "stickers" / "sticker-moon-star.png",
                "/assets/stickers/sticker-planet-rose.png": STATIC_ROOT / "assets" / "stickers" / "sticker-planet-rose.png",
                "/assets/stickers/sticker-comet-ribbon.png": STATIC_ROOT / "assets" / "stickers" / "sticker-comet-ribbon.png",
                "/assets/stickers/sticker-diary-rabbit.png": STATIC_ROOT / "assets" / "stickers" / "sticker-diary-rabbit.png",
            }
            file_path = routes.get(path)
            if file_path is None or not file_path.is_file():
                self._json(404, {"error": "页面不存在"})
                return
            body = file_path.read_bytes()
            media_type = (
                "font/otf"
                if file_path.suffix == ".otf"
                else "font/woff2"
                if file_path.suffix == ".woff2"
                else mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            )
            if media_type.startswith("text/") or media_type in {
                "application/javascript",
                "image/svg+xml",
            }:
                media_type += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _security_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )

    server = ThreadingHTTPServer((host, port), Handler)
    if server_operation_runner is not None:
        original_server_close = server.server_close
        closed = False

        def close_server() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            server_operation_runner.shutdown(wait=True, timeout=5.0)
            port_management.close()
            original_server_close()

        server.server_close = close_server
    else:
        original_server_close = server.server_close
        closed = False

        def close_server() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            port_management.close()
            original_server_close()

        server.server_close = close_server
    # Host adapters share the same authorization service as browser settings.
    server.port_management = port_management
    server.resolve_application = resolve_application
    server.application_resolver = application_resolver
    return server
