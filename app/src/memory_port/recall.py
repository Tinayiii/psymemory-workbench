"""Local eligibility-first recall for the Personal Memory Port."""

from __future__ import annotations

from dataclasses import dataclass
from collections import deque
from datetime import date
import json
import re
from typing import Literal

from ..enums import EdgeType, MemoryType
from ..models import (
    AnswerMemory,
    BasicFactMemory,
    DialogueInsight,
    EventMemory,
    PatternBeliefMemory,
    PersonMemory,
    ResourceMemory,
    emotion_chain_review_key,
)
from ..promotion import PromotionRepository
from ..edge_contract import retrieval_edge_current
from .disclosure import (
    Candidate,
    DisclosurePolicy,
    DisclosureService,
    GRANT_KEYS,
    memory_kind,
)
from .storage import PortDenied, database

Focus = Literal[
    "auto", "event", "person", "answer", "resource", "pattern", "insight", "basic_fact"
]
SCORER_VERSION = "port-pattern-event-v1"
PATTERN_EVENT_THRESHOLD = 0.70
SINGLE_VALUE_BASIC_FIELDS = {
    '姓名': 'name',
    '昵称': 'nickname',
    '称呼': 'nickname',
    '职业': 'occupation',
    '当前职业': 'occupation',
    '现职': 'occupation',
}
BASIC_ATTRIBUTE_TERMS = {
    'name': ('姓名', '名字'),
    'nickname': ('昵称', '称呼'),
    'occupation': ('职业', '工作', '现职'),
}


@dataclass(frozen=True)
class RankedCandidate:
    score: float
    candidate: Candidate
    kind: str


class _CachedRepository:
    """Request-local reads; final disclosure still revalidates against SQLite."""

    def __init__(self, repository, memories):
        self._repository = repository
        self.connection = repository.connection
        self._memories = list(memories)
        self._by_id = {item.id: item for item in self._memories}
        user_id = self._memories[0].user_id if self._memories else ""
        self._retired = repository.list_lifecycle_retired(user_id)
        self._derived_event_ids = repository.list_source_extraction_event_ids(user_id)
        self._source_projections = {}
        self._privacy_flags = {}

    def get_memory(self, identity):
        return self._by_id.get(identity)

    def list_memories(self, user_id, memory_type=None):
        values = [item for item in self._memories if item.user_id == user_id]
        if memory_type is not None:
            values = [item for item in values if item.memory_type == memory_type]
        return values

    def is_lifecycle_retired(self, user_id, entity_kind, entity_id, **kwargs):
        return (str(entity_kind), str(entity_id)) in self._retired

    def event_source_projection(self, user_id, event_id):
        key = (user_id, event_id)
        if key not in self._source_projections:
            self._source_projections[key] = (
                self._repository.event_source_projection(user_id, event_id)
                if event_id in self._derived_event_ids else {
                    "source_currency": "current",
                    "source_extraction_version_id": None,
                    "source_archive_id": None,
                    "reconciliation": None,
                }
            )
        return dict(self._source_projections[key])

    def event_source_currency(self, user_id, event_id):
        return self.event_source_projection(user_id, event_id)["source_currency"]

    def forbid_person_name_outbound(self, user_id):
        if user_id not in self._privacy_flags:
            self._privacy_flags[user_id] = bool(
                self._repository.store.privacy_settings(user_id).forbid_person_name_outbound
            )
        return self._privacy_flags[user_id]

    def __getattr__(self, name):
        return getattr(self._repository, name)


