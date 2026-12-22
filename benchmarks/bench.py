"""Local benchmark: expression throughput and flow execution overhead.
Numbers are this-machine, this-run only; rerun before quoting them."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from demo import build_flow  # noqa: E402
from flowforge import Engine  # noqa: E402
from flowforge.expressions import evaluate, parse  # noqa: E402


def main() -> None:
    ctx = {"input": {"total": 249, "tier": "gold", "email": "a@b.co"}}
    src = 'input.total > 100 and upper(input.tier) == "GOLD"'
    ast = parse(src)
    n = 50_000
    t0 = time.perf_counter()
    for _ in range(n):
        evaluate(ast, ctx)
    dt = time.perf_counter() - t0
    print(f"expression eval (pre-parsed): {n / dt:,.0f}/s")
    t0 = time.perf_counter()
    for _ in range(n):
        parse(src)
    dt = time.perf_counter() - t0
    print(f"expression parse:             {n / dt:,.0f}/s")

    engine = Engine(sleeper=lambda s: None)
    engine.register_action("send_email", lambda p, c: {"sent_to": p["to"]})
    engine.register_action("log", lambda p, c: {"logged": True})
    flow = build_flow()
    runs = 2_000
    t0 = time.perf_counter()
    for _ in range(runs):
        run = engine.start(flow, {"total": 19, "email": "a@b.co"})
        assert run.status == "succeeded"
    dt = time.perf_counter() - t0
    print(f"7-node flow runs (false branch): {runs / dt:,.0f}/s "
          f"({dt / runs * 1000:.3f} ms/run)")


if __name__ == "__main__":
    main()
