"""Memory tools: let the agent actively query deeper layers on demand."""

from __future__ import annotations

from .registry import ToolSpec


def _search(args: dict, rt) -> str:
    if rt.memory is None:
        return "(memory disabled)"
    results = rt.memory.search(str(args.get("query") or ""),
                               k=int(args.get("k") or 5))
    rt.memory.log_adoption("search", {"query": args.get("query"),
                                      "hits": len(results)})
    return "\n".join(results) or "(no hits)"


def _note(args: dict, rt) -> str:
    if rt.memory is None:
        return "(memory disabled)"
    rule = str(args.get("rule") or "").strip()
    if not rule:
        return "ERROR: rule is required"
    rt.memory.write_learning(rule, source_task=str(args.get("source_task") or ""))
    return "note recorded (L2, validation_status=observation)"


def memory_specs() -> list[ToolSpec]:
    return [
        ToolSpec("memory_search",
                 "Search the four-layer memory + graphiti knowledge graph for "
                 "relevant past experience.",
                 {"type": "object",
                  "properties": {"query": {"type": "string"},
                                 "k": {"type": "integer"}},
                  "required": ["query"]}, _search, tags=("memory",)),
        ToolSpec("memory_note",
                 "Record a learned rule as an L2 observation note (low "
                 "confidence until offline dream validates it).",
                 {"type": "object",
                  "properties": {"rule": {"type": "string"},
                                 "source_task": {"type": "string"}},
                  "required": ["rule"]}, _note, tags=("memory",)),
    ]