"""Runnable end-to-end demo for local and optional Mem0 graph recall."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone

from .enums import (
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    InsightPayloadKind,
    RelationshipType,
    RetrievalIntent,
    SourceType,
)
from .memory_store import InMemoryGraphStore
from .models import DialogueInsight, Edge, EventFact, EventMemory, PersonMemory


USER_ID = "demo-xiaoa"


def build_demo() -> tuple[InMemoryGraphStore, dict[str, object]]:
    store = InMemoryGraphStore()
    mentor = store.add_memory(
        PersonMemory(
            user_id=USER_ID,
            canonical_name="林老师",
            aliases=["林姐", "带我的老师"],
            relationship_type=RelationshipType.MENTOR,
            user_verified=True,
        )
    )
    old_event = store.add_memory(
        EventMemory(
            user_id=USER_ID,
            title="第一次进入实习团队",
            summary="刚进入实习团队时很怕被评价，在林老师耐心关怀后逐渐安心。",
            occurred_at=datetime(2022, 7, 1, tzinfo=timezone.utc),
            source=SourceType.DIARY,
            fact=EventFact(who=["林老师"], what="第一次进入陌生的实习团队", context="新环境、被评价"),
            emotion_basic=["害怕", "羞耻"],
            thoughts="如果表现不好，大家会觉得我不够格。",
            behavior="反复检查工作，不敢主动提问。",
            user_verified=True,
        )
    )
    current_event = store.add_memory(
        EventMemory(
            user_id=USER_ID,
            title="入职后的第一次汇报",
            summary="刚入职做第一次汇报时受到评价，感到紧张和挫败，很想证明自己。",
            occurred_at=datetime(2026, 7, 11, tzinfo=timezone.utc),
            source=SourceType.CHAT,
            fact=EventFact(who=["直属领导"], what="第一次工作汇报收到修改意见", context="新工作、被评价"),
            emotion_basic=["紧张", "挫败"],
            thoughts="我是不是根本不适合这份工作。",
            behavior="想连夜重做并证明自己。",
            user_verified=False,
        )
    )
    store.add_edge(
        Edge(
            user_id=USER_ID,
            source_id=old_event.id,
            target_id=mentor.id,
            edge_type=EdgeType.PARTICIPANT,
            status=EdgeStatus.CONFIRMED,
        )
    )

    candidates = [
        hit
        for hit in store.search_candidates(
            USER_ID,
            "新工作新环境里被评价后紧张，想证明自己",
            RetrievalIntent.PATTERN_RESONANCE,
        )
        if hit.memory.id != current_event.id
    ]
    insight = store.add_memory(
        DialogueInsight(
            user_id=USER_ID,
            payload_kind=InsightPayloadKind.PATTERN,
            content=(
                "候选假设：进入新环境并受到评价时，可能会先怀疑自己，"
                "再通过过度准备来证明价值。这个说法需要用户确认。"
            ),
            source_event_ids=[old_event.id, current_event.id],
            status=DialogueInsightStatus.PENDING,
        )
    )
    pattern_edge = store.add_edge(
        Edge(
            user_id=USER_ID,
            source_id=current_event.id,
            target_id=old_event.id,
            edge_type=EdgeType.SAME_PATTERN,
            status=EdgeStatus.PROPOSED,
            confidence=0.72,
            properties={
                "matched_dimensions": ["新环境", "被评价", "自我怀疑", "过度准备"],
                "confirmation_required": True,
            },
        )
    )
    return store, {
        "mentor": mentor,
        "old_event": old_event,
        "current_event": current_event,
        "candidates": candidates,
        "insight": insight,
        "pattern_edge": pattern_edge,
    }


def run_local() -> dict[str, object]:
    store, data = build_demo()
    candidates = data["candidates"]
    print("\n=== 本地图谱 demo ===")
    print(f"记忆节点: {len(store.list_memories(USER_ID))}")
    print(f"图谱边: {len(store.list_edges(USER_ID))}")
    print("\n召回的历史事件:")
    for hit in candidates:
        print(f"- {hit.memory.summary} (score={hit.score})")
    print("\n待确认洞察:")
    print(f"- {data['insight'].content}")
    print(f"- 洞察状态: {data['insight'].status.value}")
    print(f"- same_pattern 边状态: {data['pattern_edge'].status.value}")
    return data


def run_mem0(data: dict[str, object]) -> None:
    from .mem0_graph_store import Mem0GraphAdapter

    adapter = Mem0GraphAdapter.from_env()
    for key in ("mentor", "old_event", "current_event"):
        adapter.add_memory(data[key])

    result = adapter.search("新环境中受到评价时发生过什么？", USER_ID, top_k=3)
    print("\n=== Mem0 Graph Memory ===")
    for hit in result.get("results", []):
        print(f"- {hit.get('memory', hit)}")
    print("\nMem0 返回的关系:")
    for relation in result.get("relations", []):
        print(f"- {relation}")
    print("\npending 洞察未同步；same_pattern 候选边仍由本项目管理。")


def main() -> None:
    parser = argparse.ArgumentParser(description="心理成长记忆图谱 demo")
    parser.add_argument(
        "--backend", choices=("local", "mem0"), default="local", help="存储后端"
    )
    args = parser.parse_args()
    data = run_local()
    if args.backend == "mem0":
        run_mem0(data)


if __name__ == "__main__":
    main()
