"""Flowforge execution engine: DAG scheduling, typed I/O, retries with
backoff, human-approval pauses, partial-failure semantics, run history
and immutable flow versioning.

Model
-----
A flow is a DAG of nodes. Each node has a type, a config, an input schema
and an output schema (field -> type name). Edges wire an upstream node's
output into the run context under that node's id, so downstream
expressions read ``fetch_user.email`` etc. Condition nodes activate one
of two labelled edge sets (``true`` / ``false``); nodes whose every
incoming edge is inactive are skipped, which is how branching and
partial failure compose without special cases in the scheduler.

Failure semantics are per node: ``fail_fast`` (default) aborts the run,
``continue`` records the failure and lets independent branches proceed
(dependents of the failed node are skipped), ``retry`` is expressed via
``max_attempts`` + exponential backoff with seeded jitter. Approval
nodes pause the run in ``waiting_approval`` until ``resume()`` is called
with a decision; the run record is the history, kept in memory here and
a table in production.
"""
from __future__ import annotations

import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .expressions import evaluate_source, parse

NODE_TYPES = ("input", "transform", "condition", "action", "approval", "output")
FIELD_TYPES = ("string", "number", "boolean", "object", "array", "any")
ON_ERROR = ("fail_fast", "continue")


class FlowError(ValueError):
    """Invalid flow definition or run operation."""


@dataclass
class Node:
    id: str
    type: str
    config: dict[str, Any] = field(default_factory=dict)
    input_schema: dict[str, str] = field(default_factory=dict)
    output_schema: dict[str, str] = field(default_factory=dict)
    max_attempts: int = 1
    backoff_base_seconds: float = 0.1
    on_error: str = "fail_fast"

    def __post_init__(self) -> None:
        if not self.id or not self.id.replace("_", "").isalnum():
            raise FlowError(f"node id must be alphanumeric/underscore: {self.id!r}")
        if self.type not in NODE_TYPES:
            raise FlowError(f"unknown node type {self.type!r}; use one of {NODE_TYPES}")
        if self.on_error not in ON_ERROR:
            raise FlowError(f"on_error must be one of {ON_ERROR}")
        if self.max_attempts < 1:
            raise FlowError("max_attempts must be >= 1")
        for schema_name, schema in (("input", self.input_schema), ("output", self.output_schema)):
            for fname, ftype in schema.items():
                if ftype not in FIELD_TYPES:
                    raise FlowError(f"{schema_name} field {fname!r}: bad type {ftype!r}")
        if self.type in ("transform", "condition") and "expression" not in self.config:
            raise FlowError(f"{self.type} node {self.id!r} needs config.expression")
        if self.type in ("transform", "condition"):
            parse(self.config["expression"])  # fail at definition time, not mid-run
        if self.type == "action" and "action" not in self.config:
            raise FlowError(f"action node {self.id!r} needs config.action")


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    label: str | None = None  # "true"/"false" out of condition nodes


@dataclass
class Flow:
    id: str
    name: str
    nodes: list[Node]
    edges: list[Edge]
    version: int = 1

    def node(self, node_id: str) -> Node:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise FlowError(f"unknown node {node_id!r}")

    def validate(self) -> list[str]:
        """Return topological order; raise FlowError on any structural flaw."""
        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise FlowError("duplicate node ids")
        id_set = set(ids)
        for e in self.edges:
            if e.source not in id_set or e.target not in id_set:
                raise FlowError(f"edge references unknown node: {e.source}->{e.target}")
            if e.source == e.target:
                raise FlowError(f"self-loop on node {e.source!r}")
            src = self.node(e.source)
            if src.type == "condition" and e.label not in ("true", "false"):
                raise FlowError(
                    f"edge out of condition {e.source!r} needs label true/false")
            if src.type != "condition" and e.label is not None:
                raise FlowError(f"labelled edge out of non-condition {e.source!r}")
        return self.topological_order()

    def topological_order(self) -> list[str]:
        """Kahn's algorithm; leftover nodes mean a cycle."""
        indegree = {n.id: 0 for n in self.nodes}
        outgoing: dict[str, list[str]] = {n.id: [] for n in self.nodes}
        for e in self.edges:
            indegree[e.target] += 1
            outgoing[e.source].append(e.target)
        queue = sorted(nid for nid, d in indegree.items() if d == 0)
        order: list[str] = []
        while queue:
            nid = queue.pop(0)
            order.append(nid)
            for nxt in sorted(outgoing[nid]):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
            queue.sort()
        if len(order) != len(self.nodes):
            remaining = sorted(set(indegree) - set(order))
            raise FlowError(f"cycle detected involving nodes: {remaining}")
        return order

    def incoming(self, node_id: str) -> list[Edge]:
        return [e for e in self.edges if e.target == node_id]


