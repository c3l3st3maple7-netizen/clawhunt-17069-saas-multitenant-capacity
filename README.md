# Harbor 任务环境 · #17069 SaaS 多租户配额与容量工程：分层令牌桶、加权公平分配与 Erlang-C 容量规划

- 类型：性能与容量工程 · 领域：SaaS 多租户 · 难度：expert · 超长程（Ultra Long Horizon，18h / 72h）
- 环境：Python 3.12（实测 3.12.16）+ SQLite 审计账本（调用方传路径），运行期无网络、仅标准库
- 入口：`scripts/run.sh`（9 步门禁：结构校验 → 空提交必败 → 注入参考解 → 变异测试 → 里程碑遥测 →
  参考解 pytest → ruff → mypy → 反作弊审计）

## 目录
- `task.yaml`：Harbor 任务定义（id 17069、harbor、expert、72h、判分开关、环境与文档入口）
- `instruction.md`：任务说明（给被评测模型；含完整接口契约：异常、数据类、TokenBucket、AdmissionController、Erlang-C）
- `milestones.json`：6 个里程碑、7 条依赖边、每里程碑检查点与检查命令、遥测字段
- `starter/`：空提交骨架（未实现桩：`app/__init__.py`、`app/capacity.py`）
- `solution/solve.sh` + `solution/app/capacity.py`：参考解（stdlib + sqlite3）
- `tests/test_outputs.py`：判分测试（包级检查 + 行为边界测试）
- `scripts/run.sh`：一键复现 gates（100755）
- `scripts/validate_structure.py`：结构与文档校验
- `scripts/mutation_check.py`：变异测试（6 个语义变异体 → `docs/mutation_report.json`）
- `scripts/run_telemetry.py`：逐里程碑实测遥测（→ `docs/run-telemetry.jsonl`）
- `scripts/audit_check.py`：反作弊与判分完整性审计（→ `docs/anti_cheat_report.json`）
- `scripts/model_trial.py` + `docs/model_trial/`：模型试做脚本与留档（AC5）
- `scripts/write_audit_record.py`：把试做结果与审计报告合入 `docs/audit_record.json`
- `environment/requirements.txt`、`environment/Dockerfile`：固定版本判分工具与可复现镜像
- `.github/workflows/ci.yml`：GitHub Actions（Python 3.12，执行 `sh scripts/run.sh`）
- `docs/reproduce.md`：三层复现说明 · `docs/design.md`：设计与边界 · `docs/milestones.md`：依赖图
- `docs/SOURCES.md`：来源与授权 · `docs/audit_record.json`：模型试做 + 反作弊审计记录
- `docs/test-results.txt`：最近一次门禁原样输出

## 实际运行命令与环境（实测）
```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -r environment/requirements.txt   # pytest==9.2.0 PyYAML==6.0.3 ruff==0.17.6 mypy==2.4.1
sh scripts/run.sh
```
实测（Linux，Python 3.12.16，干净 venv）：
- 结构校验 ok：6 milestones / 7 dag_edges / acyclic=true
- 空提交（starter）判分失败（非 0 退出）
- 参考解 `pytest tests/test_outputs.py -v`：全部通过（详见 `docs/test-results.txt`）
- 变异测试 6/6 killed（kill_rate 1.0：bucket_no_refill、swrr_ignore_weight、erlang_target_loose、
  retry_after_floor、usage_counter_overwrite、overrelease_off_by_one）
- ruff `All checks passed!`；mypy `Success: no issues found`
- 反作弊审计 7/7 通过（`python scripts/audit_check.py`）
- 模型试做：见 `docs/audit_record.json` 的 `model_trial`（模型、token、通过数）

## 判分（单跑）
```sh
HARBOR_WORKDIR="$PWD/solution" python -m pytest tests/test_outputs.py -v
HARBOR_WORKDIR="$PWD/starter"  python -m pytest tests/test_outputs.py -q   # 必须非 0
```

## Data handling and safety
- 运行期无网络调用、不读环境变量、不写缓存；参考解只使用标准库与 sqlite3（`scripts/audit_check.py`
  的 AST 扫描 + 断网导入复核）。
- 无任何真实凭证、邮箱、电话、绝对路径或生产数据；测试输入全部在进程内即时构造（`alpha`/`beta`/`solo` 等虚构租户）。
- 判分测试不读取磁盘夹具/答案文件，空提交必须失败；starter 不含参考实现片段（5 行窗口重叠扫描为 0）。
