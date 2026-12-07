"""Conservative cleanup for source text before external extraction."""

from __future__ import annotations

import re


_OCR_METADATA_LINE = re.compile(r"^>\s*(?:原始页\b|原图[：:]|OCR JSON[：:])")
_REVIEW_NOTE_LINE = re.compile(r"^\d+[.、]\s*")
_PERSON_PLACEHOLDER = re.compile(r"\[(?:人物|PERSON[_-]?)\d+\]", re.IGNORECASE)


def evidence_text_is_grounded(evidence_text: str, source_text: str) -> bool:
    """Match a quote to source text while allowing gateway person placeholders."""

    evidence = "".join(str(evidence_text or "").split())
    source = "".join(str(source_text or "").split())
    if not evidence or not source:
        return False
    if evidence in source:
        return True
    parts = _PERSON_PLACEHOLDER.split(evidence)
    if len(parts) == 1 or sum(len(part) for part in parts) < 4:
        return False
    pattern = ".{1,40}?".join(re.escape(part) for part in parts)
    return re.search(pattern, source) is not None


def strip_known_ocr_navigation(value: str) -> str:
    """Remove known OCR navigation while preserving uncertain diary prose."""

    lines = (
        str(value or "")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .split("\n")
    )
    cleaned: list[str] = []
    in_review_notes = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "待人工确认":
            in_review_notes = True
            continue
        if in_review_notes:
            if not stripped or _REVIEW_NOTE_LINE.match(stripped):
                continue
            if stripped == "---" or _OCR_METADATA_LINE.match(stripped):
                in_review_notes = False
                continue
            in_review_notes = False
        if _OCR_METADATA_LINE.match(stripped):
            continue
        if stripped == "---":
            following = next(
                (
                    candidate.strip()
                    for candidate in lines[index + 1 :]
                    if candidate.strip()
                ),
                "",
            )
            if _OCR_METADATA_LINE.match(following):
                continue
        cleaned.append(line)

    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return "\n".join(cleaned).strip()