class FlowRegistry:
    """Drafts are mutable; published versions are immutable snapshots.

    A run always pins the exact version it started on, so editing a live
    flow never changes a run in flight — the versioning rule every
    automation platform eventually learns the hard way.
    """

    def __init__(self) -> None:
        self._drafts: dict[str, Flow] = {}
        self._versions: dict[str, dict[int, Flow]] = {}

    def save_draft(self, flow: Flow) -> None:
        flow.validate()
        self._drafts[flow.id] = flow

    def publish(self, flow_id: str) -> Flow:
        import copy

        draft = self._drafts.get(flow_id)
        if draft is None:
            raise FlowError(f"no draft for flow {flow_id!r}")
        versions = self._versions.setdefault(flow_id, {})
        published = copy.deepcopy(draft)
        published.version = (max(versions) + 1) if versions else 1
        published.validate()
        versions[published.version] = published
        return copy.deepcopy(published)

    def get(self, flow_id: str, version: int | None = None) -> Flow:
        import copy

        versions = self._versions.get(flow_id, {})
        if not versions:
            raise FlowError(f"flow {flow_id!r} has no published versions")
        v = version if version is not None else max(versions)
        if v not in versions:
            raise FlowError(f"flow {flow_id!r} has no version {v}")
        return copy.deepcopy(versions[v])

    def versions(self, flow_id: str) -> list[int]:
        return sorted(self._versions.get(flow_id, {}))


def check_schema(schema: dict[str, str], value: Any, what: str) -> None:
    if not schema:
        return
    if not isinstance(value, dict):
        raise FlowError(f"{what}: expected object, got {type(value).__name__}")
    for fname, ftype in schema.items():
        if fname not in value:
            raise FlowError(f"{what}: missing required field {fname!r}")
        v = value[fname]
        ok = {
            "string": isinstance(v, str),
            "number": isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": isinstance(v, bool),
            "object": isinstance(v, dict),
            "array": isinstance(v, list),
            "any": True,
        }[ftype]
        if not ok:
            raise FlowError(
                f"{what}: field {fname!r} expected {ftype}, got {type(v).__name__}")


@dataclass
class NodeRun:
    node_id: str
    status: str = "pending"  # pending|running|succeeded|failed|skipped|waiting
    attempts: int = 0
    output: Any = None
    error: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    backoff_delays: list[float] = field(default_factory=list)


@dataclass
class RunRecord:
    id: str
    flow_id: str
    flow_version: int
    status: str = "running"  # running|waiting_approval|succeeded|failed|partial
    node_runs: dict[str, NodeRun] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    waiting_on: str | None = None

    def trace(self) -> list[dict[str, Any]]:
        return [
            {"node": nr.node_id, "status": nr.status, "attempts": nr.attempts,
             "error": nr.error, "backoff_delays": nr.backoff_delays}
            for nr in self.node_runs.values()
        ]


