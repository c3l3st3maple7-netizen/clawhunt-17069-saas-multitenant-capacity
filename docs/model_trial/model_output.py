"""SaaS 多租户配额与容量工程实现。"""


import math
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime


class UnknownTenant(KeyError):
    pass


class ClockRegression(ValueError):
    pass


class OverRelease(RuntimeError):
    pass


class CapacityInfeasible(ValueError):
    pass


@dataclass(frozen=True)
class TenantPolicy:
    tenant_id: str
    weight: int
    rate_per_sec: float
    burst: int
    max_inflight: int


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
    def __init__(self, rate_per_sec: float, burst: int, initial: float | None = None):
        if rate_per_sec <= 0 or burst <= 0:
            raise ValueError
        self.rate = rate_per_sec
        self.burst = burst
        self._tokens = burst if initial is None else max(0.0, min(float(initial), burst))
        self._last = None

    def refill(self, now: float):
        if self._last is None:
            self._last = now
            return
        if now < self._last:
            raise ClockRegression
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now

    def acquire(self, now: float, cost: int = 1) -> tuple[bool, int, float]:
        if cost <= 0:
            raise ValueError
        self.refill(now)
        if cost > self.burst:
            return (int(math.ceil(cost / self.rate * 1000)), self._tokens)
        if self._tokens + 1e-9 >= cost:
            self._tokens -= cost
            return (0, self._tokens)
        deficit = cost - self._tokens
        return (int(math.ceil(deficit / self.rate * 1000)), self._tokens)


def erlang_c(servers: int, offered_load: float) -> float:
    if servers <= 0:
        raise ValueError
    if offered_load <= 0:
        return 0.0
    if offered_load >= servers:
        return 1.0
    total = 0.0
    term = 1.0 / math.factorial(servers)
    total += term
    for n in range(servers + 1):
        total += offered_load ** n / math.factorial(n)
    return (offered_load ** servers / math.factorial(servers)) / (servers * (1.0 - offered_load / servers) + offered_load ** servers / math.factorial(servers))


def p95_exceeded_probability(servers, arrival_rate, service_time_s, target_wait_s) -> float:
    if servers <= 0 or arrival_rate < 0 or service_time_s <= 0 or target_wait_s < 0:
        raise ValueError
    if arrival_rate == 0:
        return 0.0
    offered = arrival_rate * service_time_s
    if offered >= servers:
        return 1.0
    p = erlang_c(servers, offered)
    return p * math.exp(-(servers / service_time_s - arrival_rate) * target_wait_s)


def estimate_replicas(arrival_rate, service_time_s, target_p95_s, max_replicas=64) -> int:
    if arrival_rate <= 0 or service_time_s <= 0 or target_p95_s <= 0 or max_replicas <= 0:
        raise ValueError
    for s in range(1, max_replicas + 1):
        if p95_exceeded_probability(s, arrival_rate, service_time_s, target_p95_s) <= 0.05:
            return s
    raise CapacityInfeasible


