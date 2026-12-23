#!/usr/bin/env python3
"""Mutation testing: apply 6 semantic mutants to the reference module and require every one to be killed."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
MODULE = "app/capacity.py"
MUTANTS = [
    [
        "bucket_no_refill",
        "self.tokens = min(float(self.burst), self.tokens + (now - self._last) * self.rate)",
        "self.tokens = min(float(self.burst), self.tokens + 0.0 * (now - self._last) * self.rate)"
    ],
    [
        "swrr_ignore_weight",
        "current[tid] += self.policies[tid].weight",
        "current[tid] += 1"
    ],
    [
        "erlang_target_loose",
        "if p95_exceeded_probability(mid, arrival_rate, service_time_s, target_p95_s) <= 0.05:",
        "if p95_exceeded_probability(mid, arrival_rate, service_time_s, target_p95_s) <= 0.5:"
    ],
    [
        "retry_after_floor",
        "        return False, int(math.ceil(deficit / self.rate * 1000)), self.tokens",
        "        return False, int(deficit / self.rate * 1000), self.tokens"
    ],
    [
        "usage_counter_overwrite",
        "\"admitted = admitted + excluded.admitted, \"",
        "\"admitted = excluded.admitted, \""
    ],
    [
        "overrelease_off_by_one",
        "        if self.inflight[tenant_id] <= 0:",
        "        if self.inflight[tenant_id] < 0:"
    ]
]


def main() -> int:
    workdir = Path(sys.argv[1]).resolve()
    source = (workdir / MODULE).read_text(encoding="utf-8")
    killed = 0
    results = []
    for label, old, new in MUTANTS:
        if old not in source:
            results.append({"label": label, "status": "invalid", "reason": "pattern not found"})
            continue
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(workdir, copy)
            (copy / MODULE).write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["HARBOR_WORKDIR"] = str(copy)
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "-p", "no:cacheprovider",
                 "-k", "not telemetry and not audit and not mutation and not docs_have_no_absolute"],
                cwd=TASK_ROOT, env=env, capture_output=True, text=True,
            )
            is_killed = proc.returncode != 0
            killed += int(is_killed)
            results.append({"label": label, "status": "killed" if is_killed else "survived",
                            "returncode": proc.returncode})
    total = len(MUTANTS)
    report = {"mutants": total, "killed": killed, "kill_rate": round(killed / total, 3), "results": results}
    out = TASK_ROOT / "docs" / "mutation_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if killed == total else 1


if __name__ == "__main__":
    sys.exit(main())
