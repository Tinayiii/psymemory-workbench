"""Storage interface and a deterministic in-memory graph implementation."""

from __future__ import annotations

import math
import json
import re
from dataclasses import dataclass, field
from typing import Protocol

from .enums import (
    AnswerMemoryStatus,
    AnswerStatus,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    MemoryType,
    ProfileClaimStatus,
    RetrievalIntent,
    SensitivityLevel,
    VerificationStatus,
)
from .edge_contract import EdgeContract, edge_natural_key
from .models import AnswerMemory, DialogueInsight, Edge, MemoryRecord, UserDynamicsProfile, utc_now
from .read_snapshot import MemoryStoreReadSnapshot
from .scoring import retrieval_confidence, verification_weight


@dataclass(slots=True)
class SearchHit:
    memory: MemoryRecord
    score: float
    matched_terms: list[str] = field(default_factory=list)
    relations: list[Edge] = field(default_factory=list)


class MemoryStore(Protocol):
    def add_memory(self, node: MemoryRecord) -> MemoryRecord: ...

    def update_memory(self, node: MemoryRecord) -> MemoryRecord: ...

    def get_memory(self, memory_id: str) -> MemoryRecord | None: ...

    def list_memories(
        self, user_id: str, memory_type: MemoryType | None = None
    ) -> list[MemoryRecord]: ...

    def read_snapshot(
        self,
        user_id: str,
        *,
        include_dashboard_context: bool = False,
    ) -> MemoryStoreReadSnapshot: ...

    def add_edge(self, edge: Edge) -> Edge: ...

    def list_edges(
        self,
        user_id: str,
        edge_type: EdgeType | None = None,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        include_rejected: bool = False,
    ) -> list[Edge]: ...

    def query_edges(
        self,
        user_id: str,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        edge_type: EdgeType | None = None,
        include_rejected: bool = False,
    ) -> list[Edge]: ...

    def search_candidates(
        self,
        user_id: str,
        query: str,
        intent: RetrievalIntent,
        limit: int = 5,
        include_trauma: bool = False,
    ) -> list[SearchHit]: ...


class InMemoryGraphStore:
    """Local MVP store with user isolation and conservative retrieval rules."""

    def __init__(self, *, store_version_id: str = "default") -> None:
        self._memories: dict[str, MemoryRecord] = {}
        self._edges: dict[str, Edge] = {}
        self.store_version_id = store_version_id

    def add_memory(self, node: MemoryRecord) -> MemoryRecord:
        if node.id in self._memories:
            raise ValueError(f"记忆 ID 已存在: {node.id}")
        self._memories[node.id] = node
        return node

    def update_memory(self, node: MemoryRecord) -> MemoryRecord:
        existing = self._memories.get(node.id)
        if existing is None:
            raise KeyError(f"记忆不存在: {node.id}")
        if existing.user_id != node.user_id:
            raise ValueError("不能把记忆移动到其他用户空间")
        updated = node.model_copy(update={"updated_at": utc_now()})
        self._memories[node.id] = updated
        return updated

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        return self._memories.get(memory_id)

    def list_memories(
        self, user_id: str, memory_type: MemoryType | None = None
    ) -> list[MemoryRecord]:
        return [
            node
            for node in self._memories.values()
            if node.user_id == user_id
            and (memory_type is None or node.memory_type == memory_type)
        ]

    def read_snapshot(
        self,
        user_id: str,
        *,
        include_dashboard_context: bool = False,
    ) -> MemoryStoreReadSnapshot:
        del include_dashboard_context
        memories = self.list_memories(user_id)
        edges = self.list_edges(user_id, include_rejected=True)
        return MemoryStoreReadSnapshot(
            user_id,
            memories,
            edges,
            store_version_id=self.store_version_id,
        )

    def add_edge(self, edge: Edge) -> Edge:
        prepared = EdgeContract(
            get_memory=self.get_memory,
            store_version_id=self.store_version_id,
        ).prepare(edge)
        existing_by_id = self._edges.get(prepared.id)
        if existing_by_id is not None:
            if edge_natural_key(existing_by_id) != edge_natural_key(prepared):
                raise ValueError(f"边 ID 已存在且自然键不同: {prepared.id}")
            merged = EdgeContract.merge(existing_by_id, prepared)
            self._edges[merged.id] = merged
            return merged

        existing = next(
            (
                item
                for item in self._edges.values()
                if edge_natural_key(item) == edge_natural_key(prepared)
            ),
            None,
        )
        if existing is not None:
            merged = EdgeContract.merge(existing, prepared)
            self._edges[merged.id] = merged
            return merged
        self._edges[prepared.id] = prepared
        return prepared

    def list_edges(
        self,
        user_id: str,
        edge_type: EdgeType | None = None,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        include_rejected: bool = False,
    ) -> list[Edge]:
        contract = EdgeContract(
            get_memory=self.get_memory,
            store_version_id=self.store_version_id,
        )
        return [
            contract.annotate(edge)
            for edge in self._edges.values()
            if edge.user_id == user_id
            and (edge_type is None or edge.edge_type == edge_type)
            and (source_id is None or edge.source_id == source_id)
            and (target_id is None or edge.target_id == target_id)
            and (
                include_rejected
                or edge.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
            )
        ]

    def query_edges(
        self,
        user_id: str,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        edge_type: EdgeType | None = None,
        include_rejected: bool = False,
    ) -> list[Edge]:
        """Query physical edges without manufacturing semantic reverse edges."""

        return self.list_edges(
            user_id,
            edge_type=edge_type,
            source_id=source_id,
            target_id=target_id,
            include_rejected=include_rejected,
        )

    def search_candidates(
        self,
        user_id: str,
        query: str,
        intent: RetrievalIntent,
        limit: int = 5,
        include_trauma: bool = False,
    ) -> list[SearchHit]:
        query_terms = _tokenize(query)
        hits: list[SearchHit] = []

        for node in self.list_memories(user_id):
            if _is_pending(node):
                continue
            trust_weight = verification_weight(node)
            if trust_weight <= 0:
                continue
            if node.sensitivity == SensitivityLevel.TRAUMA and not include_trauma:
                continue

            text_terms = _tokenize(_searchable_text(node))
            overlap = sorted(query_terms & text_terms)
            if not overlap:
                continue
            score = len(overlap) / math.sqrt(max(1, len(query_terms) * len(text_terms)))
            score *= 0.5 + (retrieval_confidence(node) * 0.5)
            score *= trust_weight
            score += _intent_boost(node.memory_type, intent)
            relations = self._relations_for(node.id, user_id)
            hits.append(SearchHit(node, round(score, 4), overlap, relations))

        hits.sort(key=lambda hit: (hit.score, hit.memory.updated_at), reverse=True)
        return hits[:limit]

    def _relations_for(self, memory_id: str, user_id: str) -> list[Edge]:
        return [
            edge
            for edge in self._edges.values()
            if edge.user_id == user_id
            and edge.status not in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}
            and memory_id in (edge.source_id, edge.target_id)
        ]


