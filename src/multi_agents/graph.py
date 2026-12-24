from __future__ import annotations

import logging
from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from src.multi_agents.checkpointer import get_checkpointer
from src.multi_agents.hitl_ledger_worker import hitl_ledger_worker
from src.multi_agents.parser_worker import parser_worker
from src.multi_agents.state import DocumentProcessingState
from src.multi_agents.supervisor import supervisor_node
from src.multi_agents.validator_worker import validator_worker

logger = logging.getLogger(__name__)

RouteTarget = Literal[
    "parser_worker",
    "validator_worker",
    "hitl_ledger_worker",
    "end",
]

_VALID_TARGETS: set[str] = {
    "parser_worker",
    "validator_worker",
    "hitl_ledger_worker",
    "end",
}

_compiled_default_graph: CompiledStateGraph | None = None


def route_from_supervisor(state: DocumentProcessingState) -> RouteTarget:
    """
    Reads `state['supervisor_decision']['next_node']` and routes to the
    target worker or terminates at `end`. Defaults safely to `end` on invalid values.
    """
    decision = state.get("supervisor_decision") or {}
    raw_next = decision.get("next_node")
    next_node = str(raw_next or "end").strip().lower()

    if next_node not in _VALID_TARGETS:
        logger.warning(
            "Supervisor returned unrecognized next_node=%r for thread=%s; terminating at END.",
            raw_next,
            state.get("thread_id"),
        )
        return "end"

    return next_node  # type: ignore[return-value]


def build_document_graph(
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """
    Constructs and compiles the Star-Topology LangGraph workflow:
      START -> supervisor
      supervisor -> (parser_worker | validator_worker | hitl_ledger_worker | END)
      parser_worker -> supervisor
      validator_worker -> supervisor
      hitl_ledger_worker -> supervisor
    """
    workflow = StateGraph(DocumentProcessingState)

    workflow.add_node("supervisor", supervisor_node)
    workflow.add_node("parser_worker", parser_worker)
    workflow.add_node("validator_worker", validator_worker)
    workflow.add_node("hitl_ledger_worker", hitl_ledger_worker)

    workflow.add_edge(START, "supervisor")

    workflow.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {
            "parser_worker": "parser_worker",
            "validator_worker": "validator_worker",
            "hitl_ledger_worker": "hitl_ledger_worker",
            "end": END,
        },
    )

    workflow.add_edge("parser_worker", "supervisor")
    workflow.add_edge("validator_worker", "supervisor")
    workflow.add_edge("hitl_ledger_worker", "supervisor")

    return workflow.compile(checkpointer=checkpointer)


async def get_compiled_graph(
    custom_checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """
    Resolves the checkpointer (`custom_checkpointer` for tests or Neon
    `AsyncPostgresSaver` for production) and returns a compiled `StateGraph`.
    """
    global _compiled_default_graph

    if custom_checkpointer is not None:
        return build_document_graph(checkpointer=custom_checkpointer)

    saver = await get_checkpointer()
    if _compiled_default_graph is None:
        _compiled_default_graph = build_document_graph(checkpointer=saver)
        logger.info("Compiled default document processing graph with checkpointer.")

    return _compiled_default_graph


def reset_compiled_graph_cache() -> None:
    """Clears cached compiled graph (useful in tests or pool resets)."""
    global _compiled_default_graph
    _compiled_default_graph = None