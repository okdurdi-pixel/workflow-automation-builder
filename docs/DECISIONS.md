# Design decisions

## 1. Own expression parser, never `eval()`

Flow authors are not host-code authors. `eval()` with a "restricted"
globals dict is a well-known escape hatch (dunder traversal reaches
`os` in a few hops). A small recursive-descent parser over a grammar
that simply has no attribute access, no imports and no arbitrary calls
removes the class of bug instead of filtering it. The cost is a smaller
language, which is the point: expressions stay declarative and
reviewable. Sandbox escape attempts are enumerated in tests.

## 2. Context-addressed node outputs

Each node's output lands in the run context under its node id, and
expressions read `fetch_user.email`. This beats wiring every field
through explicit edge mappings: joins and output mapping become plain
expressions, and the run record doubles as a debuggable snapshot. The
risk is name collisions, handled by unique node ids enforced at
validation.

## 3. Branching as edge activation, not control-flow nodes

Condition nodes activate labelled edges; a node with no active incoming
edge is skipped. Partial failure reuses the same mechanism: a failed
`continue` node activates nothing, so its dependents skip while
independent branches finish. One mechanism, two features, no special
cases in the scheduler.

## 4. `partial` is a first-class run status

Automation runs that half-succeed are the norm, not an error in the
model. Collapsing them into `failed` hides that the independent work
completed; collapsing into `succeeded` hides the failure. `partial`
plus the per-node trace tells the operator exactly what to retry or fix.

## 5. Approval as a pause in the same run, pinned to version

Human approval suspends the run record instead of ending it and
starting a second run, so history stays one trace. Resume requires the
same flow version: approving against a flow that changed since the
pause would approve something other than what was presented.

## 6. Immutable published versions, mutable drafts

Editing a live automation must not change runs in flight or make past
runs unexplainable. Drafts are free to change; `publish()` deep-copies
into a numbered, immutable version; runs pin the version they started
on. Rollback is "run the previous version", not an undo log.

## 7. Injectable sleeper and seeded jitter

Backoff timing is behaviour worth testing, but tests should not sleep.
The engine takes a `sleeper` callable and a seeded RNG, so retry tests
assert exact attempt counts and delay growth in microseconds, while
production wiring passes `time.sleep`.

## 8. Sequential topological execution (for now)

Independent branches could run in parallel, but sequential execution
keeps the trace deterministic and the semantics teachable. The scheduler
already computes the DAG order, so a worker-pool executor is an
extension, not a rewrite; it is listed on the roadmap as such.
