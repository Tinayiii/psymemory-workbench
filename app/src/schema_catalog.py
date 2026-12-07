"""Validated schema-therapy catalog used by extraction and local scoring."""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any


CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "schema_catalog.zh.yaml"
REFERENCE_PATH = Path(__file__).resolve().parent.parent / "docs" / "references" / "schema_therapy_reference_zh.md"
REQUIRED_FIELDS = {
    "schema_id",
    "schema_domain",
    "definition_core",
    "core_expectations",
    "trigger_signatures",
    "self_relevant_appraisals",
    "coping_patterns",
    "belongs_when",
    "not_belongs_when",
    "objective_stressor_checks",
    "adjacent_schema_distinctions",
    "corrective_or_resource_patterns",
    "source_refs",
    "source_detail",
    "emotion_source",
    "emotion_terms",
}
REQUIRED_LIST_FIELDS = {
    "core_expectations",
    "trigger_signatures",
    "self_relevant_appraisals",
    "belongs_when",
    "not_belongs_when",
    "objective_stressor_checks",
    "adjacent_schema_distinctions",
    "corrective_or_resource_patterns",
    "source_refs",
    "emotion_terms",
}
REQUIRED_STRING_FIELDS = {"schema_id", "schema_domain", "definition_core"}
OBJECTIVE_STRESSOR_CHECK_FIELD = "objective_stressor_checks"
STRUCTURE_DIMENSIONS = {
    "trigger_signature",
    "self_relevant_appraisal",
    "emotion_body_response",
    "coping_behavior",
    "outcome_or_aftereffect",
}
MAX_COMPACT_CATALOG_CHARS = 6_000

EMOTION_FAMILY_ALIASES = {
    "shame": {"羞耻", "羞愧", "自责", "内疚", "丢脸"},
    "anxiety": {"焦虑", "紧张", "担忧", "害怕", "恐惧", "不安", "恐慌", "警惕", "紧绷", "急迫"},
    "sadness": {"悲伤", "难过", "伤心", "失落", "沮丧", "空虚", "孤独", "无望", "痛苦"},
    "anger": {"愤怒", "生气", "恼火", "委屈", "不甘", "烦躁", "暴怒", "怨恨", "厌恶"},
    "disappointment": {"失望", "落空", "被辜负", "挫败", "后悔"},
    "calm": {"安心", "平静", "踏实", "放松", "轻松"},
    "joy": {"开心", "快乐", "喜悦", "兴奋", "满足", "自豪"},
    "helplessness": {"无助", "无力", "绝望", "崩溃"},
}


@lru_cache(maxsize=1)
def load_schema_catalog() -> dict[str, Any]:
    """Load JSON-compatible YAML without adding a YAML runtime dependency."""

    payload = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    schemas = payload.get("schemas")
    if not isinstance(payload.get("version"), str) or not isinstance(schemas, list):
        raise ValueError("schema catalog 缺少 version 或 schemas")
    if payload.get("source_kind") != "psymemory-original-v1":
        derived = payload.get("derived_from")
        reference_digest = hashlib.sha256(REFERENCE_PATH.read_bytes()).hexdigest()
        if not isinstance(derived, dict) or derived.get("reference_sha256") != reference_digest:
            raise ValueError("schema catalog 与图式参考文档不同步，请运行 scripts/build_schema_catalog.py")
    seen: set[str] = set()
    for schema in schemas:
        if not isinstance(schema, dict) or REQUIRED_FIELDS - schema.keys():
            raise ValueError("schema catalog 条目字段不完整")
        if any(
            not isinstance(schema.get(field), str) or not str(schema[field]).strip()
            for field in REQUIRED_STRING_FIELDS
        ):
            raise ValueError("schema catalog 条目包含空的字符串字段")
        for field in REQUIRED_LIST_FIELDS:
            values = schema.get(field)
            if not isinstance(values, list) or not values or any(
                not isinstance(value, str) or not value.strip() for value in values
            ):
                raise ValueError(f"{schema.get('schema_id', 'unknown')} 的 {field} 必须是非空字符串数组")
        coping_patterns = schema.get("coping_patterns")
        if not isinstance(coping_patterns, dict) or not coping_patterns:
            raise ValueError(f"{schema.get('schema_id', 'unknown')} 缺少 coping_patterns")
        if any(
            not isinstance(style, str)
            or not style.strip()
            or not isinstance(values, list)
            or not values
            or any(not isinstance(value, str) or not value.strip() for value in values)
            for style, values in coping_patterns.items()
        ):
            raise ValueError(f"{schema.get('schema_id', 'unknown')} 的 coping_patterns 类型不合法")
        schema_id = str(schema["schema_id"])
        if schema_id in seen:
            raise ValueError(f"schema_id 重复: {schema_id}")
        source_detail = schema.get("source_detail")
        if (
            not isinstance(source_detail, dict)
            or not isinstance(source_detail.get("sections"), list)
            or not source_detail["sections"]
            or any(
                not isinstance(section, dict)
                or not isinstance(section.get("heading"), str)
                or not isinstance(section.get("markdown"), str)
                for section in source_detail["sections"]
            )
        ):
            raise ValueError(f"{schema_id} 缺少完整 reference sections")
        emotion_source = schema.get("emotion_source")
        if not isinstance(emotion_source, dict) or not isinstance(
            emotion_source.get("markdown"), str
        ):
            raise ValueError(f"{schema_id} 缺少 reference-derived emotion source")
        if not isinstance(schema.get("emotion_terms"), list) or not schema["emotion_terms"]:
            raise ValueError(f"{schema_id} 缺少 reference-derived emotion terms")
        seen.add(schema_id)
    if len(seen) != 18:
        raise ValueError(f"schema catalog 必须包含 18 个图式，当前为 {len(seen)}")
    return payload


