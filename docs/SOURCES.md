# 来源与授权说明 · #17069 SaaS 多租户配额与容量工程：分层令牌桶、加权公平分配与 Erlang-C 容量规划

## 原创声明
本 Harbor 任务环境（任务说明、环境骨架、参考解、判分测试、里程碑拆解与依赖图、变异测试、遥测脚本与审计记录）全部由
`maple-api` 原创编写，为本次交付新作，不复制任何第三方代码库、题面或数据集。

## 授权范围
交付物授权买方用于 AI 训练与评测（含 AI 模型训练与评测场景），并允许改写加工、二次分发与商业使用；无附加限制。

## 素材来源与合规
- 无外部素材。所有租户 id、点击 id、事件 id 等名称与数值均为虚构的测试夹具（fixture），在测试代码内即时生成；
  **不含任何真实生产数据**、有效凭证、个人隐私或无权对外交付的第三方内容。
- `docs/model_trial/` 是在交付前用第三方免费模型接口对本题做一次试做的留档（模型名、时间、token 用量见
  `docs/audit_record.json` 与 `docs/model_trial/trial_result.json`），仅作审计记录，不是题目素材，也不含真实数据。

## 依赖许可
- 运行期：仅 Python 3.12 标准库（PSF License）与 sqlite3（Public Domain），无第三方 SDK、无网络访问。
- 判分工具：pytest（MIT）、PyYAML（MIT）、ruff（MIT）、mypy（MIT），版本固定在 `environment/requirements.txt`，
  仅在本地开发/判分/CI 阶段使用，不随运行期分发。

## 可追溯性
- Git 提交历史保留每一步构造记录；`docs/test-results.txt`、`docs/mutation_report.json`、
  `docs/run-telemetry.jsonl`、`docs/anti_cheat_report.json` 与 `docs/model_trial/trial_result.json`
  均为可复现的实测输出（无绝对路径）。
