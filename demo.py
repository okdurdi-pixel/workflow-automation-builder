"""Flowforge demo: order-alert flow with branching, a flaky action that
retries, a human approval pause, and versioned publishing. Actions are
local functions standing in for integration connectors (labelled mock)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from flowforge import Edge, Engine, Flow, FlowRegistry, Node  # noqa: E402


def build_flow() -> Flow:
    return Flow(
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
                 config={"prompt": "Approve priority handling for this order?"}),
            Node("notify", "action",
                 config={"action": "send_email",
                         "params": {"to": "input.email",
                                    "subject": '"Order " + label.size'}},
                 input_schema={"to": "string", "subject": "string"},
                 max_attempts=3, backoff_base_seconds=0.05),
            Node("log_small", "action", config={"action": "log", "params": {}}),
            Node("done", "output",
                 config={"mapping": {"size": "label.size",
                                     "notified": "coalesce(notify.sent_to, 'no')"}}),
        ],
        edges=[
            Edge("start", "label"), Edge("label", "is_big"),
            Edge("is_big", "approve", "true"), Edge("is_big", "log_small", "false"),
            Edge("approve", "notify"), Edge("notify", "done"),
            Edge("log_small", "done"),
        ],
    )


def main() -> None:
    attempts = {"n": 0}

    def send_email(params, ctx):  # mock connector: fails once, then succeeds
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("mock SMTP 503")
        print(f"  [mock email] to={params['to']} subject={params['subject']!r}")
        return {"sent_to": params["to"]}

    engine = Engine(sleeper=lambda s: print(f"  [backoff] sleeping {s:.3f}s"))
    engine.register_action("send_email", send_email)
    engine.register_action("log", lambda p, c: {"logged": True})

    registry = FlowRegistry()
    registry.save_draft(build_flow())
    flow = registry.publish("order_alert")
    print(f"published flow {flow.id} v{flow.version}; "
          f"topological order: {flow.validate()}")

    print("\n== big order: pauses for approval ==")
    run = engine.start(flow, {"total": 249, "email": "buyer@example.com"})
    print(f"  run {run.id}: status={run.status} waiting_on={run.waiting_on}")
    run = engine.resume(flow, run.id, approved=True, approver="om")
    print(f"  after approval: status={run.status} output={run.context['done']}")
    for t in run.trace():
        print(f"    {t['node']:<10} {t['status']:<10} attempts={t['attempts']}"
              f" backoff={t['backoff_delays']}")

    print("\n== small order: false branch, no approval ==")
    run2 = engine.start(flow, {"total": 19, "email": "buyer@example.com"})
    print(f"  run {run2.id}: status={run2.status} output={run2.context['done']}")

    print("\n== expression sandbox ==")
    from flowforge import evaluate_source
    for src in ["__import__('os')", "input.__class__", "eval('1+1')"]:
        try:
            evaluate_source(src, {"input": {}})
            print(f"  {src!r}: NOT rejected (bug)")
        except Exception as exc:
            print(f"  {src!r}: rejected ({exc})")


if __name__ == "__main__":
    main()