class RecallService:
    def __init__(self, authorization, context):
        self.authorization = authorization
        self.context = context
        self.disclosure = DisclosureService(
            authorization,
            scorer=pattern_event_score,
            scorer_version=SCORER_VERSION,
        )

    def search(
        self,
        query: str,
        *,
        focus: Focus = "auto",
        limit: int = 5,
        context_summary: str | None = None,
        retrieval_mode: str = "auto",
        max_hops: int = 2,
        time_from: str | None = None,
        time_to: str | None = None,
    ) -> dict:
        query = str(query or "").strip()
        if not query or len(query) > 2000:
            raise PortDenied("invalid_request")
        if focus not in {
            "auto",
            "event",
            "person",
            "answer",
            "resource",
            "pattern",
            "insight",
            "basic_fact",
        }:
            raise PortDenied("invalid_request")
        if type(limit) is not int or not 1 <= limit <= 5:
            raise PortDenied("invalid_request")
        if retrieval_mode not in {"auto", "direct", "related"} or type(max_hops) is not int or not 1 <= max_hops <= 4:
            raise PortDenied("invalid_request")
        try:
            lower = date.fromisoformat(time_from) if time_from else None
            upper = date.fromisoformat(time_to) if time_to else None
        except (TypeError, ValueError):
            raise PortDenied("invalid_request") from None
        if lower and upper and lower > upper:
            raise PortDenied("invalid_request")
        context_summary = str(context_summary or "").strip()
        if len(context_summary) > 1000:
            raise PortDenied("invalid_request")

        authorization = self.authorization.authorize(self.context)
        store = self.disclosure.resolver.resolve(self.context.scope)
        with database(self.context.scope.handle.database_path) as connection:
            source_repository = PromotionRepository(store, connection)
            memories = source_repository.list_memories(self.context.scope.user_id)
            repository = _CachedRepository(source_repository, memories)
            redaction_names = DisclosurePolicy(
                repository, authorization, self.context.scope.user_id
            )._names()
            primary = self._rank_primary(
                repository,
                authorization,
                memories,
                query,
                context_summary,
                focus,
                redaction_names,
            )
            candidates = (
                [item.candidate for item in primary[:limit]]
                if retrieval_mode == "direct"
                else self._expand(
                    repository, authorization, memories, primary, query,
                    limit, redaction_names,
                )
            )
            candidates = [candidate for candidate in candidates if _date_allowed(
                repository.get_memory(candidate.memory_id), lower, upper
            )]
            graph_reason = None
            if retrieval_mode != "direct":
                seeds = primary if focus == "auto" else self._rank_primary(
                    repository, authorization, memories, query, context_summary,
                    "auto", redaction_names,
                )
                related, graph_reason = self._related(
                    repository, authorization, seeds[:8], query, focus,
                    max_hops, lower, upper, redaction_names,
                )
                existing = {item.memory_id for item in candidates}
                if retrieval_mode == "related":
                    candidates = candidates[:1]
                    existing = {item.memory_id for item in candidates}
                new_related = [item for item in related if item.memory_id not in existing]
                if retrieval_mode == "auto" and len(candidates) >= limit and limit > 1 and new_related:
                    candidates = candidates[:limit - 1] + new_related[:1] + candidates[limit - 1:] + new_related[1:]
                else:
                    candidates.extend(new_related)

        output: list[bytes] = []
        prepared = self.disclosure.prepare_disclosure(
            self.context,
            candidates[:limit],
            action="memory_search",
            summary=True,
        )
        self.disclosure.finalize_disclosure(prepared, output.append)
        result = json.loads(output[0])
        if graph_reason:
            result['truncated'] = True
            result['truncation_reason'] = graph_reason
            result['continuation_hint'] = {'suggestion': '缩小人物、时间或主题范围后重试'}
        elif len(candidates) > limit:
            result['truncated'] = True
            result['truncation_reason'] = 'result_budget'
        return result

    def get_evidence(self, evidence_ref: str) -> dict:
        evidence_ref = str(evidence_ref or "").strip()
        if not evidence_ref or len(evidence_ref) > 256:
            raise PortDenied("invalid_request")
        output: list[bytes] = []
        prepared = self.disclosure.get_evidence(self.context, evidence_ref)
        self.disclosure.finalize_disclosure(prepared, output.append)
        return json.loads(output[0])

    def close(self):
        self.disclosure.close()

    def _rank_primary(
        self,
        repository,
        authorization,
        memories,
        query,
        context_summary,
        focus,
        redaction_names,
    ):
        requested = query if not context_summary else f"{query} {context_summary}"
        allowed = _focus_types(focus)
        ranked: list[RankedCandidate] = []
        eligible_people: list[PersonMemory] = []
        eligible_basic: dict[tuple[str, str], list[BasicFactMemory]] = {}
        for node in memories:
            kind = memory_kind(node)
            if kind is None or kind not in allowed:
                continue
            policy = DisclosurePolicy(
                repository,
                authorization,
                self.context.scope.user_id,
                scorer=pattern_event_score,
                redaction_names=redaction_names,
                record_versions=False,
            )
            try:
                policy.eligible(node.id)
            except PortDenied:
                continue
            if authorization["grants"].get(GRANT_KEYS[kind], False) in (False, "off"):
                continue
            basic_key = _single_value_basic_key(node)
            if basic_key:
                eligible_basic.setdefault(basic_key, []).append(node)
            if isinstance(node, PersonMemory):
                eligible_people.append(node)
            score = _match_score(requested, _search_text(node))
            if isinstance(node, PersonMemory) and _person_names_in_query(query, _person_names(node)):
                score = 2.0
            if score > 0:
                ranked.append(
                    RankedCandidate(
                        score,
                        Candidate(
                            node.id,
                            match_reason="query_match",
                            source_note="confirmed_memory",
                        ),
                        kind,
                    )
                )

        ambiguous = _ambiguous_people(query, eligible_people)
        # Unresolved names remain useful as event-scoped mentions. They never
        # silently create or merge a stable PersonMemory identity.
        if 'person' in allowed and authorization['grants'].get('people', False):
            from ..dsh_publication import publication_for
            matched_event_ids = set()
            for node in memories:
                if not isinstance(node, EventMemory) or not node.fact.who or not publication_for(repository, node):
                    continue
                matched_names = _person_names_in_query(query, node.fact.who)
                if not matched_names:
                    continue
                candidate = Candidate(node.id, source_note='model_organized',
                                      projection='person_mentions', query_person_names=matched_names)
                policy = DisclosurePolicy(repository, authorization, self.context.scope.user_id,
                    redaction_names=redaction_names, record_versions=False)
                try:
                    policy.project(candidate)
                except PortDenied:
                    continue
                matched_event_ids.add(node.id)
                ranked.append(RankedCandidate(1.0, candidate, 'person'))
            ranked = [item for item in ranked
                      if not (item.kind == 'event' and item.candidate.memory_id in matched_event_ids)]
        if ambiguous:
            ranked = [
                item
                for item in ranked
                if not (item.kind == "person" and item.candidate.memory_id in ambiguous)
            ]
            if focus == "person":
                return []
        if focus in {'auto', 'basic_fact'} and not _historical_basic_query(query):
            by_id = {item.candidate.memory_id: item for item in ranked}
            for group in eligible_basic.values():
                if not _basic_attribute_query(query, group[0]):
                    continue
                query_text = _normalize(query)
                if any(_normalize(node.value) in query_text for node in group if node.value):
                    continue
                current = [node for node in group if node.temporal_scope == 'current']
                if not current:
                    continue
                latest = max(current, key=lambda node: (node.created_at, node.id))
                matched = [by_id[node.id] for node in group if node.id in by_id]
                if not matched or len(matched) == 1 and matched[0].candidate.memory_id == latest.id:
                    continue
                score = max(item.score for item in matched) + .0001
                candidate = Candidate(latest.id, match_reason='newer_same_attribute', source_note='model_organized')
                promoted = RankedCandidate(score, candidate, 'basic_fact')
                if latest.id in by_id:
                    ranked.remove(by_id[latest.id])
                ranked.append(promoted)
        created_order = {node.id: node.created_at.timestamp() for node in memories}
        ranked.sort(
            key=lambda item: (item.score, created_order.get(item.candidate.memory_id, 0), item.candidate.memory_id),
            reverse=True,
        )
        return ranked
    def _expand(
        self,
        repository,
        authorization,
        memories,
        primary,
        query,
        limit,
        redaction_names,
    ):
        if not primary:
            return []
        by_id = {item.id: item for item in memories}
        result: list[Candidate] = []
        for ranked in primary:
            if len(result) >= limit:
                break
            result.append(ranked.candidate)
            parent = by_id.get(ranked.candidate.memory_id)
            if isinstance(parent, PersonMemory):
                event_ids = _person_event_ids(repository, parent)
            elif isinstance(parent, PatternBeliefMemory):
                event_ids = list(parent.evidence_event_ids)
            else:
                event_ids = []
            expansions: list[tuple[float, Candidate]] = []
            for event_id in event_ids:
                event = by_id.get(event_id)
                if not isinstance(event, EventMemory):
                    continue
                candidate = Candidate(
                    event.id,
                    parent.id,
                    match_reason=(
                        "confirmed_person_relation"
                        if isinstance(parent, PersonMemory)
                        else "confirmed_pattern_relation"
                    ),
                    source_note="confirmed_related_event",
                )
                policy = DisclosurePolicy(
                    repository,
                    authorization,
                    self.context.scope.user_id,
                    scorer=pattern_event_score,
                    redaction_names=redaction_names,
                )
                try:
                    policy.project(candidate)
                except PortDenied:
                    continue
                score = _match_score(query, _search_text(event))
                expansions.append((score, candidate))
            expansions.sort(key=lambda item: (item[0], item[1].memory_id), reverse=True)
            result.extend(
                candidate for _, candidate in expansions[: min(3, limit - len(result))]
            )
        return result[:limit]

    def _related(self, repository, authorization, seeds, query, focus, max_hops, lower, upper, redaction_names):
        target_types = _focus_types(focus)
        earliest_requested = any(word in query for word in ('早年', '最早', '童年', '小时候', '很久前'))
        user_id = self.context.scope.user_id
        visited = set()
        queue = deque()
        for seed in seeds:
            if seed.candidate.projection is None and seed.candidate.memory_id not in visited:
                visited.add(seed.candidate.memory_id)
                queue.append((seed.candidate.memory_id, (), seed.score, seed.candidate.memory_id))
        seed_ids = set(visited)
        results = []
        read_edges = 0
        reason = None
        while queue:
            identity, path, seed_score, origin_id = queue.popleft()
            if len(path) >= max_hops:
                continue
            if read_edges >= 500:
                reason = 'edge_budget'
                break
            edges, clipped, read_count = repository.adjacent_confirmed_edges(
                user_id, identity, limit=12, lower=lower, upper=upper,
                scan_budget=max(1, min(120, 500-read_edges)))
            read_edges += read_count
            if clipped:
                reason = reason or 'edge_budget'
            for edge in edges:
                if not retrieval_edge_current(edge, repository.get_memory, repository.store_version_id):
                    continue
                neighbor_id = edge.target_id if edge.source_id == identity else edge.source_id
                seed_target = neighbor_id in seed_ids and neighbor_id != origin_id
                if neighbor_id in visited and not seed_target:
                    continue
                neighbor = repository.get_memory(neighbor_id)
                if neighbor is None or not _date_allowed(neighbor, lower, upper):
                    continue
                step = (edge.id, identity, neighbor_id)
                candidate = Candidate(neighbor_id, match_reason='graph_path',
                                      source_note='confirmed_relation', graph_path=path + (step,))
                policy = DisclosurePolicy(repository, authorization, user_id,
                                          scorer=pattern_event_score,
                                          redaction_names=redaction_names,
                                          record_versions=False)
                try:
                    policy.project(candidate)
                except PortDenied:
                    continue
                if not seed_target:
                    visited.add(neighbor_id)
                if memory_kind(neighbor) in target_types:
                    score = seed_score * .55 + _match_score(query, _search_text(neighbor)) * .30 + .15 / len(candidate.graph_path)
                    if earliest_requested and isinstance(neighbor, EventMemory) and neighbor.occurred_at:
                        score += .3 * min(1, max(0, date.today().year-neighbor.occurred_at.year) / 20)
                    results.append((score, candidate))
                if len(visited) >= 120:
                    reason = 'node_budget'
                    break
                if not seed_target:
                    queue.append((neighbor_id, candidate.graph_path, seed_score, origin_id))
            if reason == 'node_budget':
                break
        results.sort(key=lambda item: (item[0], -len(item[1].graph_path), item[1].memory_id), reverse=True)
        unique = dict.fromkeys(candidate.memory_id for _, candidate in results)
        return [next(candidate for _, candidate in results if candidate.memory_id == identity)
                for identity in unique], reason


