"""One disclosure gate for search and detail, independent of model providers."""

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import json
import secrets
from threading import RLock
import time

from ..eligibility import (
    EligibilityPurpose, evaluate, independent_resource_source_ids, required_memory_dependencies,
)
from ..enums import (
    DialogueInsightStatus,
    InsightPayloadKind,
    MemoryType,
    VerificationStatus,
)
from ..library_scope import ScopedApplicationResolver
from ..local_database import SQLiteMemoryStore
from ..models import (
    AnswerMemory,
    BasicFactMemory,
    DialogueInsight,
    EventMemory,
    PatternBeliefMemory,
    PersonMemory,
    ResourceMemory,
)
from ..privacy import redact_fields_text
from ..promotion import PromotionRepository
from ..pattern_workflow import stale_insight_event_ids
from ..source_archive import is_source_archive
from ..schema_modes import MODE_PREFIX, MODE_REFERENCE, recognized_modes
from .storage import PortDenied, canonical, database
from .operations import OperationsLog
from ..dsh_publication import (owner_review_publication_for, publication_for,
                               publication_retracted, published_source)
from ..edge_contract import retrieval_edge_current
from ..enums import EdgeType

REVIEWED = {VerificationStatus.USER_CONFIRMED, VerificationStatus.USER_CORRECTED}
KINDS = {
    EventMemory: "event",
    PersonMemory: "person",
    AnswerMemory: "answer",
    ResourceMemory: "resource",
    PatternBeliefMemory: "pattern",
    DialogueInsight: "insight",
    BasicFactMemory: "basic_fact",
}
GRANT_KEYS = {
    "event": "events",
    "person": "people",
    "answer": "answers",
    "resource": "resources",
    "pattern": "patterns",
    "insight": "insights",
    "basic_fact": "basic_facts",
}


def fingerprint(node):
    return hashlib.sha256(canonical(node.model_dump(mode="json")).encode()).hexdigest()


@dataclass(frozen=True)
class Candidate:
    memory_id: str
    parent_id: str | None = None
    match_reason: str = "query_match"
    source_note: str = "confirmed_memory"
    projection: str | None = None
    graph_path: tuple[tuple[str, str, str], ...] = ()
    query_person_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class PreparedDisclosure:
    token: str


def memory_kind(node) -> str | None:
    if isinstance(node, DialogueInsight):
        return {"resource": "resource", "pattern": "pattern", "belief": "pattern",
                "schema_signal": "pattern", "schema_mode_signal": "pattern",
                "answer": "answer", "person_alias": "person", "user_profile_field": "basic_fact"
                }.get(str(node.payload_kind), "insight")
    return KINDS.get(type(node))


def _graph_label(projected) -> str:
    content = projected['content']
    for key in ('title', 'name', 'answer', 'insight', 'value', 'summary'):
        value = content.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
    return projected['type']


GRAPH_RELATION_LABELS = {
    EdgeType.PARTICIPANT: '涉及',
    EdgeType.SAME_PATTERN: '与其呈现相同模式',
    EdgeType.PATTERN_INSTANCE: '体现',
    EdgeType.PATTERN_EVIDENCE: '有证据来自',
    EdgeType.USED_RESOURCE: '使用了',
    EdgeType.RESOURCE_EFFECTIVE_IN: '记录该资源有效',
    EdgeType.RESOURCE_INEFFECTIVE_IN: '记录该资源无效',
    EdgeType.PATTERN_RESOURCE: '关联资源',
    EdgeType.ANSWER_EVIDENCE: '以此事件为依据',
    EdgeType.RELATED_EVENT: '关联',
}


class _BoundCatalog:
    """Resolver never consults a mutable current-library default."""

    def resolve(self, version_id):
        raise PortDenied()