def schema_catalog_index() -> dict[str, dict[str, Any]]:
    return {item["schema_id"]: item for item in load_schema_catalog()["schemas"]}


def schema_check_id(
    schema_id: str,
    *,
    field: str = OBJECTIVE_STRESSOR_CHECK_FIELD,
    ordinal: int,
) -> str:
    """Return the stable identity for one catalog check.

    The ordinal is one-based and refers to the check's position in the
    reviewed catalog.  The natural-language question is deliberately not
    part of the identity, so wording edits do not make model responses
    impossible to reconcile with the same catalog version.
    """

    return f"{schema_id}:{field}:{ordinal}"


def schema_objective_stressor_checks(
    schema_id: str | None = None,
) -> list[dict[str, str]]:
    """Return canonical objective-stressor checks with stable IDs."""

    catalog = load_schema_catalog()
    version = str(catalog["version"])
    selected = [
        item
        for item in catalog["schemas"]
        if schema_id is None or item["schema_id"] == schema_id
    ]
    checks: list[dict[str, str]] = []
    for item in selected:
        for ordinal, question in enumerate(
            item[OBJECTIVE_STRESSOR_CHECK_FIELD], start=1
        ):
            checks.append(
                {
                    "schema_id": item["schema_id"],
                    "check_id": schema_check_id(
                        item["schema_id"],
                        ordinal=ordinal,
                    ),
                    "canonical_check": question,
                    "catalog_version": version,
                }
            )
    return checks


@lru_cache(maxsize=1)
def schema_objective_stressor_check_index() -> dict[str, dict[str, str]]:
    """Index canonical checks by their stable ID for response validation."""

    return {
        item["check_id"]: item for item in schema_objective_stressor_checks()
    }


@lru_cache(maxsize=1)
def compact_schema_catalog() -> str:
    # Keep the provenance guard outside each schema row so the compact
    # projection can spend its character budget on the reviewed examples.
    lines: list[str] = ["提示：典型自我评价仅作识别参考，不是当前事件事实。"]
    for item in load_schema_catalog()["schemas"]:
        expectations = "；".join(item.get("core_expectations", [])[:2])
        triggers = "；".join(item.get("trigger_signatures", [])[:2])
        appraisals = "；".join(item.get("self_relevant_appraisals", [])[:2])
        belongs = "；".join(item.get("belongs_when", [])[:2])
        distinctions = "；".join(item.get("adjacent_schema_distinctions", [])[:2])
        exclusions = "；".join(item.get("not_belongs_when", [])[:2])
        objective_checks = "；".join(
            f"{schema_check_id(item['schema_id'], ordinal=ordinal)}:{question}"
            for ordinal, question in enumerate(
                item.get(OBJECTIVE_STRESSOR_CHECK_FIELD, [])[:2], start=1
            )
        )
        resource_patterns = "；".join(
            item.get("corrective_or_resource_patterns", [])[:2]
        )
        lines.append(
            "|".join(
                [
                    item["schema_id"],
                    item["schema_domain"],
                    f"定义={item['definition_core']}",
                    f"核心预期={expectations}",
                    f"常见触发={triggers}",
                    f"典型自我评价={appraisals}",
                    f"成立={belongs}",
                    f"区分={distinctions}",
                    f"排除={exclusions}",
                    f"客观压力检查={objective_checks}",
                    f"资源提示={resource_patterns}",
                ]
            )
        )
    compact = "\n".join(lines)
    if len(compact) > MAX_COMPACT_CATALOG_CHARS:
        raise ValueError("compact schema catalog 超过 6,000 字符预算")
    return compact


def schema_catalog_metadata() -> dict[str, str | int]:
    compact = compact_schema_catalog()
    return {
        "version": load_schema_catalog()["version"],
        "digest": hashlib.sha256(compact.encode("utf-8")).hexdigest()[:16],
        "characters": len(compact),
    }


