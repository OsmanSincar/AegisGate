"""Reproduce the V1 hardening benchmark results using disposable local test services."""

import json
import os
import subprocess
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from scripts.benchmark.config import BenchmarkScenario
from scripts.benchmark.integrated_gateway import IntegratedMockGatewayServer
from scripts.benchmark.report import evaluate_cache_correctness
from scripts.benchmark.runner import run_managed_benchmark
from scripts.benchmark.safety import verify_harness_target
from scripts.benchmark.workloads import (
    _EXACT_PROMPTS,
    _FAQ_PARAPHRASES,
    _SYSTEM_PROMPT,
    FAQ_ANSWERS,
)
from tests.storage.test_storage_integration import isolated_storage_config

ROOT = Path(__file__).resolve().parents[3]
BASELINE = ROOT / "docs" / "results" / "raw"
OUTPUT = ROOT / "docs" / "results" / "hardening" / "raw"


def save(name, result):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / name).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def measure_locust(storage):
    for baseline_run in sorted(BASELINE.glob("*_run*.json")):
        old = json.loads(baseline_run.read_text(encoding="utf-8"))
        config = old["config"]
        scenario = BenchmarkScenario(config["scenario"])
        quota = 30 if scenario is BenchmarkScenario.CONCURRENT_RATE_LIMIT else None
        if quota is not None:
            offset = time.time() % 60
            if offset > 48:
                time.sleep(61 - offset)
        report = run_managed_benchmark(
            scenario=scenario,
            seed=config["seed"],
            users=config["users"],
            spawn_rate=config["spawn_rate"],
            warmup_s=config["warmup_s"],
            duration_s=config["duration_s"],
            provider_mode=config["provider_mode"],
            primary_delay_ms=25.0,
            fallback_delay_ms=40.0,
            rate_limit_quota=quota,
            storage_config=storage,
        )
        if report.false_hit_count:
            save(baseline_run.name, report.model_dump(mode="json"))
            raise RuntimeError(f"False cache hit in {baseline_run.name}")
        if quota is not None:
            assert report.status_counts.get("200") == quota
            assert report.upstream_dispatch_count == quota
            assert report.status_counts.get("429", 0) > 0
        else:
            assert report.error_count == 0
        if scenario is BenchmarkScenario.CHAOS_FALLBACK:
            assert report.dispatches_by_provider.get("mock-fallback", 0) > 0
        save(baseline_run.name, report.model_dump(mode="json"))
        print(
            f"{baseline_run.name}: {report.measured_requests} requests, "
            f"{report.upstream_dispatch_count} dispatches, "
            f"{report.false_miss_count} false misses",
            flush=True,
        )


def measure_unpromoted(storage, commit):
    old = json.loads((BASELINE / "semantic_accuracy.json").read_text(encoding="utf-8"))
    positives = old["positive_cases"]
    negatives = old["negative_cases"]
    canonical = {
        intent: next(p for i, p in _FAQ_PARAPHRASES if i == intent)
        for intent in FAQ_ANSWERS
    }
    # Supply the original 14-case fixture's allowlist to the disposable harness.
    allowed = tuple(canonical.items()) + tuple(
        (row["intent"], row["prompt"]) for row in positives
    )
    target = "scripts.benchmark.integrated_gateway._FAQ_PARAPHRASES"
    with (
        patch(target, allowed),
        IntegratedMockGatewayServer(
            storage, primary_delay_ms=25, fallback_delay_ms=40
        ) as gateway,
    ):
        session = verify_harness_target(gateway)
        with httpx.Client(
            base_url=session.url, trust_env=False, follow_redirects=False
        ) as client:

            def chat(prompt, mode):
                response = client.post(
                    "/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {gateway.api_key}",
                        "X-Cache-Mode": mode,
                    },
                    json={
                        "model": "chat",
                        "messages": [
                            {"role": "system", "content": _SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                        "max_tokens": 64,
                        "temperature": 0.0,
                        "stream": False,
                    },
                )
                assert response.status_code == 200
                return (
                    response.headers["X-Cache"],
                    response.json()["choices"][0]["message"]["content"],
                    round(response.elapsed.total_seconds() * 1000, 3),
                    session.dispatch_tracker.count_for_request_id(
                        response.headers["X-Request-ID"]
                    ),
                )

            def timing(prompt, mode):
                layer, _, ms, dispatches = chat(prompt, mode)
                return {
                    "cache_outcome": layer,
                    "latency_ms": ms,
                    "dispatches": dispatches,
                }

            exact = _EXACT_PROMPTS[0]
            cold = {
                "simulated": True,
                "git_commit": commit,
                "cold_cache_off": timing(exact, "off"),
                "cold_l1_miss": timing(exact, "exact"),
                "warm_l1_hit": timing(exact, "exact"),
                "cold_l2_seeds": {
                    intent: timing(prompt, "semantic")
                    for intent, prompt in canonical.items()
                },
            }
            assert cold["warm_l1_hit"]["cache_outcome"] == "HIT-L1"
            assert cold["warm_l1_hit"]["dispatches"] == 0
            save("cold_start.json", cold)

            cases = []
            for label, rows in (("positive", positives), ("negative", negatives)):
                for index, row in enumerate(rows, start=1):
                    is_negative = label == "negative"
                    layer, answer, ms, dispatches = chat(row["prompt"], "semantic")
                    hit, false_hit, false_miss = evaluate_cache_correctness(
                        status_code=200,
                        cache_outcome=layer,
                        actual_answer=answer,
                        expected_answer=None
                        if is_negative
                        else FAQ_ANSWERS[row["intent"]],
                        is_negative_semantic_case=is_negative,
                        expect_cache_hit=not is_negative,
                    )
                    cases.append(
                        {
                            "case": f"{label}-{index}",
                            "category": row["category"]
                            if is_negative
                            else row["intent"],
                            "cache_outcome": layer,
                            "latency_ms": ms,
                            "dispatches": dispatches,
                            "correct_hit": hit,
                            "false_hit": false_hit,
                            "false_miss": false_miss,
                        }
                    )

    summary = {
        "simulated": True,
        "git_commit": commit,
        "model": old["model"],
        "positive_total": len(positives),
        "negative_total": len(negatives),
        "true_hits": sum(row["correct_hit"] for row in cases),
        "false_hits": sum(row["false_hit"] for row in cases),
        "false_misses": sum(row["false_miss"] for row in cases),
        "true_rejections": sum(
            row["case"].startswith("negative-") and not row["false_hit"]
            for row in cases
        ),
        "cases": cases,
    }
    save("semantic_accuracy.json", summary)
    assert summary["false_hits"] == 0 and summary["true_hits"] > 0
    print(
        f"14-case semantic: {summary['true_hits']} hits, {summary['false_hits']} false hits, "
        f"{summary['false_misses']} false misses",
        flush=True,
    )


def main():
    os.chdir(ROOT)
    commit = subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"], text=True
    ).strip()
    if not os.environ.get("AEGISGATE_TEST_MODEL_DIR"):
        raise RuntimeError("Set AEGISGATE_TEST_MODEL_DIR to the pinned model directory")
    fixture = isolated_storage_config.__wrapped__()
    with closing(fixture):
        storage = next(fixture)
        measure_locust(storage)
        measure_unpromoted(storage, commit)


if __name__ == "__main__":
    main()
