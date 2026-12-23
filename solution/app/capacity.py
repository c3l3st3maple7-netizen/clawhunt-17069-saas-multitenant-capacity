"""Multi-tenant admission control and capacity planning (Harbor task #17069).

Public API
----------
TenantPolicy, Decision, UnknownTenant, ClockRegression, OverRelease
TokenBucket(rate_per_sec, burst).acquire(now, cost)
AdmissionController(policies, global_capacity, db_path).admit / admit_batch / release / stats
estimate_replicas(arrival_rate, service_time_s, target_p95_s, max_replicas) -> int
p95_exceeded_probability(c, arrival_rate, service_time_s, target_wait_s) -> float
"""
from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass


class UnknownTenant(KeyError):
    """Raised when a request names a tenant that has no policy."""


class ClockRegression(ValueError):
    """Raised when the caller supplies a timestamp earlier than the last one seen."""


class OverRelease(RuntimeError):
    """Raised when a tenant releases more concurrency slots than it holds."""


class CapacityInfeasible(ValueError):
    """Raised when no replica count within max_replicas meets the latency target."""


@dataclass(frozen=True)
class TenantPolicy:
    tenant_id: str
    weight: int
    rate_per_sec: float
    burst: int
    max_inflight: int

    def __post_init__(self) -> None:
        if self.weight <= 0:
            raise ValueError("weight must be positive")
        if self.rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        if self.burst <= 0:
            raise ValueError("burst must be positive")
        if self.max_inflight <= 0:
            raise ValueError("max_inflight must be positive")


@dataclass(frozen=True)
class Decision:
    tenant_id: str
    admitted: bool
    reason: str | None
    retry_after_ms: int
    tokens: float
    inflight: int
    cost: int = 1


class TokenBucket:
    def __init__(self, rate_per_sec: float, burst: int, initial: float | None = None) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        if burst <= 0:
            raise ValueError("burst must be positive")
        self.rate = float(rate_per_sec)
        self.burst = int(burst)
        start = float(burst) if initial is None else float(initial)
        self.tokens = max(0.0, min(start, float(burst)))
        self._last: float | None = None

    def refill(self, now: float) -> float:
        if self._last is None:
            self._last = float(now)
            return self.tokens
        if now < self._last:
            raise ClockRegression(f"now {now} < last {self._last}")
        self.tokens = min(float(self.burst), self.tokens + (now - self._last) * self.rate)
        self._last = float(now)
        return self.tokens

    def acquire(self, now: float, cost: int = 1) -> tuple[bool, int, float]:
        if cost <= 0:
            raise ValueError("cost must be positive")
        self.refill(now)
        if cost > self.burst:
            retry_ms = int(math.ceil(cost / self.rate * 1000))
            return False, retry_ms, self.tokens
        if self.tokens + 1e-9 >= cost:
            self.tokens = max(0.0, self.tokens - cost)
            return True, 0, self.tokens
        deficit = cost - self.tokens
        return False, int(math.ceil(deficit / self.rate * 1000)), self.tokens


_SCHEMA = """
CREATE TABLE IF NOT EXISTS admission_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT,
    cost INTEGER NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS usage_counters (
    tenant_id TEXT PRIMARY KEY,
    admitted INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0,
    cost INTEGER NOT NULL DEFAULT 0
);
"""