@lru_cache(maxsize=1)
def schema_prototype_signatures() -> tuple[dict[str, str], ...]:
    """Build small, auditable prototype texts from the full reviewed catalog."""

    prototypes: list[dict[str, str]] = []
    for item in load_schema_catalog()["schemas"]:
        coping_patterns = item.get("coping_patterns") or {}
        variants = [
            (str(style), [str(value) for value in values])
            for style, values in coping_patterns.items()
            if isinstance(values, list) and values
        ] or [("general", [])]
        for style, coping in variants:
            fields = [
                ("定义", item.get("definition_core")),
                ("核心预期", "；".join(item.get("core_expectations", []))),
                ("触发", "；".join(item.get("trigger_signatures", []))),
                ("自我与关系意义", "；".join(item.get("self_relevant_appraisals", []))),
                ("情绪身体", "；".join(item.get("emotion_body_patterns", []))),
                ("应对", "；".join(coping)),
                ("成立条件", "；".join(item.get("belongs_when", []))),
            ]
            text = "\n".join(f"{label}：{value}" for label, value in fields if value)
            prototypes.append(
                {
                    "prototype_id": f"{item['schema_id']}:{style}",
                    "schema_id": item["schema_id"],
                    "schema_domain": item["schema_domain"],
                    "variant": style,
                    "text": text,
                }
            )
    return tuple(prototypes)


@lru_cache(maxsize=1)
def emotion_family_lexicon() -> dict[str, tuple[str, ...]]:
    """Return only aliases literally present in reviewed schema emotion sections."""

    source_text = "\n".join(
        str(item["emotion_source"]["markdown"])
        for item in load_schema_catalog()["schemas"]
    )
    return {
        family: tuple(sorted(term for term in aliases if term in source_text))
        for family, aliases in EMOTION_FAMILY_ALIASES.items()
    }


@lru_cache(maxsize=1)
def emotion_term_sources() -> dict[str, tuple[str, ...]]:
    """Map each reference-derived phrase to the schemas where it was documented."""

    sources: dict[str, list[str]] = {}
    for item in load_schema_catalog()["schemas"]:
        for term in item["emotion_terms"]:
            sources.setdefault(str(term), []).append(item["schema_id"])
    return {term: tuple(schema_ids) for term, schema_ids in sources.items()}


def matched_reference_emotion_terms(text: str) -> tuple[str, ...]:
    """Return documented emotion phrases literally present in event emotion text."""

    return tuple(
        sorted(
            (term for term in emotion_term_sources() if term and term in text),
            key=lambda term: (-len(term), term),
        )
    )


def validate_schema_signal(signal: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize one model proposal and enforce the event-level evidence gate."""

    schema_id = str(signal.get("schema") or "").strip().lower().replace("/", "_").replace("-", "_")
    aliases = {
        "abandonment_instability": "abandonment_instability",
        "defectiveness_shame": "defectiveness_shame",
        "social_isolation_alienation": "social_isolation_alienation",
        "unrelenting_standards_hypercriticalness": "unrelenting_standards",
        "approval_seeking_recognition_seeking": "approval_seeking",
        "insufficient_self_control_self_discipline": "insufficient_self_control",
        "vulnerability_to_harm_or_illness": "vulnerability_harm_illness",
    }
    schema_id = aliases.get(schema_id, schema_id)
    catalog_item = schema_catalog_index().get(schema_id)
    if catalog_item is None:
        return None

    evidence = signal.get("evidence")
    if isinstance(evidence, str):
        evidence = {"self_relevant_appraisal": evidence.strip()} if evidence.strip() else {}
    if not isinstance(evidence, dict):
        evidence = {}
    clean_evidence = {
        key: str(value).strip()[:500]
        for key, value in evidence.items()
        if key in STRUCTURE_DIMENSIONS and str(value or "").strip()
    }
    if "self_relevant_appraisal" not in clean_evidence or len(clean_evidence) < 2:
        return None
    try:
        confidence = min(max(float(signal.get("confidence", 0.0)), 0.0), 1.0)
    except (TypeError, ValueError):
        confidence = 0.0
    raw_counterevidence = signal.get("counterevidence")
    if isinstance(raw_counterevidence, str):
        raw_counterevidence = [raw_counterevidence]
    counterevidence = [
        str(item)[:500]
        for item in (raw_counterevidence if isinstance(raw_counterevidence, list) else [])
        if str(item).strip()
    ][:6]
    try:
        counterevidence_strength = min(
            max(float(signal.get("counterevidence_strength", 0.5 if counterevidence else 0.0)), 0.0),
            1.0,
        )
    except (TypeError, ValueError):
        counterevidence_strength = 0.5 if counterevidence else 0.0
    return {
        "schema": schema_id,
        "evidence": clean_evidence,
        "counterevidence": counterevidence,
        "counterevidence_strength": counterevidence_strength,
        "confidence": confidence,
    }