def pattern_event_score(pattern: PatternBeliefMemory, event: EventMemory) -> float:
    chain = pattern.pattern_structure.emotion_behavior_chain
    structure_text = (
        [value for value in chain.model_dump().values() if isinstance(value, str) and value]
        if chain else
        [value for value in pattern.pattern_structure.model_dump().values()
         if isinstance(value, str) and value]
    )
    pattern_text = " ".join(
        [
            pattern.pattern_name,
            *pattern.belief_hypotheses,
            *structure_text,
        ]
    )
    event_text = ' '.join([_search_text(event), *(
        value for chain in event.emotion_chains
        if (event.verification_status in {'user_confirmed', 'user_corrected'}
            or event.emotion_chain_reviews.get(emotion_chain_review_key(chain)) == 'confirmed')
        for value in chain.model_dump().values() if isinstance(value, str) and value
    )])
    left, right = _tokens(pattern_text), _tokens(event_text)
    if not left or not right:
        return 0.0
    common = left & right
    if not common:
        return 0.0
    containment = len(common) / len(left)
    jaccard = len(common) / len(left | right)
    phrase_bonus = (
        0.15 if _normalize(pattern.pattern_name) in _normalize(event_text) else 0.0
    )
    return round(min(1.0, 0.70 * containment + 0.15 * jaccard + phrase_bonus), 4)


