"""Measure the configured deployment with synthetic input and no device I/O."""

import argparse
import asyncio
import json
from contextlib import aclosing

from dotenv import load_dotenv

from ..behavior.capabilities import CapabilityRegistry
from ..behavior.dispatcher import CommandDispatcher, UnsupportedAction
from ..behavior.performance import Benchmark, Trace, current_trace
from ..lighting.controller import LightingController
from .evaluate import actions_match, read_cases
from .llm_client import LLMClient, LLMError
from .schemas import InvalidEvent
from .stream_parser import Decision, StreamParser

CASES = ("Hello.", "Turn on the lights.", "你好。", "不要关灯。", "I'm feeling tired.", "你在做什么？")
GROUPS = ("L0", "L1", "L2", "L3", "L4")


class MinimalClient(LLMClient):
    def _messages(self, text, capabilities, history, *, streaming=False):
        return [{"role": "system", "content": "Answer with one short sentence."},
                {"role": "user", "content": text}]


async def measure(client, dispatcher, text, minimal, expected=None):
    trace = Trace()
    token = current_trace.set(trace)
    parser = StreamParser()
    status = "success"

    scores = {}

    def check(events):
        for event in events:
            if isinstance(event, Decision):
                trace.mark("action_decision_received")
                validated = dispatcher.validate(json.dumps(event.fields))
                if expected is None and text == "不要关灯。" and validated.actions:
                    raise InvalidEvent("Negated command caused an action")
                if expected is None and text == "Turn on the lights." and not any(
                        a.type == "lighting" and a.operation == "turn_on" for a in validated.actions):
                    raise InvalidEvent("Expected a light-on action")
                if expected:
                    scores.update(intent_ok=validated.intent in expected["intents"],
                                  actions_ok=actions_match(validated, expected["actions"]),
                                  false_action=expected["actions"] == [[]] and bool(validated.actions))

    try:
        capabilities = dispatcher.registry.prompt_data()
        trace.mark("llm_requested")
        async with aclosing(client.stream(text, capabilities)) as stream:
            async for delta in stream:
                trace.mark("llm_first_token")
                if not minimal:
                    check(parser.feed(delta))
        trace.mark("llm_returned")
        if not minimal:
            check(parser.finish())
        if not trace.has("llm_first_token"):
            status = "empty"
    except (InvalidEvent, UnsupportedAction):
        status = "invalid_decision"
    except LLMError as exc:
        status = str(exc)
    finally:
        current_trace.reset(token)
    return {"status": status, "jobs": [], **scores, **trace.snapshot()}


async def evaluate_cases(client, bench):
    cases = read_cases()
    gate = asyncio.Semaphore(3)
    registries = {}

    async def evaluate(case):
        async with gate:
            key = case.get("no_lighting", False), case.get("expressions_enabled", False)
            if key not in registries:
                lamp = None if key[0] else LightingController()
                registry = CapabilityRegistry(simulated=True, lighting=lamp, expressions_enabled=key[1])
                registries[key] = CommandDispatcher(registry, None, None)
            seq = bench.reserve()
            row = await measure(client, registries[key], case["text"], False, case)
            bench.add({"interaction_id": case["id"], **row}, seq)
            return row

    rows = await asyncio.gather(*(evaluate(case) for case in cases))
    print(bench.label, len(rows), "valid", sum(r["status"] == "success" for r in rows),
          {k: sum(r.get(k, False) for r in rows) for k in ("intent_ok", "actions_ok", "false_action")},
          flush=True)


async def run(args):
    registry = CapabilityRegistry(simulated=True, lighting=LightingController(), expressions_enabled=True)
    dispatcher = CommandDispatcher(registry, None, None)
    for group in args.groups:
        bench = Benchmark(group, args.output)
        client = (MinimalClient if group == "L1" else LLMClient).from_env()
        client.compact = group in ("L3", "L4")
        client.options.pop("extra_body", None)
        if group in ("L2", "L4"):
            client.options["extra_body"] = {"enable_thinking": False}
        try:
            async with client.streaming_session():
                if args.eval_cases:
                    await evaluate_cases(client, bench)
                    continue
                for i in range(args.samples):
                    row = await measure(client, dispatcher, CASES[i % len(CASES)], group == "L1")
                    bench.add({"interaction_id": f"{group}-{i}", **row}, bench.reserve())
                    print(group, i, row["status"], row["metrics"]["llm_ttft_ms"], flush=True)
                    if row["status"].startswith(("LLM stream HTTP", "Could not connect")):
                        break
        finally:
            client.client.close()
            bench.report()
        if row["status"].startswith(("Could not connect", "LLM stream HTTP 401", "LLM stream HTTP 403")):
            raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true", help="Send synthetic requests to the configured deployment")
    parser.add_argument("--eval-cases", action="store_true", help="Run the repository behavior suite instead of latency samples")
    parser.add_argument("--groups", nargs="+", choices=GROUPS, default=GROUPS)
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.eval_cases and "L1" in args.groups:
        parser.error("Choose behavior groups with --groups L0 L2 L3 L4. L1 has no behavior protocol.")
    if args.samples < 1:
        parser.error("--samples must be positive")
    load_dotenv(override=False)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
