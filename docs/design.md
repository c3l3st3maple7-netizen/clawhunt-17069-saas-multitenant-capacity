# 设计说明 · #17069 SaaS 多租户配额与容量工程

## 1. 问题域与分层模型
一套 API 卖给大小不一的租户，三类容量问题：
1. **租户配额**：大租户批量任务占满连接池、小租户高峰拿不到名额 → 每租户令牌桶 + 并发上限（`TokenBucket` + `TenantPolicy.max_inflight`）。
2. **公平分配**：全局容量固定时按权重公平分享，噪声租户不能饿死安静租户 → 加权平滑轮询（`admit_batch`）。
3. **容量估算**：说不清该扩到多少副本 → Erlang-C 排队模型（`erlang_c` / `p95_exceeded_probability` / `estimate_replicas`）。

加上 SQLite 审计账本（`admission_log` 逐条决策 + `usage_counters` 按租户聚合）。

## 2. 关键设计决策
### TokenBucket
- `tokens` 初始 `burst`（或 `initial`，钳制 `[0, burst]`）；`refill(now)` 首次只记录 `_last=now`，
  之后 `tokens = min(burst, tokens + (now - _last) * rate)`；`now < _last` → `ClockRegression`。
- `acquire(now, cost=1)`：`cost <= 0` → `ValueError`；`cost > burst` → `(False, ceil(cost/rate*1000), tokens)`（不扣令牌）；
  足够（容差 1e-9）→ 扣减 `(True, 0, tokens)`；不足 → `(False, ceil((cost-tokens)/rate*1000), tokens)`（毫秒向上取整，
  如 rate=3、tokens=0.3 时 700ms 需要 → 234）。

### AdmissionController
- 构造校验：`global_capacity > 0`、policies 非空且 `tenant_id` 不重复；`TenantPolicy` 四个数值必须为正。
- `admit` 检查顺序：未知租户 → refill（时钟倒退）→ 全局并发（`GLOBAL_CAPACITY`, 1000ms）→ 租户并发
  （`CONCURRENCY_LIMIT`, 1000ms）→ `cost > burst`（`COST_EXCEEDS_BURST`, `ceil(cost/rate*1000)`）→ 令牌不足
  （`RATE_LIMITED`, `ceil(deficit/rate*1000)`）→ 放行（`inflight += 1`）。
- 每次决策（含拒绝）写审计：有 `db_path` 时 `admission_log` 追加一行、`usage_counters` 用 `ON CONFLICT ... DO UPDATE`
  累加 `admitted/rejected/cost`；`stats` 在 DB 模式读 `usage_counters`，内存模式读内存计数，两者等价。
- `admit_batch`：先对全批做未知租户校验；每个租户可放行上限 = `min(请求数, floor(tokens), max_inflight - inflight)`，
  剩余全局名额在可放行租户间做 smooth weighted round-robin：每轮 `current[t] += weight`，选 `current` 最大者
  （平手按策略声明顺序），选中者 `current -= total_weight`，直到名额用尽或无可放行租户。
  实测 alpha:beta = 3:1（容量 4 → 3:1），`alpha*20 + beta` → beta 至少 1 个名额。
- `release`：未知 → `UnknownTenant`；`inflight <= 0` → `OverRelease`；返回剩余 inflight。
- `decision_log()`：无 DB 返回 `[]`，有 DB 按 `id` 升序返回 `(tenant_id, decision, reason)`。

### Erlang-C 容量规划
- `erlang_c(servers, offered)`：`servers <= 0` → `ValueError`；`offered <= 0` → 0；`offered >= servers` → 1；
  否则标准公式 `top / (Σ term_k + top)`，`top = term_s * s / (s - a)`。
- `p95_exceeded_probability = erlang_c * exp(-(servers/service_time - arrival_rate) * target_wait)`；
  `arrival_rate == 0` → 0；`offered >= servers` → 1。
- `estimate_replicas`：二分最小副本数使 `p95 <= 0.05`；`max_replicas` 仍不满足 → `CapacityInfeasible`；
  输入非正 → `ValueError`。单调：目标时延越宽，副本数越少或相等；到达率越高，副本数越多或相等。

## 3. 测试策略
- `tests/test_outputs.py` 共 25 条：8 条包结构/里程碑/遥测/变异/审计/许可/环境检查 + 17 条行为测试
  （令牌桶回填/burst/取整/校验、时钟倒退、未知租户、策略与控制器校验、并发上限与释放/超额释放、
  COST_EXCEEDS_BURST、RATE_LIMITED 取整、全局容量与释放恢复、3:1 公平、噪声不饿死、SQLite 账本与聚合、
  decision_log、Erlang 单调/边界/CapacityInfeasible）。
- 空提交（`starter/` 空桩）必须非 0 退出。
- 变异测试 6 个语义变异体（`docs/mutation_report.json`）：回填失效、忽略权重、目标放宽到 0.5、
  retry_after 向下取整、usage_counters 覆盖而非累加、release 在 inflight==0 时不抛 OverRelease —— 全部被测试杀死。
- 静态：`ruff` 0、`mypy` 0。

## 4. 已知边界与不做的事
- 单进程 SQLite 与内存状态；不做跨进程锁竞争、不做公平队列持久化恢复（`inflight` 为内存态）。
- `admit_batch` 的平滑轮询从 `current=0` 开始，每批独立（跨批不保留 `current` 历史），对大流量批次是近似公平。
- 时间戳由调用方传入（无系统时钟依赖），时钟倒退直接 `ClockRegression`。
- 运行期无网络、不读环境变量、不含真实凭证或个人数据；测试夹具为虚构 `alpha`/`beta`/`solo` 等租户名。
