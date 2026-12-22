# Flowforge

A workflow automation engine: DAG execution, typed node I/O, retries with
backoff, human-approval steps, run history, and a safe expression
language with its own parser — no `eval()` anywhere.

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Tests](https://img.shields.io/badge/tests-27%20unittest-2ea44f)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-lightgrey)
![License](https://img.shields.io/badge/license-MIT-blue)

## Why this exists

Zapier, n8n, Make and every internal "automation platform" are the same
machine underneath: a DAG of typed steps, branching, retries when an
integration flakes, a human in the loop for the irreversible step, a
history that explains what happened, and small expressions gluing fields
together. Agent builders are converging on the same shape — deterministic
workflow around non-deterministic steps.

Flowforge implements that machine in dependency-free Python. Actions are
registered local functions standing in for integration connectors
(labelled mocks in the demo); everything around them — scheduling,
typing, sandboxing, failure semantics, versioning — is real.

## Features

| Capability | What it does | Where |
|---|---|---|
| DAG execution | Kahn topological scheduling; cycle and structural validation at definition time | `engine.py` |
| Node types | input, transform, condition, action, approval, output | `engine.py` |
| Typed node I/O | Field schemas (`string/number/boolean/object/array/any`) checked on trigger, params and every output | `engine.py` |
| Safe expressions | Own tokenizer + recursive-descent parser + evaluator; whitelist functions; no `eval()` | `expressions.py` |
| Retries + backoff | Per-node attempts, exponential backoff with seeded jitter, injectable sleeper | `engine.py` |
| Human approval | Run pauses in `waiting_approval`; resume with approve/reject, pinned to flow version | `engine.py` |
| Partial failure | `fail_fast` vs `continue`; dependents skip, independent branches finish, run ends `partial` | `engine.py` |
| Branching | Condition nodes activate `true`/`false` edges; inactive paths skip cleanly | `engine.py` |
| Run history | Per-node status, attempts, backoff delays, errors and timings in one trace | `engine.py` |
| Flow versioning | Mutable drafts, immutable published versions, runs pinned to their version | `engine.py` |

## Architecture

```mermaid
flowchart LR
    TRIG[Trigger input] --> ENG[Engine]
    REG[Flow registry<br/>drafts + published versions] --> ENG
    ENG --> VAL[Validate DAG<br/>topological order]
    VAL --> SCHED[Scheduler<br/>edge activation]
    SCHED --> NODES[Node dispatch<br/>transform / condition / action / approval / output]
    NODES --> EXPR[Expression parser + evaluator<br/>sandboxed]
    NODES --> ACT[Registered actions<br/>mock connectors locally]
    NODES --> HIST[Run history<br/>per-node trace]
    SCHED -. pause .-> HUMAN[Human approval]
    HUMAN -. resume, same version .-> SCHED
```

### Run flow

```mermaid
sequenceDiagram
    participant C as Caller
    participant E as Engine
    participant A as Action (mock)
    participant H as Human
    C->>E: start(flow v1, {total: 249, email: ...})
    E->>E: validate DAG, seed context with input
    E->>E: transform label = "big"; condition true
    E-->>H: pause at approval node (waiting_approval)
    H->>E: resume(run_id, approved=true)
    E->>A: send_email attempt 1
    A-->>E: 503 (mock)
    E->>E: backoff with jitter
    E->>A: send_email attempt 2
    A-->>E: {sent_to: ...}
    E-->>C: status succeeded, full per-node trace
```

## Quickstart

No installs, no API keys. Python 3.11+ standard library only.

```bash
make test    # 27 unittest cases, incl. sandbox escape attempts
make demo    # branching, approval pause, flaky action retry, sandbox
make bench   # expression throughput + flow execution overhead
```

Or open `web/index.html` for the canvas DAG editor with live run
tracing, an expression sandbox tester, and version publishing — same
semantics in vanilla JavaScript.

## Defining a flow

```python
from flowforge import Edge, Engine, Flow, FlowRegistry, Node

flow = Flow(
    id="order_alert", name="Order alert",
    nodes=[
        Node("start", "input",
             input_schema={"total": "number", "email": "string"}),
        Node("label", "transform",
             config={"expression": 'input.total > 100 ? "big" : "small"',
                     "field": "size"},
             output_schema={"size": "string"}),
        Node("is_big", "condition",
             config={"expression": "input.total > 100"}),
        Node("approve", "approval",
             config={"prompt": "Approve priority handling?"}),
        Node("notify", "action",
             config={"action": "send_email",
                     "params": {"to": "input.email"}},
             input_schema={"to": "string"},
             max_attempts=3, backoff_base_seconds=0.1),
        Node("done", "output",
             config={"mapping": {"size": "label.size"}}),
    ],
    edges=[
        Edge("start", "label"), Edge("label", "is_big"),
        Edge("is_big", "approve", "true"),
        Edge("is_big", "done", "false"),
        Edge("approve", "notify"), Edge("notify", "done"),
    ],
)

registry = FlowRegistry()
registry.save_draft(flow)
published = registry.publish("order_alert")   # immutable v1

engine = Engine()
engine.register_action("send_email", lambda p, c: {"sent_to": p["to"]})
run = engine.start(published, {"total": 249, "email": "buyer@example.com"})
# run.status == "waiting_approval"
run = engine.resume(published, run.id, approved=True, approver="om")
print(run.status, run.trace())
```

## The expression language

Expressions glue fields together without giving flow authors host code:

```text
input.total > 100 and upper(customer.tier) == "GOLD"
coalesce(nickname, first_name) + " <" + email + ">"
input.total > 100 ? "big" : "small"
contains(user.tags, "pro") and len(user.tags) > 1
```

Grammar: literals, context paths (dict keys only), indexing,
arithmetic/comparison/boolean operators, ternary, list literals, and
whitelisted pure functions (`len`, `upper`, `lower`, `trim`, `abs`,
`min`, `max`, `round`, `coalesce`, `contains`, `starts_with`,
`ends_with`, `str`, `number`).

Rejected at parse time — each one covered by a test:
`__import__('os')`, `input.__class__`, `eval('1+1')`, `open(...)`,
`getattr(...)`, `input['__class__']`, method calls, statement
separators, oversized expressions. Field access on a non-object raises
instead of touching Python attributes, so there is no path from an
expression to a host object. Expressions parse when the node is
defined, so a bad flow fails at save time, not mid-run.

## Demo output (real run, mock actions labelled)

`python3 demo.py`:

```text
published flow order_alert v1; topological order: ['start', 'label',
  'is_big', 'approve', 'log_small', 'notify', 'done']

== big order: pauses for approval ==
  run fc59420e2d6d: status=waiting_approval waiting_on=approve
  [backoff] sleeping 0.066s
  [mock email] to=buyer@example.com subject='Order big'
  after approval: status=succeeded
    output={'size': 'big', 'notified': 'buyer@example.com'}
    start      succeeded  attempts=1
    label      succeeded  attempts=1
    is_big     succeeded  attempts=1
    approve    succeeded  attempts=1
    log_small  skipped    attempts=0
    notify     succeeded  attempts=2  backoff=[0.0662]
    done       succeeded  attempts=1

== small order: false branch, no approval ==
  status=succeeded output={'size': 'small', 'notified': 'no'}

== expression sandbox ==
  "__import__('os')": rejected (forbidden name: '__import__')
  'input.__class__': rejected (forbidden name: '__class__')
  "eval('1+1')": rejected (forbidden name: 'eval')
```

## Benchmarks (local, labelled)

`python3 benchmarks/bench.py`, this machine, in-process:

| Operation | Throughput |
|---|---|
| Expression evaluation (pre-parsed AST) | ~232,000/s |
| Expression parsing | ~20,000/s |
| 7-node flow run (false branch, mock actions) | ~4,100 runs/s (0.245 ms/run) |

These measure engine overhead only — real actions are network calls and
dominate everything. Rerun before quoting.

## Design tradeoffs

- **Own parser over restricted `eval()`.** Restricted-globals `eval` is
  a known escape hatch via dunder traversal. A grammar with no attribute
  access, no imports and no arbitrary calls removes the bug class
  instead of filtering it. The language is smaller on purpose.
- **Branching as edge activation.** Condition nodes activate labelled
  edges; a node with no active incoming edge skips. Partial failure
  reuses the same mechanism — a failed `continue` node activates
  nothing, so dependents skip while independent branches finish. One
  mechanism, two features.
- **`partial` is a first-class status.** Half-succeeded runs are the
  norm in automation. Collapsing them into `failed` or `succeeded`
  hides what an operator needs to retry; the per-node trace says exactly
  what happened.
- **Approval pauses the same run, pinned to version.** One trace, and
  the human approves the flow as presented — resume against a changed
  version is rejected.
- **Immutable published versions.** Editing a live flow never changes a
  run in flight or makes a past run unexplainable. Rollback is running
  the previous version.
- **Sequential execution, for now.** Deterministic traces beat parallel
  speed at this scale; the scheduler already knows the DAG, so a worker
  pool is an extension, not a rewrite.

See `docs/DECISIONS.md` and `docs/ARCHITECTURE.md` for the full
reasoning and invariants.

## Honest production mapping

| Here | Production equivalent |
|---|---|
| Registered local functions | Integration connectors (HTTP, SaaS APIs) with credential vaults and OAuth |
| In-memory run history | Postgres run/node-run tables, retention and replay |
| Manual `start()` | Webhook/cron/polling triggers with dedupe and idempotency keys |
| Sequential scheduler | Worker queue with per-node concurrency, rate limits, dead-letter handling |
| Approval pause in-process | Durable pause: persisted run state, notification, timeout/escalation policy |
| Draft/publish registry in memory | Versioned flow store with diff, rollback, per-environment promotion |
| Typed field schemas | JSON Schema per connector, generated from OpenAPI where possible |

What this repo does **not** do: persistence, real connectors, triggers,
parallel execution, multi-user editing, or credential management. The
engine semantics those systems need are the part implemented here.

## Security notes

- No `eval`/`exec` anywhere; expressions are parsed into an AST over an
  allow-listed grammar and evaluated against plain dicts/lists/scalars.
- Sandbox escape attempts are enumerated in tests, including dunder
  traversal through both dot and index syntax.
- Expression length and AST size are capped, so a hostile flow cannot
  burn unbounded CPU at parse time.
- Typed schemas fail nodes with field-level errors instead of letting
  malformed data propagate downstream silently.
- Actions are the trust boundary: a registered action is host code by
  definition. In production they are connectors running with scoped
  credentials; here they are local functions you register yourself.
- No network surface and no dependencies beyond the standard library.

## Testing

```bash
make test
```

27 tests, including:

- Expression semantics: precedence, ternary, coalesce, string ops,
  indexing, missing-field-as-null, division by zero.
- 14 sandbox escape attempts, all rejected.
- DAG validation: cycles, self-loops, unknown edges, unlabelled
  condition edges, bad expressions failing at definition time.
- Execution: both branches, typed input/output violations, retry with
  backoff growth, `continue` partial failure, `fail_fast` skipping.
- Approval pause/resume/reject, resume with the wrong version rejected.
- Versioning: publish increments, published snapshots immutable under
  draft mutation.

## Roadmap

- Parallel branch execution on a worker pool with deterministic trace
  merging.
- Durable run store (SQLite first) so approval pauses survive restarts.
- Cron and webhook triggers with idempotency keys.
- Connector SDK shape: typed params from JSON Schema, credential
  references instead of raw secrets in flow config.
- Flow diff between versions and one-click rollback in the editor.
- Loop/iteration node over arrays with per-item failure policy.

## Interview Q&A

**Why not just use `eval()` with restricted globals?**
Because it is escapable: from any literal you can walk
`__class__.__subclasses__()` to `os` and beyond. Filtering names is a
blocklist game. A parser over a grammar that has no attribute access or
arbitrary calls makes the dangerous programs unrepresentable, which is
a stronger guarantee than checking them after the fact.

**How do branching and partial failure interact?**
They are the same mechanism. Edges activate when their source succeeds
(and matches the label, for conditions). A node with no active incoming
edge skips. So a failed node under `continue` automatically skips its
dependents while independent branches complete, and the run reports
`partial` with a trace showing exactly which path died.

**Why pin runs to a flow version?**
Two reasons: correctness (editing a live flow must not change a run
mid-flight, especially one paused for approval) and explainability (a
run from last week must be reproducible against the exact definition
that produced it). Immutable published versions give both; drafts stay
free to change.

**Where does idempotency belong?**
At the action boundary, not the scheduler. Retries mean an action may
run more than once, so connectors need idempotency keys derived from
run id + node id + attempt-invariant payload. The engine provides stable
run/node identity and attempt counts; the connector decides what
"already done" means for its API.

**What breaks first at scale?**
In-memory state: run history and paused approvals must become durable
before anything else, then sequential execution becomes the throughput
ceiling, then connector rate limits dominate scheduling decisions. The
semantics — typing, sandboxing, versioning, partial failure — carry
over unchanged.

## Repository layout

```text
src/flowforge/    expressions.py (parser/evaluator), engine.py (DAG, runs, versions)
tests/            expression, sandbox, DAG, execution, versioning tests
web/index.html    canvas DAG editor with live run tracing (vanilla JS)
demo.py           branching + approval + retry + sandbox demo
benchmarks/       expression and flow throughput, labelled local numbers
docs/             ARCHITECTURE.md, DECISIONS.md
```

## License

MIT — see `LICENSE`. Copyright (c) 2026 Om Durdi.
