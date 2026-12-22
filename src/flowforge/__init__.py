"""Flowforge: workflow automation engine (DAG execution, typed node I/O,
retries/backoff, human approval, safe expression language, versioning)."""
from .engine import Edge, Engine, Flow, FlowError, FlowRegistry, Node, RunRecord
from .expressions import ExpressionError, evaluate_source, parse

__all__ = ["Edge", "Engine", "ExpressionError", "Flow", "FlowError",
           "FlowRegistry", "Node", "RunRecord", "evaluate_source", "parse"]
__version__ = "0.1.0"