class AdmissionController:
    def __init__(
        self,
        policies: Iterable[TenantPolicy],
        global_capacity: int,
        db_path: str | None = None,
    ) -> None:
        if global_capacity <= 0:
            raise ValueError("global_capacity must be positive")
        policy_list = list(policies)
        if not policy_list:
            raise ValueError("at least one tenant policy is required")
        self.policies = {p.tenant_id: p for p in policy_list}
        if len(self.policies) != len(policy_list):
            raise ValueError("duplicate tenant_id in policies")
        self.order = [p.tenant_id for p in policy_list]
        self.global_capacity = int(global_capacity)
        self.buckets = {t: TokenBucket(p.rate_per_sec, p.burst) for t, p in self.policies.items()}
        self.inflight = dict.fromkeys(self.policies, 0)
        self._memory_usage: dict[str, dict[str, int]] = {}
        for tenant in self.policies:
            self._memory_usage[tenant] = {"admitted": 0, "rejected": 0, "cost": 0}
        self._conn: sqlite3.Connection | None = None
        if db_path is not None:
            self._conn = sqlite3.connect(db_path)
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- internals ---------------------------------------------------------
    def _policy(self, tenant_id: str) -> TenantPolicy:
        try:
            return self.policies[tenant_id]
        except KeyError as exc:
            raise UnknownTenant(tenant_id) from exc

    def _total_inflight(self) -> int:
        return sum(self.inflight.values())

    def _record(self, decision: Decision, now: float) -> None:
        mem = self._memory_usage[decision.tenant_id]
        if decision.admitted:
            mem["admitted"] += 1
            mem["cost"] += decision.cost
        else:
            mem["rejected"] += 1
        if self._conn is not None:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO admission_log (tenant_id, decision, reason, cost, ts) VALUES (?,?,?,?,?)",
                    (decision.tenant_id, "admit" if decision.admitted else "reject", decision.reason,
                     decision.cost, float(now)),
                )
                self._conn.execute(
                    "INSERT INTO usage_counters (tenant_id, admitted, rejected, cost) VALUES (?,?,?,?) "
                    "ON CONFLICT(tenant_id) DO UPDATE SET "
                    "admitted = admitted + excluded.admitted, "
                    "rejected = rejected + excluded.rejected, "
                    "cost = cost + excluded.cost",
                    (decision.tenant_id, int(decision.admitted), int(not decision.admitted),
                     decision.cost if decision.admitted else 0),
                )

    def _reject(self, tenant_id: str, reason: str, retry_ms: int, cost: int, now: float) -> Decision:
        d = Decision(tenant_id, False, reason, retry_ms, self.buckets[tenant_id].tokens,
                     self.inflight[tenant_id], cost)
        self._record(d, now)
        return d

    def _admit(self, tenant_id: str, cost: int, now: float) -> Decision:
        self.inflight[tenant_id] += 1
        d = Decision(tenant_id, True, None, 0, self.buckets[tenant_id].tokens,
                     self.inflight[tenant_id], cost)
        self._record(d, now)
        return d

    # -- public API --------------------------------------------------------
    def admit(self, tenant_id: str, now: float, cost: int = 1) -> Decision:
        policy = self._policy(tenant_id)
        bucket = self.buckets[tenant_id]
        bucket.refill(now)
        if self._total_inflight() + 1 > self.global_capacity:
            return self._reject(tenant_id, "GLOBAL_CAPACITY", 1000, cost, now)
        if self.inflight[tenant_id] >= policy.max_inflight:
            return self._reject(tenant_id, "CONCURRENCY_LIMIT", 1000, cost, now)
        if cost > bucket.burst:
            retry_ms = int(math.ceil(cost / bucket.rate * 1000))
            return self._reject(tenant_id, "COST_EXCEEDS_BURST", retry_ms, cost, now)
        ok, retry_ms, _tokens = bucket.acquire(now, cost)
        if not ok:
            return self._reject(tenant_id, "RATE_LIMITED", retry_ms, cost, now)
        return self._admit(tenant_id, cost, now)

    def admit_batch(self, tenant_ids: list[str], now: float) -> list[Decision]:
        """Admit a mixed batch of unit requests with weighted smooth round-robin sharing."""
        if any(t not in self.policies for t in tenant_ids):
            missing = [t for t in tenant_ids if t not in self.policies][0]
            raise UnknownTenant(missing)
        remaining = self.global_capacity - self._total_inflight()
        pending: dict[str, int] = {}
        eligible: dict[str, int] = {}
        bucket_limited: dict[str, bool] = {}
        conc_limited: dict[str, bool] = {}
        for tid in self.order:
            n = tenant_ids.count(tid)
            if n == 0:
                continue
            pending[tid] = n
            policy = self.policies[tid]
            bucket = self.buckets[tid]
            bucket.refill(now)
            by_tokens = int(bucket.tokens + 1e-9)
            by_inflight = policy.max_inflight - self.inflight[tid]
            cap = max(0, min(n, by_tokens, by_inflight))
            eligible[tid] = cap
            bucket_limited[tid] = by_tokens < min(n, by_inflight)
            conc_limited[tid] = by_inflight < min(n, by_tokens)
        alloc = dict.fromkeys(pending, 0)
        active = [tid for tid in pending if eligible[tid] > 0]
        if active and remaining > 0:
            current = dict.fromkeys(active, 0.0)
            total_weight = sum(self.policies[tid].weight for tid in active)
            while remaining > 0:
                open_tids = [tid for tid in active if alloc[tid] < eligible[tid]]
                if not open_tids:
                    break
                for tid in open_tids:
                    current[tid] += self.policies[tid].weight
                winner = max(open_tids, key=lambda t: (current[t], -self.order.index(t)))
                current[winner] -= total_weight
                alloc[winner] += 1
                remaining -= 1

        decisions: list[Decision] = []
        used = dict.fromkeys(pending, 0)
        for tid in tenant_ids:
            if used[tid] < alloc[tid]:
                self.buckets[tid].tokens = max(0.0, self.buckets[tid].tokens - 1)
                used[tid] += 1
                decisions.append(self._admit(tid, 1, now))
                continue
            if used[tid] < eligible[tid]:
                decisions.append(self._reject(tid, "GLOBAL_CAPACITY", 1000, 1, now))
            elif conc_limited[tid] and not bucket_limited[tid]:
                decisions.append(self._reject(tid, "CONCURRENCY_LIMIT", 1000, 1, now))
            elif bucket_limited[tid]:
                deficit = max(0.0, 1.0 - self.buckets[tid].tokens)
                retry_ms = int(math.ceil(deficit / self.buckets[tid].rate * 1000)) or 1
                decisions.append(self._reject(tid, "RATE_LIMITED", retry_ms, 1, now))
            else:
                decisions.append(self._reject(tid, "CONCURRENCY_LIMIT", 1000, 1, now))
            used[tid] += 1
        return decisions

    def release(self, tenant_id: str, now: float | None = None) -> int:
        self._policy(tenant_id)
        if self.inflight[tenant_id] <= 0:
            raise OverRelease(tenant_id)
        self.inflight[tenant_id] -= 1
        return self.inflight[tenant_id]

    def stats(self, tenant_id: str) -> dict[str, int]:
        self._policy(tenant_id)
        if self._conn is None:
            return dict(self._memory_usage[tenant_id])
        row = self._conn.execute(
            "SELECT admitted, rejected, cost FROM usage_counters WHERE tenant_id = ?", (tenant_id,)
        ).fetchone()
        if row is None:
            return {"admitted": 0, "rejected": 0, "cost": 0}
        return {"admitted": int(row[0]), "rejected": int(row[1]), "cost": int(row[2])}

    def decision_log(self) -> list[tuple[str, str, str | None]]:
        if self._conn is None:
            return []
        rows = self._conn.execute("SELECT tenant_id, decision, reason FROM admission_log ORDER BY id").fetchall()
        return [(str(r[0]), str(r[1]), r[2]) for r in rows]


