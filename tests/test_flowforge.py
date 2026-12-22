import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flowforge import Edge, Engine, Flow, FlowError, FlowRegistry, Node  # noqa: E402
from flowforge.expressions import ExpressionError, evaluate_source  # noqa: E402

CTX = {"input": {"total": 150, "tier": "gold", "email": "a@b.co"},
       "user": {"name": "Om", "tags": ["beta", "pro"]}}


class TestExpressions(unittest.TestCase):
    def test_arithmetic_precedence_and_parens(self):
        self.assertEqual(evaluate_source("1 + 2 * 3", {}), 7)
        self.assertEqual(evaluate_source("(1 + 2) * 3", {}), 9)
        self.assertEqual(evaluate_source("-4 + 10 % 3", {}), -3)

    def test_paths_comparison_and_logic(self):
        self.assertTrue(evaluate_source(
            'input.total > 100 and upper(input.tier) == "GOLD"', CTX))
        self.assertTrue(evaluate_source("not (input.total < 100)", CTX))

    def test_ternary_and_coalesce(self):
        self.assertEqual(evaluate_source('input.total > 100 ? "big" : "small"', CTX), "big")
        self.assertEqual(evaluate_source("coalesce(user.nickname, user.name)", CTX), "Om")

    def test_string_concat_and_functions(self):
        self.assertEqual(evaluate_source('upper(user.name) + "!"', CTX), "OM!")
        self.assertTrue(evaluate_source('contains(user.tags, "pro")', CTX))
        self.assertEqual(evaluate_source("len(user.tags)", CTX), 2)
        self.assertEqual(evaluate_source("user.tags[1]", CTX), "pro")

    def test_missing_field_is_null_not_crash(self):
        self.assertIsNone(evaluate_source("user.nickname", CTX))

    def test_division_by_zero_is_expression_error(self):
        with self.assertRaises(ExpressionError):
            evaluate_source("1 / 0", {})

    def test_unknown_variable_and_function_rejected(self):
        with self.assertRaises(ExpressionError):
            evaluate_source("nope + 1", CTX)
        with self.assertRaises(ExpressionError):
            evaluate_source("random()", CTX)

    def test_sandbox_escape_attempts_rejected(self):
        escapes = [
            "__import__('os')",
            "input.__class__",
            "input.total.__init__",
            "eval('1+1')",
            "exec('x=1')",
            "open('/etc/passwd')",
            "getattr(input, 'total')",
            "input['__class__']",
            "_private",
            "lambda x: x",
            "import os",
            "().__class__.__bases__",
            "user.name.upper()",          # method calls are not in the grammar
            "input.total; input.tier",    # statement separator
        ]
        for src in escapes:
            with self.assertRaises(ExpressionError, msg=src):
                evaluate_source(src, CTX)

    def test_oversized_expression_rejected(self):
        with self.assertRaises(ExpressionError):
            evaluate_source("1+" * 2000 + "1", {})


def demo_flow():
    return Flow(
        id="order_alert", name="Order alert",
        nodes=[
            Node("start", "input", input_schema={"total": "number", "email": "string"}),
            Node("label", "transform",
                 config={"expression": 'input.total > 100 ? "big" : "small"',
                         "field": "size"},
                 output_schema={"size": "string"}),
            Node("is_big", "condition", config={"expression": "input.total > 100"}),
            Node("notify", "action", config={"action": "send_email",
                                             "params": {"to": "input.email"}},
                 input_schema={"to": "string"}),
            Node("log_small", "action", config={"action": "log", "params": {}}),
            Node("done", "output", config={"mapping": {"size": "label.size"}}),
        ],
        edges=[
            Edge("start", "label"), Edge("label", "is_big"),
            Edge("is_big", "notify", "true"), Edge("is_big", "log_small", "false"),
            Edge("notify", "done"), Edge("log_small", "done"),
        ],
    )


