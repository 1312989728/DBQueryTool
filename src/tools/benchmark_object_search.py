"""Repeatable search benchmark with simulated metadata latency; no database access."""

import argparse
import json
import statistics
import time
from unittest.mock import patch

from core.metadata_cache import MetadataCache
from models.connection_config import ConnectionConfig
from ui.tree_panel import _GlobalObjectSearchWorker


def benchmark(rounds=10, database_count=8, object_count=1000, latency_ms=5):
    config = ConnectionConfig(id="benchmark", db_type="mysql")
    connections = [("benchmark", "Benchmark", config, False)]
    databases = [f"schema_{index}" for index in range(database_count)]
    tables = [f"table_{index}" for index in range(object_count)]
    views = [f"view_{index}" for index in range(object_count // 4)]
    report = {}
    expected_results = {}

    for mode in ("uncached", "cached"):
        cache = MetadataCache() if mode == "cached" else None
        calls = {"databases": 0, "tables": 0, "views": 0}

        def metadata(kind, names):
            def load(*_args):
                calls[kind] += 1
                time.sleep(latency_ms / 1000)
                return True, names
            return load

        def search(keyword):
            worker = _GlobalObjectSearchWorker(
                connections, [keyword], catalog_cache=cache
            )
            worker.run()
            if worker.errors:
                raise RuntimeError(worker.errors)
            return worker.results

        with patch(
            "ui.tree_panel.ConnectionManager.list_databases",
            side_effect=metadata("databases", databases),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_tables",
            side_effect=metadata("tables", tables),
        ), patch(
            "ui.tree_panel.ConnectionManager.list_views",
            side_effect=metadata("views", views),
        ):
            if cache is not None:
                search("warmup")
                calls = dict.fromkeys(calls, 0)
            durations = []
            for index in range(rounds):
                keyword = f"table_{index % object_count}"
                started = time.perf_counter()
                results = search(keyword)
                durations.append((time.perf_counter() - started) * 1000)
                if mode == "uncached":
                    expected_results[index] = results
                elif results != expected_results[index]:
                    raise AssertionError("Cached search changed result contents")

        report[mode] = {
            "median_ms": round(statistics.median(durations), 3),
            "metadata_calls": calls,
        }
    report["median_speedup"] = round(
        report["uncached"]["median_ms"] / max(report["cached"]["median_ms"], 0.001), 2
    )
    return {
        "scenario": "simulated metadata latency; cached measurements exclude warmup",
        "rounds": rounds,
        "schemas": database_count,
        "tables_per_schema": object_count,
        "views_per_schema": object_count // 4,
        "latency_per_metadata_call_ms": latency_ms,
        "results": report,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--schemas", type=int, default=8)
    parser.add_argument("--objects", type=int, default=1000)
    parser.add_argument("--latency-ms", type=float, default=5)
    args = parser.parse_args()
    if min(args.rounds, args.schemas, args.objects) < 1 or args.latency_ms < 0:
        parser.error("Counts must be positive and latency must be nonnegative")
    print(json.dumps(
        benchmark(args.rounds, args.schemas, args.objects, args.latency_ms),
        indent=2,
    ))


if __name__ == "__main__":
    main()