def _is_pending(node: MemoryRecord) -> bool:
    if isinstance(node, DialogueInsight):
        return node.status != DialogueInsightStatus.PROMOTED
    if isinstance(node, AnswerMemory):
        return (
            node.status
            in {
                AnswerMemoryStatus.PENDING,
                AnswerMemoryStatus.NEEDS_REVIEW,
                AnswerMemoryStatus.RETIRED,
            }
            or (
                node.status == AnswerMemoryStatus.REVISED
                and node.verification_status
                not in {
                    VerificationStatus.USER_CONFIRMED,
                    VerificationStatus.USER_CORRECTED,
                }
            )
            or node.answer_status == AnswerStatus.RETIRED
        )
    return False


def _searchable_text(node: MemoryRecord) -> str:
    if isinstance(node, UserDynamicsProfile):
        payload = node.model_dump(mode="json", exclude={"id", "user_id", "created_at", "updated_at"})
        for section in (
            "emotion_dynamics",
            "relationship_dynamics",
            "meaning_system",
            "regulation_system",
            "metacognition_system",
        ):
            payload[section] = [
                claim
                for claim in payload.get(section, [])
                if claim.get("status") == ProfileClaimStatus.ACTIVE.value
                and claim.get("verification_status")
                in {
                    VerificationStatus.USER_CONFIRMED.value,
                    VerificationStatus.USER_CORRECTED.value,
                }
            ]
        return json.dumps(payload, ensure_ascii=False)
    return node.model_dump_json(exclude={"id", "user_id", "created_at", "updated_at"})


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", text.lower()))


def _intent_boost(memory_type: MemoryType, intent: RetrievalIntent) -> float:
    preferred: dict[RetrievalIntent, set[MemoryType]] = {
        RetrievalIntent.PATTERN_RESONANCE: {MemoryType.EVENT, MemoryType.PATTERN_BELIEF},
        RetrievalIntent.PERSON_CONTEXT: {MemoryType.PERSON, MemoryType.EVENT},
        RetrievalIntent.RESOURCE_RECOMMENDATION: {MemoryType.RESOURCE, MemoryType.EVENT},
        RetrievalIntent.GUIDED_EXPLORATION: {MemoryType.EVENT},
        RetrievalIntent.THERAPY_REVIEW: {
            MemoryType.EVENT,
            MemoryType.PERSON,
            MemoryType.USER_DYNAMICS_PROFILE,
        },
    }
    return 0.15 if memory_type in preferred.get(intent, set()) else 0.0
