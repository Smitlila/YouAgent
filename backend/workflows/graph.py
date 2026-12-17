"""The creative pipeline as a LangGraph graph (D-007). State holds IDs only.

    research → script → storyboard → spend_gate → narrate → align → retime → visuals
             → render → qa → review_gate

Every edge is conditional: a node that halts the run (failed, blocked, canceled) routes
straight to END. Nodes are tagged with the Celery queue they run on; the executor pauses
before a node that belongs to another queue and hands the run over (D-008: media work runs
on the `media` queue with concurrency 1).
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from functools import partial
from itertools import pairwise
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from backend.domain.enums import WorkflowStep
from backend.workflows import nodes
from backend.workflows.context import WorkflowContext
from backend.workflows.nodes import GraphState


class Queue(StrEnum):
    DEFAULT = "default"
    MEDIA = "media"


REVIEW_GATE = "review_gate"
ORDER: tuple[str, ...] = (
    WorkflowStep.RESEARCH.value,
    WorkflowStep.SCRIPT.value,
    WorkflowStep.STORYBOARD.value,
    WorkflowStep.SPEND_GATE.value,
    WorkflowStep.NARRATE.value,
    WorkflowStep.ALIGN.value,
    WorkflowStep.RETIME.value,
    WorkflowStep.VISUALS.value,
    WorkflowStep.RENDER.value,
    WorkflowStep.QA.value,
    REVIEW_GATE,
)
NODE_QUEUES: dict[str, Queue] = {
    WorkflowStep.RESEARCH.value: Queue.DEFAULT,
    WorkflowStep.SCRIPT.value: Queue.DEFAULT,
    WorkflowStep.STORYBOARD.value: Queue.DEFAULT,
    WorkflowStep.SPEND_GATE.value: Queue.DEFAULT,
    WorkflowStep.NARRATE.value: Queue.MEDIA,
    WorkflowStep.ALIGN.value: Queue.MEDIA,
    WorkflowStep.RETIME.value: Queue.MEDIA,
    WorkflowStep.VISUALS.value: Queue.MEDIA,
    # FFmpeg rendering is media work (concurrency 1); QA and the gate are light.
    WorkflowStep.RENDER.value: Queue.MEDIA,
    WorkflowStep.QA.value: Queue.DEFAULT,
    REVIEW_GATE: Queue.DEFAULT,
}


def _route(next_node: str) -> Callable[[GraphState], str]:
    def route(state: GraphState) -> str:
        return END if state.get("halted") else next_node

    return route


def build_graph(
    ctx: WorkflowContext, checkpointer: BaseCheckpointSaver[Any]
) -> CompiledStateGraph[GraphState, Any, GraphState, GraphState]:
    graph: StateGraph[GraphState, Any, GraphState, GraphState] = StateGraph(GraphState)
    for step, spec in nodes.STEPS.items():
        graph.add_node(step.value, partial(nodes.run_step, ctx, step=step, **spec))
    graph.add_node(WorkflowStep.SPEND_GATE.value, partial(nodes.spend_gate, ctx))
    graph.add_node(REVIEW_GATE, partial(nodes.review_gate, ctx))
    graph.add_edge(START, ORDER[0])
    for current, following in pairwise(ORDER):
        graph.add_conditional_edges(current, _route(following), [following, END])
    graph.add_edge(ORDER[-1], END)
    return graph.compile(checkpointer=checkpointer)