def make_engine():
    sent = []
    engine = Engine(sleeper=lambda s: None)
    engine.register_action("send_email",
                           lambda p, c: sent.append(p) or {"sent_to": p["to"]})
    engine.register_action("log", lambda p, c: {"logged": True})
    return engine, sent


class TestDagValidation(unittest.TestCase):
    def test_cycle_detected(self):
        flow = Flow("f", "f", [Node("a", "transform", {"expression": "1"}),
                               Node("b", "transform", {"expression": "2"})],
                    [Edge("a", "b"), Edge("b", "a")])
        with self.assertRaises(FlowError) as cm:
            flow.validate()
        self.assertIn("cycle", str(cm.exception))

    def test_self_loop_and_unknown_edge_rejected(self):
        with self.assertRaises(FlowError):
            Flow("f", "f", [Node("a", "output")], [Edge("a", "a")]).validate()
        with self.assertRaises(FlowError):
            Flow("f", "f", [Node("a", "output")], [Edge("a", "ghost")]).validate()

    def test_condition_edges_must_be_labelled(self):
        flow = Flow("f", "f", [Node("c", "condition", {"expression": "true"}),
                               Node("o", "output")], [Edge("c", "o")])
        with self.assertRaises(FlowError):
            flow.validate()

    def test_bad_expression_fails_at_definition_time(self):
        with self.assertRaises(ExpressionError):
            Node("t", "transform", {"expression": "__import__('os')"})

    def test_topological_order_respects_edges(self):
        order = demo_flow().validate()
        self.assertLess(order.index("start"), order.index("label"))
        self.assertLess(order.index("is_big"), order.index("notify"))
        self.assertEqual(order[-1], "done")


