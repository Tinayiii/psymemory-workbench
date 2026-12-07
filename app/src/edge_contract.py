"""Shared graph-edge contract used by every local storage adapter.

The graph deliberately keeps the physical edge model small.  Direction,
endpoint types, version isolation, legacy auditing, and evidence aggregation
belong here so that SQLite and the in-memory adapter cannot slowly acquire
different graph semantics.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Mapping

from .enums import EdgeStatus, EdgeType, MemoryType, VerificationStatus
from .event_features import is_timeline_event
from .models import Edge, MemoryRecord
from .source_archive import is_source_archive


MemoryLookup = Callable[[str], MemoryRecord | None]


@dataclass(frozen=True, slots=True)
class EndpointRule:
    """One legal source/target memory-type pair for an edge type."""

    source_types: frozenset[MemoryType]
    target_types: frozenset[MemoryType]

    def matches(self, source: MemoryRecord, target: MemoryRecord) -> bool:
        return (
            _memory_type(source) in self.source_types
            and _memory_type(target) in self.target_types
        )

    @property
    def label(self) -> str:
        return (
            f"{','.join(sorted(item.value for item in self.source_types))} -> "
            f"{','.join(sorted(item.value for item in self.target_types))}"
        )


@dataclass(frozen=True, slots=True)
class EdgeTypeRule:
    """Documented contract metadata for one ``EdgeType``."""

    edge_type: EdgeType
    endpoints: tuple[EndpointRule, ...]
    required_audit_properties: tuple[str, ...] = ("store_version_id",)
    writable: bool = True

    @property
    def direction(self) -> tuple[str, ...]:
        return tuple(endpoint.label for endpoint in self.endpoints)


def _types(*values: MemoryType) -> frozenset[MemoryType]:
    return frozenset(values)


def _endpoint(source: MemoryType | tuple[MemoryType, ...], target: MemoryType | tuple[MemoryType, ...]) -> EndpointRule:
    source_types = source if isinstance(source, tuple) else (source,)
    target_types = target if isinstance(target, tuple) else (target,)
    return EndpointRule(_types(*source_types), _types(*target_types))


_EVENT = MemoryType.EVENT
_PERSON = MemoryType.PERSON
_INSIGHT = MemoryType.DIALOGUE_INSIGHT
_ANSWER = MemoryType.ANSWER
_PATTERN = MemoryType.PATTERN_BELIEF
_RESOURCE = MemoryType.RESOURCE
_PROFILE = MemoryType.USER_DYNAMICS_PROFILE

_CONTRACT_VERSION = "edge-contract.v1"
RETRIEVAL_EDGE_TYPES = frozenset({
    EdgeType.PARTICIPANT, EdgeType.SAME_PATTERN,
    EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE,
    EdgeType.USED_RESOURCE, EdgeType.RESOURCE_EFFECTIVE_IN,
    EdgeType.RESOURCE_INEFFECTIVE_IN, EdgeType.PATTERN_RESOURCE,
    EdgeType.ANSWER_EVIDENCE, EdgeType.RELATED_EVENT,
})


def retrieval_edge_current(edge: Edge, get_memory: MemoryLookup, store_version_id: str) -> bool:
    if (edge.status != EdgeStatus.CONFIRMED or edge.edge_type not in RETRIEVAL_EDGE_TYPES
            or edge.properties.get("edge_contract_anomalies")
            or edge.properties.get("store_version_id") != store_version_id):
        return False
    versions = edge.properties.get("related_object_versions")
    if not isinstance(versions, dict):
        return False
    for role, identity in (("source", edge.source_id), ("target", edge.target_id)):
        node = get_memory(identity)
        supplied = versions.get(role)
        if (node is None or not isinstance(supplied, dict) or supplied.get("id") != identity
                or supplied.get("version") != _node_version(node)):
            return False
    return True
_COMMON_AUDIT_PROPERTIES = (
    "contract_version",
    "source",
    "creation_reason",
    "related_object_versions",
    "store_version_id",
)


EDGE_CONTRACT_RULES: dict[EdgeType, EdgeTypeRule] = {
    EdgeType.PARTICIPANT: EdgeTypeRule(
        EdgeType.PARTICIPANT,
        (_endpoint(_EVENT, _PERSON),),
        ("store_version_id", "identity_event_version", "evidence_items"),
    ),
    EdgeType.SAME_PERSON_AS: EdgeTypeRule(
        EdgeType.SAME_PERSON_AS,
        (_endpoint(_PERSON, _PERSON),),
        ("store_version_id", "merge_audit_id", "merge_source"),
    ),
    EdgeType.SAME_PATTERN: EdgeTypeRule(
        EdgeType.SAME_PATTERN,
        (_endpoint(_EVENT, _EVENT),),
        (
            "store_version_id",
            "pair_fingerprint",
            "cluster_fingerprint",
            "event_versions",
            "similarity_evidence",
            "insight_id",
            "evidence_items",
        ),
    ),
    EdgeType.PATTERN_INSTANCE: EdgeTypeRule(
        EdgeType.PATTERN_INSTANCE,
        (_endpoint(_EVENT, _PATTERN),),
        (
            "store_version_id",
            "association_id",
            "event_versions",
            "pattern_version",
            "evidence_summary",
            "evidence_items",
        ),
    ),
    EdgeType.PATTERN_EVIDENCE: EdgeTypeRule(
        EdgeType.PATTERN_EVIDENCE,
        (_endpoint(_PATTERN, _EVENT),),
        (
            "store_version_id",
            "association_id",
            "event_versions",
            "pattern_version",
            "evidence_summary",
            "evidence_items",
        ),
    ),
    EdgeType.USED_RESOURCE: EdgeTypeRule(
        EdgeType.USED_RESOURCE,
        (_endpoint(_EVENT, _RESOURCE),),
        ("store_version_id", "event_version", "evidence_items"),
    ),
    EdgeType.RESOURCE_EFFECTIVE_IN: EdgeTypeRule(
        EdgeType.RESOURCE_EFFECTIVE_IN,
        (_endpoint(_EVENT, _RESOURCE),),
        (
            "store_version_id",
            "event_version",
            "effect_decision",
            "effect_context",
            "effect_context_key",
            "evidence_items",
        ),
    ),
    EdgeType.RESOURCE_INEFFECTIVE_IN: EdgeTypeRule(
        EdgeType.RESOURCE_INEFFECTIVE_IN,
        (_endpoint(_EVENT, _RESOURCE),),
        (
            "store_version_id",
            "event_version",
            "effect_decision",
            "effect_context",
            "effect_context_key",
            "evidence_items",
        ),
    ),
    EdgeType.PATTERN_RESOURCE: EdgeTypeRule(
        EdgeType.PATTERN_RESOURCE,
        (_endpoint(_PATTERN, _RESOURCE),),
        (
            "store_version_id",
            "pattern_version",
            "resource_version",
            "relationship_evidence",
            "applicability_conditions",
            "review_record_id",
            "evidence_items",
        ),
    ),
    EdgeType.PROFILE_EVIDENCE: EdgeTypeRule(
        EdgeType.PROFILE_EVIDENCE,
        (_endpoint(_PROFILE, _EVENT),),
        ("store_version_id", "profile_claim_ids", "event_version", "evidence_items"),
    ),
    EdgeType.ANSWER_EVIDENCE: EdgeTypeRule(
        EdgeType.ANSWER_EVIDENCE,
        (_endpoint(_ANSWER, _EVENT),),
        (
            "store_version_id",
            "answer_version",
            "event_version",
            "evidence_text",
            "source_answer_ids",
            "evidence_items",
        ),
    ),
    EdgeType.DERIVED_FROM: EdgeTypeRule(
        EdgeType.DERIVED_FROM,
        (
            _endpoint(_EVENT, _EVENT),
            _endpoint(_INSIGHT, _EVENT),
            _endpoint(
                _PROFILE,
                (_ANSWER, _PERSON, _RESOURCE, _PATTERN),
            ),
        ),
        ("store_version_id", "derivation_kind", "source_version", "model", "raw_ref"),
    ),
    # Reserved types still have explicit read/audit endpoint rules.  They are
    # intentionally not writable until their individual product workflows are
    # implemented.
    EdgeType.ABOUT_PERSON: EdgeTypeRule(
        EdgeType.ABOUT_PERSON, (_endpoint(_INSIGHT, _PERSON),), writable=False
    ),
    EdgeType.BELIEF_EVIDENCE: EdgeTypeRule(
        EdgeType.BELIEF_EVIDENCE, (_endpoint(_PATTERN, _EVENT),), writable=False
    ),
    EdgeType.REVISED_FROM: EdgeTypeRule(
        EdgeType.REVISED_FROM,
        (
            _endpoint(_EVENT, _EVENT),
            _endpoint(_PERSON, _PERSON),
            _endpoint(_INSIGHT, _INSIGHT),
            _endpoint(_ANSWER, _ANSWER),
            _endpoint(_PATTERN, _PATTERN),
            _endpoint(_RESOURCE, _RESOURCE),
            _endpoint(_PROFILE, _PROFILE),
        ),
        writable=False,
    ),
    EdgeType.RELATED_EVENT: EdgeTypeRule(
        EdgeType.RELATED_EVENT, (_endpoint(_EVENT, _EVENT),), writable=False
    ),
    EdgeType.RELATED_PATTERN: EdgeTypeRule(
        EdgeType.RELATED_PATTERN, (_endpoint(_PATTERN, _PATTERN),), writable=False
    ),
    EdgeType.CONFLICTS_WITH: EdgeTypeRule(
        EdgeType.CONFLICTS_WITH,
        (
            _endpoint(_EVENT, _EVENT),
            _endpoint(_PERSON, _PERSON),
            _endpoint(_INSIGHT, _INSIGHT),
            _endpoint(_ANSWER, _ANSWER),
            _endpoint(_PATTERN, _PATTERN),
            _endpoint(_RESOURCE, _RESOURCE),
            _endpoint(_PROFILE, _PROFILE),
        ),
        writable=False,
    ),
}

# Keep the exported read/audit set derived from the authoritative rule table;
# write policy must not drift between two independent lists.
RESERVED_WRITE_EDGE_TYPES = frozenset(
    edge_type
    for edge_type, rule in EDGE_CONTRACT_RULES.items()
    if not rule.writable
)

# Every current rule exposes the common audit contract as well as its
# edge-specific fields.  ``replace`` keeps the readable matrix above concise
# while making the required set authoritative for callers and audit reports.
EDGE_CONTRACT_RULES = {
    edge_type: replace(
        rule,
        required_audit_properties=tuple(
            dict.fromkeys((*_COMMON_AUDIT_PROPERTIES, *rule.required_audit_properties))
        ),
    )
    for edge_type, rule in EDGE_CONTRACT_RULES.items()
}


_EVIDENCE_KEYS = frozenset(
    {
        "evidence_items",
        "pair_evidence",
        "source_answer_ids",
    }
)
_IDENTITY_KEYS = (
    "evidence_id",
    "relation_id",
    "relationship_id",
    "item_id",
    "mention_id",
    "candidate_id",
    "pair_id",
    "event_id",
    "claim_id",
    "context_id",
    "id",
)


class EdgeContract:
    """Validate, prepare, audit, and merge graph edges for one store context."""

    def __init__(
        self,
        *,
        get_memory: MemoryLookup,
        store_version_id: str = "default",
        allow_resource_effect_writes: bool = False,
        allow_pattern_resource_writes: bool = False,
    ) -> None:
        store_version_id = str(store_version_id or "").strip()
        if not store_version_id:
            raise ValueError("记忆库版本不能为空")
        self._get_memory = get_memory
        self.store_version_id = store_version_id
        self.allow_resource_effect_writes = allow_resource_effect_writes
        self.allow_pattern_resource_writes = allow_pattern_resource_writes

    def prepare(self, edge: Edge) -> Edge:
        """Validate a new edge and fill deterministic audit attributes."""

        source = self._get_memory(edge.source_id)
        target = self._get_memory(edge.target_id)
        self._validate_user_and_endpoints(edge, source, target)

        edge_type = _edge_type(edge)
        rule = EDGE_CONTRACT_RULES.get(edge_type)
        if rule is None:
            raise ValueError(f"不支持的边类型: {edge.edge_type}")
        if not rule.writable:
            raise ValueError(f"边类型 {edge_type.value} 当前为保留禁写")

        supplied_version = edge.properties.get("store_version_id")
        if supplied_version is not None and str(supplied_version) != self.store_version_id:
            raise ValueError(
                f"边的记忆库版本不匹配: {supplied_version} != {self.store_version_id}"
            )
        supplied_contract = edge.properties.get("contract_version")
        if supplied_contract is not None and str(supplied_contract) != _CONTRACT_VERSION:
            raise ValueError(
                f"边合同版本不受支持: {supplied_contract} != {_CONTRACT_VERSION}"
            )

        if source is None or target is None:
            # _validate_user_and_endpoints already raises, this keeps the type
            # checker aware that endpoint matching is safe below.
            raise ValueError("边的起点和终点必须先写入存储")
        if not any(endpoint.matches(source, target) for endpoint in rule.endpoints):
            actual = f"{_memory_type(source).value} -> {_memory_type(target).value}"
            expected = "; ".join(rule.direction)
            raise ValueError(
                f"边类型 {edge_type.value} 的端点/方向非法: {actual}; 允许: {expected}"
            )
        if edge.source_id == edge.target_id:
            raise ValueError("图谱边的起点和终点不能相同")

        if edge_type == EdgeType.DERIVED_FROM:
            _validate_derived_from(source, target, edge.properties, status=edge.status)

        if edge_type == EdgeType.SAME_PATTERN and edge.source_id > edge.target_id:
            edge = edge.model_copy(
                update={
                    "source_id": edge.target_id,
                    "target_id": edge.source_id,
                }
            )
            source, target = target, source

        properties = dict(edge.properties)
        properties["store_version_id"] = self.store_version_id
        properties["contract_version"] = _CONTRACT_VERSION
        if not properties.get("source"):
            properties["source"] = f"edge_contract:{edge_type.value}"
        if not properties.get("creation_reason"):
            properties["creation_reason"] = f"edge_contract:{edge_type.value}"
        properties.setdefault(
            "related_object_versions",
            {
                "source": {
                    "id": edge.source_id,
                    "version": _node_version(source),
                },
                "target": {
                    "id": edge.target_id,
                    "version": _node_version(target),
                },
            },
        )
        _fill_audit_defaults(properties, edge_type, edge, source, target, rule)
        if (
            edge_type
            in {
                EdgeType.RESOURCE_EFFECTIVE_IN,
                EdgeType.RESOURCE_INEFFECTIVE_IN,
            }
            and not self.allow_resource_effect_writes
        ):
            raise ValueError("资源效果边必须通过用户审核事务写入")
        if edge_type == EdgeType.PATTERN_RESOURCE and not self.allow_pattern_resource_writes:
            raise ValueError("模式资源关系边必须通过用户审核事务写入")
        return edge.model_copy(update={"properties": properties})

    def audit(self, edge: Edge) -> list[str]:
        """Return stable anomaly codes without rejecting a legacy row."""

        reasons: list[str] = []
        source = self._get_memory(edge.source_id)
        target = self._get_memory(edge.target_id)
        if source is None:
            reasons.append("missing_source")
        if target is None:
            reasons.append("missing_target")
        if source is not None and target is not None:
            if source.user_id != edge.user_id or target.user_id != edge.user_id:
                reasons.append("cross_user")
            edge_type = _edge_type_or_none(edge)
            if edge.source_id == edge.target_id:
                reasons.append("self_loop")
            if edge_type is None:
                reasons.append("unknown_edge_type")
            else:
                if edge_type in RESERVED_WRITE_EDGE_TYPES:
                    reasons.append("reserved_edge_type")
                rule = EDGE_CONTRACT_RULES[edge_type]
                if not any(endpoint.matches(source, target) for endpoint in rule.endpoints):
                    reasons.append("invalid_endpoint_direction")
                for name in rule.required_audit_properties:
                    missing = _property_missing(
                        edge.properties.get(name),
                        allow_empty=(
                            name == "profile_claim_ids"
                            and _edge_status_value(edge) in {"proposed", "rejected", "retired"}
                            and _has_claim_evidence(edge.properties.get("evidence_items"))
                        ),
                    )
                    if missing:
                        reasons.append(f"missing_audit_property:{name}")
                if edge_type in {
                    EdgeType.RESOURCE_EFFECTIVE_IN,
                    EdgeType.RESOURCE_INEFFECTIVE_IN,
                }:
                    expected_decision = (
                        "effective"
                        if edge_type == EdgeType.RESOURCE_EFFECTIVE_IN
                        else "ineffective"
                    )
                    decision = str(edge.properties.get("effect_decision") or "").strip().lower()
                    if decision and decision != expected_decision:
                        reasons.append("effect_decision_edge_type_mismatch")
                    context = edge.properties.get("effect_context")
                    supplied_key = str(edge.properties.get("effect_context_key") or "").strip()
                    if _context_has_content(context) and supplied_key:
                        if supplied_key != resource_effect_context_key(context):
                            reasons.append("effect_context_key_mismatch")
        supplied_version = edge.properties.get("store_version_id")
        if supplied_version is not None and str(supplied_version) != self.store_version_id:
            reasons.append("store_version_mismatch")
        return list(dict.fromkeys(reasons))

    def annotate(self, edge: Edge) -> Edge:
        anomalies = self.audit(edge)
        if not anomalies:
            return edge
        properties = dict(edge.properties)
        properties["edge_contract_anomalies"] = anomalies
        return edge.model_copy(update={"properties": properties})

    @staticmethod
    def merge(existing: Edge, incoming: Edge) -> Edge:
        """Merge a duplicate natural-key write without dropping evidence."""

        if edge_natural_key(existing) != edge_natural_key(incoming):
            raise ValueError("不能把不同自然键的边合并")
        properties = merge_edge_properties(existing.properties, incoming.properties)
        confidence = incoming.confidence if incoming.confidence is not None else existing.confidence
        updated_at = max(existing.updated_at, incoming.updated_at)
        return existing.model_copy(
            update={
                "status": incoming.status,
                "confidence": confidence,
                "properties": properties,
                "updated_at": updated_at,
            }
        )

    def _validate_user_and_endpoints(
        self,
        edge: Edge,
        source: MemoryRecord | None,
        target: MemoryRecord | None,
    ) -> None:
        if source is None or target is None:
            raise ValueError("边的起点和终点必须先写入存储")
        if source.user_id != edge.user_id or target.user_id != edge.user_id:
            raise ValueError("边不能跨越用户记忆空间")


def merge_edge_properties(
    existing: Mapping[str, Any], incoming: Mapping[str, Any]
) -> dict[str, Any]:
    """Merge evidence-like lists by stable identity and preserve other keys."""

    merged = dict(existing)
    for key, value in incoming.items():
        if value is None and key in merged:
            continue
        if _is_evidence_list(key, value, merged.get(key)):
            merged[key] = _merge_list(merged.get(key), value)
        elif isinstance(merged.get(key), dict) and isinstance(value, Mapping):
            merged[key] = {**merged[key], **dict(value)}
        else:
            merged[key] = value
    return merged


def edge_natural_key(edge: Edge) -> tuple[str, str, str, EdgeType | str | None]:
    """Return the storage identity shared by SQLite and in-memory adapters."""

    return (
        edge.user_id,
        edge.source_id,
        edge.target_id,
        _edge_type_or_none(edge) or str(edge.edge_type),
    )


def _fill_audit_defaults(
    properties: dict[str, Any],
    edge_type: EdgeType,
    edge: Edge,
    source: MemoryRecord,
    target: MemoryRecord,
    rule: EdgeTypeRule,
) -> None:
    if edge_type == EdgeType.PARTICIPANT:
        properties.setdefault("identity_event_version", _node_version(source))
        properties.setdefault("mention_ids", [])
        properties.setdefault("candidate_ids", [])
    elif edge_type == EdgeType.SAME_PERSON_AS:
        properties.setdefault("merge_audit_id", "merge-" + _fingerprint([edge.source_id, edge.target_id]))
        properties.setdefault("merge_source", properties.get("source"))
    if edge_type == EdgeType.SAME_PATTERN:
        properties.setdefault("pair_fingerprint", _fingerprint([edge.source_id, edge.target_id]))
        properties.setdefault(
            "cluster_fingerprint",
            properties.get("pair_fingerprint")
            or _fingerprint([edge.source_id, edge.target_id, "cluster"]),
        )
        properties.setdefault(
            "event_versions",
            {
                edge.source_id: _node_version(source),
                edge.target_id: _node_version(target),
            },
        )
        properties.setdefault(
            "similarity_evidence",
            properties.get("pair_evidence")
            or properties.get("similarity_note")
            or {
                "source_event_id": edge.source_id,
                "target_event_id": edge.target_id,
                "source_version": _node_version(source),
                "target_version": _node_version(target),
            },
        )
        properties.setdefault(
            "insight_id",
            properties.get("created_from")
            or properties.get("source_insight_id")
            or "edge:" + str(properties["pair_fingerprint"]),
        )
    elif edge_type in {EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE}:
        event = source if _memory_type(source) == _EVENT else target
        pattern = source if _memory_type(source) == _PATTERN else target
        properties.setdefault(
            "association_id",
            _association_id(edge.source_id, edge.target_id, source, target),
        )
        properties.setdefault(
            "event_versions",
            {
                event.id: _node_version(event),
            },
        )
        properties.setdefault("pattern_version", _node_version(pattern))
        properties.setdefault(
            "evidence_summary",
            properties.get("evidence_text")
            or getattr(pattern, "pattern_name", None)
            or {
                "event_id": event.id,
                "event_version": _node_version(event),
                "pattern_id": pattern.id,
                "pattern_version": _node_version(pattern),
            },
        )
    elif edge_type == EdgeType.DERIVED_FROM:
        properties.setdefault("derivation_kind", _derivation_kind(source, target))
        properties.setdefault("source_version", _node_version(target))
        properties.setdefault(
            "model",
            properties.get("provider")
            or getattr(source, "metadata", {}).get("model")
            or "local-workflow",
        )
        properties.setdefault(
            "raw_ref",
            properties.get("raw_ref")
            or getattr(target, "raw_ref", None)
            or f"memory:{target.id}",
        )
        if _memory_type(source) == _PROFILE:
            properties.setdefault("profile_claim_ids", [])
    elif edge_type == EdgeType.USED_RESOURCE:
        properties.setdefault(
            "event_version",
            _node_version(source),
        )
    elif edge_type == EdgeType.PATTERN_RESOURCE:
        properties.setdefault("pattern_version", _node_version(source))
        properties.setdefault("resource_version", _node_version(target))
        if _property_missing(properties.get("relationship_evidence")):
            raise ValueError("pattern_resource 必须提供 relationship_evidence")
        if _property_missing(properties.get("applicability_conditions")):
            raise ValueError("pattern_resource 必须提供 applicability_conditions")
        if _property_missing(properties.get("review_record_id")):
            raise ValueError("pattern_resource 必须提供 review_record_id")
    elif edge_type == EdgeType.PROFILE_EVIDENCE:
        properties.setdefault("event_version", _node_version(target))
        claim_ids = properties.get("profile_claim_ids")
        if _property_missing(claim_ids):
            terminal = _edge_status_value(edge) in {"proposed", "rejected", "retired"}
            if not terminal or not _has_claim_evidence(properties.get("evidence_items")):
                raise ValueError("profile_evidence 必须提供 profile_claim_ids")
    elif edge_type == EdgeType.ANSWER_EVIDENCE:
        properties.setdefault("answer_version", _node_version(source))
        properties.setdefault("event_version", _node_version(target))
        evidence_text = properties.get("evidence_text") or getattr(source, "evidence_text", None)
        if _property_missing(evidence_text):
            raise ValueError("answer_evidence 必须提供 evidence_text")
        properties["evidence_text"] = evidence_text
        source_answer_ids = properties.get("source_answer_ids") or getattr(source, "source_answer_ids", None)
        if isinstance(source_answer_ids, (list, tuple, set, frozenset)):
            normalized_source_answer_ids = [str(value) for value in source_answer_ids if str(value).strip()]
        elif source_answer_ids:
            normalized_source_answer_ids = [str(source_answer_ids)]
        else:
            normalized_source_answer_ids = [source.id]
        if not normalized_source_answer_ids:
            normalized_source_answer_ids = [source.id]
        properties["source_answer_ids"] = normalized_source_answer_ids
    elif edge_type in {
        EdgeType.RESOURCE_EFFECTIVE_IN,
        EdgeType.RESOURCE_INEFFECTIVE_IN,
    }:
        properties.setdefault("event_version", _node_version(source))
        context = properties.get("effect_context")
        decision = str(properties.get("effect_decision") or "").strip().lower()
        if not decision:
            raise ValueError("资源效果边必须提供 effect_decision")
        expected_decision = (
            "effective"
            if edge_type == EdgeType.RESOURCE_EFFECTIVE_IN
            else "ineffective"
        )
        if decision != expected_decision:
            raise ValueError(
                f"{edge_type.value} 的 effect_decision 必须为 {expected_decision}"
            )
        properties["effect_decision"] = decision
        if not _context_has_content(context):
            raise ValueError("资源效果边必须提供非空 effect_context")
        expected_context_key = resource_effect_context_key(context)
        supplied_context_key = properties.get("effect_context_key")
        if supplied_context_key and str(supplied_context_key) != expected_context_key:
            raise ValueError("effect_context_key 必须由 effect_context 稳定派生")
        properties["effect_context_key"] = expected_context_key

    if "evidence_items" in rule.required_audit_properties:
        _ensure_evidence_items(properties, edge_type, edge, source, target)
    if "profile_claim_ids" in rule.required_audit_properties:
        properties.setdefault("profile_claim_ids", [])


def _ensure_evidence_items(
    properties: dict[str, Any],
    edge_type: EdgeType,
    edge: Edge,
    source: MemoryRecord,
    target: MemoryRecord,
) -> None:
    """Keep the evidence collection non-empty for every evidence-bearing edge.

    Older workflow seams often supplied the endpoint relation first and added
    detailed evidence later.  The contract keeps those writes auditable with a
    deterministic endpoint/version anchor; richer evidence supplied by a
    workflow is preserved verbatim and merged by item identity.
    """

    if "evidence_items" in properties and _property_missing(properties.get("evidence_items")):
        raise ValueError("边的 evidence_items 不能显式为空")
    if "evidence_items" in properties:
        return
    status = _edge_status_value(edge)
    base = {
        "evidence_id": "edge-evidence:" + _fingerprint([edge.source_id, edge.target_id, edge_type.value]),
        "source_id": edge.source_id,
        "target_id": edge.target_id,
        "source_version": _node_version(source),
        "target_version": _node_version(target),
        "status": "retired" if status == "retired" else "active",
    }
    if edge_type == EdgeType.PROFILE_EVIDENCE:
        claim_ids = [str(value) for value in properties.get("profile_claim_ids", []) if str(value).strip()]
        properties["evidence_items"] = [
            {**base, "claim_id": claim_id} for claim_id in claim_ids
        ] or [base]
    elif edge_type == EdgeType.ANSWER_EVIDENCE:
        properties["evidence_items"] = [
            {**base, "evidence_text": properties.get("evidence_text", "")}
        ]
    elif edge_type in {EdgeType.SAME_PATTERN}:
        properties["evidence_items"] = [
            {**base, "similarity_evidence": properties.get("similarity_evidence")}
        ]
    elif edge_type in {EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE}:
        properties["evidence_items"] = [
            {**base, "evidence_summary": properties.get("evidence_summary")}
        ]
    elif edge_type in {
        EdgeType.RESOURCE_EFFECTIVE_IN,
        EdgeType.RESOURCE_INEFFECTIVE_IN,
    }:
        properties["evidence_items"] = [
            {
                **base,
                "context_id": properties.get("effect_context_key"),
                "effect_context_key": properties.get("effect_context_key"),
                "effect_context": properties.get("effect_context"),
                "effect_decision": properties.get("effect_decision"),
            }
        ]
    elif edge_type == EdgeType.PATTERN_RESOURCE:
        properties["evidence_items"] = [
            {
                **base,
                "review_record_id": properties.get("review_record_id"),
                "relationship_evidence": properties.get("relationship_evidence"),
                "applicability_conditions": properties.get("applicability_conditions"),
            }
        ]
    else:
        properties["evidence_items"] = [base]


def _property_missing(value: Any, *, allow_empty: bool = False) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (Mapping, list, tuple, set, frozenset)):
        return not value if not allow_empty else False
    return not bool(value)


def _context_has_content(value: Any) -> bool:
    """Reject containers that only contain blank context fragments."""

    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return any(_context_has_content(child) for child in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_context_has_content(child) for child in value)
    return value is not None


def _edge_status_value(edge: Edge) -> str:
    return str(getattr(edge.status, "value", edge.status))


def _has_claim_evidence(value: Any) -> bool:
    return isinstance(value, list) and any(
        isinstance(item, Mapping) and str(item.get("claim_id") or "").strip()
        for item in value
    )


def _validate_derived_from(
    source: MemoryRecord,
    target: MemoryRecord,
    properties: Mapping[str, Any],
    *, status: EdgeStatus = EdgeStatus.CONFIRMED,
) -> None:
    source_type = _memory_type(source)
    target_type = _memory_type(target)
    if source_type == _EVENT and target_type == _EVENT:
        if not is_timeline_event(source) or is_source_archive(source) or not is_source_archive(target):
            raise ValueError(
                "derived_from 的事件端点必须是时间线事件 -> 原始档案事件"
            )
        return
    if source_type == _INSIGHT and target_type == _EVENT:
        return
    if source_type == _PROFILE and target_type in {
        _ANSWER,
        _PERSON,
        _RESOURCE,
        _PATTERN,
    }:
        historical = status != EdgeStatus.CONFIRMED and _has_claim_evidence(properties.get("evidence_items"))
        if not properties.get("profile_claim_ids") and not historical:
            raise ValueError("画像到 L2 的 derived_from 必须提供 profile_claim_ids")
        from .profile_sources import confirmed_profile_source
        if not historical and not confirmed_profile_source(target, source.user_id):
            raise ValueError("画像只能指向已确认的 L2 节点")
        for field in ("claim_revision", "claim_status", "review_record_id", "source_version", "evidence_items"):
            if _property_missing(properties.get(field)):
                raise ValueError(f"画像来源关系缺少审核属性: {field}")
        from .profile_sources import profile_claims
        claims = {claim.id: claim for claim in profile_claims(source)}
        for item in properties["evidence_items"]:
            if not isinstance(item, Mapping) or not item.get("claim_id"):
                raise ValueError("画像来源关系证据必须指明 claim_id")
            if str(item.get("status")) != "active":
                continue
            claim = claims.get(str(item["claim_id"]))
            if claim is None or target.id not in claim.source_memory_ids or str(item.get("review_record_id")) not in {str(review.get("id")) for review in claim.review_history}:
                raise ValueError("画像来源关系必须对应已审核条目的来源记录")
        return
    raise ValueError("derived_from 端点组合不在白名单内")


def _node_version(node: MemoryRecord) -> str:
    return node.updated_at.isoformat()


def _association_id(
    source_id: str,
    target_id: str,
    source: MemoryRecord,
    target: MemoryRecord,
) -> str:
    event_id = source_id if _memory_type(source) == _EVENT else target_id
    pattern_id = source_id if _memory_type(source) == _PATTERN else target_id
    return "assoc-" + _fingerprint([event_id, pattern_id])[:24]


def _derivation_kind(source: MemoryRecord, target: MemoryRecord) -> str:
    source_type = _memory_type(source)
    target_type = _memory_type(target)
    if source_type == _EVENT and target_type == _EVENT:
        return "timeline_event_from_source_archive"
    if source_type == _INSIGHT and target_type == _EVENT:
        return "insight_from_event"
    if source_type == _PROFILE:
        return "profile_to_l2"
    return "derived_from"


def _fingerprint(values: Iterable[str]) -> str:
    payload = "\x1f".join(sorted(str(value) for value in values))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def resource_effect_context_key(context: Any) -> str:
    """Return the stable identity for an effect context.

    Evidence wording is intentionally not an input.  A caller can therefore
    correct the quote while keeping the same context item and its history.
    """

    return _fingerprint([_stable_json(context)])


def resource_effect_edge_status(items: Iterable[Mapping[str, Any]]) -> EdgeStatus:
    """Recompute an effect aggregate's lifecycle from its evidence items."""

    return (
        EdgeStatus.CONFIRMED
        if any(str(item.get("status") or "").strip().lower() == "active" for item in items)
        else EdgeStatus.RETIRED
    )


