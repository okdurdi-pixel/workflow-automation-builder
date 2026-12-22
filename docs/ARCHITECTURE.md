# Flowforge architecture

## Components

| Component | File | Responsibility |
|---|---|---|
| Expression language | `src/flowforge/expressions.py` | Tokenizer, recursive-descent parser, AST evaluator; whitelist functions; no `eval()` |
| Flow model | `src/flowforge/engine.py` | `Node`/`Edge`/`Flow`, structural validation, Kahn topological order, cycle detection |
| Registry | `src/flowforge/engine.py` | Mutable drafts, immutable published versions, version pinning per run |
| Engine | `src/flowforge/engine.py` | Scheduling, typed I/O checks, retries/backoff, approval pauses, partial-failure semantics |
| Run history | `src/flowforge/engine.py` | `RunRecord` + per-node `NodeRun` (status, attempts, backoff delays, error, timings) |

## Execution model

1. `Engine.start(flow, trigger_input)` validates the DAG, creates a run
   record pinned to the flow version, seeds the context with `input`.
2. Nodes run in topological order. A node runs when at least one incoming
   edge is active; condition nodes activate only their `true` or `false`
   edges, other successful nodes activate all outgoing edges.
3. A node whose incoming edges are all inactive is `skipped` (branch not
   taken, or upstream failed under `continue`). Skipped/failed nodes put
   an empty object in the context so downstream joins can `coalesce()`
   over them instead of crashing.
4. Each attempt validates output against the node's output schema.
   Failures retry up to `max_attempts` with exponential backoff plus
   seeded jitter; the sleeper is injectable so tests never really sleep.
5. Approval nodes pause the run (`waiting_approval`) until
   `Engine.resume(...)` supplies a decision. Resume must present the
   same flow id+version the run started on.
6. Final status: `succeeded` (all succeeded/skipped), `partial` (some
   failed under `continue`, independent work completed), `failed`
   (a `fail_fast` node failed; the rest are skipped).

## Expression sandbox

Grammar: literals, variable paths into the run context (dict keys only),
indexing, arithmetic/comparison/boolean operators, ternary, list
literals, and whitelisted pure functions (`upper`, `coalesce`,
`contains`, …). Rejected at parse time: dunder/underscore names, imports,
`eval`/`exec`/`open`/`getattr`, method calls, statement separators,
oversized expressions. Field access on non-dict values raises instead of
touching Python attributes, so there is no path from an expression to a
host object. Expressions are parsed when a node is defined, so a bad
flow fails at save time, not mid-run.

## Typed node I/O

Schemas map field names to `string|number|boolean|object|array|any`.
Trigger input, action params and every node output are checked; a
violation fails that node with a field-level error in the run history.
Booleans are not numbers (Python's `bool` subclassing is handled).

## Invariants

- A published version never changes; editing creates a new draft/version.
- A run's behaviour is fully determined by its pinned version + input +
  approval decisions + action results.
- Every node ends in exactly one of succeeded/failed/skipped (or waiting
  while paused), and the trace explains which and why.
- No expression can call host code beyond the whitelist.

## What is deliberately not here

Persistence (run history is in memory), a scheduler/cron trigger, real
integration connectors (actions are registered local functions; demos
label them mocks), parallel branch execution, and a multi-user editor
backend. The README maps each to its production counterpart.
