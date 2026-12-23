"""Grading tests for Harbor task #17069 (SaaS 多租户 · 性能与容量工程)."""
from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
import yaml

TASK_ROOT = Path(__file__).resolve().parents[1]
WORKDIR = Path(os.environ.get("HARBOR_WORKDIR", TASK_ROOT / "solution")).resolve()
if str(WORKDIR) not in sys.path:
    sys.path.insert(0, str(WORKDIR))

cap: Any = importlib.import_module("app.capacity")

TELEMETRY_FIELDS = (
    "milestone_id", "timestamp", "started_at", "finished_at",
    "wait_ms", "tokens_in", "tokens_out", "agent_turns",
)


def _fresh(with_db: bool = False) -> tuple[Any, str | None]:
    db: str | None = None
    if with_db:
        fd, db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
    policies = [
        cap.TenantPolicy("alpha", weight=3, rate_per_sec=100.0, burst=10, max_inflight=10),
        cap.TenantPolicy("beta", weight=1, rate_per_sec=100.0, burst=10, max_inflight=10),
    ]
    return cap.AdmissionController(policies, global_capacity=4, db_path=db), db


# -- package-level checks (AC1 / AC3 / AC4 / AC5 / AC6) ----------------------
def test_task_yaml_and_layout() -> None:
    meta = yaml.safe_load((TASK_ROOT / "task.yaml").read_text(encoding="utf-8"))
    assert meta["format"] == "harbor"
    assert str(meta["id"]) == "17069"
    for rel in ("instruction.md", "milestones.json", "solution/solve.sh",
                "tests/test_outputs.py", "scripts/run.sh", "docs/SOURCES.md",
                "docs/reproduce.md", "docs/design.md", "docs/milestones.md",
                "docs/audit_record.json", "docs/mutation_report.json", "docs/run-telemetry.jsonl",
                "environment/Dockerfile", "environment/requirements.txt",
                ".github/workflows/ci.yml",
                "starter/app/__init__.py", "starter/app/capacity.py"):
        assert (TASK_ROOT / rel).exists(), rel
    for script in ("scripts/run.sh", "scripts/validate_structure.py", "scripts/mutation_check.py",
                   "scripts/audit_check.py", "scripts/run_telemetry.py", "solution/solve.sh"):
        assert (os.stat(TASK_ROOT / script).st_mode & 0o777) == 0o755, script
    assert len((TASK_ROOT / "instruction.md").read_text(encoding="utf-8")) >= 1200


def test_milestones_dag() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in ms["milestones"]}
    assert len(nodes) >= 5
    assert {"M1", "M6"} <= set(nodes)
    for node in nodes.values():
        assert node["checkpoint"] and node["check"]
        assert all(dep in nodes for dep in node["depends_on"])
    indeg = {k: len(v["depends_on"]) for k, v in nodes.items()}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    for k, v in nodes.items():
        for dep in v["depends_on"]:
            children[dep].append(k)
    stack = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                stack.append(nxt)
    assert visited == len(nodes)
    assert sum(len(v["depends_on"]) for v in nodes.values()) >= 6
    assert "mermaid" in (TASK_ROOT / "docs" / "milestones.md").read_text(encoding="utf-8").lower()
    assert set(TELEMETRY_FIELDS) <= set(ms["telemetry"]["fields"])