def _single_value_basic_key(node) -> tuple[str, str] | None:
    if not isinstance(node, BasicFactMemory):
        return None
    key = SINGLE_VALUE_BASIC_FIELDS.get(_normalize(node.field))
    return (node.subject, key) if key else None


def _historical_basic_query(query: str) -> bool:
    return any(word in query for word in ('以前', '当年', '过去', '原先', '曾经', '之前', '历史'))


def _basic_attribute_query(query: str, node: BasicFactMemory) -> bool:
    key = _single_value_basic_key(node)
    return bool(key and any(term in query for term in BASIC_ATTRIBUTE_TERMS[key[1]]))


def _focus_types(focus: Focus) -> set[str]:
    return (
        {"event", "person", "answer", "resource", "pattern", "insight", "basic_fact"}
        if focus == "auto"
        else {focus}
    )


def _date_allowed(node, lower: date | None, upper: date | None) -> bool:
    if not isinstance(node, EventMemory) or (lower is None and upper is None):
        return True
    if node.occurred_at is None:
        return False
    occurred = node.occurred_at.date()
    return (lower is None or occurred >= lower) and (upper is None or occurred <= upper)


def _search_text(node) -> str:
    if isinstance(node, BasicFactMemory):
        return " ".join([node.subject, node.field, node.value])
    if isinstance(node, EventMemory):
        return " ".join(
            filter(
                None,
                [
                    node.title,
                    node.summary,
                    node.fact.what,
                    node.fact.context,
                    node.fact.trigger,
                    node.fact.result,
                    *node.fact.who,
                ],
            )
        )
    if isinstance(node, AnswerMemory):
        return " ".join([node.answer_contents, *node.applies_when])
    if isinstance(node, DialogueInsight):
        return node.content
    if isinstance(node, ResourceMemory):
        return " ".join(
            [
                node.name,
                *node.helps_with_emotion,
                *node.helps_with_condition,
                *(node.effective_when or []),
            ]
        )
    if isinstance(node, PatternBeliefMemory):
        chain = node.pattern_structure.emotion_behavior_chain
        structure_text = (
            [value for value in chain.model_dump().values() if isinstance(value, str) and value]
            if chain else
            [value for value in node.pattern_structure.model_dump().values()
             if isinstance(value, str) and value]
        )
        return " ".join(
            [
                node.pattern_name,
                *node.belief_hypotheses,
                *structure_text,
            ]
        )
    if isinstance(node, PersonMemory):
        return " ".join(_person_names(node))
    return ""


