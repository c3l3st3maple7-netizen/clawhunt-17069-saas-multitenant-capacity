# 任务：SaaS 多租户配额与容量工程：分层令牌桶、加权公平分配与 Erlang-C 容量规划

## 背景
一家 SaaS 平台把同一套 API 卖给了大小不一的租户。大租户的批量任务会把全局连接池占满，小租户在高峰期拿不到任何名额；限流又只有一张全局计数器，既不公平也说不清容量该扩到多少。团队需要一套可复现的工程环境，考核工程师在租户配额、公平分配、容量估算三件事上的完整实现。

## 目标（交付的参考解须全部满足）
1. 实现租户级令牌桶（rate_per_sec / burst）与每租户并发上限，超限返回可重试的 retry_after_ms。
2. 实现全局容量约束下的加权平滑轮询（smooth weighted round-robin）公平分配，权重 3:1 的两个租户在容量 4 时得到 3:1 的名额，噪声租户不能饿死安静租户。
3. 把每次准入决策落入 SQLite 审计表（admission_log / usage_counters），支持按租户聚合查询。
4. 实现基于 Erlang-C 的容量规划器：给定到达率、平均服务时间、目标 P95 时延，返回最少副本数，并对目标时延单调。
5. 边界处理：未知租户抛 UnknownTenant、时钟倒退抛 ClockRegression、超额释放抛 OverRelease、cost 大于 burst 直接拒绝。

## 环境约定
- Python 3.12，仅标准库 + sqlite3（SQLite 审计账本 admission_log / usage_counters，由调用方传入路径），无网络访问，无第三方 SDK。
- 交付目录 `app/`（包内模块 `capacity.py`），`HARBOR_WORKDIR` 指向提交根目录；`starter/` 里是未实现的空桩。
- 金额统一用整数分（cents）；时间戳用 Unix 秒（float）；时区无关。
- 运行期配置只读环境变量，代码内不得出现任何真实凭证、真实个人数据或生产数据。

## 接口契约（判分测试按此调用；名称、签名与返回形状必须一致）

### 异常
- `UnknownTenant(KeyError)`、`ClockRegression(ValueError)`、`OverRelease(RuntimeError)`、`CapacityInfeasible(ValueError)`

### 数据类
- `@dataclass(frozen=True) TenantPolicy(tenant_id: str, weight: int, rate_per_sec: float, burst: int, max_inflight: int)`：
  `weight / rate_per_sec / burst / max_inflight` 均须为正，否则 `ValueError`。
- `@dataclass(frozen=True) Decision(tenant_id, admitted, reason, retry_after_ms, tokens, inflight, cost=1)`。

### `class TokenBucket(rate_per_sec: float, burst: int, initial: float | None = None)`
- `rate_per_sec > 0`、`burst > 0` 否则 `ValueError`；`tokens` 初始为 `burst`（或 `initial`，钳在 `[0, burst]`）。
- `refill(now)`：第一次调用只记 `_last = now`；之后按 `(now - _last) * rate` 回填，上限 `burst`；
  `now < _last` → `ClockRegression`。
- `acquire(now, cost=1) -> tuple[bool, int, float]`：`cost <= 0` → `ValueError`；先 `refill(now)`；
  `cost > burst` → `(False, ceil(cost / rate * 1000), tokens)`；
  `tokens >= cost`（容差 1e-9）→ 扣减并返回 `(True, 0, tokens)`；
  否则返回 `(False, ceil((cost - tokens) / rate * 1000), tokens)`（毫秒向上取整）。

### `class AdmissionController(policies, global_capacity: int, db_path: str | None = None)`
- 校验：`global_capacity > 0`、`policies` 非空、`tenant_id` 不重复，否则 `ValueError`。
- 状态：每租户一个 `TokenBucket(policy.rate_per_sec, policy.burst)`、`inflight` 计数；
  若给了 `db_path` 则建表 `admission_log(id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, decision TEXT, reason TEXT, cost INTEGER, ts REAL)` 与
  `usage_counters(tenant_id TEXT PRIMARY KEY, admitted INTEGER, rejected INTEGER, cost INTEGER)`。
