"""Composition seam for the local application.

Adapters should assemble the local application once and then depend on its
workflow modules.  The compatibility façade in :mod:`src.local_app` still
exposes the historical methods used by the existing product and tests, while
this object gives new adapters a concentrated place to find the deep modules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .embeddings import EmbeddingService
from .answer_workflow import AnswerAggregationWorkflow
from .graph_workflow import GraphWorkflow
from .identity_workflow import IdentityWorkflow
from .local_database import SQLiteMemoryStore
from .model_config import load_model_config
from .outbound_gateway import OutboundGateway
from .profile_workflow import ProfileWorkflow
from .pattern_workflow import PatternWorkflow
from .simulation_workflow import (
    ChatCompletionPort,
    RuntimeCapabilitiesPort,
    SimulationWorkflow,
)
from .source_archive import SourceArchiveWorkflow


class LocalApplicationPort(Protocol):
    """HTTP-facing application port implemented by the compatibility façade.

    The HTTP adapter only needs this route-level contract. It does not need to
    know how the façade composes identity, extraction, graph, profile, or
    simulation workflows, and tests can provide a small fake without opening
    SQLite or constructing model clients.
    """

    def dashboard(self, user_id: str) -> dict[str, Any]: ...

    def dashboard_read_only(self, user_id: str) -> dict[str, Any]: ...

    def dashboard_summary(self, user_id: str) -> dict[str, Any]: ...

    def dashboard_summary_read_only(self, user_id: str) -> dict[str, Any]: ...

    def archive_records(self, user_id: str) -> dict[str, Any]: ...

    def review_queue(
        self,
        user_id: str,
        *,
        stage: str,
        limit: int = 20,
        cursor: str | None = None,
        generation: str | None = None,
    ) -> dict[str, Any]: ...

    def timeline_page(
        self,
        user_id: str,
        *,
        limit: int = 30,
        cursor: str | None = None,
        generation: str | None = None,
        query: str = "",
    ) -> dict[str, Any]: ...

    def source_archive_page(
        self,
        user_id: str,
        *,
        limit: int = 24,
        cursor: str | None = None,
        generation: str | None = None,
        query: str = "",
        review_filter: str = "all",
        extraction_filter: str = "all",
    ) -> dict[str, Any]: ...

    def resources(self, user_id: str) -> dict[str, Any]: ...

    def resource_detail(self, resource_id: str, user_id: str) -> dict[str, Any]: ...

    def patterns(self, user_id: str) -> dict[str, Any]: ...

    def pattern_detail(self, pattern_id: str, user_id: str) -> dict[str, Any]: ...

    def pattern_resources(self, pattern_id: str, user_id: str) -> dict[str, Any]: ...

    def resource_patterns(self, resource_id: str, user_id: str) -> dict[str, Any]: ...

    def review_resource_effect(
        self,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def resource_lifecycle(
        self,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def pattern_lifecycle(
        self,
        pattern_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def confirm_resource_effect(
        self,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def review_pattern_resource(
        self,
        pattern_id: str,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def confirm_pattern_resource(
        self,
        pattern_id: str,
        resource_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def answers(self, user_id: str) -> dict[str, Any]: ...

    def create_answer(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def save_manual_answer(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def update_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def link_answer_evidence(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def retire_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def delete_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def aggregate_answers(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def summarize_answers(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def confirm_answer(self, answer_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def answer_lifecycle(
        self,
        answer_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def graph(
        self,
        user_id: str,
        *,
        include_source_archives: bool = False,
        layers: list[str] | tuple[str, ...] | set[str] | None = None,
        review_states: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> dict[str, Any]: ...

    def graph_expand(
        self,
        node_id: str,
        user_id: str,
        *,
        include_source_archives: bool = True,
        include_history: bool = True,
    ) -> dict[str, Any]: ...

    def extraction_chunks(self, user_id: str) -> dict[str, Any]: ...

    def extraction_chunks_read_only(self, user_id: str) -> dict[str, Any]: ...

    def people(self, user_id: str, *, include_ignored: bool = False) -> dict[str, Any]: ...

    def person_management(self, person_id: str, user_id: str) -> dict[str, Any]: ...

    def merge_people_preview(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def merge_people(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def person_identity_review(
        self,
        user_id: str,
        *,
        bucket: str = "all",
        search: str = "",
        event_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        cursor: str | None = None,
        generation: str | None = None,
    ) -> dict[str, Any]: ...

    def identity_postprocess_jobs(
        self,
        user_id: str,
        *,
        event_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]: ...

    def retry_identity_postprocess_job(
        self,
        job_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def profile(self, user_id: str) -> dict[str, Any]: ...

    def understanding_update_status(
        self,
        user_id: str,
        *,
        store_id: str,
    ) -> dict[str, Any]: ...

    def run_understanding_update(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def run_understanding_update_stream(
        self,
        payload: dict[str, Any],
        emit: Any,
    ) -> dict[str, Any]: ...

    def get_understanding_update_operation(
        self,
        operation_id: str,
        user_id: str,
        *,
        store_id: str,
    ) -> dict[str, Any]: ...

    def retry_understanding_update(
        self,
        operation_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def retry_understanding_update_stream(
        self,
        operation_id: str,
        payload: dict[str, Any],
        emit: Any,
    ) -> dict[str, Any]: ...

    def cancel_understanding_update(
        self,
        operation_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def runtime_capabilities(
        self,
        user_id: str,
        *,
        sensitivity: Any = "normal",
        explicit_consent: bool = False,
        enforce_per_request_consent: bool = True,
        event_ids: list[str] | None = None,
    ) -> dict[str, Any]: ...

    def simulation_rules(self) -> dict[str, Any]: ...

    def save_event(self, payload: dict[str, Any]) -> Any: ...

    def import_source(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def privacy_preview(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def update_privacy_settings(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def get_privacy_settings(self, user_id: str) -> dict[str, Any]: ...

    def update_model_settings(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def memory_store_versions(self, user_id: str) -> dict[str, Any]: ...

    def reconcile_traceable_edges(
        self,
        user_id: str,
        *,
        mode: str = "dry-run",
        relation_ids: list[str] | None = None,
        store_version_id: str | None = None,
    ) -> dict[str, Any]: ...

    def backfill_traceable_edges(
        self,
        user_id: str,
        *,
        store_version_id: str | None = None,
    ) -> dict[str, Any]: ...

    def create_memory_store_version(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def switch_memory_store_version(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def simulation_preview(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def simulation_chat(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def run_chunk_extraction(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def create_extraction_draft(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def commit_extraction_draft(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def run_chunk_extraction_stream(self, payload: dict[str, Any], emit: Any) -> dict[str, Any]: ...

    def list_extraction_operations(
        self,
        user_id: str,
        *,
        store_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]: ...

    def get_extraction_operation(
        self,
        operation_id: str,
        user_id: str,
        *,
        store_id: str | None = None,
    ) -> dict[str, Any]: ...

    def propose_insight_links(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def discard_pattern_insight_candidates(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def person_network_draft(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def organize_person_network(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def commit_person_network(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def backfill_person_mentions(self, user_id: str, *, limit: int = 500) -> dict[str, Any]: ...

    def resolve_person_identity_candidates(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def resolve_person_identity_candidate(self, candidate_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def ensure_person_identity_candidate(self, mention_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def reassign_person_mention(self, mention_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def add_person_mention(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def retire_person_mention(self, mention_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def profile_draft(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def profile_commit(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def save_manual_profile_claim(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def update_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def undo_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def retire_profile_claim(self, claim_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def profile_claim_lifecycle(
        self,
        claim_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    def update_person(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def save_person_card(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def ignore_person(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def person_insight_draft(self, person_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def unlink_person_event(self, person_id: str, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def review_source_chunk(self, chunk_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def correct_source_archive(self, archive_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def source_archive_management(
        self,
        archive_id: str,
        user_id: str,
        *,
        store_id: str | None = None,
    ) -> dict[str, Any]: ...

    def delete_source_archive(self, archive_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def confirm_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def retire_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def restore_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def update_event(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def undo_event_update(self, event_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def confirm_insight(self, insight_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def seed_demo(self, user_id: str = "local-user") -> None: ...


@dataclass(slots=True)
class LocalApplication:
    """The local application's workflow composition.

    The repository and embedding service are construction dependencies, not
    workflow policy.  Workflow objects own the rules that callers should use;
    the concrete SQLite store remains the deliberate transaction seam required
    by the identity and source-archive ADRs.
    """

    repository: SQLiteMemoryStore
    embedding_service: EmbeddingService
    identity: IdentityWorkflow
    source_archive: SourceArchiveWorkflow
    graph: GraphWorkflow
    profile: ProfileWorkflow
    pattern: PatternWorkflow
    answer_aggregation: AnswerAggregationWorkflow
    extraction: Any
    simulation: SimulationWorkflow

    @classmethod
    def build(
        cls,
        repository: SQLiteMemoryStore,
        *,
        embedding_service: EmbeddingService | None,
        runtime_capabilities: RuntimeCapabilitiesPort,
        chat_completion: ChatCompletionPort,
        outbound_gateway: OutboundGateway | None = None,
        model_config_loader: Callable[[], Any] = load_model_config,
        extraction_model_config_loader: Callable[[], Any] | None = None,
        pattern_semantic_model_config_loader: Callable[[], Any] | None = None,
        operation_runner: Any | None = None,
        store_id: str | None = None,
    ) -> "LocalApplication":
        from .extraction_workflow import ExtractionWorkflow

        resolved_outbound_gateway = outbound_gateway or OutboundGateway(
            repository,
            chat_completion=chat_completion,
            model_config_loader=model_config_loader,
        )
        embedding = embedding_service or EmbeddingService(
            repository,
            outbound_gateway=resolved_outbound_gateway,
        )
        embedding.bind_outbound_gateway(resolved_outbound_gateway)
        source_archive = SourceArchiveWorkflow(repository)
        answer_aggregation = AnswerAggregationWorkflow(
            repository,
            runtime_capabilities=runtime_capabilities,
            model_config_loader=model_config_loader,
            chat_completion=chat_completion,
            outbound_gateway=resolved_outbound_gateway,
        )
        identity = IdentityWorkflow(
            repository,
            model_config_loader=model_config_loader,
            model_call=chat_completion,
            outbound_gateway=resolved_outbound_gateway,
        )
        return cls(
            repository=repository,
            embedding_service=embedding,
            identity=identity,
            source_archive=source_archive,
            graph=GraphWorkflow(repository),
            pattern=PatternWorkflow(
                repository,
                semantic_model_config_loader=(
                    pattern_semantic_model_config_loader or model_config_loader
                ),
            ),
            answer_aggregation=answer_aggregation,
            profile=ProfileWorkflow(
                repository,
                embedding,
                model_config_loader=model_config_loader,
                chat_completion=chat_completion,
                outbound_gateway=resolved_outbound_gateway,
            ),
            extraction=ExtractionWorkflow(
                repository,
                source_archive,
                runtime_capabilities=runtime_capabilities,
                model_config_loader=(
                    extraction_model_config_loader or model_config_loader
                ),
                chat_completion=chat_completion,
                process_event_person_mentions=identity.process_event_person_mentions,
                operation_runner=operation_runner,
                store_id=store_id or repository.store_version_id,
                outbound_gateway=resolved_outbound_gateway,
            ),
            simulation=SimulationWorkflow(
                repository,
                runtime_capabilities=runtime_capabilities,
                chat_completion=chat_completion,
                outbound_gateway=resolved_outbound_gateway,
            ),
        )
