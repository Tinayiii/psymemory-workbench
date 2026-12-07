"""STDIO MCP entry point for the read-only Personal Memory Port."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Annotated, Literal

from mcp.server import MCPServer
from pydantic import BaseModel, Field

from .authorization import AuthorizationService
from .recall import RecallService
from .storage import PortDenied


class ToolResponse(BaseModel):
    items: list[dict] = Field(default_factory=list)
    truncated: bool = False
    error: str | None = None


def build_server(service: RecallService) -> MCPServer:
    server = MCPServer(
        name="psy-memory-port",
        title="Psy Memory Personal Memory Port",
        description="Read-only access to user-authorized local memories.",
        version="0.1.0",
    )

    @server.tool(
        name="memory_search",
        description=(
            "Search only the memory categories authorized for this connection. "
            "Returns an empty items list when no eligible memory matches. "
            "Each result includes created_at, the memory creation time. Basic information also includes temporal_scope (current, past, or unspecified). For mutually exclusive statements, compare applicability, content, and creation time; use the newer current fact and retain additive preferences. "
            "Results labelled model_organized with confirmed=false are model interpretations awaiting user review. "
            "limit must be an integer from 1 to 5. A non-null error means the request failed; "
            "items=[] with error=null means the authorized search found no eligible match."
        ),
        structured_output=True,
    )
    def memory_search(
        query: Annotated[str, Field(min_length=1, max_length=2000,
                                    description="Non-empty search text, up to 2000 characters.")],
        focus: Literal[
            "auto",
            "event",
            "person",
            "answer",
            "resource",
            "pattern",
            "insight",
            "basic_fact",
        ] = "auto",
        limit: Annotated[int, Field(ge=1, le=5,
                                    description="Maximum number of results, from 1 to 5.")] = 5,
        context_summary: Annotated[str | None, Field(max_length=1000,
                                    description="Optional search context, up to 1000 characters.")] = None,
    ) -> ToolResponse:
        try:
            return ToolResponse(
                **service.search(
                    query,
                    focus=focus,
                    limit=limit,
                    context_summary=context_summary,
                )
            )
        except PortDenied as error:
            return ToolResponse(error=error.code)
        except Exception:
            return ToolResponse(error="unavailable")

    @server.tool(
        name="memory_get_evidence",
        description="Expand one opaque evidence_ref returned by memory_search.",
        structured_output=True,
    )
    def memory_get_evidence(evidence_ref: str) -> ToolResponse:
        try:
            return ToolResponse(**service.get_evidence(evidence_ref))
        except PortDenied as error:
            return ToolResponse(error=error.code)
        except Exception:
            return ToolResponse(error="unavailable")

    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="psy-memory-port")
    parser.add_argument("--control-root", required=True)
    parser.add_argument("--connection-id", required=True)
    args = parser.parse_args(argv)
    try:
        authorization = AuthorizationService(Path(args.control_root))
        context = authorization.connection_context(args.connection_id)
        service = RecallService(authorization, context)
    except Exception:
        print("Memory Port startup failed.", file=sys.stderr)
        return 2
    try:
        build_server(service).run("stdio")
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
