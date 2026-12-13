"""Measure real PyMySQL cursor buffering using a synthetic result source."""

import argparse
import json
import time
import tracemalloc

from pymysql.cursors import Cursor, SSCursor


class _Result:
    def __init__(self, count, unbuffered):
        self._source = ((number, f"row-{number}") for number in range(count))
        self.rows = None if unbuffered else tuple(self._source)
        self.affected_rows = count
        self.warning_count = 0
        self.description = [("id",), ("value",)]
        self.insert_id = None
        self.has_next = False

    def _read_rowdata_packet_unbuffered(self):
        return next(self._source, None)

    def _finish_unbuffered_query(self):
        pass


class _Connection:
    encoding = "utf8"

    def __init__(self, count):
        self.count = count
        self._result = None

    def query(self, sql, unbuffered=False):
        self._result = _Result(self.count, unbuffered)


def benchmark(count):
    report = {}
    for cursor_type in (Cursor, SSCursor):
        tracemalloc.start()
        started = time.perf_counter()
        with cursor_type(_Connection(count)) as cursor:
            cursor.execute("SELECT id, value FROM synthetic_rows")
            total = 0
            checksum = 0
            while True:
                batch = cursor.fetchmany(256)
                if not batch:
                    break
                total += len(batch)
                checksum += sum(row[0] for row in batch)
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        if total != count or checksum != count * (count - 1) // 2:
            raise AssertionError("Cursor output is incomplete")
        report[cursor_type.__name__] = {
            "rows": total, "peak_python_bytes": peak, "elapsed_seconds": round(elapsed, 3),
        }
    report["peak_memory_reduction"] = round(
        report["Cursor"]["peak_python_bytes"] / report["SSCursor"]["peak_python_bytes"], 2
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=200_000)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("Row count must be positive")
    print(json.dumps(benchmark(args.rows), indent=2))


if __name__ == "__main__":
    main()
