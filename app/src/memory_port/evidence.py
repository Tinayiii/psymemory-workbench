"""Proof of the exact evidence list accepted in an existing review transaction."""

import json
import secrets
import time

from ..enums import VerificationStatus
from ..models import DialogueInsight, EventMemory, PatternBeliefMemory
from ..promotion import PromotionRepository
from ..person_identity import current_identity_event_version
from .storage import PortDenied, canonical, database

DISPLAY_CONTRACT = "port-pattern-evidence-v1"


def create_review_snapshot(store, user_id, insight_id, *, now=None, store_handle=None):
    from .disclosure import fingerprint

    now = time.time() if now is None else now
    with database(store.database_path, write=True, store_handle=store_handle) as connection:
        repository = PromotionRepository(store, connection)
        insight = repository.get_memory(insight_id)
        if (
            not isinstance(insight, DialogueInsight)
            or insight.user_id != user_id
            or not insight.source_event_ids
            or len(insight.source_event_ids) > 128
        ):
            raise PortDenied()
        events = []
        versions = {}
        for identity in dict.fromkeys(insight.source_event_ids):
            event = repository.get_memory(identity)
            if not isinstance(event, EventMemory) or event.user_id != user_id:
                raise PortDenied()
            events.append(
                {
                    "id": event.id,
                    "title": event.title,
                    "summary": event.summary,
                    "updated_at": event.updated_at.isoformat(),
                }
            )
            versions[identity] = fingerprint(event)
        connection.execute("DELETE FROM port_review_snapshots WHERE expires<=?", (now,))
        if (
            connection.execute("SELECT count(*) FROM port_review_snapshots").fetchone()[
                0
            ]
            >= 1000
        ):
            raise PortDenied("busy")
        token = secrets.token_urlsafe(32)
        connection.execute(
            "INSERT INTO port_review_snapshots VALUES(?,?,?,?,?,?)",
            (
                token,
                user_id,
                insight.id,
                fingerprint(insight),
                canonical(versions),
                now + 300,
            ),
        )
        return {
            "token": token,
            "display_contract": DISPLAY_CONTRACT,
            "events": events,
            "expires_in": 300,
        }


def accept_review_snapshot(repository, original_insight, result, token, command_id):
    from .disclosure import fingerprint

    connection = repository.connection
    row = connection.execute(
        "SELECT * FROM port_review_snapshots WHERE token=?", (token,)
    ).fetchone()
    pattern_data = (result.get("promoted") or {}).get("pattern")
    if (
        row is None
        or row["user_id"] != original_insight.user_id
        or row["insight_id"] != original_insight.id
        or row["insight_version"] != fingerprint(original_insight)
        or row["expires"] <= time.time()
        or not isinstance(pattern_data, dict)
    ):
        raise PortDenied("evidence_snapshot_expired")
    pattern = repository.get_memory(pattern_data.get("id", ""))
    if (
        not isinstance(pattern, PatternBeliefMemory)
        or pattern.user_id != original_insight.user_id
    ):
        raise PortDenied()
    versions = json.loads(row["events"])
    for identity, version in versions.items():
        event = repository.get_memory(identity)
        if (
            not isinstance(event, EventMemory)
            or event.user_id != pattern.user_id
            or event.verification_status
            not in (
                VerificationStatus.USER_CONFIRMED,
                VerificationStatus.USER_CORRECTED,
            )
            or fingerprint(event) != version
            or identity not in pattern.evidence_event_ids
        ):
            raise PortDenied("evidence_snapshot_expired")
        connection.execute(
            "INSERT OR REPLACE INTO port_pattern_confirmations VALUES(?,?,?,?,?,?,?,?,?)",
            (
                pattern.user_id,
                pattern.id,
                fingerprint(pattern),
                event.id,
                version,
                original_insight.id,
                command_id,
                DISPLAY_CONTRACT,
                time.time(),
            ),
        )
    connection.execute("DELETE FROM port_review_snapshots WHERE token=?", (token,))


def confirmed_pattern_relation(connection, pattern, event):
    from .disclosure import fingerprint

    row = connection.execute(
        "SELECT * FROM port_pattern_confirmations WHERE user_id=? AND pattern_id=? AND event_id=?",
        (pattern.user_id, pattern.id, event.id),
    ).fetchone()
    if (
        row is None
        or row["display_contract"] != DISPLAY_CONTRACT
        or row["pattern_version"] != fingerprint(pattern)
        or row["event_version"] != fingerprint(event)
        or event.id not in pattern.evidence_event_ids
    ):
        return False
    # A current proof cannot survive a later rejection of its originating review.
    source = connection.execute(
        "SELECT content_json FROM memories WHERE id=? AND user_id=?",
        (row["insight_id"], pattern.user_id),
    ).fetchone()
    if source is None:
        return False
    insight = json.loads(source[0])
    if (
        insight.get("status") in ("promoted", "accepted")
        and insight.get("verification_status") != "rejected"
    ):
        return dict(row)
    return False


def confirmed_person_relation(connection, person, event):
    rows = connection.execute(
        "SELECT * FROM graph_edges WHERE user_id=? AND edge_type='participant' AND status='confirmed' AND ((source_id=? AND target_id=?) OR (source_id=? AND target_id=?))",
        (person.user_id, person.id, event.id, event.id, person.id),
    ).fetchall()
    for row in rows:
        for item in json.loads(row["properties_json"]).get("evidence_items", []):
            if (
                item.get("status") == "active"
                and item.get("identity_event_version")
                == current_identity_event_version(event)
                and item.get("match_method") in ("direct_exact", "user_confirmed")
                and item.get("resolution_status")
                in ("confirmed_link", "confirmed_new", "auto_linked")
            ):
                return dict(row)
    return False
