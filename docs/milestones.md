# 里程碑拆解、依赖图与检查点 · #17069 SaaS 多租户配额与容量工程：分层令牌桶、加权公平分配与 Erlang-C 容量规划

## 子任务依赖图（Mermaid）
```mermaid
graph TD
    M1["M1 · 环境与规格骨架"]
    M2["M2 · 令牌桶与并发配额"]
    M3["M3 · 加权公平分配与全局容量"]
    M4["M4 · SQLite 审计账本"]
    M5["M5 · Erlang-C 容量规划"]
    M6["M6 · 判分测试、变异、审计与文档"]
    M1 --> M2
    M2 --> M3
    M2 --> M4
    M3 --> M5
    M4 --> M6
    M5 --> M6
```

## 里程碑检查点
| ID | 里程碑 | 依赖 | 预计(分) | 检查点 | 检查命令 |
| --- | --- | --- | ---: | --- | --- |
| M1 | 环境与规格骨架 | — | 90 | task.yaml / instruction.md / 目录结构通过 validate_structure.py | `python3 scripts/validate_structure.py` |
| M2 | 令牌桶与并发配额 | M1 | 90 | 桶回填、burst 上限、retry_after_ms 取整与并发放行/释放全部断言通过 | `pytest tests/test_outputs.py -k 'bucket or concurrency' -q` |
| M3 | 加权公平分配与全局容量 | M2 | 90 | 权重 3:1 分配 3:1、噪声租户不饿死、全局满载返回 GLOBAL_CAPACITY | `pytest tests/test_outputs.py -k 'fair or global' -q` |
| M4 | SQLite 审计账本 | M2 | 90 | admission_log 行数与 usage_counters 聚合和内存计数一致 | `pytest tests/test_outputs.py -k 'sqlite or audit' -q` |
| M5 | Erlang-C 容量规划 | M3 | 90 | 副本数对目标时延单调，且满足目标 P95 的队列检查 | `pytest tests/test_outputs.py -k 'erlang' -q` |
| M6 | 判分测试、变异、审计与文档 | M4, M5 | 150 | 空提交失败、参考解通过、6/6 变异被杀、遥测字段齐全、反作弊审计 7/7、ruff/mypy 0 | `sh scripts/run.sh` |

## 遥测记录
- 字段：milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns
- 日志：`docs/run-telemetry.jsonl`（每次 `scripts/run.sh` 第 5 步由 `scripts/run_telemetry.py` 逐里程碑实测写入，缺失任一字段即校验失败）
- 说明：每个里程碑记录开始/结束时间戳、等待时长(wait_ms)与 token 用量；缺失任一字段检查点判失败。
- `wait_ms` = 该里程碑检查点命令的实测耗时（毫秒）；`tokens_in/tokens_out` 为确定性门禁运行时的模型调用 token（此门禁不调用模型，记 0；模型试做的 token 另记于 `docs/audit_record.json`）。