def _merge_list(existing: Any, incoming: Any) -> list[Any]:
    left = list(existing) if isinstance(existing, list) else ([] if existing is None else [existing])
    right = list(incoming) if isinstance(incoming, list) else ([] if incoming is None else [incoming])
    result = list(left)
    positions: dict[str, int] = {}
    for index, item in enumerate(result):
        positions[_item_identity(item)] = index
    for item in right:
        identity = _item_identity(item)
        if identity in positions and isinstance(result[positions[identity]], Mapping) and isinstance(item, Mapping):
            result[positions[identity]] = {
                **dict(result[positions[identity]]),
                **dict(item),
            }
            continue
        if identity not in positions:
            positions[identity] = len(result)
            result.append(item)
    return result


def _item_identity(item: Any) -> str:
    if isinstance(item, Mapping):
        for key in _IDENTITY_KEYS:
            if item.get(key) not in (None, ""):
                return f"{key}:{item[key]}"
    return _stable_json(item)


def _is_evidence_list(key: str, value: Any, old_value: Any) -> bool:
    if key in _EVIDENCE_KEYS:
        return True
    # ``*_ids`` fields such as ``profile_claim_ids`` and ``mention_ids`` are
    # derived aggregate projections.  Callers must be able to recompute them
    # after a claim/mention is retired; unioning those lists would resurrect
    # historical IDs.  Only explicit evidence collections get append-only
    # merge semantics.
    return False


def _memory_type(node: MemoryRecord) -> MemoryType:
    return MemoryType(node.memory_type)


def _edge_type(edge: Edge) -> EdgeType:
    try:
        return EdgeType(edge.edge_type)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"不支持的边类型: {edge.edge_type}") from exc


def _edge_type_or_none(edge: Edge) -> EdgeType | None:
    try:
        return EdgeType(edge.edge_type)
    except (TypeError, ValueError):
        return None


__all__ = [
    "EDGE_CONTRACT_RULES",
    "RESERVED_WRITE_EDGE_TYPES",
    "EdgeContract",
    "EdgeTypeRule",
    "EndpointRule",
    "edge_natural_key",
    "merge_edge_properties",
    "resource_effect_context_key",
    "resource_effect_edge_status",
]
