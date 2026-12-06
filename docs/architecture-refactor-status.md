# 架构重构验收记录

本次重构以 `2a432eb` 为基线。固定快照已通过 macOS 与 Linux 全量测试、覆盖率、离线发行和浏览器验收。计划中的代码规模和整条 CI 耗时仍待达标。

| 检查项 | 计划目标 | 本机结果与复测入口 |
| --- | --- | --- |
| 15 步工作流持久化 | ≥1,200 runs/s | 启用可回放的状态日志后连续五轮均通过，中位数 1,258.63 runs/s，范围 1,246.09–1,268.98。运行 `python scripts/bench_runtime.py --check final`，使用磁盘 SQLite、2 KiB 输入和 50 次顺序执行 |
| 50 个运行的看板快照 | ≤0.5 ms | 同五轮的中位数为 0.386 ms。另测 50 个已发布版本时，持久化拓扑计数将中位数从 7.147 ms 降到 0.471 ms |
| 100 个未到期调度 | ≤0.01 ms | 同五轮的中位数为 0.00938 ms。此前共享主机七轮曾测得 0.00992–0.01008 ms |
| 触发接入 | ≥1,000 req/s | 启用状态日志后为 1,625 req/s。运行 `python scripts/bench_service.py --check`，在已有 100 个阻塞外部请求时额外提交了 500 个作业 |
| 读取和取消 | P99 <30 ms，无 429 | 同轮读取 P99 为 3.34 ms，取消为 15.53 ms，429 为 0。四个 100 ms HTTP 分支并行执行的端到端中位数为 139.25 ms |
| 跨进程工作流 | 从辅助编译到崩溃恢复的全链路 | `tests.e2e.test_assisted_workflow` 从真实 CLI 编译、审阅、发布，经并行 MCP/HTTP、模型决策和双人审批，在最终读取期间强杀服务。恢复后检查调用次数、表单、审计链及 trace 父子关系 |
| PostgreSQL 多实例 | 异机抢占、接管、隔离 | `tests.test_postgres_jobs` 用两个独立服务实例、连接池和本地目录检验工作区隔离、调度接管、LISTEN/NOTIFY、通知游标与分批保留 |
| Linux Docker | 从镜像安装至持久化恢复 | 固定快照 `29c945c` 在独立 Linux VM 内通过 19 项检查，含断网导出 OpenAPI、恢复后审批、定时任务暂停与恢复 |
| 浏览器筛选交互 | 计划预计延迟改善 >20 倍 | 同一 Chromium 158 加载 400 次运行，预热两轮后按版本交替测七轮。逐键输入到下一可绘制帧 19.05→8.15 ms（2.34 倍）。首键到匹配行首次可绘制 356.2→157.4 ms（2.26 倍），含固定 8 ms 击键间隔。末键到该帧 3.7→4.5 ms。运行 `node scripts/bench_workspace.mjs 2a432eb` 可复测 |

工作区使用的索引在输入时同步筛选，中文输入法在组合结束后提交。此前按帧延迟筛选时，末键到匹配行需 30.5 ms（同期基线 6.8 ms）。去掉这层延迟后，正式资产两次七轮复测分别为 11.4 ms（基线 6.4 ms）和 4.5 ms（基线 3.7 ms）。逐键帧延迟与首键到首次匹配均低于基线，末键仍有 0.8–5.0 ms 差距。脚本另保留了确认匹配后再等待一帧的 `settled_ms`，这个值含观测耗时。[三组原始样本](benchmarks/workspace-filter.json)

恢复测试删除了等待审批运行的状态和查询投影，从追加事件与持久检查点恢复，再执行审批、重启并与原终态核对。历史三库升级时会建立首个可回放的检查点。升级前未记录的中间状态无法重建。

SQLite 数字来自 macOS arm64、Python 3.14.2 与 SQLite 3.51.3。HTTP 触发测量的是服务返回持久化接收回执的速率。端到端用例在本地启动模型及 MCP 协议对端，能复现返回值、延迟与进程中断。配置可见 [执行与恢复指南](durable-execution.md) 和 [运行时可观测性](observability.md)。

