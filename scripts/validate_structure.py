#!/usr/bin/env python3
"""Validate the Harbor task package structure, milestone DAG, telemetry, audit record and license notes."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = ["id", "name", "format", "difficulty", "task_type", "domain", "instruction",
            "milestones", "solution", "tests", "entrypoint", "grading"]
TELEMETRY_FIELDS = ("milestone_id", "timestamp", "started_at", "finished_at",
                    "wait_ms", "tokens_in", "tokens_out", "agent_turns")
EXTRA_FILES = ["docs/reproduce.md", "docs/design.md", "docs/milestones.md",
               "docs/audit_record.json", "docs/mutation_report.json", "docs/run-telemetry.jsonl",
               "docs/test-results.txt", "environment/Dockerfile", "environment/requirements.txt",
               ".github/workflows/ci.yml"]


def main() -> int:
    errors: list[str] = []
    meta = yaml.safe_load((ROOT / "task.yaml").read_text(encoding="utf-8"))
    for key in REQUIRED:
        if key not in meta:
            errors.append(f"task.yaml missing key: {key}")
    if meta.get("format") != "harbor":
        errors.append("format must be harbor")
    for key in ("instruction", "milestones", "solution", "tests", "entrypoint"):
        if not (ROOT / str(meta.get(key, ""))).exists():
            errors.append(f"referenced file missing: {meta.get(key)}")
    if len((ROOT / "instruction.md").read_text(encoding="utf-8")) < 1200:
        errors.append("instruction.md shorter than 1200 chars")
    for rel in EXTRA_FILES:
        if not (ROOT / rel).exists():
            errors.append(f"missing file: {rel}")
    for pkg in ("pytest==", "PyYAML==", "ruff==", "mypy=="):
        if pkg not in (ROOT / "environment" / "requirements.txt").read_text(encoding="utf-8"):
            errors.append(f"requirements.txt missing pin: {pkg}")
    if "FROM python:3.12" not in (ROOT / "environment" / "Dockerfile").read_text(encoding="utf-8"):
        errors.append("Dockerfile must be based on python:3.12")

    ms = json.loads((ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = ms.get("milestones", [])
    ids = [n["id"] for n in nodes]
    if len(nodes) < 5:
        errors.append("fewer than 5 milestones")
    if len(set(ids)) != len(ids):
        errors.append("duplicate milestone ids")
    graph = {n["id"]: list(n.get("depends_on", [])) for n in nodes}
    for n in nodes:
        if not n.get("checkpoint"):
            errors.append(f"{n['id']} missing checkpoint")
        if not n.get("check"):
            errors.append(f"{n['id']} missing check command")
        for dep in graph[n["id"]]:
            if dep not in graph:
                errors.append(f"{n['id']} depends on unknown {dep}")
    indeg = {k: len([d for d in v if d in graph]) for k, v in graph.items()}
    rev: dict[str, list[str]] = {k: [] for k in graph}
    for k, deps in graph.items():
        for d in deps:
            if d in rev:
                rev[d].append(k)
    queue = [k for k, v in indeg.items() if v == 0]
    seen = 0
    while queue:
        cur = queue.pop()
        seen += 1
        for nxt in rev[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if seen != len(graph):
        errors.append("milestone DAG has a cycle")
    tele = ms.get("telemetry", {})
    for need in TELEMETRY_FIELDS:
        if need not in tele.get("fields", []):
            errors.append(f"telemetry fields missing {need}")
    edges = sum(len([d for d in v if d in graph]) for v in graph.values())
    if "```mermaid" not in (ROOT / "docs" / "milestones.md").read_text(encoding="utf-8"):
        errors.append("docs/milestones.md missing mermaid dependency graph")

    for script in ("scripts/run.sh", "scripts/validate_structure.py", "scripts/mutation_check.py",
                   "scripts/audit_check.py", "scripts/run_telemetry.py", "solution/solve.sh"):
        path = ROOT / script
        if not path.exists():
            errors.append(f"missing script: {script}")
            continue
        mode = os.stat(path).st_mode & 0o777
        if mode != 0o755:
            errors.append(f"{script} mode {oct(mode)} != 0o755")

    sources = (ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("AI 训练", "授权", "许可", "原创", "不含任何真实生产数据"):
        if kw not in sources:
            errors.append(f"SOURCES.md missing keyword: {kw}")

    audit = json.loads((ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    for key in ("model_trial", "anti_cheat"):
        if key not in audit:
            errors.append(f"audit_record.json missing {key}")
    trial = audit.get("model_trial", {})
    if trial.get("status") != "completed":
        errors.append("audit_record model_trial.status must be completed")
    if not (isinstance(trial.get("tokens_in"), int) and trial.get("tokens_in", 0) > 0):
        errors.append("audit_record model_trial.tokens_in must be > 0")
    if not (isinstance(trial.get("tokens_out"), int) and trial.get("tokens_out", 0) > 0):
        errors.append("audit_record model_trial.tokens_out must be > 0")
    ac = audit.get("anti_cheat", {})
    if ac.get("status") != "passed":
        errors.append("audit_record anti_cheat.status must be passed")
    for check in ac.get("checks", []):
        if check.get("passed") is not True:
            errors.append(f"anti_cheat check failed: {check.get('id')}")

    report = json.loads((ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    if report.get("mutants", 0) < 5 or report.get("killed") != report.get("mutants") or report.get("kill_rate") != 1.0:
        errors.append("mutation_report must show all mutants (>=5) killed")

    rows = [json.loads(line) for line in
            (ROOT / "docs" / "run-telemetry.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    if {str(r.get("milestone_id")) for r in rows} != set(ids):
        errors.append("run-telemetry.jsonl does not cover every milestone")
    for row in rows:
        for field in TELEMETRY_FIELDS:
            if field not in row:
                errors.append(f"run-telemetry row {row.get('milestone_id')} missing {field}")

    for rel in ("docs/test-results.txt", "docs/reproduce.md", "README.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        for bad in ("/workspace/", "/home/", "/Users/"):
            if bad in text:
                errors.append(f"{rel} contains absolute path prefix {bad}")

    if errors:
        print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({
        "ok": True, "task_id": str(meta["id"]), "milestones": len(nodes), "dag_edges": edges,
        "acyclic": True, "mutants": report["mutants"], "model_trial": trial.get("model"),
        "checks": ["task.yaml", "instruction.md", "milestones.json", "docs/run-telemetry.jsonl",
                   "scripts 100755", "SOURCES.md", "audit_record.json", "mutation_report.json",
                   "environment/requirements.txt", "environment/Dockerfile", ".github/workflows/ci.yml"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