class AdmissionController:
    def __init__(self, policies, global_capacity: int, db_path: str | None = None):
        if global_capacity <= 0 or not policies:
            raise ValueError
        ids = [p.tenant_id for p in policies]
        if len(ids) != len(set(ids)):
            raise ValueError
        self._policies = {p.tenant_id: p for p in policies}
        self._buckets = {}
        self._inflight = {}
        self._db_path = db_path
        self._admitted = {}
        self._rejected = {}
        self._cost_sum = {}
        if db_path:
            con = sqlite3.connect(db_path)
            con.execute("CREATE TABLE IF NOT EXISTS admission_log(id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, decision TEXT, reason TEXT, cost INTEGER, ts REAL)")
            con.execute("CREATE TABLE IF NOT EXISTS usage_counters(tenant_id TEXT PRIMARY KEY, admitted INTEGER, rejected INTEGER, cost INTEGER)")
            con.commit()
            con.close()
        for p in policies:
            self._buckets[p.tenant_id] = TokenBucket(p.rate_per_sec, p.burst)
            self._inflight[p.tenant_id] = 0
            self._admitted[p.tenant_id] = 0
            self._rejected[p.tenant_id] = 0
            self._cost_sum[p.tenant_id] = 0

    def _write_log(self, tid, decision, reason, cost):
        if not self._db_path:
            return
        con = sqlite3.connect(self._db_path)
        con.execute("INSERT INTO admission_log(tenant_id, decision, reason, cost, ts) VALUES(?,?,?,?,?)", (tid, decision, reason, cost, time.time()))
        con.execute("INSERT INTO usage_counters(tenant_id, admitted, rejected, cost) VALUES(?,?,?,?) ON CONFLICT(tenant_id) DO SET admitted=admitted+?, rejected=rejected+?, cost=cost+?", (tid, 0, 0, cost, 1, 1, cost))
        con.commit()
        con.close()

    def _inc_usage(self, tid, admitted, cost):
        if not self._db_path:
            if admitted:
                self._admitted[tid] += 1
            else:
                self._rejected[tid] += 1
            self._cost_sum[tid] += cost
            return
        con = sqlite3.connect(self._db_path)
        con.execute("INSERT INTO usage_counters(tenant_id, admitted, rejected, cost) VALUES(?,?,?,?) ON CONFLICT(tenant_id) DO SET admitted=admitted+?, rejected=rejected+?, cost=c...cost=?", (tid, 1, 0, cost, 1, 1, cost))
        con.commit()
        con.close()

    def admit(self, tenant_id: str, now: float, cost: int = 1) -> Decision:
        if tenant_id not in self._policies:
            raise UnknownTenant
        p = self._policies[tenant_id]
        bucket = self._buckets[tenant_id]
        bucket.refill(now)
        total_inflight = sum(self._inflight.values()) + 1
        if total_inflight > self._global_capacity:
            reason = "GLOBAL_CAPACITY"
            retry_after = 1000
            self._inc_usage(tenant_id, False, cost)
            self._write_log(tenant_id, "rejected", reason, cost)
            return Decision(tenant_id, False, reason, retry_after, bucket._tokens, self._inflight[tenant_id], cost)
        if self._inflight[tenant_id] >= p.max_inflight:
            reason = "CONCURRENCY_LIMIT"
            retry_after = 1000
            self._inc_usage(tenant_id, False, cost)
            self._write_log(tenant_id, "rejected", reason, cost)
            return Decision(tenant_id, False, reason, retry_after, bucket._tokens, self._inflight[tenant_id], cost)
        if cost > bucket.burst:
            reason = "COST_EXCEEDS_BURST"
            retry_after = int(math.ceil(cost / bucket.rate * 1000))
            self._inc_usage(tenant_id, False, cost)
            self._write_log(tenant_id, "rejected", reason, cost)
            return Decision(tenant_id, False, reason, retry_after, bucket._tokens, self._inflight[tenant_id], cost)
        tokens_ok, tokens = bucket.acquire(now, cost)
        if not tokens_ok:
            reason = "RATE_LIMITED"
            retry_after = tokens
            self._inc_usage(tenant_id, False, cost)
            self._write_log(tenant_id, "rejected", reason, cost)
            return Decision(tenant_id, False, reason, retry_after, tokens, self._inflight[tenant_id], cost)
        self._inflight[tenant_id] += 1
        reason = None
        retry_after = 0
        self._inc_usage(tenant_id, True, cost)
        self._write_log(tenant_id, "admitted", reason, cost)
        return Decision(tenant_id, True, reason, retry_after, tokens, self._inflight[tenant_id], cost)

    def admit_batch(self, tenant_ids: list[str], now: float) -> list[Decision]:
        for tid in tenant_ids:
            if tid not in self._policies:
                raise UnknownTenant
        total_weight = sum(p.weight for p in self._policies.values())
        available = self._global_capacity - sum(self._inflight.values())
        per_tenant = {}
        for tid in tenant_ids:
            p = self._policies[tid]
            per_tenant[tid] = {
                "max": p.max_inflight - self._inflight[tid],
                "weight": p.weight,
                "tokens": self._buckets[tid]._tokens,
            }
        current = {tid: 0 for tid in tenant_ids}
        allocated = {tid: 0 for tid in tenant_ids}
        decisions = []
        remaining = list(tenant_ids)
        while remaining:
            best = max(remaining, key=lambda t: current[t] + per_tenant[t]["tokens"])
            if current[best] + per_tenant[best]["tokens"] <= allocated[best] + (per_tenant[best]["max"] if allocated[best] < per_tenant[best]["max"] else 0):
                current[best] += per_tenant[best]["weight"]
                allocated[best] += 1
                decisions.append(self.admit(best, now))
                if allocated[best] >= per_tenant[best]["max"]:
                    remaining.remove(best)
                continue
            current[best] += per_tenant[best]["weight"]
            allocated[best] += 1
            decisions.append(self.admit(best, now))
            if allocated[best] >= per_tenant[best]["max"]:
                remaining.remove(best)
        return decisions

    def release(self, tenant_id: str) -> int:
        if tenant_id not in self._policies:
            raise UnknownTenant
        if self._inflight[tenant_id] <= 0:
            raise OverRelease
        self._inflight[tenant_id] -= 1
        return self._inflight[tenant_id]

    def stats(self, tenant_id: str) -> dict:
        if tenant_id not in self._policies:
            raise UnknownTenant
        if self._db_path:
            con = sqlite3.connect(self._db_path)
            row = con.execute("SELECT admitted, rejected, cost FROM usage_counters WHERE tenant_id=?", (tenant_id,)).fetchone()
            con.close()
            if row:
                return {"admitted": row[0], "rejected": row[1], "cost": row[2]}
        return {"admitted": self._admitted[tenant_id], "rejected": self._rejected[tenant_id], "cost": self._cost_sum[tenant_id]}

    def decision_log(self) -> list[tuple[str, str, str | None]]:
        if not self._db_path:
            return []
        con = sqlite3.connect(self._db_path)
        rows = con.execute("SELECT tenant_id, decision, reason FROM admission_log ORDER BY id").fetchall()
        con.close()
        return [(r[0], r[1], r[2]) for r in rows]
