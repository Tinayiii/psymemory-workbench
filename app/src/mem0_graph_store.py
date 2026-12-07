"""Optional Mem0 Graph Memory adapter.

Mem0 owns semantic recall and extracted entity relations. The application keeps
its typed psychological nodes, confirmation state, and evidence edges locally.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .env_loader import load_local_env
from .enums import DialogueInsightStatus, MemoryType, SensitivityLevel
from .models import DialogueInsight, MemoryRecord
from .network_policy import assert_real_adapter_allowed


@dataclass(frozen=True, slots=True)
class _DeterministicMem0TestDouble:
    client: Any


class Mem0GraphAdapter:
    def __init__(self, client: Any) -> None:
        self._test_double = isinstance(client, _DeterministicMem0TestDouble)
        if not self._test_double:
            assert_real_adapter_allowed(purpose="Mem0 adapter")
        self.client = client.client if self._test_double else client

    @classmethod
    def for_test(cls, client: Any) -> "Mem0GraphAdapter":
        """Build an adapter around a deterministic in-process test double."""

        return cls(_DeterministicMem0TestDouble(client))

    @classmethod
    def from_env(cls) -> "Mem0GraphAdapter":
        assert_real_adapter_allowed(purpose="Mem0 adapter")
        load_local_env()
        try:
            from mem0 import Memory
        except ImportError as exc:
            raise RuntimeError(
                "尚未安装 Mem0 Graph 依赖，请运行: pip install -r requirements-mem0.txt"
            ) from exc

        graph_store = _graph_store_config()
        config = {
            "graph_store": graph_store,
            "custom_instructions": (
                "只提取用户明确表达的事件、人物、地点、资源和关系。"
                "不要推断心理诊断、核心信念、人格本质或创伤结论。"
            ),
        }
        return cls(Memory.from_config(config_dict=config))

    def add_memory(self, node: MemoryRecord) -> Any:
        self._assert_adapter_allowed()
        reason = self.sync_block_reason(node)
        if reason:
            raise ValueError(reason)

        return self.client.add(
            _memory_text(node),
            user_id=node.user_id,
            metadata={
                "app_memory_id": node.id,
                "memory_type": node.memory_type.value,
                "sensitivity": node.sensitivity.value,
                "user_verified": getattr(node, "user_verified", False),
            },
        )

    def search(self, query: str, user_id: str, top_k: int = 5) -> dict[str, Any]:
        self._assert_adapter_allowed()
        result = self.client.search(query, user_id=user_id, top_k=top_k)
        if isinstance(result, dict):
            return result
        return {"results": result, "relations": []}

    def _assert_adapter_allowed(self) -> None:
        if not self._test_double:
            assert_real_adapter_allowed(purpose="Mem0 adapter")

    @staticmethod
    def sync_block_reason(node: MemoryRecord) -> str | None:
        if isinstance(node, DialogueInsight) and node.status != DialogueInsightStatus.PROMOTED:
            return "pending 或 editing 洞察不能同步到 Mem0 长期记忆"
        if node.sensitivity == SensitivityLevel.TRAUMA:
            return "创伤内容默认不自动同步，需要单独授权流程"
        if node.memory_type in {
            MemoryType.PATTERN_BELIEF,
            MemoryType.USER_DYNAMICS_PROFILE,
            MemoryType.RESOURCE,
        } and not getattr(node, "user_verified", False):
            return "第二层心理记忆必须经用户确认后才能同步"
        return None


def _graph_store_config() -> dict[str, Any]:
    neo4j_values = (
        os.getenv("NEO4J_URL"),
        os.getenv("NEO4J_USERNAME"),
        os.getenv("NEO4J_PASSWORD"),
    )
    if all(neo4j_values):
        return {
            "provider": "neo4j",
            "config": {
                "url": neo4j_values[0],
                "username": neo4j_values[1],
                "password": neo4j_values[2],
                "database": os.getenv("NEO4J_DATABASE", "neo4j"),
                "threshold": float(os.getenv("MEM0_GRAPH_THRESHOLD", "0.75")),
            },
            "custom_prompt": (
                "Extract only explicit people, places, events, resources, and relations. "
                "Never infer diagnoses, personality essence, core beliefs, or trauma conclusions."
            ),
        }

    db_path = Path(os.getenv("MEM0_KUZU_PATH", ".data/mem0_graph.kuzu"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return {
        "provider": "kuzu",
        "config": {"db": str(db_path)},
        "custom_prompt": (
            "Extract only explicit people, places, events, resources, and relations. "
            "Never infer diagnoses, personality essence, core beliefs, or trauma conclusions."
        ),
    }


def _memory_text(node: MemoryRecord) -> str:
    if hasattr(node, "summary") and getattr(node, "summary"):
        return str(getattr(node, "summary"))
    if hasattr(node, "canonical_name"):
        canonical = getattr(node, "canonical_name") or "未知姓名"
        aliases = "、".join(getattr(node, "aliases", []))
        return f"重要人物：{canonical}；别名：{aliases or '无'}"
    if hasattr(node, "name"):
        return f"用户确认的资源：{getattr(node, 'name')}"
    if hasattr(node, "pattern_name"):
        return f"用户确认的阶段性模式：{getattr(node, 'pattern_name')}"
    if hasattr(node, "content"):
        return str(getattr(node, "content"))
    return node.model_dump_json()