## 固定快照验收

| 环境 | 实测结果 |
| --- | --- |
| macOS arm64，Python 3.14.2，Git tree `97f3927` | 一次串行执行 2,741 项，跳过 5 项，190.30 秒。覆盖 9,774 个分支中的 7,860 个，覆盖率 80.417%。对照基线为 8,002/10,054（79.590%） |
| 同一 macOS 快照，CI 四进程测试入口 | 2,741 项、5 项跳过，78.84 秒。合并各进程覆盖数据后为 7,861/9,774（80.428%） |
| macOS arm64，Python 3.14.2，Git tree `d840a81` | CI 四进程入口执行 2,760 项，跳过 5 项，77.65 秒。合并覆盖数据后为 7,872/9,756（80.689%），高于基线 79.590% |
| macOS arm64，最低支持版本 Python 3.10.19，Git tree `d840a81` | 2,760 项、8 项跳过，72.36 秒。包含 CommonMark 解析和运行时生成的 OpenAPI |
| Linux，Python 3.12，Git tree `d840a81` | 2,760 项、8 项跳过，85.59 秒。同快照在 macOS 通过 production-baseline 的全部 19 项检查 |
| 离线 wheel，Git tree `d840a81` | 发行资格 68.37 秒。SHA-256 为 `df4c424457ff410b7664b7e469bb87372804dd6681e400def82fecd250e0255e`。同包通过 quickstart 23 项检查、真实 Chromium 编辑与导出、两名独立审批人在父运行提交同一子流程表单，以及编译到崩溃恢复的安装态 E2E |
| macOS arm64 与 Linux，Git tree `29c945c` | 三个环境均通过 2,742 项测试。最低版本 Python 3.10.19 用时 67.26 秒，跳过 8 项。Linux Python 3.12 用时 96.26 秒，跳过 8 项。macOS Python 3.14.2 的四进程覆盖率测试用时 79.84 秒，跳过 5 项，覆盖 7,792/9,610 个分支（81.082%） |
| 离线 wheel，Git tree `29c945c` | SHA-256 为 `32c5ed3e1d02c5363a73cc553b5858ee9c02ce7d95775cde2a1bb0041ebc7029`。同包通过 quickstart 23 项、安装态浏览器与企业 E2E 两项、Docker 19 项。断网且禁用构建缓存时，Linux 仅使用本地 wheel 完成安装，导出的 OpenAPI 与发行指纹一致 |
| PostgreSQL | 两个独立服务进程或实例使用同一 PostgreSQL，验证主备触发与审批、相互取消、工作区隔离、接管与在线保留。对应专项 5 项全过 |

E2E 模型与 MCP 使用本地协议对端。进程强杀、网络、数据库、浏览器、审计和 trace 均在实际运行中验证。对锁争用或机器负载敏感的微基准应保留原始多轮结果。

## 规模与整条 CI 耗时

在 `29c945c`，`src` 44,887 行、`web` 9,231 行、`schemas` 17,210 行、`scripts` 14,584 行、`tests` 76,530 行。源码较基线净减 2,561 行，目标为 16,000 行。核心合计 54,118 行，限额 18,500 行。五个目录合计 162,442 行，限额 50,000 行。运行 `python scripts/refactor_gates.py --require-size` 可复查，同一命令附加 `--coverage coverage.json` 可验证分支比例。

`2a432eb` 的 GitHub Actions push CI 历时 297 秒，对应提速 50% 的上限为 148.5 秒。合入前的 PR 另跑 release-preflight，两个工作流从同时创建到最后完成共 309 秒。全量测试的本地墙钟时间单独报告，整条 CI 的比较需要相同触发类型和成功的托管运行记录。[基线 push](https://github.com/pearjelly/skill2workflow/actions/runs/47527955380) · [基线 PR CI](https://github.com/pearjelly/skill2workflow/actions/runs/47527472402) · [基线 PR 发行检查](https://github.com/pearjelly/skill2workflow/actions/runs/47527472530)
