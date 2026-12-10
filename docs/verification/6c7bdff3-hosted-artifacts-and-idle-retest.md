# 提交 `6c7bdff3` 托管制品最终核验与空载复测报告

- **核验对象**：分支 `origin/refactor/architecture-ci-20261206`（提交 `6c7bdff3ee7f91739d4a6f55fa1c1223833a4818`）
- **基线对比**：`main` @ `2a432eb197ef34b8a945aecd6aae693e43958001`（基线 push CI 用时 `297s`，分支覆盖率 `79.590%`）
- **核验环境**：macOS（Mac Studio，`Python 3.14.2`），GitHub Actions Run `47726242942`
- **核验时间**：2026-12-10

---

## 一、工作区与分支状态盘点

1. 远端分支 `origin/refactor/architecture-ci-20261206` 指向 `6c7bdff3ee7f91739d4a6f55fa1c1223833a4818`，直接基于当前 `main`（`2a432eb1`，`merge-base` 一致，领先 `86` 个提交、落后 `0` 个提交）。
2. 当前本地目录 `/Users/hxb/orca/workspaces/skill2workflow/halfbeak` 的 `HEAD` 处于 `main`（`2a432eb1`），工作树包含 `6c7bdff3` 的完整文件树及尚未提交的 [docs/architecture-refactor-status.md](file:///Users/hxb/orca/workspaces/skill2workflow/halfbeak/docs/architecture-refactor-status.md) 顶部 `6c7bdff3` 本地记录（除该文件外，其余全部文件与 `6c7bdff3` 逐字节一致，无缺失或多余未追踪文件）。
3. 本地分支指针 `refactor/architecture-ci-20261206` 仍停留在历史提交 `f993af3575c51b312034573c2246462f82a1c3cc`，且 GitHub 上目前尚未创建 `refactor/architecture-ci-20261206 -> main` 的 PR（`gh pr list --head refactor/architecture-ci-20261206 --state all` 返回空）。
4. 本次核验严格遵守分支约束：未合并 PR、未强推、未推送任何修改至受保护主干或远端。

---

## 二、托管 CI 与制品最终核验

### 2.1 GitHub Actions 运行概览

- **工作流**：`ci`（Run ID `47726242942`）
- **运行链接**：https://github.com/pearjelly/skill2workflow/actions/runs/47726242942
- **分支覆盖率作业**：https://github.com/pearjelly/skill2workflow/actions/runs/47726242942/job/146325754542
- **触发与耗时**：`2026-12-07T01:01:24Z` -> `2026-12-07T01:03:41Z`，总耗时 **`137s`**（较 `297s` 基线缩短 **53.9%**，满足 ≥ 50% 提速门禁）。
- **作业结果**：**21/21 全部 `success`**。

| 作业名称 | 结论 | 耗时 | Job ID |
|---|---|---:|---|
| `offline workspace build` | success | 9.0s | `146325066809` |
| `systemd unit verification` | success | 12.0s | `146325066828` |
| `local user journey gates` | success | 22.0s | `146325142919` |
| `independent fixed-epoch wheel builds` | success | 29.0s | `146325142956` |
| `lint and core types` | success | 31.0s | `146325066567` |
| `installed enterprise journeys` | success | 35.0s | `146325324216` |
| `release wheel operator` | success | 43.0s | `146325324178` |
| `recovery and state-safety gates` | success | 58.0s | `146325066838` |
| `single-service Docker verification` | success | 60.0s | `146325142920` |
| `installed browser journeys` | success | 67.0s | `146325324177` |
| `release wheel runtime` | success | 71.0s | `146325324184` |
| `test (Python 3.10, shard 1)` | success | 71.0s | `146325143058` |
| `test (Python 3.14, shard 3)` | success | 74.0s | `146325143017` |
| `test (Python 3.12, shard 1)` | success | 80.0s | `146325143059` |
| `test (Python 3.12, shard 2)` | success | 86.0s | `146325143097` |
| `PostgreSQL failover, OIDC and traced crash recovery` | success | 89.0s | `146325142935` |
| `test (Python 3.14, shard 2)` | success | 90.0s | `146325142988` |
| `test (Python 3.14, shard 1)` | success | 99.0s | `146325142990` |
| `test (Python 3.10, shard 2)` | success | 105.0s | `146325143029` |
| `release artifact gates` | success | 4.0s | `146325743422` |
| `branch-coverage` | success | 12.0s | `146325754542` |

- **托管分支覆盖率**：`7,795/9,330`（**`83.548%`**，高于 `79.590%` 基线）。

### 2.2 托管制品一致性、清单、SBOM 与安装态核验

已通过 `gh run download 47726242942` 下载托管制品，并与上一版 `f1684596`（Run `47724850664`）及本地重构工作树逐项交叉校验：

1. **产品 Wheel 与跨平台可复现性**：
   - 托管制品 `skill2workflow-wheelhouse-linux/wheelhouse/skill2workflow-0.1.0-py3-none-any.whl` 大小 `686,199` 字节，SHA-256 为 **`6a906c772aa4eeb8acdd0b5fbbe96c625d748bedc619f5b1fbd3cd298ab1191f`**。
   - 本地执行 `scripts/reproducible_build.py` 两次固定纪元（`SOURCE_DATE_EPOCH=946684800`）构建，两份本地 wheel 均为 `686,199` 字节、SHA-256 `6a906c772aa4eeb8acdd0b5fbbe96c625d748bedc619f5b1fbd3cd298ab1191f`，与托管 Linux 构建结果 **100% 逐字节一致**。
2. **包内摘要与依赖盘点**：
   - `python3 scripts/release_manifest.py --wheel ... --verify .../release-artifact-manifest.json` 校验通过：`status="verified"`，`file_count=218`，218 项包内文件摘要逐一吻合。
   - `wheelhouse/` 中除产品 wheel 外含 **26 份依赖 wheel**，全部通过 `zipfile.ZipFile.testzip()` 完整性检查（`ZIP integrity bad count: 0`）。
3. **两份 SBOM 与两份安装资格回执**：
   - SPDX SBOM（`release-artifact-sbom.json`，`141,912` 字节）：`sbom_wheel_sha256` 匹配 `6a906c772aa4eeb8acdd0b5fbbe96c625d748bedc619f5b1fbd3cd298ab1191f`。
   - CycloneDX 1.6 SBOM（`wheelhouse/bom.cdx.json`，`11,025` 字节）：包含 `26` 个组件。
   - 托管 `release wheel runtime`（Job `146325324184`）与 `release wheel operator`（Job `146325324178`）均产出 `status="passed"` 资格回执，经 `release artifact gates`（Job `146325743422`）复核绑定至同一产品 wheel 摘要。
4. **托管产品 Wheel 本地安装态全量复核**：
   - `scripts/package_smoke.py --prepare-wheel <hosted-wheel>`（耗时 `4.81s`）与 `--from-release ... --checks all`（耗时 `54.51s`）全部返回 `ok: true`；
   - `tests.e2e.test_installed_quickstart`（`SKILL2WORKFLOW_QUICKSTART_CHECKS=operator`）通过（`Ran 1 test in 24.404s`，`OK`）。
5. **契约、OpenAPI 与浏览器产物逐字节核对**：
   - `skill2workflow-contracts`（共 `100` 个文件：97 份 `.schema.json`、`openapi.json`、`openapi.sha256`、`standalone.sha256`）与上一版 `f1684596` 及本机 `scripts/export_contracts.py --verify-before-export` 导出结果 **100% 逐字节一致**。
   - `skill2workflow-openapi/openapi.json`（`329,041` 字节，SHA-256 `b2661736ba5e4498b8ed378ee6104bf4e41764cae875663957ebc1515386a0f9`）与 `f1684596` 及本地一致。
   - 浏览器静态制品 `workspace.js`（`55,583` 字节，SHA-256 `b008e2a1f47de6602737c3af9ab4a57c849c6744859bd62b6649ebdf6a6c4797`）与 `vendor.js`（`79,294` 字节，SHA-256 `97569cfeff5994f3ebab97a775c3268c631dfe0b105d8f740d7ca606bbafba25`）与 `f1684596`、本地 `web/assets/` 及托管 wheel 内打包文件全部一致（wheel 内 `workspace.css` 与 `licenses.md` 亦与本地逐字节一致）。

---

## 三、空载复测与本地质量门禁结果

### 3.1 空载 SQLite 主节点后台 SQL 复测（`6c7bdff3` 核心改动）

在统一 SQLite 主节点上加载 `100` 条未来计划（`starts_at="2099-01-01T00:00:00Z"`），使用默认租约（`sched=10s`, `pool=30s`），待原生文件时钟就绪后采集连续 **`20.70s`** 空载窗口的 SQLite 跟踪记录：

- **总后台 SQL 数**：**`70` 条**
- **`worker_jobs` 查询次数**：**`0` 次**（确认空载跳过空领取与恢复扫描）
- **调度租约续期（`lease_renew`）**：**`6` 次**
- **`pragma data_version` 读取**：**`6` 次**

### 3.2 本地运行时微基准（5 轮 `scripts/bench_runtime.py --check final --snapshot-100-writes`）

| 轮次 | 耗时 | 持久化吞吐 (`>=1200`) | 50行快照 (`<=0.5ms`) | 100行快照 (`<=0.5ms`) | 持续写入100行快照 (`<=0.5ms`) | 空载调度 (`<=0.01ms`) | 门槛判定 |
|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 0.43s | 1231.97 runs/s | 0.22137 ms | 0.35446 ms | 0.46917 ms | 0.00883 ms | 全通过 |
| 2 | 0.42s | 1251.28 runs/s | 0.22492 ms | 0.35954 ms | 0.47154 ms | 0.00883 ms | 全通过 |
| 3 | 0.41s | 1361.16 runs/s | 0.22417 ms | 0.35467 ms | 0.46979 ms | 0.00892 ms | 全通过 |
| 4 | 0.41s | 1375.77 runs/s | 0.22404 ms | 0.35863 ms | 0.46704 ms | 0.00871 ms | 全通过 |
| 5 | 0.41s | 1368.43 runs/s | 0.22100 ms | 0.35117 ms | 0.46421 ms | 0.00879 ms | 全通过 |

### 3.3 HTTP 控制面与并发压力基准（2 轮 `scripts/bench_service.py --check`）

| 轮次 | 耗时 | Trigger 吞吐 (`>=1000`) | Read P99 (`<30ms`) | Cancel P99 (`<30ms`) | 4路并行中位数 (`<=150ms`) | 峰值并发 | HTTP 429 | 门槛判定 |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 3.67s | 1391.28 req/s | 2.851 ms | 13.516 ms | 145.65 ms | 128 | 0 | 全通过 |
| 2 | 3.79s | 1416.77 req/s | 3.106 ms | 13.661 ms | 143.11 ms | 128 | 0 | 全通过 |

### 3.4 本地测试套件与代码质量门禁

- **`6c7bdff3` 变更关联单测**：
  - `tests.test_sqlite_timer_notifications`、`tests.test_backup`、`tests.test_bundle_gate_preview`、`tests.test_offline_run_audit_scan` 共 98 项中 95 项通过、3 项（Linux `inotify`）按平台条件跳过；
  - `tests.test_contract_export` 12/12 通过（`1.846s`）。
- **全量本地测试套件**（`PYTHONPATH=src python scripts/test_suite.py --workers 4`）：**`2969 tests, 37 skipped, 75.13s, passed`**（0 失败）。
- **静态质量与安全门禁**：
  - `ruff check src scripts tests`：全部通过；
  - `mypy`：`Success: no issues found in 4 source files`；
  - `scripts/secret_hygiene.py --repository-root .`：`ok: true`, `findings: []`；
  - `scripts/release_preflight.py --version 0.1.0 --notes docs/releases/v0.1.0.md --dry-run --skip-git --skip-commands`：5 项版本/变更日志/发布说明检查全部 `PASSED`；
  - `scripts/refactor_gates.py`：`src=42186 web=4282 schemas=2169 scripts=13254 tests=72164`，`src_reduction=5262/16000 core=46468/18500 total=134055/50000`。

---

## 四、遗留问题与是否具备合入主干条件评估

### 4.1 发现的现状与非代码阻塞点

1. **本地 worktree 分支错位**：当前工作区 `/Users/hxb/orca/workspaces/skill2workflow/halfbeak` `HEAD` 指向 `main`（`2a432eb1`），包含以 `6c7bdff3` 为基础的未提交全量改动以及尚未提交的 [docs/architecture-refactor-status.md](file:///Users/hxb/orca/workspaces/skill2workflow/halfbeak/docs/architecture-refactor-status.md) 顶部 4 段验收记录；本地 `refactor/architecture-ci-20261206` 指针仍停在 `f993af35`。
2. **尚未创建 PR / 尚未跑 PR `release-preflight`**：远端分支 `origin/refactor/architecture-ci-20261206` 暂无对应 PR，因此 `.github/workflows/release-preflight.yml`（含 `--production-baseline`）尚未在 GitHub Actions 触发实跑。
3. **代码规模与终态瘦身目标的口径差异**：当前分支较 `main` 已净减核心源码 `5,262` 行，全部 CI 性能、覆盖率与提速指标均大幅优于门槛；但按 `ARCHITECTURE_REFACTOR_PLAN.md` 终态门禁（`--require-size`：`src_reduction >= 16000`、`core <= 18500`、`total <= 50000`），当前 `46,468` 核心行 / `134,055` 总行尚未到达终态清零线（`ci.yml` 当前仅启用了 `--coverage` 门禁）。

### 4.2 合入主干条件建议

- **结论**：**作为阶段性重构里程碑（CI 提速 53.9% + SQLite 空载优化 + 已落地运行时/存储/契约/SPA 改造）合入 `main`，技术与质量条件已具备；建议完成以下三步收尾流程后再合入，且严禁不经授权直接合并或推送主干：**
  1. 整理提交：确认是否将 [docs/architecture-refactor-status.md](file:///Users/hxb/orca/workspaces/skill2workflow/halfbeak/docs/architecture-refactor-status.md) 的 `6c7bdff3` 记录与本核验报告补充提交到 `refactor/architecture-ci-20261206` 分支（并清理错位的本地 worktree 状态）。
  2. 打开 PR 并等待门禁通过：在 GitHub 创建 `refactor/architecture-ci-20261206 -> main` PR，确认 `ci`（21/21）及 PR 专属 `release-preflight`（`production_baseline`）均通过。
  3. 明确阶段边界：在 PR 描述中注明本次合入尚未达到终态 `--require-size` 行数目标，后续 Phase 1–3 瘦身在主干上继续按小步 PR 推进。
