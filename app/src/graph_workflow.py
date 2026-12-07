"""Unified event and people graph application workflow.

The graph is one evidence graph with different node layers. Events, people,
insights, patterns, resources, and their edges are projected together so the
HTTP adapter does not have to coordinate separate graph policies.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from .application_contracts import serialize_node as _serialize
from .edge_contract import EDGE_CONTRACT_RULES, RETRIEVAL_EDGE_TYPES, retrieval_edge_current
from .eligibility import EligibilityPurpose, evaluate
from .enums import (
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    EventStatus,
    PersonStatus,
    PatternStatus,
    ResourceStatus,
)
from .event_features import event_recall_signature, is_recallable_event, is_timeline_event, person_features
from .models import (
    AnswerMemory,
    BasicFactMemory,
    DialogueInsight,
    Edge,
    EventMemory,
    PatternBeliefMemory,
    PersonMemory,
    ResourceMemory,
    UserDynamicsProfile,
)
from .scoring import cluster_confidence, event_similarity_metrics
from .source_archive import (
    extracted_source_archive_ids as _extracted_source_archive_ids,
    is_source_archive as _is_source_archive,
    is_source_chunk as _is_source_chunk,
    source_archive_identity as _source_archive_identity,
    source_archive_kind as _source_archive_kind,
    source_archive_extraction_status as _source_archive_extraction_status,
    source_archive_review_status as _source_archive_review_status,
)

CANONICAL_VALUE_ALIASES = {
    "defectiveness_shame": {
        "defectiveness/shame",
        "defectiveness",
        "shame",
        "羞耻",
        "自责",
        "内疚",
        "丢脸",
        "不够好",
        "有问题",
        "被否定",
        "被批评",
        "self_blame",
        "self_criticism",
        "inferiority",
        "inadequacy",
    },
    "failure_incompetence": {
        "failure",
        "incompetence",
        "失败",
        "无能",
        "能力不足",
        "不胜任",
        "做不好",
        "不可靠",
        "performance_anxiety",
    },
    "abandonment_disconnection": {
        "abandonment/instability",
        "abandonment",
        "emotional_deprivation",
        "social_isolation/alienation",
        "social_isolation",
        "被抛下",
        "被丢下",
        "没人支持",
        "孤立",
        "孤独",
        "不被看见",
        "不被理解",
    },
    "mistrust_threat": {
        "mistrust/abuse",
        "mistrust",
        "abuse",
        "vulnerability_to_harm",
        "被伤害",
        "被利用",
        "危险",
        "不安全",
        "威胁",
        "警惕",
    },
    "subjugation_approval": {
        "subjugation",
        "approval-seeking",
        "approval-seeking/recognition-seeking",
        "approval_seeking",
        "self-sacrifice",
        "self_sacrifice",
        "讨好",
        "顺从",
        "压抑需求",
        "害怕冲突",
        "需要认可",
        "迎合",
    },
    "unrelenting_punitive_standards": {
        "unrelenting_standards/hypercriticalness",
        "unrelenting_standards",
        "hypercriticalness",
        "punitiveness",
        "苛责",
        "惩罚",
        "高标准",
        "必须",
        "应该",
        "完美",
        "不能犯错",
        "严厉",
    },
    "avoidance_detachment": {
        "avoidance",
        "detached_protector",
        "avoidant_protector",
        "回避",
        "逃避",
        "隔离",
        "麻木",
        "切断",
        "躲开",
    },
    "anger_protest": {
        "angry_child",
        "anger",
        "愤怒",
        "生气",
        "火大",
        "不甘",
        "反击",
        "抗议",
    },
    "vulnerable_child": {
        "vulnerable_child",
        "sadness",
        "fear",
        "害怕",
        "难过",
        "受伤",
        "委屈",
        "脆弱",
        "无助",
    },
    "inner_critic": {
        "punitive_critic",
        "demanding_critic",
        "critic",
        "self_criticism",
        "self-critical",
        "self_critical",
        "inner_critic",
        "自我攻击",
        "自我批评",
        "苛责自己",
        "骂自己",
        "要求自己",
    },
    "healthy_response": {
        "healthy_adult",
        "healthy_response",
        "安心",
        "踏实",
        "稳定",
        "照顾自己",
        "自我支持",
    },
}

CANONICAL_LOOKUP = {
    alias: canonical
    for canonical, aliases in CANONICAL_VALUE_ALIASES.items()
    for alias in aliases
}

PATTERN_DISPLAY_LABELS = {
    "defectiveness_shame": "不够好/羞耻感",
    "failure_incompetence": "失败/能力不足感",
    "abandonment_disconnection": "被抛下/不被理解感",
    "mistrust_threat": "不安全/被伤害感",
    "subjugation_approval": "寻求认可/迎合",
    "unrelenting_punitive_standards": "高标准和自我苛责",
    "avoidance_detachment": "回避和情感切断",
    "anger_protest": "愤怒抗议状态",
    "vulnerable_child": "脆弱受伤状态",
    "inner_critic": "内在批评",
    "healthy_response": "健康回应",
    "surrender": "顺从",
    "avoidance": "回避",
    "overcompensation": "证明/控制",
    "unknown": "尚不明确的应对",
}

PATTERN_DISPLAY_PRIORITY = {
    "defectiveness_shame": 0,
    "subjugation_approval": 1,
    "unrelenting_punitive_standards": 2,
    "inner_critic": 3,
    "vulnerable_child": 4,
}

PATTERN_TITLE_OVERRIDES = (
    (frozenset({"defectiveness_shame", "unrelenting_punitive_standards"}), "不够好感引发的高标准自我苛责"),
    (frozenset({"defectiveness_shame", "subjugation_approval"}), "通过获得认可来缓解不够好感"),
    (frozenset({"defectiveness_shame", "inner_critic"}), "羞耻感触发后的自我惩罚"),
    (frozenset({"defectiveness_shame", "vulnerable_child"}), "不够好感下的脆弱受伤状态"),
)

PATTERN_SEMANTIC_FAMILIES = {
    "defectiveness_shame": "self_worth",
    "failure_incompetence": "self_worth",
    "unrelenting_punitive_standards": "self_criticism",
    "inner_critic": "self_criticism",
    "vulnerable_child": "vulnerable_injury",
    "abandonment_disconnection": "vulnerable_injury",
    "mistrust_threat": "threat_safety",
    "avoidance_detachment": "self_protection",
    "subjugation_approval": "approval_safety",
    "anger_protest": "protest",
    "healthy_response": "repair",
    "avoidance": "self_protection",
    "surrender": "approval_safety",
    "overcompensation": "control_proving",
}

class GraphWorkflow:
    def __init__(self, repository: Any) -> None:
        self._repository = repository
        self.repository = repository

    def graph(
        self,
        user_id: str,
        *,
        include_source_archives: bool = False,
        layers: list[str] | tuple[str, ...] | set[str] | None = None,
        review_states: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> dict[str, Any]:
        """Return the graph read model without changing its storage policy.

        The historical ``nodes``/``edges`` keys deliberately keep their old
        default (source archives are not timeline nodes and rejected/retired
        edges are hidden).  Additive metadata makes the layer contract and
        missing provenance visible to new clients, while ``source_archives``
        provides an explicit read-only archive lane.  Callers that want an
        archive in the main canvas can opt in with ``include_source_archives``.
        """

        repository = self.repository.read_snapshot(user_id)
        memories = repository.list_memories(user_id)
        memory_by_id = {item.id: item for item in memories}
        all_edges = [_edge_current_projection(edge, repository)
                     for edge in repository.list_edges(user_id, include_rejected=True)]
        normalized_layers = _normalize_layer_filter_values(layers)
        normalized_review_states = _normalize_filter_values(review_states)
        visible = [item for item in memories if _is_graph_visible(item)]
        source_archives = [item for item in memories if _is_source_archive(item)]
        if include_source_archives or "source_archive" in normalized_layers:
            visible = [*visible, *source_archives]

        if normalized_layers and "all" not in normalized_layers:
            visible = [
                item
                for item in visible
                if str(_serialize(item).get("memory_layer") or "") in normalized_layers
            ]
        if normalized_review_states and "all" not in normalized_review_states:
            visible = [
                item
                for item in visible
                if str(_serialize(item).get("review_state") or "") in normalized_review_states
            ]

        visible_ids = {item.id for item in visible}
        edges = [
            edge
            for edge in all_edges
            if _edge_is_readable(edge) or _edge_is_graph_reviewable(edge)
            if edge.source_id in visible_ids
            and edge.target_id in visible_ids
            and (
                edge.edge_type not in {EdgeType.PARTICIPANT, EdgeType.SAME_PERSON_AS}
                or _is_person_edge_visible_to_user(edge)
            )
        ]
        # ``list_edges`` intentionally remains a storage read.  Apply the
        # relation read-model guard here as well as in the detail endpoints so
        # a direct pattern/resource edit cannot leave the graph showing a
        # stale confirmed relationship.
        edges = [
            _pattern_resource_edge_for_graph(edge, user_id, repository)
            for edge in edges
        ]
        active_all_edges = [edge for edge in all_edges if _edge_is_readable(edge)]
        expand_targets_by_node = _expand_targets_by_node(active_all_edges)
        archive_extracted_ids = _extracted_source_archive_ids(all_edges, memories)
        archive_extraction_statuses = {
            item.id: _source_archive_extraction_status(item, archive_extracted_ids)
            for item in source_archives
        }
        completeness = {
            item.id: _node_source_completeness(item, memory_by_id, active_all_edges)
            for item in memories
        }
        node_payloads = {
            item.id: _graph_node(
                item,
                source_completeness=completeness.get(item.id),
                archive_extraction_status=archive_extraction_statuses.get(item.id),
            )
            for item in visible
        }
        for item_id, payload in node_payloads.items():
            targets = expand_targets_by_node.get(item_id)
            if targets is None:
                targets = {
                    "incoming": [],
                    "outgoing": [],
                    "upstream": [],
                    "downstream": [],
                }
            payload["expand_targets"] = targets
            payload["expandable"] = bool(targets["incoming"] or targets["outgoing"])
        graph_edges = [
            _graph_edge(
                edge,
                source_node=memory_by_id.get(edge.source_id),
                target_node=memory_by_id.get(edge.target_id),
            )
            for edge in edges
        ]
        archive_payloads = [
            _graph_node(
                item,
                source_completeness=completeness.get(item.id),
                archive_extraction_status=archive_extraction_statuses.get(item.id),
            )
            for item in source_archives
        ]
        incomplete = [
            {
                "id": item.id,
                "label": node_payloads[item.id].get("label"),
                **completeness[item.id],
            }
            for item in visible
            if not completeness[item.id]["complete"]
        ]
        visible_layer_counts = _layer_counts(
            [node_payloads[item.id] for item in visible]
        )
        layer_counts = _layer_counts(
            [
                *node_payloads.values(),
                *[
                    payload
                    for payload in archive_payloads
                    if payload["id"] not in node_payloads
                ],
            ]
        )
        return {
            "nodes": list(node_payloads.values()),
            "edges": graph_edges,
            "pattern_clusters": _pattern_clusters(visible, edges),
            "source_archives": archive_payloads,
            "incomplete_nodes": incomplete,
            "source_incomplete_nodes": incomplete,
            "source_incomplete_objects": incomplete,
            "source_completeness": {
                item.id: completeness[item.id] for item in memories
            },
            "layer_counts": layer_counts,
            "visible_layer_counts": visible_layer_counts,
            "expandable_nodes": [
                item.id
                for item in visible
                if node_payloads[item.id]["expandable"]
            ],
        }

    def expand(
        self,
        user_id: str,
        node_id: str,
        *,
        include_source_archives: bool = True,
        include_history: bool = True,
    ) -> dict[str, Any]:
        """Expand one node in both physical directions.

        Expansion is read-only.  It uses the canonical edge direction from
        ``EDGE_CONTRACT_RULES`` and returns the same edge envelope used by the
        main graph, plus terminal history so old relationships remain
        inspectable instead of disappearing without explanation.
        """

        repository = self.repository.read_snapshot(user_id)
        memories = repository.list_memories(user_id)
        memory_by_id = {item.id: item for item in memories}
        node = memory_by_id.get(node_id)
        if node is None:
            raise KeyError("图谱节点不存在")
        all_edges = [_edge_current_projection(edge, repository)
                     for edge in repository.list_edges(user_id, include_rejected=True)]
        related_edges = [
            edge
            for edge in all_edges
            if node_id in {edge.source_id, edge.target_id}
            and edge.source_id in memory_by_id
            and edge.target_id in memory_by_id
            and (
                edge.edge_type not in {EdgeType.PARTICIPANT, EdgeType.SAME_PERSON_AS}
                or _is_person_edge_visible_to_user(edge)
            )
            and (include_history or _edge_is_readable(edge) or _edge_is_graph_reviewable(edge))
        ]
        related_edges = [
            _pattern_resource_edge_for_graph(edge, user_id, repository)
            for edge in related_edges
        ]
        active_edges = [edge for edge in all_edges if _edge_is_readable(edge)]
        archive_extracted_ids = _extracted_source_archive_ids(all_edges, memories)
        archive_extraction_statuses = {
            item.id: _source_archive_extraction_status(item, archive_extracted_ids)
            for item in memories
            if _is_source_archive(item)
        }
        completeness = {
            item.id: _node_source_completeness(item, memory_by_id, active_edges)
            for item in memories
        }
        neighbor_ids = {
            edge.target_id if edge.source_id == node_id else edge.source_id
            for edge in related_edges
        }
        result_node_ids = [node_id, *sorted(neighbor_ids)]
        result_nodes = [
            _graph_node(
                memory_by_id[item_id],
                source_completeness=completeness.get(item_id),
                archive_extraction_status=archive_extraction_statuses.get(item_id),
            )
            for item_id in result_node_ids
            if item_id == node_id
            or include_source_archives
            or not _is_source_archive(memory_by_id[item_id])
        ]
        navigation_edges = related_edges if include_history else active_edges
        for payload in result_nodes:
            targets = _expand_targets(payload["id"], navigation_edges, include_history=include_history)
            payload["expand_targets"] = targets
            payload["expandable"] = bool(targets["incoming"] or targets["outgoing"])
        result_node_id_set = {item["id"] for item in result_nodes}
        result_edges = [
            _graph_edge(
                edge,
                source_node=memory_by_id.get(edge.source_id),
                target_node=memory_by_id.get(edge.target_id),
            )
            for edge in related_edges
            if edge.source_id in result_node_id_set and edge.target_id in result_node_id_set
        ]
        outgoing = [edge for edge in result_edges if edge["source_id"] == node_id]
        incoming = [edge for edge in result_edges if edge["target_id"] == node_id]
        target_ids = _expand_targets(node_id, navigation_edges, include_history=include_history)
        selected_payload = _graph_node(
            node,
            source_completeness=completeness.get(node_id),
            archive_extraction_status=archive_extraction_statuses.get(node_id),
        )
        selected_payload["expand_targets"] = target_ids
        selected_payload["expandable"] = bool(
            target_ids["incoming"] or target_ids["outgoing"]
        )
        return {
            "node": selected_payload,
            "nodes": result_nodes,
            "edges": result_edges,
            "outgoing": outgoing,
            "incoming": incoming,
            "downstream": outgoing,
            "upstream": incoming,
            "expand_targets": target_ids,
            "source_incomplete": not completeness[node_id]["complete"],
            "source_completeness": completeness[node_id],
            "source_archives": [
                payload
                for payload in result_nodes
                if payload.get("memory_layer") == "source_archive"
            ],
        }


def _normalize_filter_values(values: Any) -> set[str]:
    """Normalize query filters while accepting comma-separated API values."""

    if values is None:
        return set()
    if isinstance(values, str):
        values = values.split(",")
    if not isinstance(values, (list, tuple, set, frozenset)):
        return set()
    return {
        str(value).strip()
        for value in values
        if str(value).strip()
    }


def _normalize_layer_filter_values(values: Any) -> set[str]:
    """Normalize layer aliases accepted by query-string clients."""

    aliases = {
        "l1": "L1",
        "l2": "L2",
        "l3": "L3",
        "source": "source_archive",
        "archive": "source_archive",
        "source_archive": "source_archive",
    }
    return {
        aliases.get(value.lower(), value)
        for value in _normalize_filter_values(values)
    }


def _layer_counts(nodes: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for node in nodes:
        layer = str(node.get("memory_layer") or "unclassified")
        counts[layer] = counts.get(layer, 0) + 1
    return counts


def _edge_is_readable(edge: Edge) -> bool:
    status = edge.status.value if isinstance(edge.status, EdgeStatus) else str(edge.status)
    return status not in {EdgeStatus.REJECTED.value, EdgeStatus.RETIRED.value} and not (
        edge.properties or {}).get("_projection_stale") and (
        edge.properties or {}).get("evidence_review_status") != "needs_review"


def _edge_is_graph_reviewable(edge: Edge) -> bool:
    properties = edge.properties or {}
    return (
        edge.edge_type in RETRIEVAL_EDGE_TYPES
        and edge.status in {EdgeStatus.PROPOSED, EdgeStatus.CONFIRMED}
        and properties.get("evidence_review_status") == "needs_review"
    )


def _edge_current_projection(edge: Edge, repository: Any) -> Edge:
    # Legacy rows with incomplete audit metadata remain visible as pending
    # history.  They are still ineligible for retrieval and confirmation.
    if (edge.properties or {}).get('edge_contract_anomalies'):
        return edge
    if (edge.status == EdgeStatus.CONFIRMED and edge.edge_type in RETRIEVAL_EDGE_TYPES
            and not retrieval_edge_current(edge, repository.get_memory, repository.store_version_id)):
        return edge.model_copy(update={'properties': {**edge.properties, '_projection_stale': True}})
    return edge


def _edge_is_confirmed(edge: Edge) -> bool:
    status = edge.status.value if isinstance(edge.status, EdgeStatus) else str(edge.status)
    return status == EdgeStatus.CONFIRMED.value and not any((edge.properties or {}).get(key)
        for key in ("edge_contract_anomalies", "_projection_stale"))


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


def _default_source_completeness(node: Any) -> dict[str, Any]:
    return {
        "state": "complete",
        "complete": True,
        "reasons": [],
        "missing_ids": [],
        "declared_ids": [],
        "missing_edges": [],
    }


def _node_source_completeness(
    node: Any,
    memory_by_id: dict[str, Any],
    edges: list[Edge],
) -> dict[str, Any]:
    """Check explicit provenance fields against the current graph projection.

    This is intentionally a read-only diagnostic.  It does not infer new
    relationships and it does not delete or hide a node when a legacy store
    has only the old array-based provenance.
    """

    if _is_source_archive(node):
        return _default_source_completeness(node)

    reasons: list[str] = []
    declared: list[str] = []
    missing: list[str] = []
    expected_edges: list[tuple[str, str, EdgeType]] = []
    origin = _enum_value(getattr(node, "origin", ""))

    def add_ids(values: Any) -> list[str]:
        if not isinstance(values, (list, tuple, set)):
            return []
        result: list[str] = []
        for value in values:
            item = str(value).strip()
            if item and item not in result:
                result.append(item)
        declared.extend(item for item in result if item not in declared)
        return result

    if isinstance(node, EventMemory):
        raw_ref = str(node.raw_ref or "").strip()
        if not raw_ref:
            # Explicitly entered events are their own source.  Extracted
            # events, on the other hand, must retain a raw_ref and a derived
            # edge so a long-lived node can always be audited.
            if not (
                origin == "explicit_user"
                and _enum_value(getattr(node, "source", "")) == "manual"
            ):
                reasons.append("missing_raw_ref")
        else:
            archive_ref = raw_ref.split("::event-", 1)[0]
            archives = [
                item
                for item in memory_by_id.values()
                if isinstance(item, EventMemory)
                and _is_source_archive(item)
                and str(item.raw_ref or "") in {raw_ref, archive_ref}
            ]
            if not archives:
                reasons.append("missing_source_archive")
            else:
                archive_ids = {item.id for item in archives}
                expected_edges.extend(
                    (node.id, archive_id, EdgeType.DERIVED_FROM)
                    for archive_id in archive_ids
                )
    elif isinstance(node, DialogueInsight):
        event_ids = add_ids(node.source_event_ids)
        if not event_ids:
            reasons.append("missing_source_events")
        expected_edges.extend(
            (node.id, event_id, EdgeType.DERIVED_FROM) for event_id in event_ids
        )
    elif isinstance(node, AnswerMemory):
        event_ids = add_ids([*node.source_event_ids, *node.evidence_event_ids])
        answer_ids = add_ids(node.source_answer_ids)
        if not event_ids and not answer_ids and origin != "explicit_user":
            reasons.append("missing_answer_sources")
        expected_edges.extend(
            (node.id, event_id, EdgeType.ANSWER_EVIDENCE) for event_id in event_ids
        )
        # An aggregated answer can be grounded in prior answer memories.  The
        # source IDs are still useful even when no direct event edge exists.
    elif isinstance(node, PatternBeliefMemory):
        event_ids = add_ids(node.evidence_event_ids)
        if not event_ids:
            reasons.append("missing_pattern_evidence")
        for event_id in event_ids:
            expected_edges.extend(
                (
                    (node.id, event_id, EdgeType.PATTERN_EVIDENCE),
                    (event_id, node.id, EdgeType.PATTERN_INSTANCE),
                )
            )
    elif isinstance(node, ResourceMemory):
        event_ids = add_ids(node.evidence_event_ids)
        if not event_ids and origin not in {"explicit_user", "legacy"}:
            reasons.append("missing_resource_evidence")
        expected_edges.extend(
            (event_id, node.id, EdgeType.USED_RESOURCE) for event_id in event_ids
        )
    elif isinstance(node, UserDynamicsProfile):
        claims = []
        for section in (
            "emotion_dynamics",
            "relationship_dynamics",
            "meaning_system",
            "regulation_system",
            "metacognition_system",
        ):
            claims.extend(getattr(node, section, []) or [])
        profile_event_ids = add_ids(node.evidence_event_ids)
        for claim in claims:
            claim_source_state = _enum_value(
                getattr(claim, "source_completeness", "")
            )
            claim_review_state = _enum_value(
                getattr(claim, "evidence_review_status", "")
            )
            if claim_source_state in {"incomplete", "needs_review"} or claim_review_state == "needs_review":
                reasons.append("profile_claim_source_incomplete")
            l2_ids = add_ids(getattr(claim, "source_memory_ids", []))
            event_ids = add_ids(getattr(claim, "evidence_event_ids", []))
            expected_edges.extend(
                (node.id, source_id, EdgeType.DERIVED_FROM) for source_id in l2_ids
            )
            expected_edges.extend(
                (node.id, event_id, EdgeType.PROFILE_EVIDENCE) for event_id in event_ids
            )
        expected_edges.extend(
            (node.id, event_id, EdgeType.PROFILE_EVIDENCE)
            for event_id in profile_event_ids
            if event_id not in {item[1] for item in expected_edges}
        )
        # An empty profile is a valid starting point, not a broken source.
        if not claims and not profile_event_ids:
            return _default_source_completeness(node)
    elif isinstance(node, PersonMemory):
        for effect in getattr(node, "profile_effects", []) or []:
            add_ids(getattr(effect, "evidence_event_ids", []))

    for reference_id in declared:
        if reference_id not in memory_by_id:
            missing.append(reference_id)
    if missing:
        reasons.append("missing_source_nodes")

    def has_edge(source_id: str, target_id: str, edge_type: EdgeType) -> bool:
        return any(
            edge.source_id == source_id
            and edge.target_id == target_id
            and edge.edge_type == edge_type
            and _edge_is_confirmed(edge)
            for edge in edges
        )

    missing_edges = [
        {
            "source_id": source_id,
            "target_id": target_id,
            "edge_type": edge_type.value,
        }
        for source_id, target_id, edge_type in expected_edges
        if source_id in memory_by_id
        and target_id in memory_by_id
        and not has_edge(source_id, target_id, edge_type)
    ]
    if missing_edges:
        reasons.append("missing_source_edges")
    reasons = list(dict.fromkeys(reasons))
    complete = not reasons
    return {
        "state": "complete" if complete else "incomplete",
        "complete": complete,
        "reasons": reasons,
        "missing_ids": sorted(set(missing)),
        "declared_ids": sorted(set(declared)),
        "missing_edges": missing_edges,
    }


def _expand_targets(
    node_id: str, edges: list[Edge], *, include_history: bool = False,
) -> dict[str, list[str]]:
    """Return both physical and semantic aliases for reverse expansion."""

    incoming: list[str] = []
    outgoing: list[str] = []
    for edge in edges:
        if not include_history and not _edge_is_readable(edge):
            continue
        if edge.target_id == node_id and edge.source_id not in incoming:
            incoming.append(edge.source_id)
        if edge.source_id == node_id and edge.target_id not in outgoing:
            outgoing.append(edge.target_id)
    return {
        "incoming": incoming,
        "outgoing": outgoing,
        "upstream": list(incoming),
        "downstream": list(outgoing),
    }


def _expand_targets_by_node(edges: list[Edge]) -> dict[str, dict[str, list[str]]]:
    """Index expansion targets once while preserving edge iteration order."""

    incoming_by_node: dict[str, list[str]] = {}
    outgoing_by_node: dict[str, list[str]] = {}
    for edge in edges:
        if not _edge_is_readable(edge):
            continue
        incoming = incoming_by_node.setdefault(edge.target_id, [])
        if edge.source_id not in incoming:
            incoming.append(edge.source_id)
        outgoing = outgoing_by_node.setdefault(edge.source_id, [])
        if edge.target_id not in outgoing:
            outgoing.append(edge.target_id)

    node_ids = incoming_by_node.keys() | outgoing_by_node.keys()
    return {
        node_id: {
            "incoming": list(incoming_by_node.get(node_id, [])),
            "outgoing": list(outgoing_by_node.get(node_id, [])),
            "upstream": list(incoming_by_node.get(node_id, [])),
            "downstream": list(outgoing_by_node.get(node_id, [])),
        }
        for node_id in node_ids
    }


def _datetime_sort_key(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _event_timeline_sort_key(event: EventMemory) -> datetime:
    if event.occurred_at is not None and event.occurred_at_status == "valid":
        return _datetime_sort_key(event.occurred_at)
    return _datetime_sort_key(event.created_at)


def _is_graph_visible(node: Any) -> bool:
    if isinstance(node, EventMemory):
        return not _is_source_archive(node) and is_timeline_event(node)
    if isinstance(node, DialogueInsight):
        return node.status in {
            DialogueInsightStatus.PENDING,
            DialogueInsightStatus.EDITING,
            DialogueInsightStatus.ACCEPTED,
            DialogueInsightStatus.PROMOTED,
            DialogueInsightStatus.RETIRED,
        }
    if isinstance(node, PersonMemory):
        return node.status not in {PersonStatus.IGNORED, PersonStatus.MERGED}
    return True

def _is_person_edge_visible_to_user(edge: Edge) -> bool:
    """Hide new proposed identity links while keeping legacy confirmed data visible.

    Older databases contain participant edges created before edge provenance was
    recorded.  Those edges are preserved when they have no identity-pipeline
    source marker; all new proposed identity edges remain review-only.
    """

    if edge.status == EdgeStatus.CONFIRMED:
        return True
    # The contract adds a provenance value to every newly written edge.  Its
    # generic participant marker is audit metadata, not an identity-pipeline
    # proposal marker, so keep the historical participant visibility behavior
    # for it.  Real identity-pipeline sources remain review-only here.
    source = (edge.properties or {}).get("source")
    if edge.edge_type == EdgeType.PARTICIPANT and source in {
        None,
        "",
        "edge_contract:participant",
    }:
        return True
    return False

def _event_similarity_score(
    left: EventMemory,
    right: EventMemory,
    *,
    schema_shortlist_by_event: dict[str, list[dict[str, object]]] | None = None,
) -> tuple[int, list[str], dict[str, Any]]:
    """Score two events from the shared fact/experience recall projection.

    Schema, mode, coping and emotion-chain fields remain useful for later
    explanation/promotion workflows, but they are intentionally not inputs to
    this cross-event recall score.  ``schema_shortlist_by_event`` is accepted
    for adapter compatibility and ignored here.
    """

    _ = schema_shortlist_by_event
    left_projection = event_recall_signature(left)
    right_projection = event_recall_signature(right)
    left_fact = left_projection["fact"]
    right_fact = right_projection["fact"]
    left_experience = left_projection["experience"]
    right_experience = right_projection["experience"]
    score = 0
    reasons: list[str] = []
    pattern_structure = {
        "trigger_context": _shared_text_note(
            [left_fact["what"], left_fact["context"], left_fact["trigger"]],
            [right_fact["what"], right_fact["context"], right_fact["trigger"]],
        ),
        "internal_response": _shared_text_note(
            [
                left_experience["thoughts"],
                "、".join(left_experience["emotion_basic"]),
                "、".join(left_experience["emotion_actual"]),
                left_experience["body_sense"],
            ],
            [
                right_experience["thoughts"],
                "、".join(right_experience["emotion_basic"]),
                "、".join(right_experience["emotion_actual"]),
                right_experience["body_sense"],
            ],
        ),
        "external_behavior": _shared_text_note(
            [left_experience["behavior"]],
            [right_experience["behavior"]],
        ),
        "outcome": _shared_text_note(
            [left_fact["result"]],
            [right_fact["result"]],
        ),
    }
    shared_emotions = sorted(
        _canonical_emotion_values(
            [*left_experience["emotion_basic"], *left_experience["emotion_actual"]]
        )
        & _canonical_emotion_values(
            [*right_experience["emotion_basic"], *right_experience["emotion_actual"]]
        )
    )
    if shared_emotions:
        score += 1
        reasons.append(f"相似情绪：{', '.join(shared_emotions[:3])}")

    left_context = " ".join(
        filter(None, [left_fact["what"], left_fact["context"], left_fact["trigger"]])
    ).strip()
    right_context = " ".join(
        filter(None, [right_fact["what"], right_fact["context"], right_fact["trigger"]])
    ).strip()
    if left_context and right_context and _text_overlap(left_context, right_context) >= 1:
        score += 1
        reasons.append("触发情境有重叠")

    if set(person_features(left)) & set(person_features(right)):
        score += 1
        reasons.append("参与人物线索有重叠")
    left_what = left_fact["what"] or ""
    right_what = right_fact["what"] or ""
    if left_what and right_what and _text_overlap(left_what, right_what) >= 1:
        score += 1
        reasons.append("事实内容有重叠")
    left_thoughts = left_experience["thoughts"] or ""
    right_thoughts = right_experience["thoughts"] or ""
    if left_thoughts and right_thoughts and _text_overlap(left_thoughts, right_thoughts) >= 2:
        score += 1
        reasons.append("想法表达有相似词")
    left_behavior = left_experience["behavior"] or ""
    right_behavior = right_experience["behavior"] or ""
    if left_behavior and right_behavior and _text_overlap(left_behavior, right_behavior) >= 1:
        score += 1
        reasons.append("行为/应对方式有相似词")
    left_result = left_fact["result"] or ""
    right_result = right_fact["result"] or ""
    if left_result and right_result and _text_overlap(left_result, right_result) >= 1:
        score += 1
        reasons.append("结果或后果有重叠")

    return score, reasons, pattern_structure

def _shared_text_note(left_values: list[str | None], right_values: list[str | None]) -> str | None:
    left_text = "；".join(str(item).strip() for item in left_values if str(item or "").strip())
    right_text = "；".join(str(item).strip() for item in right_values if str(item or "").strip())
    if not left_text or not right_text:
        return None
    overlap = _text_tokens(left_text) & _text_tokens(right_text)
    if overlap:
        return " / ".join(sorted(overlap)[:4])
    return None

def _merge_pattern_structures(structures: list[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for key in (
        "trigger_context",
        "internal_response",
        "external_behavior",
        "outcome",
        "trigger_signature",
        "self_relevant_appraisal",
        "emotion_body_response",
        "coping_behavior",
        "outcome_or_aftereffect",
    ):
        merged[key] = " / ".join(
            _unique_texts(
                [
                    str(structure.get(key) or "").strip()
                    for structure in structures
                    if str(structure.get(key) or "").strip()
                ]
            )[:4]
        ) or None
    for key in ("schema_keys", "mode_keys", "coping_styles"):
        values = [
            str(item).strip()
            for structure in structures
            for item in (structure.get(key) if isinstance(structure.get(key), list) else [])
            if str(item).strip()
        ]
        merged[key] = _unique_texts(values)[:5]
    merged["matched_structure_dimensions"] = _unique_texts(
        [
            str(item)
            for structure in structures
            for item in (structure.get("matched_structure_dimensions") or [])
        ]
    )
    evidence: dict[str, str] = {}
    for structure in structures:
        for key, value in (structure.get("structure_evidence") or {}).items():
            if value and key not in evidence:
                evidence[str(key)] = str(value)
    merged["structure_evidence"] = evidence
    pair_evidence = [
        item
        for structure in structures
        for item in (
            structure.get("pair_evidence")
            if isinstance(structure.get("pair_evidence"), list)
            else [structure.get("pair_evidence")]
        )
        if isinstance(item, dict)
    ]
    if pair_evidence:
        seen_pair_ids: set[str] = set()
        unique_pair_evidence: list[dict[str, Any]] = []
        for item in pair_evidence:
            pair_id = str(item.get("pair_id") or "")
            if not pair_id or pair_id in seen_pair_ids:
                continue
            seen_pair_ids.add(pair_id)
            unique_pair_evidence.append(item)
        merged["pair_evidence"] = unique_pair_evidence
    else:
        merged["pair_evidence"] = []
    levels = [str(structure.get("shared_structure_level") or "none") for structure in structures]
    merged["shared_structure_level"] = max(
        levels,
        key=lambda value: {"none": 0, "weak": 1, "candidate": 2, "strong": 3}.get(value, 0),
        default="none",
    )
    return merged

def _unique_texts(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result

def _event_label(event: EventMemory) -> str:
    return _truncate(event.title or event.summary or event.fact.what or "未命名事件", 48)

def _pattern_key(pattern_structure: dict[str, Any], reasons: list[str]) -> str:
    parts: list[str] = []
    for key in ("schema_keys", "mode_keys", "coping_styles"):
        value = pattern_structure.get(key)
        if isinstance(value, list):
            parts.extend(str(item) for item in value[:3] if str(item).strip())
    if not parts:
        parts.extend(re.sub(r"\W+", "_", reason.lower()).strip("_") for reason in reasons[:2])
    return "|".join(parts)[:120] or "candidate_pattern"

def _pattern_cluster_group_key(pattern_key: str, pattern_structure: dict[str, Any]) -> str:
    title = _pattern_display_title(pattern_structure)
    if title and title != "候选模式类":
        normalized = re.sub(r"\s+", "", title)
        return f"display:{normalized}"[:140]
    return pattern_key or "candidate_pattern"

def _merge_semantic_pattern_clusters(clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(clusters) < 2:
        return clusters
    signatures = [_pattern_cluster_signature(cluster) for cluster in clusters]
    parent = list(range(len(clusters)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left = find(left)
        root_right = find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for left in range(len(clusters)):
        for right in range(left + 1, len(clusters)):
            if _pattern_signature_similarity(signatures[left], signatures[right]) >= 0.34:
                union(left, right)

    grouped: dict[int, dict[str, Any]] = {}
    for index, cluster in enumerate(clusters):
        root = find(index)
        target = grouped.setdefault(root, _empty_semantic_cluster(clusters[root]))
        _extend_semantic_cluster(target, cluster)
    merged = list(grouped.values())
    for cluster in merged:
        cluster["id"] = f"pattern:semantic:{hashlib.sha256('|'.join(_unique_texts(cluster.get('pattern_keys', []))).encode('utf-8')).hexdigest()[:16]}"
    return merged

def _empty_semantic_cluster(seed: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": seed.get("id"),
        "pattern_key": seed.get("pattern_key"),
        "pattern_keys": [],
        "event_ids": [],
        "edge_ids": [],
        "created_from": seed.get("created_from"),
        "created_from_ids": [],
        "status": seed.get("status", EdgeStatus.CONFIRMED.value),
        "review_state": seed.get("review_state", "confirmed"),
        "review_status_label": seed.get("review_status_label"),
        "review_anomaly": list(seed.get("review_anomaly", [])),
        "historical_review_state": seed.get("historical_review_state"),
        "evidence_review_status": seed.get("evidence_review_status", "current"),
        "evidence_review_reasons": list(seed.get("evidence_review_reasons", [])),
        "evidence_review_event_ids": list(seed.get("evidence_review_event_ids", [])),
        "previously_rejected": bool(seed.get("previously_rejected", False)),
        "reconsideration_reasons": list(seed.get("reconsideration_reasons", [])),
        "reconsideration_event_ids": list(seed.get("reconsideration_event_ids", [])),
        "previous_rejection_history": list(seed.get("previous_rejection_history", [])),
        "scores": [],
        "weighted_scores": [],
        "confidences": [],
        "reasons": [],
        "structures": [],
    }

def _extend_semantic_cluster(target: dict[str, Any], cluster: dict[str, Any]) -> None:
    for key in ("pattern_keys", "event_ids", "edge_ids", "created_from_ids", "reasons", "structures"):
        target[key].extend(cluster.get(key, []))
    for key in ("scores", "weighted_scores", "confidences"):
        target[key].extend(cluster.get(key, []))
    if cluster.get("status") == EdgeStatus.PROPOSED.value or cluster.get("review_state") == "pending":
        target["status"] = EdgeStatus.PROPOSED.value
    if cluster.get("review_state") == "pending":
        target["review_state"] = "pending"
    target["review_anomaly"].extend(cluster.get("review_anomaly", []))
    if cluster.get("historical_review_state") and not target.get("historical_review_state"):
        target["historical_review_state"] = cluster.get("historical_review_state")
    if cluster.get("evidence_review_status") == "needs_review":
        target["evidence_review_status"] = "needs_review"
    target["evidence_review_reasons"].extend(cluster.get("evidence_review_reasons", []))
    target["evidence_review_event_ids"].extend(cluster.get("evidence_review_event_ids", []))
    if cluster.get("previously_rejected"):
        target["previously_rejected"] = True
    target["reconsideration_reasons"].extend(cluster.get("reconsideration_reasons", []))
    target["reconsideration_event_ids"].extend(cluster.get("reconsideration_event_ids", []))
    target["previous_rejection_history"].extend(cluster.get("previous_rejection_history", []))
    if cluster.get("created_from") and not target.get("created_from"):
        target["created_from"] = cluster.get("created_from")
    if not target.get("pattern_key") and cluster.get("pattern_key"):
        target["pattern_key"] = cluster.get("pattern_key")

def _pattern_cluster_signature(cluster: dict[str, Any]) -> dict[str, set[str]]:
    structure = _merge_pattern_structures(cluster.get("structures", []))
    display_keys = _canonical_display_keys(structure)
    canonical = set(display_keys["schema"]) | set(display_keys["mode"]) | set(display_keys["coping"])
    families = {PATTERN_SEMANTIC_FAMILIES.get(key, key) for key in canonical}
    title = _pattern_display_title(structure)
    summary = _pattern_display_summary(structure)
    token_text = " ".join([title, summary, " ".join(cluster.get("reasons", [])), " ".join(cluster.get("pattern_keys", []))])
    return {
        "canonical": canonical,
        "families": families,
        "tokens": _text_tokens(token_text),
        "events": set(cluster.get("event_ids", [])),
    }

def _pattern_signature_similarity(left: dict[str, set[str]], right: dict[str, set[str]]) -> float:
    canonical_intersection = left["canonical"] & right["canonical"]
    family_intersection = left["families"] & right["families"]
    if not (canonical_intersection or family_intersection):
        return 0.0
    canonical_overlap = _jaccard(left["canonical"], right["canonical"])
    family_overlap = _jaccard(left["families"], right["families"])
    token_overlap = _jaccard(left["tokens"], right["tokens"])
    event_overlap = _jaccard(left["events"], right["events"])
    subset_overlap = 0.0
    smaller = min(len(left["canonical"]), len(right["canonical"]))
    if smaller:
        subset_overlap = len(canonical_intersection) / smaller
    score = (
        canonical_overlap * 0.48
        + family_overlap * 0.27
        + token_overlap * 0.15
        + event_overlap * 0.10
    )
    if subset_overlap >= 0.66 and family_intersection:
        score += 0.12
    return min(score, 1.0)

def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)

def _pattern_display_payload(pattern_structure: dict[str, Any]) -> dict[str, Any]:
    return {
        "display_title": _pattern_display_title(pattern_structure),
        "display_summary": _pattern_display_summary(pattern_structure),
        "evidence_labels": _pattern_evidence_labels(pattern_structure),
    }

def _pattern_display_title(pattern_structure: dict[str, Any]) -> str:
    display_keys = _canonical_display_keys(pattern_structure)
    all_keys = set(display_keys["schema"]) | set(display_keys["mode"]) | set(display_keys["coping"])
    for required_keys, title in PATTERN_TITLE_OVERRIDES:
        if required_keys <= all_keys:
            return title

    schema = _primary_display_label(display_keys["schema"])
    mode = _primary_display_label(display_keys["mode"])
    coping = _primary_display_label(display_keys["coping"])
    if schema and mode and coping:
        return f"{schema}下，通过{coping}进入{mode}"
    if schema and mode:
        return f"{schema}触发后的{mode}"
    if schema and coping:
        return f"用{coping}应对{schema}"
    if schema:
        return f"反复出现的{schema}"
    if mode:
        return f"反复出现的{mode}"
    if coping:
        return f"反复出现的{coping}应对"
    return "候选模式类"

def _pattern_display_summary(pattern_structure: dict[str, Any]) -> str:
    evidence_labels = _pattern_evidence_labels(pattern_structure)
    if not evidence_labels:
        return "这组事件存在可归为同一模式类的结构相似线索。"
    labels = _unique_texts([item["label"] for item in evidence_labels])[:4]
    return f"这些事件共同出现了{'、'.join(labels)}等线索。"

def _pattern_evidence_labels(pattern_structure: dict[str, Any]) -> list[dict[str, str]]:
    display_keys = _canonical_display_keys(pattern_structure)
    evidence: list[dict[str, str]] = []
    for kind in ("schema", "mode", "coping"):
        for key in display_keys[kind]:
            evidence.append(
                {
                    "kind": kind,
                    "key": key,
                    "label": PATTERN_DISPLAY_LABELS.get(key, key),
                }
            )
    return evidence

def _canonical_display_keys(pattern_structure: dict[str, Any]) -> dict[str, list[str]]:
    return {
        "schema": _canonical_display_values(pattern_structure.get("schema_keys")),
        "mode": _canonical_display_values(pattern_structure.get("mode_keys")),
        "coping": _canonical_display_values(pattern_structure.get("coping_styles")),
    }

def _canonical_display_values(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        key = _display_canonical_key(value)
        if key:
            result.append(key)
    return sorted(_unique_texts(result), key=lambda item: (PATTERN_DISPLAY_PRIORITY.get(item, 100), item))

def _display_canonical_key(value: Any) -> str:
    key = _normalize_key(value)
    if not key:
        return ""
    if key in CANONICAL_VALUE_ALIASES:
        return key
    return CANONICAL_LOOKUP.get(key, key)

def _primary_display_label(keys: list[str]) -> str:
    if not keys:
        return ""
    return PATTERN_DISPLAY_LABELS.get(keys[0], keys[0])

def _signal_values(signals: list[dict[str, Any]], key: str) -> set[str]:
    values: set[str] = set()
    for signal in signals:
        value = _normalize_key(signal.get(key))
        if value:
            values.add(value)
    return values

def _canonical_signal_values(signals: list[dict[str, Any]], key: str) -> set[str]:
    values: set[str] = set()
    for value in _signal_values(signals, key):
        values.update(_canonicalize_value(value))
    return values

def _canonical_emotion_values(emotions: list[str]) -> set[str]:
    values: set[str] = set()
    for emotion in emotions:
        values.update(_canonicalize_value(emotion))
    return values

def _normalize_key(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")

def _canonicalize_value(value: Any) -> set[str]:
    key = _normalize_key(value)
    if not key:
        return set()
    return {key, CANONICAL_LOOKUP.get(key, key)}

def _text_overlap(left: str, right: str) -> int:
    left_tokens = _text_tokens(left)
    right_tokens = _text_tokens(right)
    return len(left_tokens & right_tokens)

def _text_tokens(value: str) -> set[str]:
    text = value.lower()
    ascii_tokens = set(re.findall(r"[a-z0-9_]{3,}", text))
    chinese_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", text))
    tokens = ascii_tokens | chinese_tokens
    expanded = set(tokens)
    for token in tokens:
        expanded.update(_canonicalize_value(token))
    for canonical, aliases in CANONICAL_VALUE_ALIASES.items():
        if any(alias in text for alias in aliases if re.search(r"[\u4e00-\u9fff]", alias)):
            expanded.add(canonical)
    return expanded

def _pattern_clusters(memories: list[Any], edges: list[Edge]) -> list[dict[str, Any]]:
    event_by_id = {
        item.id: item
        for item in memories
        if is_recallable_event(item)
    }
    clusters: dict[str, dict[str, Any]] = {}
    for edge in edges:
        if edge.edge_type != EdgeType.SAME_PATTERN:
            continue
        if edge.status == EdgeStatus.REJECTED:
            continue
        properties = edge.properties or {}
        raw_event_ids = properties.get("evidence_event_ids")
        event_ids = [str(item) for item in raw_event_ids] if isinstance(raw_event_ids, list) else []
        if not event_ids:
            event_ids = [edge.source_id, edge.target_id]
        event_ids = _unique_texts([event_id for event_id in event_ids if event_id in event_by_id])
        if len(event_ids) < 2:
            continue

        edge_projection = _serialize(edge)
        edge_review_state = str(
            edge_projection.get("review_state")
            or ("pending" if edge.status == EdgeStatus.PROPOSED else "confirmed")
        )
        edge_review_anomaly = [
            str(item).strip()
            for item in edge_projection.get("review_anomaly", [])
            if str(item).strip()
        ]
        edge_historical_review_state = edge_projection.get("historical_review_state")

        pattern_structure = properties.get("pattern_structure")
        if not isinstance(pattern_structure, dict):
            pattern_structure = {}
        reasons = properties.get("reasons")
        reason_values = [str(item) for item in reasons] if isinstance(reasons, list) else []
        pattern_key = str(properties.get("pattern_key") or "").strip()
        if not pattern_key:
            pattern_key = _pattern_key(pattern_structure, reason_values)
        if pattern_key == "candidate_pattern":
            pattern_key = f"same_pattern:{properties.get('created_from') or edge.id}"
        cluster_key = _pattern_cluster_group_key(pattern_key, pattern_structure)

        cluster = clusters.setdefault(
            cluster_key,
            {
                "id": f"pattern:{cluster_key}",
                "pattern_key": pattern_key,
                "pattern_keys": [],
                "event_ids": [],
                "edge_ids": [],
                "created_from": properties.get("created_from"),
                "created_from_ids": [],
                # ``status`` remains the compact cluster vocabulary used by
                # existing clients.  A legacy confirmed edge with contract
                # anomalies is projected as proposed here, while the
                # physical edge status stays available on the edge itself.
                "status": (
                    EdgeStatus.PROPOSED.value
                    if edge_review_state == "pending"
                    else EdgeStatus.CONFIRMED.value
                ),
                "review_state": edge_review_state,
                "review_status_label": _status_label(edge_review_state),
                "review_anomaly": edge_review_anomaly,
                "historical_review_state": edge_historical_review_state,
                "evidence_review_status": "current",
                "evidence_review_reasons": [],
                "evidence_review_event_ids": [],
                "previously_rejected": False,
                "reconsideration_reasons": [],
                "reconsideration_event_ids": [],
                "previous_rejection_history": [],
                "scores": [],
                "weighted_scores": [],
                "confidences": [],
                "reasons": [],
                "structures": [],
            },
        )
        cluster["pattern_keys"].append(pattern_key)
        cluster["event_ids"].extend(event_ids)
        cluster["edge_ids"].append(edge.id)
        if properties.get("created_from"):
            cluster["created_from_ids"].append(str(properties.get("created_from")))
        cluster["reasons"].extend(reason_values)
        cluster["structures"].append(pattern_structure)
        if edge_review_state == "pending":
            cluster["review_state"] = "pending"
            cluster["status"] = EdgeStatus.PROPOSED.value
        cluster["review_anomaly"].extend(edge_review_anomaly)
        if edge_historical_review_state and not cluster.get("historical_review_state"):
            cluster["historical_review_state"] = edge_historical_review_state
        if properties.get("evidence_review_status") == "needs_review":
            cluster["evidence_review_status"] = "needs_review"
            review_reason = str(properties.get("evidence_review_reason") or "").strip()
            if review_reason:
                cluster["evidence_review_reasons"].append(review_reason)
            raw_review_ids = properties.get("evidence_review_event_ids")
            if isinstance(raw_review_ids, list):
                cluster["evidence_review_event_ids"].extend(str(item) for item in raw_review_ids)
            else:
                cluster["evidence_review_event_ids"].extend(
                    [edge.source_id, edge.target_id]
                )
        if properties.get("previously_rejected"):
            cluster["previously_rejected"] = True
        reconsideration_reason = str(properties.get("reconsideration_reason") or "").strip()
        if reconsideration_reason:
            cluster["reconsideration_reasons"].append(reconsideration_reason)
        raw_reconsideration_ids = properties.get("reconsideration_event_ids")
        if isinstance(raw_reconsideration_ids, list):
            cluster["reconsideration_event_ids"].extend(
                str(item) for item in raw_reconsideration_ids
            )
        raw_rejection_history = properties.get("previous_rejection_history")
        if isinstance(raw_rejection_history, list):
            cluster["previous_rejection_history"].extend(
                item for item in raw_rejection_history if isinstance(item, dict)
            )
        if edge.status == EdgeStatus.PROPOSED:
            cluster["status"] = EdgeStatus.PROPOSED.value
        if properties.get("created_from") and not cluster.get("created_from"):
            cluster["created_from"] = properties.get("created_from")
        score = properties.get("score")
        if isinstance(score, (int, float)):
            cluster["scores"].append(float(score))
        elif edge.confidence is not None:
            cluster["scores"].append(round(edge.confidence * 10, 2))
        weighted_score = properties.get("weighted_score")
        if isinstance(weighted_score, (int, float)):
            cluster["weighted_scores"].append(float(weighted_score))
        if edge.confidence is not None:
            cluster["confidences"].append(float(edge.confidence))

    result: list[dict[str, Any]] = []
    for cluster in _merge_semantic_pattern_clusters(list(clusters.values())):
        event_ids = _unique_texts(cluster["event_ids"])
        events = sorted(
            [event_by_id[event_id] for event_id in event_ids],
            key=_event_timeline_sort_key,
        )
        if len(events) < 2:
            continue
        pair_edges = _cluster_pair_edges(events)
        structure = _merge_pattern_structures(cluster["structures"])
        display_payload = _pattern_display_payload(structure)
        scores = cluster["scores"]
        weighted_scores = cluster["weighted_scores"]
        confidence = cluster_confidence(
            event_count=len(events),
            edge_confidences=cluster["confidences"],
            event_confidences=[event.confidence or 0.5 for event in events],
        )
        result.append(
            {
                "id": cluster["id"],
                "pattern_key": cluster["pattern_key"],
                "merged_pattern_keys": _unique_texts(cluster.get("pattern_keys", []))[:12],
                "status": (
                    EdgeStatus.PROPOSED.value
                    if cluster.get("review_state") == "pending"
                    else cluster["status"]
                ),
                "status_label": _status_label(
                    EdgeStatus.PROPOSED.value
                    if cluster.get("review_state") == "pending"
                    else cluster["status"]
                ),
                "review_state": cluster.get("review_state", "confirmed"),
                "review_status_label": _status_label(
                    cluster.get("review_state", "confirmed")
                ),
                "review_anomaly": list(dict.fromkeys(cluster.get("review_anomaly", []))),
                "historical_review_state": cluster.get("historical_review_state"),
                "created_from": cluster.get("created_from"),
                "created_from_ids": _unique_texts(cluster.get("created_from_ids", []))[:12],
                "edge_ids": _unique_texts(cluster["edge_ids"]),
                "event_ids": [event.id for event in events],
                "events": [_cluster_event_summary(event) for event in events],
                "event_count": len(events),
                "score": round(max(scores), 2) if scores else None,
                "avg_score": round(sum(scores) / len(scores), 2) if scores else None,
                "weighted_score": round(max(weighted_scores), 2) if weighted_scores else None,
                "avg_weighted_score": round(sum(weighted_scores) / len(weighted_scores), 2) if weighted_scores else None,
                "confidence": confidence,
                "evidence_review_status": cluster.get("evidence_review_status", "current"),
                "evidence_review_reason": (
                    _unique_texts(cluster.get("evidence_review_reasons", []))[:4][0]
                    if cluster.get("evidence_review_reasons")
                    else None
                ),
                "evidence_review_event_ids": _unique_texts(
                    cluster.get("evidence_review_event_ids", [])
                ),
                "previously_rejected": bool(cluster.get("previously_rejected", False)),
                "reconsideration_reason": (
                    _unique_texts(cluster.get("reconsideration_reasons", []))[:4][0]
                    if cluster.get("reconsideration_reasons")
                    else None
                ),
                "reconsideration_event_ids": _unique_texts(
                    cluster.get("reconsideration_event_ids", [])
                ),
                "previous_rejection_history": cluster.get("previous_rejection_history", [])[:8],
                "schema_keys": structure.get("schema_keys") or [],
                "mode_keys": structure.get("mode_keys") or [],
                "coping_styles": structure.get("coping_styles") or [],
                **display_payload,
                "pattern_structure": structure,
                "reasons": _unique_texts(cluster["reasons"])[:8],
                "pair_edges": pair_edges,
            }
        )
    result.sort(
        key=lambda item: (
            item["status"] == EdgeStatus.PROPOSED.value,
            item.get("confidence") or 0,
            item.get("weighted_score") or 0,
            item.get("score") or 0,
            item["event_count"],
        ),
        reverse=True,
    )
    return result

def _cluster_event_summary(event: EventMemory) -> dict[str, Any]:
    return {
        "id": event.id,
        "label": _event_label(event),
        "time": _node_time(event),
        "summary": event.summary,
        "emotion_basic": event.emotion_basic[:5],
        "status": event.status.value,
        "payload": _serialize(event),
    }

def _cluster_pair_edges(events: list[EventMemory]) -> list[dict[str, Any]]:
    pairs: list[dict[str, Any]] = []
    capped_events = events[:10]
    for left_index, left in enumerate(capped_events):
        for right in capped_events[left_index + 1 :]:
            score, reasons, pattern_structure = _event_similarity_score(left, right)
            dimensions, details = _pair_dimensions(reasons, pattern_structure)
            if not dimensions:
                continue
            metrics = event_similarity_metrics(
                left,
                right,
                raw_score=score,
                pattern_structure=pattern_structure,
                canonical_signal_values=_canonical_signal_values,
            )
            pairs.append(
                {
                    "id": f"{left.id}:{right.id}",
                    "source_id": left.id,
                    "target_id": right.id,
                    "source_label": _event_label(left),
                    "target_label": _event_label(right),
                    "score": score,
                    "raw_score": metrics["raw_score"],
                    "weighted_score": metrics["weighted_score"],
                    "confidence": metrics["confidence"],
                    "dimensions": dimensions,
                    "details": details,
                    "reasons": reasons,
                }
            )
    pairs.sort(key=lambda item: (item["score"], len(item["dimensions"])), reverse=True)
    return pairs[:28]

def _pair_dimensions(
    reasons: list[str],
    pattern_structure: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    dimensions: list[str] = []
    details: dict[str, Any] = {}
    dimension_map = [
        ("trigger_context", "trigger_context"),
        ("schema_keys", "schema"),
        ("mode_keys", "mode"),
        ("coping_styles", "coping_style"),
        ("external_behavior", "behavior"),
        ("outcome", "outcome"),
    ]
    for key, dimension in dimension_map:
        value = pattern_structure.get(key)
        if isinstance(value, list):
            if value:
                dimensions.append(dimension)
                details[dimension] = value
        elif value:
            dimensions.append(dimension)
            details[dimension] = value
    for reason in reasons:
        if reason.startswith("相似情绪"):
            dimensions.append("emotion")
            details.setdefault("emotion", reason)
        if reason.startswith("想法表达"):
            dimensions.append("thoughts")
            details.setdefault("thoughts", reason)
    return _unique_texts(dimensions), details

def _graph_node(
    node: Any,
    *,
    source_completeness: dict[str, Any] | None = None,
    archive_extraction_status: str | None = None,
) -> dict[str, Any]:
    payload = _serialize(node)
    if isinstance(node, EventMemory):
        if _is_source_archive(node):
            payload.update(
                {
                    "archive_kind": _source_archive_kind(node),
                    "archive_identity": _source_archive_identity(node),
                    "review_status": _source_archive_review_status(node),
                }
            )
            label = f"原始档案 · {node.title or node.summary[:36] or (node.fact.what or '')[:36] or '未命名档案'}"
        else:
            label = node.title or node.summary[:36] or "未命名事件"
        detail = node.summary
    elif isinstance(node, DialogueInsight):
        label = "候选洞察"
        detail = node.content
    elif isinstance(node, AnswerMemory):
        label = node.answer_contents[:36] or "回答记忆"
        detail = node.evidence_text
    elif isinstance(node, BasicFactMemory):
        label = f"{node.field}：{node.value}"[:60]
        detail = node.evidence_text
    else:
        label = (
            getattr(node, "canonical_name", None)
            or getattr(node, "pattern_name", None)
            or getattr(node, "name", None)
            or node.memory_type.value
        )
        detail = getattr(node, "impact_notes", None) or ""
    payload_fields: dict[str, Any] = {}
    if isinstance(node, PatternBeliefMemory):
        payload_fields = {
            "evidence_review_status": node.evidence_review_status,
            "evidence_review_reason": node.evidence_review_reason,
            "evidence_review_event_ids": node.evidence_review_event_ids,
        }
    completeness = source_completeness or _default_source_completeness(node)
    expand_targets = {
        "incoming": [],
        "outgoing": [],
        "upstream": [],
        "downstream": [],
    }
    archive_fields = (
        {
            "archive_kind": payload.get("archive_kind"),
            "archive_identity": payload.get("archive_identity"),
            "review_status": payload.get("review_status"),
            "archive_review_status": payload.get("review_status"),
            "extraction_status": archive_extraction_status,
        }
        if isinstance(node, EventMemory) and _is_source_archive(node)
        else {}
    )
    if archive_extraction_status and isinstance(node, EventMemory) and _is_source_archive(node):
        payload["extraction_status"] = archive_extraction_status
    return {
        "id": node.id,
        "type": node.memory_type.value,
        "label": label,
        "detail": detail,
        "status": str(getattr(node, "status", "active")),
        "status_label": _status_label(str(getattr(node, "status", "active"))),
        "sensitivity": node.sensitivity.value,
        "created_at": node.created_at.isoformat(),
        "time": _node_time(node),
        "layer": _node_layer(node),
        "layer_label": _node_layer_label(node),
        **_graph_contract_fields(payload),
        "source_complete": completeness["complete"],
        "source_incomplete": not completeness["complete"],
        "source_completeness": completeness,
        "source_incomplete_reasons": completeness["reasons"],
        "expandable": False,
        "expand_targets": expand_targets,
        **archive_fields,
        "cluster_keys": _cluster_keys(node),
        "evidence_summary": _evidence_summary(node),
        **payload_fields,
        "payload": payload,
    }


def _pattern_resource_edge_for_graph(
    edge: Edge,
    user_id: str,
    repository: Any,
) -> Edge:
    """Project stale pattern/resource evidence before graph serialization.

    Relation detail endpoints use the same lifecycle rule.  Keeping this
    small, read-only projection in the graph workflow closes the other path
    by which a legacy or directly edited edge could otherwise remain visibly
    ``confirmed`` after an endpoint or evidence version changed.
    """

    if edge.edge_type != EdgeType.PATTERN_RESOURCE:
        return edge
    if edge.status in {EdgeStatus.REJECTED, EdgeStatus.RETIRED}:
        return edge
    pattern = repository.get_memory(edge.source_id)
    resource = repository.get_memory(edge.target_id)
    properties = dict(edge.properties or {})
    if (
        isinstance(pattern, PatternBeliefMemory)
        and pattern.status == PatternStatus.RETIRED
    ) or (
        isinstance(resource, ResourceMemory)
        and resource.status == ResourceStatus.RETIRED
    ):
        properties.update(
            {
                "user_confirmed": False,
                "evidence_review_status": "current",
                "retired_reason": properties.get("retired_reason")
                or "endpoint_retired",
            }
        )
        return edge.model_copy(
            update={"status": EdgeStatus.RETIRED, "properties": properties}
        )

    item_values = properties.get("evidence_items")
    items = [item for item in item_values if isinstance(item, dict)] if isinstance(item_values, list) else []
    event_ids = properties.get("evidence_event_ids")
    event_ids = list(event_ids) if isinstance(event_ids, list) else []
    versions = properties.get("event_versions")
    versions = dict(versions) if isinstance(versions, dict) else {}
    for item in items:
        for event_id in item.get("evidence_event_ids", []):
            if str(event_id).strip() and str(event_id) not in event_ids:
                event_ids.append(str(event_id))
        item_versions = item.get("event_versions")
        if isinstance(item_versions, dict):
            for event_id, version in item_versions.items():
                versions.setdefault(str(event_id), str(version))

    stale_reason: str | None = None
    stale_id = ""
    for event_id in event_ids:
        event = repository.get_memory(str(event_id))
        if not (
            isinstance(event, EventMemory)
            and event.user_id == user_id
            and not _is_source_archive(event)
            and is_timeline_event(event)
            and evaluate(
                event,
                EligibilityPurpose.PROMOTE,
                user_id=user_id,
                repository=repository,
            ).eligible
        ):
            stale_id = str(event_id)
            stale_reason = "event_evidence_changed"
            break
        expected = str(versions.get(str(event_id)) or "").strip()
        if expected and expected != event.updated_at.isoformat():
            stale_id = str(event_id)
            stale_reason = "event_evidence_changed"
            break

    expected_pattern_version = str(
        properties.get("pattern_version")
        or (items[-1].get("pattern_version") if items else "")
        or ""
    ).strip()
    expected_resource_version = str(
        properties.get("resource_version")
        or (items[-1].get("resource_version") if items else "")
        or ""
    ).strip()
    if (
        not stale_reason
        and isinstance(pattern, PatternBeliefMemory)
        and expected_pattern_version
        and expected_pattern_version != pattern.updated_at.isoformat()
    ):
        stale_id = edge.source_id
        stale_reason = "pattern_version_changed"
    if (
        not stale_reason
        and isinstance(resource, ResourceMemory)
        and expected_resource_version
        and expected_resource_version != resource.updated_at.isoformat()
    ):
        stale_id = edge.target_id
        stale_reason = "resource_version_changed"
    if not stale_reason:
        return edge

    review_ids = properties.get("evidence_review_event_ids")
    review_ids = list(review_ids) if isinstance(review_ids, list) else []
    if stale_reason == "event_evidence_changed" and stale_id:
        review_ids.append(stale_id)
    properties.update(
        {
            "evidence_review_status": "needs_review",
            "evidence_review_reason": stale_reason,
            "evidence_review_event_ids": list(dict.fromkeys(review_ids)),
            "user_confirmed": False,
        }
    )
    if isinstance(item_values, list):
        properties["evidence_items"] = [
            {
                **item,
                "status": "proposed",
                "evidence_review_status": "needs_review",
                "evidence_review_reason": stale_reason,
            }
            if isinstance(item, dict)
            else item
            for item in item_values
        ]
    return edge.model_copy(
        update={"status": EdgeStatus.PROPOSED, "properties": properties}
    )


def _graph_edge(
    edge: Edge,
    *,
    source_node: Any | None = None,
    target_node: Any | None = None,
) -> dict[str, Any]:
    payload = _serialize(edge)
    properties = edge.properties or {}
    stale = bool(properties.get("_projection_stale"))
    needs_review = properties.get("evidence_review_status") == "needs_review"
    if stale and isinstance(payload.get("properties"), dict):
        payload["properties"].pop("_projection_stale", None)
    edge_type_value = (
        edge.edge_type.value
        if isinstance(edge.edge_type, EdgeType)
        else str(edge.edge_type)
    )
    status_value = (
        edge.status.value
        if isinstance(edge.status, EdgeStatus)
        else str(edge.status)
    )
    review_state_value = str(payload.get("review_state") or status_value)
    pattern_structure = properties.get("pattern_structure")
    display_payload = (
        _pattern_display_payload(pattern_structure)
        if edge_type_value == EdgeType.SAME_PATTERN.value and isinstance(pattern_structure, dict)
        else {}
    )
    payload.update(
        {
            "edge_type": edge_type_value,
            **_graph_contract_fields(payload),
            # ``status`` remains the physical lifecycle value for audit and
            # maintenance.  The user-facing label follows the effective
            # review state so a legacy confirmed row with missing contract
            # fields cannot look like a newly confirmed fact.
            "effective_state": "stale" if stale else "needs_review" if needs_review else "current",
            "status_label": "证据待核对" if needs_review else "关联已失效" if stale else _status_label(review_state_value),
            "review_status_label": "证据待核对" if needs_review else "关联已失效" if stale else _status_label(review_state_value),
            "historical_status_label": _status_label(status_value),
            "created_from": properties.get("created_from"),
            "similarity_note": properties.get("similarity_note"),
            "pattern_structure": pattern_structure,
            "display_title": properties.get("display_title") or display_payload.get("display_title"),
            "display_summary": properties.get("display_summary") or display_payload.get("display_summary"),
            "evidence_labels": properties.get("evidence_labels") or display_payload.get("evidence_labels") or [],
            "evidence": properties.get("evidence") or properties.get("reasons") or [],
            "evidence_event_ids": properties.get("evidence_event_ids") or [],
            "evidence_review_status": properties.get("evidence_review_status"),
            "evidence_review_reason": properties.get("evidence_review_reason"),
            "evidence_review_event_ids": properties.get("evidence_review_event_ids") or [],
        }
    )
    rule = EDGE_CONTRACT_RULES.get(edge.edge_type)
    direction = list(rule.direction) if rule is not None else []
    payload.update(
        {
            "direction": direction[0] if len(direction) == 1 else direction,
            "direction_options": direction,
            "canonical_direction": direction[0] if len(direction) == 1 else direction,
            "canonical_source_type": (
                source_node.memory_type.value
                if source_node is not None and hasattr(source_node.memory_type, "value")
                else getattr(source_node, "memory_type", None)
            ),
            "canonical_target_type": (
                target_node.memory_type.value
                if target_node is not None and hasattr(target_node.memory_type, "value")
                else getattr(target_node, "memory_type", None)
            ),
            "writable": bool(rule.writable) if rule is not None else False,
            "reserved_write": bool(rule is not None and not rule.writable),
            "is_reserved": bool(rule is not None and not rule.writable),
            "reserved_write_reason": (
                "保留禁写边：当前仅允许兼容读取和审计"
                if rule is not None and not rule.writable
                else None
            ),
        }
    )
    if edge_type_value == EdgeType.PATTERN_RESOURCE.value:
        # Keep relation evidence at the graph envelope as well as inside the
        # generic properties object so thin clients can render a selected
        # relationship without knowing storage internals.
        payload.update(
            {
                "relation_id": properties.get("relation_id"),
                "relationship_evidence": properties.get("relationship_evidence"),
                "applicability_conditions": properties.get("applicability_conditions"),
                "pattern_version": properties.get("pattern_version"),
                "resource_version": properties.get("resource_version"),
                "review_record_id": properties.get("review_record_id"),
                "review_action": properties.get("review_action"),
                "event_versions": properties.get("event_versions") or {},
                "review_history": properties.get("review_history") or [],
                "revisions": properties.get("revisions") or [],
            }
        )
    return payload

def _node_layer(node: Any) -> str:
    if isinstance(node, EventMemory):
        return "source_archive" if _is_source_archive(node) else "event"
    if isinstance(node, DialogueInsight):
        return "insight_confirmed" if node.status == DialogueInsightStatus.PROMOTED else "insight_candidate"
    if isinstance(node, PatternBeliefMemory):
        return "pattern"
    if isinstance(node, PersonMemory):
        return "person"
    if isinstance(node, ResourceMemory):
        return "resource"
    if isinstance(node, AnswerMemory):
        return "answer"
    if isinstance(node, UserDynamicsProfile):
        return "profile"
    return "other"


def _node_layer_label(node: Any) -> str:
    """Return a stable user-facing label for the graph's memory layer."""

    payload = _serialize(node)
    memory_layer = payload.get("memory_layer")
    labels = {
        "source_archive": "原始档案",
        "L1": "L1 事件 / 候选",
        "L2": "L2 长期记忆",
        "L3": "L3 用户画像",
        "edge": "关系边",
    }
    return labels.get(str(memory_layer), str(memory_layer or _node_layer(node)))