# -- Erlang-C capacity planning --------------------------------------------
def erlang_c(servers: int, offered_load: float) -> float:
    if servers <= 0:
        raise ValueError("servers must be positive")
    if offered_load <= 0:
        return 0.0
    if offered_load >= servers:
        return 1.0
    term = 1.0
    total = 1.0
    for k in range(1, servers):
        term *= offered_load / k
        total += term
    term *= offered_load / servers
    top = term * servers / (servers - offered_load)
    return top / (total + top)


def p95_exceeded_probability(servers: int, arrival_rate: float, service_time_s: float,
                             target_wait_s: float) -> float:
    if arrival_rate < 0 or service_time_s <= 0 or target_wait_s < 0:
        raise ValueError("invalid planning inputs")
    if arrival_rate == 0:
        return 0.0
    offered = arrival_rate * service_time_s
    if offered >= servers:
        return 1.0
    wait_prob = erlang_c(servers, offered)
    drain_rate = servers / service_time_s - arrival_rate
    return wait_prob * math.exp(-drain_rate * target_wait_s)


def estimate_replicas(arrival_rate: float, service_time_s: float, target_p95_s: float,
                      max_replicas: int = 64) -> int:
    if arrival_rate <= 0 or service_time_s <= 0 or target_p95_s <= 0 or max_replicas <= 0:
        raise ValueError("all planning inputs must be positive")
    lo, hi = 1, int(max_replicas)
    if p95_exceeded_probability(hi, arrival_rate, service_time_s, target_p95_s) > 0.05:
        raise CapacityInfeasible(f"max_replicas={max_replicas} cannot meet P95 target")
    while lo < hi:
        mid = (lo + hi) // 2
        if p95_exceeded_probability(mid, arrival_rate, service_time_s, target_p95_s) <= 0.05:
            hi = mid
        else:
            lo = mid + 1
    return lo
