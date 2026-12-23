#!/usr/bin/env python3
"""Merge the model-trial result and the anti-cheat report into docs/audit_record.json (AC5)."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    task_id = str(yaml.safe_load((ROOT / "task.yaml").read_text(encoding="utf-8"))["id"])
    trial = json.loads((ROOT / "docs" / "model_trial" / "trial_result.json").read_text(encoding="utf-8"))
    report = json.loads((ROOT / "docs" / "anti_cheat_report.json").read_text(encoding="utf-8"))
    if trial.get("test_returncode") == 0:
        result = "passed"
    elif int(trial.get("tests_passed") or 0) > 0:
        result = "partial"
    else:
        result = "failed"
    audit = {
        "schema_version": "1.1",
        "task_id": task_id,
        "model_trial": {
            "status": "completed",
            "model": trial["model"],
            "provider": trial.get("provider"),
            "endpoint": trial.get("endpoint"),
            "protocol": trial.get("protocol"),
            "run_at": trial["run_at"],
            "duration_seconds": trial.get("duration_seconds"),
            "rounds": trial.get("rounds"),
            "tokens_in": trial["tokens_in"],
            "tokens_out": trial["tokens_out"],
            "finish_reason": trial.get("finish_reason"),
            "result": result,
            "tests_passed": trial.get("tests_passed"),
            "tests_failed": trial.get("tests_failed"),
            "tests_errors": trial.get("tests_errors"),
            "behavior_tests_passed": trial.get("behavior_tests_passed"),
            "behavior_tests_failed": trial.get("behavior_tests_failed"),
            "behavior_tests_errors": trial.get("behavior_tests_errors"),
            "summary_line": trial.get("summary_line"),
            "notes": (
                "Prompt = instruction.md + starter stub only (no reference solution, no grading tests, "
                "no credentials or personal data). The produced app module was graded with "
                "tests/test_outputs.py under HARBOR_WORKDIR; artifacts in docs/model_trial/."
            ),
            "artifacts": trial.get("artifacts", []),
        },
        "anti_cheat": {
            "status": report["status"],
            "auditor": report.get("auditor", "maple-api"),
            "audited_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "method": report.get("method"),
            "checks": report["checks"],
            "notes": "Deterministic offline audit: scripts/audit_check.py -> docs/anti_cheat_report.json.",
        },
    }
    (ROOT / "docs" / "audit_record.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"task_id": task_id, "model_trial_result": result,
                      "tests_passed": trial.get("tests_passed"), "anti_cheat": report["status"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