def _graph_contract_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Expose the shared review contract at the graph envelope level."""

    return {
        "memory_layer": payload.get("memory_layer"),
        "memory_role": payload.get("memory_role"),
        "review_state": payload.get("review_state"),
        "review_anomaly": payload.get("review_anomaly", []),
    }

def _node_time(node: Any) -> str | None:
    if isinstance(node, EventMemory) and node.occurred_at:
        return node.occurred_at.isoformat()
    return getattr(node, "created_at", None).isoformat() if getattr(node, "created_at", None) else None

def _cluster_keys(node: Any) -> list[str]:
    if not isinstance(node, EventMemory):
        if isinstance(node, DialogueInsight):
            return [node.payload_kind.value, node.status.value]
        return []
    keys: list[str] = []
    keys.extend(f"emotion:{item}" for item in node.emotion_basic[:4])
    keys.extend(f"schema:{item}" for item in sorted(_signal_values(node.schema_signals, "schema"))[:4])
    keys.extend(f"mode:{item}" for item in sorted(_signal_values(node.schema_mode_signals, "mode"))[:4])
    return keys

def _evidence_summary(node: Any) -> str:
    if isinstance(node, EventMemory):
        parts = []
        if node.emotion_basic:
            parts.append(f"情绪：{'、'.join(node.emotion_basic[:3])}")
        if node.thoughts:
            parts.append(f"想法：{_truncate(node.thoughts, 60)}")
        schemas = sorted(_signal_values(node.schema_signals, "schema"))
        modes = sorted(_signal_values(node.schema_mode_signals, "mode"))
        if schemas:
            parts.append(f"图式线索：{'、'.join(schemas[:3])}")
        if modes:
            parts.append(f"模式状态：{'、'.join(modes[:3])}")
        return "；".join(parts)
    if isinstance(node, DialogueInsight):
        return _truncate(node.content, 120)
    if isinstance(node, AnswerMemory):
        return _truncate(node.evidence_text, 120)
    return ""

def _status_label(value: str) -> str:
    return {
        "active": "已写入",
        "revised": "已修订",
        "needs_review": "需要复核",
        "pending": "待确认",
        "editing": "编辑中",
        "promoted": "已确认",
        "discarded": "已丢弃",
        "proposed": "候选",
        "confirmed": "已确认",
        "rejected": "已拒绝",
        "retired": "已停用",
        "ignored": "不重要",
    }.get(value, value)

def _truncate(value: str, maximum: int) -> str:
    return value.strip()[:maximum]


# These are the graph policy utilities still needed by the compatibility
# façade while the older pattern proposal route is migrated behind
# ``GraphWorkflow``. They are public so adapters do not import implementation
# details by convention.
canonical_emotion_values = _canonical_emotion_values
canonical_signal_values = _canonical_signal_values
canonicalize_value = _canonicalize_value
event_label = _event_label
event_similarity_score = _event_similarity_score
is_graph_visible = _is_graph_visible
is_person_edge_visible_to_user = _is_person_edge_visible_to_user
merge_pattern_structures = _merge_pattern_structures
pattern_cluster_group_key = _pattern_cluster_group_key
pattern_display_payload = _pattern_display_payload
pattern_key = _pattern_key