- `admit(tenant_id, now, cost=1) -> Decision`：未知租户 → `UnknownTenant`；`bucket.refill(now)`（时间倒退 → `ClockRegression`）；
  依次检查：全局 `total_inflight + 1 > global_capacity` → 拒绝 `GLOBAL_CAPACITY`（`retry_after_ms = 1000`）；
  该租户 `inflight >= max_inflight` → 拒绝 `CONCURRENCY_LIMIT`（1000）；
  `cost > burst` → 拒绝 `COST_EXCEEDS_BURST`（`ceil(cost / rate * 1000)`）；
  令牌不足 → 拒绝 `RATE_LIMITED`（`ceil(deficit / rate * 1000)`）；
  通过 → `admitted=True, reason=None, retry_after_ms=0`，`inflight += 1`。
  每次决策（含拒绝）都写入审计（有 db 时写 `admission_log` 与累加 `usage_counters`；无 db 时只记内存计数）。
- `admit_batch(tenant_ids: list[str], now: float) -> list[Decision]`：任何未知租户 → `UnknownTenant`；
  按各租户当前 `tokens`、`max_inflight - inflight`、`global_capacity - total_inflight` 计算本批可放行名额，
  用**加权平滑轮询**（smooth weighted round-robin：每轮 `current[t] += weight`，选 `current` 最大者，选中者 `current -= total_weight`）
  在可放行租户间分配名额；`tenant_ids` 中按请求顺序为每条请求产出 Decision（被放行的写 `admit`，其余为对应拒绝理由）。
  本方法对每条请求都记审计。
- `release(tenant_id) -> int`：未知租户 → `UnknownTenant`；`inflight <= 0` → `OverRelease`；否则 `inflight -= 1` 并返回剩余 inflight。
- `stats(tenant_id) -> dict`：未知租户 → `UnknownTenant`；返回 `{"admitted": int, "rejected": int, "cost": int}`（有 db 时从 `usage_counters` 读，无 db 时读内存计数）。
- `decision_log() -> list[tuple[str, str, str | None]]`：无 db 返回 `[]`；有 db 按 `id` 升序返回 `(tenant_id, decision, reason)`。

### Erlang-C 容量规划
- `erlang_c(servers: int, offered_load: float) -> float`：`servers <= 0` → `ValueError`；`offered_load <= 0` → 0.0；
  `offered_load >= servers` → 1.0；否则标准 Erlang-C 公式。
- `p95_exceeded_probability(servers, arrival_rate, service_time_s, target_wait_s) -> float`：
  非法输入 → `ValueError`；`arrival_rate == 0` → 0.0；`offered = arrival_rate * service_time_s >= servers` → 1.0；
  否则 `erlang_c(servers, offered) * exp(-(servers / service_time_s - arrival_rate) * target_wait_s)`。
- `estimate_replicas(arrival_rate, service_time_s, target_p95_s, max_replicas=64) -> int`：输入非正 → `ValueError`；
  若 `max_replicas` 也不能满足 `p95_exceeded_probability <= 0.05` → `CapacityInfeasible`；
  否则返回满足 `p95_exceeded_probability <= 0.05` 的**最少副本数**（对目标时延单调：目标越宽副本越少或相等）。

## 判分
```sh
HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v
```
判分包含：结构检查（task.yaml / 里程碑 DAG / 审计记录 / 来源授权 / 环境声明 / 遥测字段）、参考解全量通过、空提交必须失败、变异测试全部被杀、ruff 与 mypy 0。

## 交付物
- `app/capacity.py` 实现全部接口
- `tests/test_outputs.py` 判分测试全部通过
- `scripts/run.sh` 一键复现 gates（结构 → 空提交必败 → 参考解 → 变异 → 遥测 → pytest → ruff → mypy → 反作弊审计）
- `docs/`：reproduce.md、design.md、milestones.md、SOURCES.md、audit_record.json、mutation_report.json、run-telemetry.jsonl、test-results.txt