class TestExecution(unittest.TestCase):
    def test_happy_path_big_order(self):
        engine, sent = make_engine()
        run = engine.start(demo_flow(), {"total": 150, "email": "a@b.co"})
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(sent, [{"to": "a@b.co"}])
        self.assertEqual(run.node_runs["log_small"].status, "skipped")
        self.assertEqual(run.context["done"], {"size": "big"})

    def test_branch_false_path(self):
        engine, sent = make_engine()
        run = engine.start(demo_flow(), {"total": 20, "email": "a@b.co"})
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(sent, [])
        self.assertEqual(run.node_runs["notify"].status, "skipped")
        self.assertEqual(run.context["done"], {"size": "small"})

    def test_typed_input_validation(self):
        engine, _ = make_engine()
        run = engine.start(demo_flow(), {"total": "lots", "email": "a@b.co"})
        self.assertEqual(run.status, "failed")
        self.assertIn("total", run.node_runs["start"].error)

    def test_output_schema_violation_fails_node(self):
        flow = Flow("f", "f", [Node("t", "transform", {"expression": "1 + 1",
                                                       "field": "n"},
                                    output_schema={"n": "string"})], [])
        run = Engine(sleeper=lambda s: None).start(flow, {})
        self.assertEqual(run.status, "failed")
        self.assertIn("expected string", run.node_runs["t"].error)

    def test_retries_with_backoff_then_success(self):
        calls = {"n": 0}

        def flaky(params, ctx):
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("upstream 503")
            return {"ok": True}

        engine = Engine(sleeper=lambda s: None)
        engine.register_action("flaky", flaky)
        flow = Flow("f", "f", [Node("call", "action", {"action": "flaky"},
                                    max_attempts=3, backoff_base_seconds=0.1)], [])
        run = engine.start(flow, {})
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(run.node_runs["call"].attempts, 3)
        delays = run.node_runs["call"].backoff_delays
        self.assertEqual(len(delays), 2)
        self.assertLess(delays[0], delays[1] + 0.1)  # exponential trend + jitter

    def test_partial_failure_continue_semantics(self):
        engine = Engine(sleeper=lambda s: None)
        engine.register_action("boom", lambda p, c: (_ for _ in ()).throw(RuntimeError("x")))
        engine.register_action("fine", lambda p, c: {"ok": True})
        flow = Flow("f", "f", [
            Node("bad", "action", {"action": "boom"}, on_error="continue"),
            Node("after_bad", "action", {"action": "fine"}),
            Node("independent", "action", {"action": "fine"}),
        ], [Edge("bad", "after_bad")])
        run = engine.start(flow, {})
        self.assertEqual(run.status, "partial")
        self.assertEqual(run.node_runs["after_bad"].status, "skipped")
        self.assertEqual(run.node_runs["independent"].status, "succeeded")

    def test_fail_fast_skips_rest(self):
        engine = Engine(sleeper=lambda s: None)
        engine.register_action("boom", lambda p, c: (_ for _ in ()).throw(RuntimeError("x")))
        flow = Flow("f", "f", [
            Node("bad", "action", {"action": "boom"}),
            Node("later", "output"),
        ], [Edge("bad", "later")])
        run = engine.start(flow, {})
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.node_runs["later"].status, "skipped")

    def test_human_approval_pause_and_resume(self):
        engine, sent = make_engine()
        flow = Flow("f", "f", [
            Node("start", "input"),
            Node("approve", "approval", {"prompt": "Send refund?"}),
            Node("notify", "action", {"action": "send_email",
                                      "params": {"to": "input.email"}}),
        ], [Edge("start", "approve"), Edge("approve", "notify")])
        run = engine.start(flow, {"email": "a@b.co"})
        self.assertEqual(run.status, "waiting_approval")
        self.assertEqual(sent, [])
        run = engine.resume(flow, run.id, approved=True, approver="om")
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(sent, [{"to": "a@b.co"}])
        self.assertEqual(run.context["approve"]["approver"], "om")

    def test_approval_rejection_fails_run(self):
        engine, sent = make_engine()
        flow = Flow("f", "f", [Node("approve", "approval"),
                               Node("notify", "action", {"action": "send_email",
                                                         "params": {"to": "'x@y.z'"}})],
                    [Edge("approve", "notify")])
        run = engine.start(flow, {})
        run = engine.resume(flow, run.id, approved=False, approver="om")
        self.assertEqual(run.status, "failed")
        self.assertIn("rejected", run.node_runs["approve"].error)
        self.assertEqual(sent, [])

    def test_run_history_trace(self):
        engine, _ = make_engine()
        run = engine.start(demo_flow(), {"total": 150, "email": "a@b.co"})
        trace = run.trace()
        self.assertEqual(len(trace), 6)
        self.assertTrue(all(t["attempts"] >= 0 for t in trace))


class TestVersioning(unittest.TestCase):
    def test_publish_increments_and_pins_versions(self):
        registry = FlowRegistry()
        registry.save_draft(demo_flow())
        v1 = registry.publish("order_alert")
        changed = demo_flow()
        changed.name = "Order alert v2"
        registry.save_draft(changed)
        v2 = registry.publish("order_alert")
        self.assertEqual((v1.version, v2.version), (1, 2))
        self.assertEqual(registry.get("order_alert", 1).name, "Order alert")
        self.assertEqual(registry.versions("order_alert"), [1, 2])

    def test_published_version_is_immutable_snapshot(self):
        registry = FlowRegistry()
        draft = demo_flow()
        registry.save_draft(draft)
        registry.publish("order_alert")
        draft.nodes.clear()  # mutating the draft object must not leak
        self.assertEqual(len(registry.get("order_alert", 1).nodes), 6)

    def test_resume_with_wrong_version_rejected(self):
        engine, _ = make_engine()
        flow = Flow("f", "f", [Node("approve", "approval")], [], version=1)
        run = engine.start(flow, {})
        newer = Flow("f", "f", [Node("approve", "approval")], [], version=2)
        with self.assertRaises(FlowError):
            engine.resume(newer, run.id, approved=True)


if __name__ == "__main__":
    unittest.main()
