#!/usr/bin/env python3
"""Run every milestone checkpoint command against the reference workdir and record real telemetry.

Writes docs/run-telemetry.jsonl with one JSON object per milestone containing the fields
declared in milestones.json: milestone_id, timestamp, started_at, finished_at, wait_ms,
tokens_in, tokens_out, agent_turns (plus check/rc/note evidence).

The deterministic gate makes no model calls, so tokens_in/tokens_out/agent_turns are 0 here;
the model trial's token usage is recorded separately in docs/audit_record.json.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    workdir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "solution"
    ms = json.loads((ROOT / "milestones.json").read_text(encoding="utf-8"))
    env = dict(os.environ)
    env["HARBOR_WORKDIR"] = str(workdir)
    rows = []
    for node in ms["milestones"]:
        check = str(node["check"])
        note = ""
        if "run.sh" in check:
            # The outer gate executes scripts/run.sh end to end; this row records the
            # reference full-suite checkpoint without recursing into run.sh.
            check_cmd = f"{sys.executable} -m pytest tests/test_outputs.py -q"
            note = "outer scripts/run.sh runs the full gate; this row records the reference full-suite checkpoint"
        elif check.startswith("python3 ") or check.startswith("pytest "):
            check_cmd = check.replace("python3", sys.executable, 1)
            if check_cmd.startswith("pytest "):
                check_cmd = f"{sys.executable} -m {check_cmd}"
        else:
            check_cmd = check
        started_at = datetime.now(UTC).isoformat(timespec="seconds")
        t0 = time.monotonic()
        proc = subprocess.run(["/bin/sh", "-c", check_cmd], cwd=ROOT, env=env,
                              capture_output=True, text=True)
        wait_ms = int(round((time.monotonic() - t0) * 1000))
        finished_at = datetime.now(UTC).isoformat(timespec="seconds")
        rows.append({
            "milestone_id": node["id"],
            "timestamp": finished_at,
            "started_at": started_at,
            "finished_at": finished_at,
            "wait_ms": wait_ms,
            "tokens_in": 0,
            "tokens_out": 0,
            "agent_turns": 0,
            "check": check,
            "check_ran": check_cmd.replace(str(ROOT), "<task>").replace(str(workdir), "<workdir>"),
            "rc": proc.returncode,
            "note": note,
        })
    out = ROOT / "docs" / "run-telemetry.jsonl"
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    failed = [r["milestone_id"] for r in rows if r["rc"] != 0]
    print(json.dumps({"milestones": len(rows), "failed": failed,
                      "total_wait_ms": sum(int(r["wait_ms"]) for r in rows)}))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
