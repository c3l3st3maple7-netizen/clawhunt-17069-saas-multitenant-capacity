# 复现指南 · #17069 SaaS 多租户配额与容量工程：分层令牌桶、加权公平分配与 Erlang-C 容量规划

本任务环境只依赖 Python 3.12 标准库 + sqlite3，判分工具（pytest / PyYAML / ruff / mypy）已固定版本。
下分三层复现：①离线一键门禁 ②干净 venv 复现 ③Docker 复现。

## 0. 前置条件
- Python 3.12.x（实测 3.12.16），Linux 或 macOS
- 判分依赖（`environment/requirements.txt`，仅判分阶段使用，运行期不需要）：
  `pytest==9.2.0`、`PyYAML==6.0.3`、`ruff==0.17.6`、`mypy==2.4.1`
- 运行期无网络访问、无第三方 SDK、不读环境变量

## 1. 离线一键门禁（离线可跑，不需要联网）
```sh
sh scripts/run.sh
# 或指定解释器：PYTHON=/path/to/python sh scripts/run.sh
```
依次执行 9 步：结构校验 → 空提交必败 → 注入参考解 → 变异测试 → 里程碑遥测 → 参考解 pytest →
ruff → mypy → 反作弊审计。全部通过时最后一行输出 `ALL GATES PASSED`。
完整原样输出见 `docs/test-results.txt`。

## 2. 干净 venv 复现（实测路径）
```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r environment/requirements.txt
sh scripts/run.sh
```
只跑判分（不跑门禁）：
```sh
HARBOR_WORKDIR="$PWD/solution" python -m pytest tests/test_outputs.py -v
# 空提交必须失败：
HARBOR_WORKDIR="$PWD/starter" python -m pytest tests/test_outputs.py -q   # 期望非 0 退出
```

## 3. Docker 复现
```sh
docker build -f environment/Dockerfile -t clawhunt-17069 .
docker run --rm --network none clawhunt-17069
```
镜像基于 `python:3.12-slim`，构建时安装固定版本判分工具；容器内运行期无网络。
（本地沙箱无 Docker 守护进程，本文件中的等价步骤已在干净 venv 实测，见 `docs/test-results.txt`。）

## 4. 判分测试组成
- 包级检查：task.yaml 布局、里程碑 DAG、`docs/run-telemetry.jsonl` 字段、变异报告、
  审计记录（模型试做 + 反作弊）、来源许可、环境声明、文档无绝对路径
- 行为测试：`app/capacity.py` 的全部接口与边界（令牌桶补充与 retry_after 取整、时钟回退、租户并发上限、加权 3:1 公平分配、SQLite 审计账本、Erlang-C 容量单调性）

## 5. 模型试做与反作弊审计
- 模型试做：`scripts/model_trial.py` 把 `instruction.md`（不含参考解）与 starter 说明发给模型，
  把回复中的代码写入临时 `app/capacity.py` 后运行 `tests/test_outputs.py` 判分，
  产物写入 `docs/model_trial/`，token 用量与结果记录在 `docs/audit_record.json` 的 `model_trial`。
- 反作弊审计：`python scripts/audit_check.py` 逐项执行 7 项确定性检查，
  输出 `docs/anti_cheat_report.json` 并写入 `docs/audit_record.json` 的 `anti_cheat`。

## 6. CI
`.github/workflows/ci.yml`：`ubuntu-latest` + Python 3.12，`pip install -r environment/requirements.txt`
后执行 `sh scripts/run.sh`。所有步骤 success 才算通过。