class DisclosurePolicy:
    def __init__(
        self,
        repository,
        authorization,
        user_id,
        *,
        scorer=None,
        prepared_scores=None,
        redaction_names=None,
        record_versions=True,
    ):
        self.repository = repository
        self.authorization = authorization
        self.user_id = user_id
        self.scorer = scorer
        self.prepared_scores = prepared_scores
        self.redaction_names = redaction_names
        self.record_versions = record_versions
        self.scores = {}
        self.versions = {}
        self.nodes = {}
        self._recognized_modes = None

    def _mode_content(self, signal):
        mode = signal.get('mode')
        if not isinstance(mode, str) or mode not in MODE_REFERENCE:
            return signal
        if self._recognized_modes is None:
            self._recognized_modes = recognized_modes(self.repository.connection, self.user_id,
                                                     self.repository.store_version_id)
        title, description = MODE_REFERENCE[mode]
        return {**signal, 'mode_label': title, 'mode_description': description,
                'mode_recognized_by_user': MODE_PREFIX + mode in self._recognized_modes}

    def eligible(self, identity, *, depth=0, visiting=frozenset(), provenance=False,
                 review_only=False, owner_review=False):
        if (
            identity in visiting
            or depth > 8
            or (identity not in self.nodes and len(self.nodes) >= 128)
        ):
            raise PortDenied()
        node = self.repository.get_memory(identity)
        if type(node) not in KINDS or node.user_id != self.user_id:
            raise PortDenied()
        if publication_retracted(self.repository, node):
            raise PortDenied()
        from ..source_extraction_versions import source_input_fingerprint
        for source_id, version in node.source_archive_versions.items():
            source = self.repository.get_memory(source_id)
            if not isinstance(source, EventMemory) or source.user_id != self.user_id or source_input_fingerprint(source) != version:
                raise PortDenied()
        self.nodes[identity] = node
        if self.record_versions:
            self.versions[identity] = fingerprint(node)
        if node.sensitivity == "trauma" or (
            node.sensitivity == "sensitive" and not self.authorization["sensitive"]
        ):
            raise PortDenied()
        # A stale linked candidate may be shown to its owner for review.  This
        # branch is never used by normal recall and still requires the source
        # publication, event permission, owner and sensitivity checks.
        if owner_review and isinstance(node, (DialogueInsight, ResourceMemory, AnswerMemory)):
            if (not self.authorization['grants'].get('events')
                    or owner_review_publication_for(self.repository, node) is None):
                raise PortDenied()
            return node
        if isinstance(node, PersonMemory):
            if (
                node.card_state != "present"
                or node.card_revision < 1
                or not node.card_saved_at
            ):
                raise PortDenied()
            if not any(
                item.revision == node.card_revision
                for item in node.card_revision_history
            ):
                raise PortDenied()
        elif node.verification_status not in REVIEWED and not publication_for(self.repository, node):
            raise PortDenied()
        if isinstance(node, BasicFactMemory):
            from ..source_extraction_versions import source_input_fingerprint
            source = self._eligible_insight_archive(node.source_archive_id)
            if node.status != 'active' or source_input_fingerprint(source) != node.source_revision:
                raise PortDenied()
            return node
        if isinstance(node, DialogueInsight):
            user_schema_statement = (
                node.origin == 'explicit_user'
                and node.payload_kind == InsightPayloadKind.SCHEMA_MODE_SIGNAL
                and node.verification_status in REVIEWED
                and node.metadata.get('evidence_status') == 'missing_event_evidence'
            )
            if (
                (not publication_for(self.repository, node) and node.status
                not in {
                    DialogueInsightStatus.ACCEPTED,
                    DialogueInsightStatus.PROMOTED,
                })
                or not node.source_event_ids and not user_schema_statement
                or len(node.source_event_ids) > 128
            ):
                raise PortDenied()
            source_events = [
                self._eligible_insight_source(source_id)
                for source_id in dict.fromkeys(node.source_event_ids)
            ]
            if stale_insight_event_ids(node, source_events):
                raise PortDenied()
            return node
        dependencies = set()
        if isinstance(node, EventMemory) and not is_source_archive(node):
            source = self.repository.event_source_projection(node.user_id, node.id)
            if source.get("source_archive_id"):
                dependencies.add(source["source_archive_id"])
            elif node.raw_ref and "::event-" in node.raw_ref:
                prefix = node.raw_ref.rsplit("::event-", 1)[0]
                archives = [
                    item
                    for item in self.repository.list_memories(
                        self.user_id, MemoryType.EVENT
                    )
                    if item.raw_ref == prefix and is_source_archive(item)
                ]
                if len(archives) != 1:
                    raise PortDenied()
                dependencies.add(archives[0].id)
        dependencies.update(required_memory_dependencies(node, self.repository.get_memory))
        for dependency in dependencies:
            self.eligible(
                dependency,
                depth=depth + 1,
                visiting=visiting | {identity},
                provenance=True,
            )
        decision = evaluate(
            node,
            EligibilityPurpose.RECALL,
            repository=self.repository,
            user_id=self.user_id,
            allow_source_archive_provenance=provenance,
        )
        if (isinstance(node, PatternBeliefMemory) and node.evidence_review_status != 'current'
                and not review_only):
            raise PortDenied()
        model_published = publication_for(self.repository, node)
        # Dependencies above already passed this gate, including their exact
        # publication version and source currency. Their domain lifecycle stays
        # pending; this exception must never manufacture human verification.
        model_reasons = {"lifecycle_not_current", "unconfirmed"}
        if dependencies:
            model_reasons.add("evidence_not_current")
        model_exception = bool(model_published and set(decision.reasons) <= model_reasons)
        if provenance and published_source(self.repository, node):
            return node
        if (not decision.eligible or (not provenance and not decision.sendable)) and not model_exception:
            raise PortDenied()
        if model_published and isinstance(node, EventMemory):
            checked = evaluate(node, EligibilityPurpose.REVIEW_EVIDENCE, repository=self.repository, user_id=self.user_id)
            if not checked.eligible or not checked.sendable:
                raise PortDenied()
        if isinstance(node, PatternBeliefMemory) and not dependencies and node.origin != 'explicit_user':
            raise PortDenied()
        if (
            isinstance(node, (AnswerMemory, ResourceMemory))
            and not dependencies
            and node.origin != "explicit_user"
        ):
            raise PortDenied()
        return node

    def project(self, candidate, *, review_only=False, owner_review=False, review_slots=False):
        node = self.eligible(candidate.memory_id, review_only=review_only,
                             owner_review=owner_review)
        kind = memory_kind(node)
        if candidate.projection == 'person_mentions':
            if not isinstance(node, EventMemory) or not publication_for(self.repository, node):
                raise PortDenied()
            kind = 'person'
        elif candidate.projection is not None:
            raise PortDenied()
        if kind is None:
            raise PortDenied()
        grants = self.authorization["grants"]
        if candidate.parent_id:
            if kind != "event":
                raise PortDenied()
            parent = self.eligible(candidate.parent_id)
            self._relation(parent, node)
        elif grants.get(GRANT_KEYS[kind], False) in (False, "off"):
            raise PortDenied()
        if candidate.projection == 'person_mentions':
            participants = self._event_participants(node)
            matched = {name.strip().casefold() for name in candidate.query_person_names if name.strip()}
            participants = [item for item in participants
                            if str(item['name']).strip().casefold() in matched]
            if not participants:
                raise PortDenied()
            content = {'name': '、'.join(item['name'] for item in participants),
                       'mentions': participants, 'identity_state': 'event_scoped_mentions'}
            if grants.get('events'):
                content['related_event'] = {'title': node.title, 'summary': node.summary}
        elif isinstance(node, BasicFactMemory):
            content = {"subject": node.subject, "field": node.field, "value": node.value,
                       "temporal_scope": node.temporal_scope}
        elif isinstance(node, AnswerMemory):
            content = {
                "answer": node.answer_contents,
                "answer_type": node.answer_type.value,
            }
        elif isinstance(node, DialogueInsight):
            content = {"insight": node.content}
            if node.payload_kind != InsightPayloadKind.MEANING:
                content['payload_kind'] = str(node.payload_kind)
            if node.payload_kind == InsightPayloadKind.SCHEMA_MODE_SIGNAL and grants.get('patterns', 'off') not in (False, 'off'):
                content.update(self._mode_content({key: node.metadata.get(key) for key in
                                              ('mode', 'coping_style', 'evidence_status')}))
            if node.payload_kind == InsightPayloadKind.RESOURCE:
                content.update({key: node.metadata.get(key) for key in (
                    'name', 'resource_type', 'helps_with_emotion', 'helps_with_condition',
                    'observed_effect', 'effect_decision', 'usage_condition_details')})
        elif isinstance(node, EventMemory):
            content = {
                "title": node.title,
                "summary": node.summary,
                "fact": {
                    key: getattr(node.fact, key)
                    for key in ("what", "context", "result", "trigger")
                },
                "participants": self._event_participants(node),
                "experience_mode": node.experience_mode,
                "emotions": node.emotion_actual,
                "thoughts": node.thoughts,
                "behavior": node.behavior,
                "meaning": node.meaning,
                "emotion_chains": [item.model_dump(mode='json') for item in node.emotion_chains],
                "occurred_at": (
                    node.occurred_at.isoformat() if node.occurred_at else None
                ),
            }
            if grants.get('patterns', 'off') not in (False, 'off'):
                for field in ('schema_signals', 'schema_mode_signals', 'schema_candidate_evaluations'):
                    signals = [entry if entry.get('review_status') != 'withdrawn' else None
                               for entry in getattr(node, field)]
                    if field == 'schema_mode_signals':
                        signals = [self._mode_content(entry) if entry else None for entry in signals]
                    content[field] = signals if review_slots else [entry for entry in signals if entry is not None]
        elif isinstance(node, PersonMemory):
            saved_card = next(
                item.after
                for item in node.card_revision_history
                if item.revision == node.card_revision
            )
            content = {
                "name": saved_card.get("canonical_name"),
                "relationship": saved_card.get("relationship_type"),
                "closeness": saved_card.get("closeness"),
                "impact": saved_card.get("impact_notes"),
                "tags": saved_card.get("custom_tags", []),
                "roles": [
                    {
                        key: role.get(key)
                        for key in ("role_label", "role_status", "custom_label")
                    }
                    for role in saved_card.get("role_tags", [])
                    if role.get("source") == "explicit_user"
                ],
            }
        elif isinstance(node, ResourceMemory):
            content = {
                "name": node.name,
                "type": node.resource_type.value,
                "helps_with": node.helps_with_condition,
                "effective_when": node.effective_when,
                "ineffective_when": node.ineffective_when,
                "effect": node.effect,
            }
        else:
            content = {
                "name": node.pattern_name,
                "structure": node.pattern_structure.model_dump(),
                "beliefs": node.belief_hypotheses,
                "evidence_status": ("missing_event_evidence" if node.origin == 'explicit_user'
                    and not node.evidence_event_ids else "current"),
            }
        names = self._names()
        if isinstance(node, EventMemory):
            for name in node.fact.who:
                names.setdefault(name, self._alias("mention:" + name))
            for participant in self._event_participants(node):
                name = str(participant.get('name') or '').strip()
                if name:
                    names.setdefault(name, self._alias('mention:' + name))
        redacted_content = self._redact(content, names)
        strict_names = self._strict_person_name_outbound()
        if isinstance(node, PersonMemory) and not strict_names:
            redacted_content['name'] = redact_fields_text(
                str(content['name'] or ''), {}
            )[:2000]
        elif candidate.projection == 'person_mentions' and not strict_names:
            redacted_content['name'] = redact_fields_text(content['name'], {})[:2000]
            for original, redacted in zip(content['mentions'], redacted_content['mentions']):
                redacted['name'] = redact_fields_text(str(original['name']), {})[:2000]
        elif isinstance(node, EventMemory) and grants.get('events') and grants.get('people') and not strict_names:
            for original, redacted in zip(content['participants'], redacted_content['participants']):
                redacted['name'] = redact_fields_text(str(original['name']), {})[:2000]
        projected = {
            "type": kind,
            "content": redacted_content,
            "created_at": node.created_at.isoformat(),
            "confirmed": False if candidate.projection else node.verification_status in REVIEWED or isinstance(node, PersonMemory),
            "verification_status": node.verification_status.value,
            "source": "model_organized" if publication_for(self.repository, node) and node.verification_status not in REVIEWED else "confirmed_memory",
            "evidence_current": not (isinstance(node, PatternBeliefMemory)
                                     and node.evidence_review_status != 'current'),
        }
        if (node.origin == 'explicit_user' and isinstance(node, (AnswerMemory, ResourceMemory, PatternBeliefMemory))
                and not getattr(node, 'evidence_event_ids', [])) or (
                isinstance(node, DialogueInsight)
                and node.metadata.get('evidence_status') == 'missing_event_evidence'):
            projected['evidence_status'] = 'missing_event_evidence'
        if independent_resource_source_ids(node, self.repository.get_memory):
            current_events = []
            evidence_policy = DisclosurePolicy(self.repository, self.authorization, self.user_id,
                                               record_versions=False)
            for identity in node.evidence_event_ids:
                try:
                    evidence_policy.eligible(identity, provenance=True)
                except PortDenied:
                    continue
                current_events.append(identity)
            projected['evidence_current'] = bool(current_events) and len(current_events) == len(node.evidence_event_ids)
            if not current_events:
                projected['evidence_status'] = 'missing_event_evidence'
            elif len(current_events) < len(node.evidence_event_ids):
                projected['evidence_status'] = 'partial_event_evidence'
        if isinstance(node, EventMemory) and candidate.projection != 'person_mentions':
            projected['participant_identity_scope'] = 'event_scoped' if grants.get('people') else 'masked'
        from ..dsh_publication import memory_action
        action = memory_action(self.repository, node)
        if action:
            projected['memory_action'] = action
        if candidate.graph_path:
            projected['graph_path'] = self._graph_path(candidate)
        return projected

    def _graph_path(self, candidate):
        if len(candidate.graph_path) > 4:
            raise PortDenied()
        parts = []
        visited = set()
        cursor = candidate.graph_path[0][1]
        for edge_id, from_id, to_id in candidate.graph_path:
            if from_id != cursor or to_id in visited or from_id == to_id:
                raise PortDenied()
            edge = self.repository.confirmed_edge(self.user_id, edge_id)
            if (edge is None or not retrieval_edge_current(edge, self.repository.get_memory, self.repository.store_version_id)
                    or {edge.source_id, edge.target_id} != {from_id, to_id}):
                raise PortDenied()
            if (edge.edge_type in {EdgeType.PATTERN_INSTANCE, EdgeType.PATTERN_EVIDENCE}
                    and self.authorization['grants']['patterns'] != 'with_related_events'):
                raise PortDenied()
            from_view = self.project(Candidate(from_id))
            to_view = self.project(Candidate(to_id))
            forward = edge.source_id == from_id
            source_view = from_view if forward else to_view
            target_view = to_view if forward else from_view
            self.versions['edge:' + edge_id] = fingerprint(edge)
            parts.append({
                'from': {'type': from_view['type'], 'summary': _graph_label(from_view)},
                'relation': edge.edge_type.value,
                'to': {'type': to_view['type'], 'summary': _graph_label(to_view)},
                'direction': 'forward' if forward else 'reverse',
                'edge_source': {'type': source_view['type'], 'summary': _graph_label(source_view)},
                'edge_target': {'type': target_view['type'], 'summary': _graph_label(target_view)},
                'relation_label': GRAPH_RELATION_LABELS[edge.edge_type],
            })
            visited.add(from_id)
            cursor = to_id
        if cursor != candidate.memory_id:
            raise PortDenied()
        return parts

    def _eligible_insight_source(self, identity):
        event = self.repository.get_memory(identity)
        if not isinstance(event, EventMemory) or event.user_id != self.user_id:
            raise PortDenied()
        if publication_retracted(self.repository, event):
            raise PortDenied()
        if self.record_versions:
            self.versions[event.id] = fingerprint(event)
        if event.sensitivity == "trauma" or (
            event.sensitivity == "sensitive" and not self.authorization["sensitive"]
        ):
            raise PortDenied()
        decision = evaluate(
            event,
            EligibilityPurpose.REVIEW_EVIDENCE,
            repository=self.repository,
            user_id=self.user_id,
        )
        if not decision.eligible or not decision.sendable:
            raise PortDenied()
        projection = self.repository.event_source_projection(event.user_id, event.id)
        archive_id = projection.get("source_archive_id")
        if not archive_id and event.raw_ref and "::event-" in event.raw_ref:
            prefix = event.raw_ref.rsplit("::event-", 1)[0]
            archives = [
                item
                for item in self.repository.list_memories(
                    self.user_id, MemoryType.EVENT
                )
                if item.raw_ref == prefix and is_source_archive(item)
            ]
            if len(archives) != 1:
                raise PortDenied()
            archive_id = archives[0].id
        if archive_id:
            self._eligible_insight_archive(archive_id)
        return event

    def _eligible_insight_archive(self, identity):
        archive = self.repository.get_memory(identity)
        if (
            not isinstance(archive, EventMemory)
            or archive.user_id != self.user_id
            or not is_source_archive(archive)
        ):
            raise PortDenied()
        if self.record_versions:
            self.versions[archive.id] = fingerprint(archive)
        if archive.sensitivity == "trauma" or (
            archive.sensitivity == "sensitive"
            and not self.authorization["sensitive"]
        ):
            raise PortDenied()
        decision = evaluate(
            archive,
            EligibilityPurpose.REVIEW_EVIDENCE,
            repository=self.repository,
            user_id=self.user_id,
            allow_source_archive_provenance=True,
        )
        if (
            not decision.eligible
            or "source_archive_provenance_only" not in decision.reasons
        ) and not published_source(self.repository, archive):
            raise PortDenied()
        return archive

    def _event_participants(self, event):
        mentions = self.repository.list_person_mentions(self.user_id, event_id=event.id)
        by_name = {}
        for mention in mentions:
            if self.record_versions:
                self.versions['mention:' + mention.id] = fingerprint(mention)
            key = str(mention.mention_text or "").strip().casefold()
            if key:
                by_name.setdefault(key, []).append(mention)
        participants = []
        for name in event.fact.who:
            matches = by_name.get(str(name).strip().casefold(), [])
            matched = [mention for mention in matches
                       if mention.resolution_status not in {'retired', 'rejected'}]
            if matches and not matched and any(
                    mention.suppression_reason == 'user_retired_event_mention' for mention in matches):
                continue
            item = {"name": name}
            if self.authorization['grants'].get('people', False) and matched:
                item['model_mentions'] = [
                    {'role': mention.raw_role_text, 'relationship_hint': str(mention.relationship_hint) if mention.relationship_hint else None,
                     'identity_state': str(mention.resolution_status)}
                    for mention in matched if not mention.suppression_reason]
            person_ids = {
                mention.resolved_person_id
                for mention in matched
                if mention.resolved_person_id
            }
            if len(person_ids) == 1:
                person_id = next(iter(person_ids))
                try:
                    person = self.eligible(person_id)
                except PortDenied:
                    person = None
                if isinstance(person, PersonMemory):
                    from .evidence import confirmed_person_relation

                    proof = confirmed_person_relation(
                        self.repository.connection, person, event
                    )
                    if proof:
                        card = next(
                            entry.after
                            for entry in person.card_revision_history
                            if entry.revision == person.card_revision
                        )
                        item["relationship"] = card.get("relationship_type")
                        item["roles"] = [
                            {
                                key: role.get(key)
                                for key in (
                                    "role_label",
                                    "role_status",
                                    "custom_label",
                                )
                            }
                            for role in card.get("role_tags", [])
                            if role.get("source") == "explicit_user"
                        ]
                        relation_key = "relation:" + person.id + ":" + event.id
                        self.versions[relation_key] = hashlib.sha256(
                            canonical(proof).encode()
                        ).hexdigest()
            participants.append(item)
        return participants

    def _relation(self, parent, event):
        # Parent-bound capabilities require explicit provenance, not a supplied score.
        if isinstance(parent, PatternBeliefMemory):
            from .evidence import confirmed_pattern_relation

            proof = confirmed_pattern_relation(
                self.repository.connection, parent, event
            )
            if (
                self.authorization["grants"]["patterns"] != "with_related_events"
                or not proof
            ):
                raise PortDenied()
            key = (parent.id, event.id)
            if self.prepared_scores is not None:
                score = self.prepared_scores.get(key)
            else:
                score = self.scorer(parent, event) if self.scorer else None
            import math

            if (
                type(score) not in (int, float)
                or not math.isfinite(score)
                or not 0.70 <= score <= 1.0
            ):
                raise PortDenied()
            self.scores[key] = score
        elif isinstance(parent, PersonMemory):
            if not self.authorization["grants"]["people"]:
                raise PortDenied()
            from .evidence import confirmed_person_relation

            proof = confirmed_person_relation(self.repository.connection, parent, event)
            if not proof:
                raise PortDenied()
        else:
            raise PortDenied()
        self.versions["relation:" + parent.id + ":" + event.id] = hashlib.sha256(
            canonical(proof).encode()
        ).hexdigest()

    def _alias(self, identity):
        digest = hmac.new(
            self.authorization["salt"].encode(), identity.encode(), hashlib.sha256
        ).hexdigest()[:16]
        return "[person-" + digest + "]"

    def _names(self):
        if self.redaction_names is not None:
            return self.redaction_names
        names = {}
        for person in self.repository.list_memories(self.user_id, MemoryType.PERSON):
            for name in [
                person.canonical_name,
                *person.aliases,
                *(item.value for item in person.identity_names),
            ]:
                if name:
                    alias = self._alias(person.id)
                    names[name] = (
                        alias
                        if name not in names or names[name] == alias
                        else "[person]"
                    )
        return names

    def _strict_person_name_outbound(self):
        request_read = getattr(self.repository, 'forbid_person_name_outbound', None)
        if request_read is not None:
            return request_read(self.user_id)
        store = getattr(self.repository, 'store', self.repository)
        settings = getattr(store, 'privacy_settings', None)
        return bool(settings(self.user_id).forbid_person_name_outbound) if settings else False

    def _redact(self, value, names):
        if isinstance(value, str):
            return redact_fields_text(value, names)[:2000]
        if isinstance(value, dict):
            return {key: self._redact(item, names) for key, item in value.items()}
        if isinstance(value, list):
            return [self._redact(item, names) for item in value[:30]]
        return value


