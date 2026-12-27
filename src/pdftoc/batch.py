"""Parallel batch execution helpers."""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Callable


def resolve_jobs(jobs: int | None) -> int:
    if jobs is None or jobs == 1:
        return 1
    if jobs <= 0:
        return max(1, os.cpu_count() or 1)
    return jobs


def run_jobs(
    worker: Callable[[dict], dict],
    payloads: list[dict],
    jobs: int,
) -> list[dict]:
    if not payloads:
        return []
    workers = resolve_jobs(jobs)
    if workers == 1 or len(payloads) == 1:
        results = []
        for payload in payloads:
            results.append(worker(payload))
        return results

    results: list[dict | None] = [None] * len(payloads)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(worker, payload): index for index, payload in enumerate(payloads)
        }
        for future in as_completed(future_map):
            index = future_map[future]
            try:
                results[index] = future.result()
            except Exception as exc:  # noqa: BLE001
                payload = payloads[index]
                results[index] = {
                    "ok": False,
                    "input": payload.get("input"),
                    "error": str(exc),
                    "exit_code": 1,
                }
    return [item for item in results if item is not None]