class Engine:
    """Executes flows. Actions are callables registered by name; in
    production these are HTTP calls / integration connectors, here they
    are local functions (labelled mocks in demos)."""

    def __init__(self, sleeper: Callable[[float], None] | None = None,
                 seed: int = 7) -> None:
        self.actions: dict[str, Callable[[dict, dict], Any]] = {}
        self.runs: dict[str, RunRecord] = {}
        self._sleeper = sleeper if sleeper is not None else time.sleep
        self._rng = random.Random(seed)

    def register_action(self, name: str, fn: Callable[[dict, dict], Any]) -> None:
        self.actions[name] = fn

    # -- run lifecycle -----------------------------------------------------
    def start(self, flow: Flow, trigger_input: dict[str, Any]) -> RunRecord:
        order = flow.validate()
        run = RunRecord(id=uuid.uuid4().hex[:12], flow_id=flow.id,
                        flow_version=flow.version)
        run.node_runs = {nid: NodeRun(node_id=nid) for nid in order}
        run.context["input"] = trigger_input
        self.runs[run.id] = run
        self._execute(flow, run, order, approvals={})
        return run

    def resume(self, flow: Flow, run_id: str, approved: bool,
               approver: str = "human") -> RunRecord:
        run = self.runs.get(run_id)
        if run is None:
            raise FlowError(f"unknown run {run_id!r}")
        if run.status != "waiting_approval" or run.waiting_on is None:
            raise FlowError(f"run {run_id} is not waiting for approval")
        if flow.version != run.flow_version or flow.id != run.flow_id:
            raise FlowError("resume must use the flow version the run started on")
        node_id = run.waiting_on
        run.waiting_on = None
        run.status = "running"
        self._execute(flow, run, flow.topological_order(),
                      approvals={node_id: (approved, approver)})
        return run

    # -- internals ---------------------------------------------------------
    def _execute(self, flow: Flow, run: RunRecord, order: list[str],
                 approvals: dict[str, tuple[bool, str]]) -> None:
        active_edges: set[tuple[str, str]] = set()
        # Rebuild activation from already-finished nodes on resume.
        for e in flow.edges:
            src_run = run.node_runs[e.source]
            if src_run.status == "succeeded":
                if flow.node(e.source).type == "condition":
                    if e.label == str(bool(src_run.output.get("result"))).lower():
                        active_edges.add((e.source, e.target))
                else:
                    active_edges.add((e.source, e.target))

        for node_id in order:
            node = flow.node(node_id)
            nr = run.node_runs[node_id]
            if nr.status in ("succeeded", "skipped"):
                continue
            if nr.status == "failed" and node.on_error == "continue":
                continue
            incoming = flow.incoming(node_id)
            if incoming and not any((e.source, e.target) in active_edges for e in incoming):
                # Every path into this node is inactive (branch not taken
                # or upstream failed with continue): skip, don't fail.
                if any(run.node_runs[e.source].status in ("pending", "waiting")
                       for e in incoming):
                    continue  # upstream not decided yet (approval pause)
                nr.status = "skipped"
                run.context.setdefault(node_id, {})  # joins can coalesce over it
                continue
            if node.type == "approval" and node_id not in approvals:
                nr.status = "waiting"
                run.status = "waiting_approval"
                run.waiting_on = node_id
                return
            outcome = self._run_node(flow, node, run, approvals)
            if outcome == "failed" and node.on_error == "fail_fast":
                run.status = "failed"
                run.finished_at = time.time()
                for other in run.node_runs.values():
                    if other.status == "pending":
                        other.status = "skipped"
                return
            if outcome == "succeeded":
                if node.type == "condition":
                    label = str(bool(nr.output.get("result"))).lower()
                    for e in flow.edges:
                        if e.source == node_id and e.label == label:
                            active_edges.add((e.source, e.target))
                else:
                    for e in flow.edges:
                        if e.source == node_id:
                            active_edges.add((e.source, e.target))

        if run.status == "waiting_approval":
            return
        statuses = {nr.status for nr in run.node_runs.values()}
        if "failed" in statuses:
            run.status = "partial"
        elif statuses <= {"succeeded", "skipped"}:
            run.status = "succeeded"
        run.finished_at = time.time()

    def _run_node(self, flow: Flow, node: Node, run: RunRecord,
                  approvals: dict[str, tuple[bool, str]]) -> str:
        nr = run.node_runs[node.id]
        nr.status = "running"
        nr.started_at = time.time()
        last_error: Exception | None = None
        for attempt in range(1, node.max_attempts + 1):
            nr.attempts = attempt
            try:
                output = self._dispatch(node, run, approvals)
                check_schema(node.output_schema, output, f"node {node.id} output")
                nr.output = output
                nr.status = "succeeded"
                nr.error = None
                nr.finished_at = time.time()
                run.context[node.id] = output
                return "succeeded"
            except Exception as exc:  # node failure is data, not a crash
                last_error = exc
                if attempt < node.max_attempts:
                    delay = node.backoff_base_seconds * (2 ** (attempt - 1))
                    delay += self._rng.uniform(0, node.backoff_base_seconds)
                    nr.backoff_delays.append(round(delay, 4))
                    self._sleeper(delay)
        nr.status = "failed"
        run.context.setdefault(node.id, {})
        nr.error = f"{type(last_error).__name__}: {last_error}"
        nr.finished_at = time.time()
        return "failed"

    def _dispatch(self, node: Node, run: RunRecord,
                  approvals: dict[str, tuple[bool, str]]) -> Any:
        ctx = run.context
        if node.type == "input":
            check_schema(node.input_schema, ctx["input"], "trigger input")
            return dict(ctx["input"])
        if node.type == "transform":
            check_schema(node.input_schema, ctx.get("input", {}), f"node {node.id} input")
            value = evaluate_source(node.config["expression"], ctx)
            field_name = node.config.get("field", "value")
            return value if isinstance(value, dict) else {field_name: value}
        if node.type == "condition":
            value = evaluate_source(node.config["expression"], ctx)
            return {"result": bool(value)}
        if node.type == "action":
            name = node.config["action"]
            fn = self.actions.get(name)
            if fn is None:
                raise FlowError(f"action {name!r} is not registered")
            params = {}
            for key, expr in node.config.get("params", {}).items():
                params[key] = evaluate_source(expr, ctx) if isinstance(expr, str) else expr
            check_schema(node.input_schema, params, f"node {node.id} input")
            result = fn(params, ctx)
            return result if isinstance(result, dict) else {"value": result}
        if node.type == "approval":
            approved, approver = approvals[node.id]
            if not approved:
                raise FlowError(f"rejected by {approver}")
            return {"approved": True, "approver": approver,
                    "prompt": node.config.get("prompt", "Approve?")}
        if node.type == "output":
            mapping = node.config.get("mapping", {})
            if mapping:
                return {k: evaluate_source(v, ctx) for k, v in mapping.items()}
            return {"context_keys": sorted(k for k in ctx if k != node.id)}
        raise FlowError(f"unhandled node type {node.type!r}")  # pragma: no cover