class DisclosureService:
    def __init__(
        self, authorization, *, clock=time.monotonic, scorer=None, scorer_version="none"
    ):
        self.authorization = authorization
        self.clock = clock
        self.scorer = scorer
        self.scorer_version = scorer_version
        self._prepared = OrderedDict()
        self._refs = OrderedDict()
        self._lock = RLock()
        self.operations = OperationsLog(authorization)
        self.resolver = ScopedApplicationResolver(
            _BoundCatalog(),
            lambda handle: SQLiteMemoryStore(
                handle.database_path, store_handle=handle, initialize=False
            ),
        )

    @staticmethod
    def _stamp(authorization):
        return (
            authorization["generation"],
            authorization["global_generation"],
            authorization["policy_version"],
        )

    def _remember(self, cache, value):
        while len(cache) >= 1000:
            cache.popitem(last=False)
        token = secrets.token_urlsafe(32)
        cache[token] = value
        return token

    def prepare_disclosure(
        self, context, candidates, *, action="memory_search", summary=False
    ):
        if len(candidates) > 128:
            raise PortDenied()
        authorization = self.authorization.authorize(context)
        request_id = secrets.token_urlsafe(16)
        self.operations.record(
            context.connection_id,
            action,
            "started",
            request_id=request_id,
            generation=authorization["generation"],
        )
        store = self.resolver.resolve(context.scope)
        entries = []
        parent_counts = {}
        with database(context.scope.handle.database_path) as connection:
            repository = PromotionRepository(store, connection)
            for candidate in candidates:
                if len(entries) >= 5:
                    break
                if isinstance(candidate, str):
                    candidate = Candidate(candidate)
                if (
                    candidate.parent_id
                    and parent_counts.get(candidate.parent_id, 0) >= 3
                ):
                    continue
                policy = DisclosurePolicy(
                    repository, authorization, context.scope.user_id, scorer=self.scorer
                )
                try:
                    projected = policy.project(candidate)
                except PortDenied as error:
                    if error.code != "no_longer_available":
                        raise
                    continue
                if candidate.parent_id:
                    parent_counts[candidate.parent_id] = (
                        parent_counts.get(candidate.parent_id, 0) + 1
                    )
                entries.append(
                    (candidate, projected, dict(policy.versions), dict(policy.scores))
                )
        with self._lock:
            token = self._remember(
                self._prepared,
                (
                    context,
                    self._stamp(authorization),
                    self.scorer_version,
                    self.clock() + 300,
                    entries,
                    (request_id, action, self.clock(), summary),
                ),
            )
        return PreparedDisclosure(token)

    def finalize_disclosure(self, prepared, bounded_sink):
        with self._lock:
            saved = self._prepared.get(prepared.token)
        if saved is None:
            raise PortDenied()
        context, stamp = saved[:2]
        request_id, action, started, _ = saved[5]
        try:
            count = self._deliver(prepared, bounded_sink)
        except BaseException:
            self.operations.record(
                context.connection_id,
                action,
                "failed",
                request_id=request_id,
                reason="unavailable",
                generation=stamp[0],
            )
            raise
        self.operations.record(
            context.connection_id,
            action,
            "completed",
            request_id=request_id,
            returned_count=count,
            duration_ms=int((self.clock() - started) * 1000),
            generation=stamp[0],
        )

    def _deliver(self, prepared, bounded_sink):
        with self._lock:
            saved = self._prepared.pop(prepared.token, None)
        if not saved or saved[3] <= self.clock() or saved[2] != self.scorer_version:
            raise PortDenied()
        context, stamp, _, _, entries, operation = saved
        action = operation[1]
        summary = operation[3]
        store = self.resolver.resolve(context.scope)
        started = self.clock()
        created_refs = []
        try:
            # Existing business writers and authorization writers share this order.
            with database(
                context.scope.handle.database_path,
                write=True,
                store_handle=context.scope.handle,
            ) as business:
                with database(self.authorization.path, write=True) as control:
                    authorization = self.authorization.authorize(
                        context, connection=control
                    )
                    if self._stamp(authorization) != stamp:
                        raise PortDenied()
                    repository = PromotionRepository(store, business)
                    items = []
                    truncated = False
                    for candidate, old_projection, versions, scores in entries:
                        policy = DisclosurePolicy(
                            repository,
                            authorization,
                            context.scope.user_id,
                            prepared_scores=scores,
                        )
                        projected = policy.project(candidate)
                        if policy.versions != versions or projected != old_projection:
                            raise PortDenied()
                        delivered = projected
                        if action != "memory_get_evidence":
                            with self._lock:
                                ref = self._remember(
                                    self._refs,
                                    (
                                        context,
                                        stamp,
                                        self.scorer_version,
                                        self.clock() + 300,
                                        candidate,
                                        versions,
                                    ),
                                )
                            created_refs.append(ref)
                            if summary:
                                delivered = self._search_packet(
                                    projected, candidate, ref
                                )
                            else:
                                delivered = dict(projected, evidence_ref=ref)
                        if (
                            len(
                                canonical(
                                    {"items": items + [delivered], "truncated": False}
                                ).encode()
                            )
                            > 16384
                        ):
                            truncated = True
                            break
                        items.append(delivered)
                    if self.clock() - started > 1.0:
                        raise PortDenied("busy")
                    # Must be a bounded local transport handoff, never a network wait.
                    bounded_sink(
                        canonical({"items": items, "truncated": truncated}).encode(
                            "utf-8"
                        )
                    )
                    return len(items)
        except BaseException:
            with self._lock:
                for ref in created_refs:
                    self._refs.pop(ref, None)
            raise

    @staticmethod
    def _search_packet(projected, candidate, ref):
        content = projected["content"]
        kind = projected["type"]
        if candidate.projection == 'person_mentions':
            summary = f"仅在单篇事件中提到{content['name']}，身份尚未确认"
            related = content.get('related_event')
            if related:
                summary += '；相关经历：' + str(related.get('summary') or related.get('title') or '事件')
        elif kind == "event":
            summary = content.get("title") or content.get("summary") or "事件"
        elif kind == "person":
            summary = content.get("name") or content.get("insight") or "人物"
        elif kind == "answer":
            summary = content.get("answer") or content.get("insight") or "回答"
        elif kind == "resource":
            summary = content.get("name") or content.get("insight") or "资源"
        elif kind == "basic_fact":
            summary = content.get('insight') or f"{content.get('field', '')}：{content.get('value', '')}"
        elif kind == "insight":
            summary = content.get("insight") or "事件洞察"
        else:
            summary = content.get("name") or content.get("insight") or "图式"
        packet = {
            "type": kind,
            "summary": str(summary)[:300],
            "created_at": projected["created_at"],
            "match_reason": candidate.match_reason,
            "source": projected.get("source", candidate.source_note),
            "confirmed": projected["confirmed"],
            "verification_status": projected["verification_status"],
            "evidence_current": projected["evidence_current"],
            "evidence_ref": ref,
        }
        if kind == 'basic_fact':
            packet['temporal_scope'] = content['temporal_scope']
        if kind == 'event' and projected.get('participant_identity_scope') == 'event_scoped':
            packet['participant_names'] = [item['name'] for item in content['participants']]
            packet['participant_identity_scope'] = 'event_scoped'
        if candidate.projection == 'person_mentions':
            packet['identity_state'] = 'event_scoped_mentions'
        if projected.get('graph_path'):
            packet['match_kind'] = 'graph_path'
            packet['paths'] = [projected['graph_path']]
            packet['connection_explanation'] = '；'.join(
                f"{step['edge_source']['summary']} {step['relation_label']} {step['edge_target']['summary']}"
                for step in projected['graph_path']
            )
        else:
            packet['match_kind'] = 'direct'
        if projected.get('memory_action'):
            packet['memory_action'] = projected['memory_action']
        if kind == "event" and content.get("occurred_at"):
            packet["occurred_at"] = content["occurred_at"]
        return packet

    def get_evidence(self, context, ref):
        with self._lock:
            saved = self._refs.get(ref)
        if (
            not saved
            or saved[0] != context
            or saved[3] <= self.clock()
            or saved[2] != self.scorer_version
        ):
            raise PortDenied()
        authorization = self.authorization.authorize(context)
        if self._stamp(authorization) != saved[1]:
            raise PortDenied()
        prepared = self.prepare_disclosure(
            context, [saved[4]], action="memory_get_evidence"
        )
        with self._lock:
            entries = self._prepared[prepared.token][4]
            if not entries or entries[0][2] != saved[5]:
                self._prepared.pop(prepared.token, None)
                raise PortDenied()
        return prepared

    def close(self):
        self.operations.close()
        with self._lock:
            self._refs.clear()
            self._prepared.clear()