def _person_names(person: PersonMemory) -> list[str]:
    saved = next(
        (
            item.after
            for item in person.card_revision_history
            if item.revision == person.card_revision
        ),
        {},
    )
    return [
        str(value).strip()
        for value in [saved.get("canonical_name"), *(saved.get("aliases") or [])]
        if str(value or "").strip()
    ]


def _person_names_in_query(query: str, names: list[str]) -> tuple[str, ...]:
    normalized_query = _normalize(query)
    matches = []
    for name in names:
        clean = str(name or '').strip()
        normalized_name = _normalize(clean)
        if len(normalized_name) < 2:
            continue
        if re.search(r'[a-z0-9]', clean, re.I):
            found = re.search(rf'(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])', query, re.I)
        else:
            found = normalized_name in normalized_query
        if found and clean not in matches:
            matches.append(clean)
    return tuple(matches)


def _ambiguous_people(query: str, people: list[PersonMemory]) -> set[str]:
    normalized = _normalize(query)
    by_name: dict[str, set[str]] = {}
    for person in people:
        for name in _person_names(person):
            key = _normalize(name)
            if key and key in normalized:
                by_name.setdefault(key, set()).add(person.id)
    return {
        person_id
        for person_ids in by_name.values()
        if len(person_ids) > 1
        for person_id in person_ids
    }


def _person_event_ids(repository, person: PersonMemory) -> list[str]:
    ids: list[str] = []
    for edge in repository.list_edges(person.user_id):
        if edge.edge_type != EdgeType.PARTICIPANT:
            continue
        if edge.source_id == person.id:
            ids.append(edge.target_id)
        elif edge.target_id == person.id:
            ids.append(edge.source_id)
    return list(dict.fromkeys(ids))


def _match_score(query: str, text: str) -> float:
    query_norm, text_norm = _normalize(query), _normalize(text)
    if not query_norm or not text_norm:
        return 0.0
    if query_norm in text_norm:
        return 1.0
    left, right = _tokens(query), _tokens(text)
    if not left or not right:
        return 0.0
    common = left & right
    return round(len(common) / len(left), 4) if common else 0.0


def _normalize(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "").casefold())


def _tokens(value: str) -> set[str]:
    text = str(value or "").casefold()
    words = set(re.findall(r"[a-z0-9_]+", text))
    cjk = "".join(re.findall(r"[\u3400-\u9fff]", text))
    words.update(cjk[index : index + 2] for index in range(max(0, len(cjk) - 1)))
    if len(cjk) == 1:
        words.add(cjk)
    return {item for item in words if item}