def test_run_telemetry() -> None:
    lines = (TASK_ROOT / "docs" / "run-telemetry.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    expected = {n["id"] for n in ms["milestones"]}
    assert {str(r["milestone_id"]) for r in rows} == expected
    for row in rows:
        for field in TELEMETRY_FIELDS:
            assert field in row, field
        assert isinstance(row["wait_ms"], (int, float)) and row["wait_ms"] >= 0
        assert isinstance(row["tokens_in"], int) and isinstance(row["tokens_out"], int)
        assert isinstance(row["agent_turns"], int)
        assert row["timestamp"] and row["started_at"] and row["finished_at"]


def test_mutation_report() -> None:
    report = json.loads((TASK_ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    assert report["mutants"] >= 5 and report["killed"] == report["mutants"] and report["kill_rate"] == 1.0
    assert all(r["status"] == "killed" for r in report["results"])
    assert len(report["results"]) == report["mutants"]


def test_audit_record() -> None:
    audit = json.loads((TASK_ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    assert audit["task_id"] == "17069"
    trial = audit["model_trial"]
    assert trial["status"] == "completed"
    assert trial["model"] and trial["model"] != "to-be-recorded-before-delivery"
    assert isinstance(trial["tokens_in"], int) and trial["tokens_in"] > 0
    assert isinstance(trial["tokens_out"], int) and trial["tokens_out"] > 0
    assert trial["run_at"] and trial["result"] in {"passed", "failed", "partial"}
    checks = audit["anti_cheat"]["checks"]
    assert len(checks) >= 4
    assert audit["anti_cheat"]["status"] == "passed"
    assert all(c["passed"] is True for c in checks)
    assert audit["anti_cheat"]["audited_at"]


def test_sources_license() -> None:
    text = (TASK_ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据"):
        assert kw in text, kw


def test_environment_reproducible() -> None:
    reqs = (TASK_ROOT / "environment" / "requirements.txt").read_text(encoding="utf-8")
    for pkg in ("pytest==", "PyYAML==", "ruff==", "mypy=="):
        assert pkg in reqs, pkg
    dockerfile = (TASK_ROOT / "environment" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12" in dockerfile
    ci = (TASK_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/run.sh" in ci and "scripts/audit_check.py" in ci


def test_docs_have_no_absolute_paths() -> None:
    for rel in ("docs/test-results.txt", "docs/reproduce.md", "README.md"):
        text = (TASK_ROOT / rel).read_text(encoding="utf-8")
        for prefix in ("workspace", "home", "Users"):
            assert ("/" + prefix + "/") not in text, rel


# -- solution behaviour ------------------------------------------------------
def test_bucket_refill_and_burst_limit() -> None:
    bucket = cap.TokenBucket(rate_per_sec=2.0, burst=2)
    ok1, _, _ = bucket.acquire(0.0, cost=1)
    ok2, _, _ = bucket.acquire(0.0, cost=1)
    ok3, retry_ms, _ = bucket.acquire(0.0, cost=1)
    assert ok1 and ok2 and not ok3
    assert retry_ms == 500
    ok4, _, tokens = bucket.acquire(0.5, cost=1)
    assert ok4 and tokens == pytest.approx(0.0, abs=1e-9)
    for i in range(10):
        bucket.acquire(100.0 + i * 10.0, cost=1)
    assert bucket.tokens <= 2.0


def test_bucket_retry_after_rounds_up() -> None:
    bucket = cap.TokenBucket(rate_per_sec=2.0, burst=2)
    bucket.acquire(0.0, cost=2)
    ok, retry_ms, _ = bucket.acquire(0.1, cost=1)
    assert not ok
    assert retry_ms == 400
    ok_cost, retry_cost, _ = bucket.acquire(0.1, cost=5)
    assert not ok_cost and retry_cost == 2500


def test_token_bucket_initial_and_cost_validation() -> None:
    bucket = cap.TokenBucket(rate_per_sec=2.0, burst=3, initial=1.0)
    assert bucket.tokens == pytest.approx(1.0)
    assert cap.TokenBucket(rate_per_sec=2.0, burst=3, initial=99.0).tokens == pytest.approx(3.0)
    assert cap.TokenBucket(rate_per_sec=2.0, burst=3, initial=-4.0).tokens == pytest.approx(0.0)
    with pytest.raises(ValueError):
        bucket.acquire(0.0, cost=0)
    with pytest.raises(ValueError):
        cap.TokenBucket(rate_per_sec=0.0, burst=1)
    with pytest.raises(ValueError):
        cap.TokenBucket(rate_per_sec=1.0, burst=0)
    ok, retry_ms, _ = bucket.acquire(0.0, cost=4)
    assert not ok and retry_ms == 2000


def test_clock_regression_raises() -> None:
    bucket = cap.TokenBucket(rate_per_sec=1.0, burst=1)
    bucket.acquire(10.0)
    with pytest.raises(cap.ClockRegression):
        bucket.acquire(9.0)


def test_unknown_tenant_raises() -> None:
    controller, _ = _fresh()
    with pytest.raises(cap.UnknownTenant):
        controller.admit("ghost", 0.0)
    with pytest.raises(cap.UnknownTenant):
        controller.admit_batch(["alpha", "ghost"], 0.0)
    with pytest.raises(cap.UnknownTenant):
        controller.release("ghost")
    with pytest.raises(cap.UnknownTenant):
        controller.stats("ghost")


def test_tenant_policy_and_controller_validation() -> None:
    for kwargs in ({"weight": 0}, {"rate_per_sec": 0.0}, {"burst": 0}, {"max_inflight": 0}):
        base = {"tenant_id": "t", "weight": 1, "rate_per_sec": 1.0, "burst": 1, "max_inflight": 1}
        base.update(kwargs)
        with pytest.raises(ValueError):
            cap.TenantPolicy(**base)
    policy = cap.TenantPolicy("solo", weight=1, rate_per_sec=1.0, burst=1, max_inflight=1)
    with pytest.raises(ValueError):
        cap.AdmissionController([policy], global_capacity=0)
    with pytest.raises(ValueError):
        cap.AdmissionController([], global_capacity=4)
    with pytest.raises(ValueError):
        cap.AdmissionController([policy, policy], global_capacity=4)


def test_concurrency_cap_and_release() -> None:
    policy = cap.TenantPolicy("solo", weight=1, rate_per_sec=100.0, burst=10, max_inflight=2)
    controller = cap.AdmissionController([policy], global_capacity=10)
    assert controller.admit("solo", 0.0).admitted
    assert controller.admit("solo", 0.0).admitted
    third = controller.admit("solo", 0.0)
    assert not third.admitted and third.reason == "CONCURRENCY_LIMIT" and third.retry_after_ms > 0
    assert controller.release("solo") == 1
    assert controller.admit("solo", 0.0).admitted
    assert controller.release("solo") == 1
    assert controller.release("solo") == 0
    with pytest.raises(cap.OverRelease):
        controller.release("solo")


def test_admit_cost_exceeds_burst() -> None:
    policy = cap.TenantPolicy("solo", weight=1, rate_per_sec=1.0, burst=2, max_inflight=5)
    controller = cap.AdmissionController([policy], global_capacity=5)
    decision = controller.admit("solo", 0.0, cost=3)
    assert not decision.admitted and decision.reason == "COST_EXCEEDS_BURST"
    assert decision.retry_after_ms == 3000
    assert controller.admit("solo", 0.0, cost=2).admitted


def test_admit_rate_limited_and_retry_after_ceil() -> None:
    policy = cap.TenantPolicy("solo", weight=1, rate_per_sec=3.0, burst=1, max_inflight=5)
    controller = cap.AdmissionController([policy], global_capacity=5)
    assert controller.admit("solo", 0.0).admitted
    limited = controller.admit("solo", 0.1)
    assert not limited.admitted and limited.reason == "RATE_LIMITED"
    assert limited.retry_after_ms == 234  # ceil((1 - 0.3) / 3 * 1000)
    assert controller.admit("solo", 0.6).admitted


def test_global_capacity_release_restores() -> None:
    policies = [
        cap.TenantPolicy("alpha", weight=1, rate_per_sec=100.0, burst=10, max_inflight=10),
        cap.TenantPolicy("beta", weight=1, rate_per_sec=100.0, burst=10, max_inflight=10),
    ]
    controller = cap.AdmissionController(policies, global_capacity=1)
    assert controller.admit("alpha", 0.0).admitted
    blocked = controller.admit("beta", 0.0)
    assert not blocked.admitted and blocked.reason == "GLOBAL_CAPACITY" and blocked.retry_after_ms == 1000
    assert controller.release("alpha") == 0
    assert controller.admit("beta", 0.0).admitted


def test_controller_clock_regression() -> None:
    controller, _ = _fresh()
    assert controller.admit("alpha", 10.0).admitted
    with pytest.raises(cap.ClockRegression):
        controller.admit("alpha", 9.0)


def test_global_capacity_fair_share_3_to_1() -> None:
    controller, _ = _fresh()
    requests = ["alpha", "alpha", "alpha", "beta", "alpha", "beta", "beta"]
    decisions = controller.admit_batch(requests, now=0.0)
    admitted = [d for d in decisions if d.admitted]
    assert sum(1 for d in admitted if d.tenant_id == "alpha") == 3
    assert sum(1 for d in admitted if d.tenant_id == "beta") == 1
    rejected = [d for d in decisions if not d.admitted]
    assert len(rejected) == 3
    assert all(d.reason == "GLOBAL_CAPACITY" for d in rejected)


def test_noisy_tenant_cannot_starve_quiet() -> None:
    controller, _ = _fresh()
    requests = ["alpha"] * 20 + ["beta"]
    decisions = controller.admit_batch(requests, now=0.0)
    admitted = [d for d in decisions if d.admitted]
    assert sum(1 for d in admitted if d.tenant_id == "beta") >= 1
    assert sum(1 for d in admitted if d.tenant_id == "alpha") <= 3
    assert len(admitted) == 4


def test_sqlite_audit_ledger() -> None:
    controller, db = _fresh(with_db=True)
    assert db is not None
    controller.admit("alpha", 0.0)
    controller.admit("beta", 0.0)
    controller.admit("beta", 0.0)
    controller.release("alpha")
    controller.admit("alpha", 0.0)
    for tid in ("alpha", "beta"):
        assert controller.stats(tid) == {"admitted": 2, "rejected": 0, "cost": 2}
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT tenant_id, decision, reason FROM admission_log ORDER BY id").fetchall()
    conn.close()
    assert len(rows) == 4
    assert [r[1] for r in rows].count("admit") == 4
    os.unlink(db)


def test_decision_log_and_usage_counters() -> None:
    controller, db = _fresh(with_db=True)
    assert db is not None
    controller.admit("alpha", 0.0)
    controller.admit("beta", 0.0)
    controller.admit("beta", 0.0)
    controller.release("alpha")
    controller.admit("alpha", 0.0)
    log = controller.decision_log()
    assert log == [("alpha", "admit", None), ("beta", "admit", None),
                   ("beta", "admit", None), ("alpha", "admit", None)]
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT tenant_id, admitted, rejected, cost FROM usage_counters ORDER BY tenant_id"
    ).fetchall()
    conn.close()
    os.unlink(db)
    assert rows == [("alpha", 2, 0, 2), ("beta", 2, 0, 2)]
    memory_only, _ = _fresh(with_db=False)
    memory_only.admit("alpha", 0.0)
    assert memory_only.decision_log() == []


def test_erlang_planner_monotonic_and_target() -> None:
    c = cap.estimate_replicas(arrival_rate=8.0, service_time_s=1.0, target_p95_s=2.0, max_replicas=64)
    assert c >= 9
    assert cap.p95_exceeded_probability(c, 8.0, 1.0, 2.0) <= 0.05
    assert cap.p95_exceeded_probability(c - 1, 8.0, 1.0, 2.0) > 0.05
    assert cap.estimate_replicas(8.0, 1.0, 5.0, 64) <= c
    assert cap.estimate_replicas(12.0, 1.0, 2.0, 64) >= c
    with pytest.raises(cap.CapacityInfeasible):
        cap.estimate_replicas(100.0, 1.0, 0.001, max_replicas=3)
    with pytest.raises(ValueError):
        cap.estimate_replicas(0.0, 1.0, 1.0)


def test_erlang_edge_cases() -> None:
    assert cap.p95_exceeded_probability(8, 8.0, 1.0, 2.0) == 1.0
    assert cap.p95_exceeded_probability(8, 0.0, 1.0, 2.0) == 0.0
    with pytest.raises(ValueError):
        cap.p95_exceeded_probability(8, -1.0, 1.0, 2.0)
    with pytest.raises(ValueError):
        cap.p95_exceeded_probability(8, 1.0, 0.0, 2.0)
    with pytest.raises(ValueError):
        cap.p95_exceeded_probability(8, 1.0, 1.0, -1.0)
    with pytest.raises(ValueError):
        cap.erlang_c(0, 1.0)
    assert cap.erlang_c(4, 0.0) == 0.0
    assert cap.erlang_c(5, 2.0) < cap.erlang_c(3, 2.0)
    assert cap.estimate_replicas(8.0, 1.0, 1.0, 64) >= cap.estimate_replicas(8.0, 1.0, 2.0, 64)
    with pytest.raises(ValueError):
        cap.estimate_replicas(8.0, 0.0, 2.0)
    with pytest.raises(ValueError):
        cap.estimate_replicas(8.0, 1.0, 0.0)
    with pytest.raises(ValueError):
        cap.estimate_replicas(8.0, 1.0, 2.0, max_replicas=0)
