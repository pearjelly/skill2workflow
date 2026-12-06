# 架构重构验收记录

本次重构以 `2a432eb` 为基线。提交 `b59d1e5` 的 18 项 GitHub Actions 作业全部通过，整条 push CI 用时 144 秒，比 297 秒基线缩短 51.5%。已有四次首次运行即通过的完整 push CI 达到 50% 门槛，最快一次为 119 秒。后续提交 `1c19d35` 的首次 CI 遇到服务退出超时，同一提交的整套重跑 18/18 通过，用时 146 秒。代码规模仍超过计划限额，浏览器逐键到下一可绘制帧的延迟改善为 2.23 倍。

| 检查项 | 计划目标 | 本机结果与复测入口 |
| --- | --- | --- |
| 15 步工作流持久化 | ≥1,200 runs/s | 使用磁盘 SQLite、2 KiB 输入和 50 次顺序执行。首组五轮均通过，中位数 1,254.39 runs/s。后一次五轮依次为 1,239.5、1,245.5、1,255.7、1,071.0、1,239.9，中位数 1,239.9，第四轮低于门槛。串行全测完成后再跑五轮，实测 1,241.86–1,263.29 runs/s，五轮均通过。可运行 `python scripts/bench_runtime.py --check final` 复测 |
| 50 个运行的看板快照 | ≤0.5 ms | 同五轮的中位数为 0.38683 ms。另测 50 个已发布版本时，持久化拓扑计数将中位数从 7.147 ms 降到 0.471 ms |
| 100 个未到期调度 | ≤0.01 ms | 同五轮的中位数为 0.00963 ms。此前共享主机七轮曾测得 0.00992–0.01008 ms |
| 触发接入 | ≥1,000 req/s | 工作线程复用并行分支线程池后，两次实测均 ≥1,423.94 req/s。运行 `python scripts/bench_service.py --check`，在已有 100 个阻塞外部请求时额外提交了 500 个作业 |
| 读取和取消 | P99 <30 ms，无 429 | 其中一轮读取 P99 为 3.07 ms，取消为 15.30 ms，两轮均无 429。四个 100 ms HTTP 分支并行执行的端到端中位数分别为 124.69 和 125.39 ms |
| 跨进程工作流 | 从辅助编译到崩溃恢复的全链路 | `tests.e2e.test_assisted_workflow` 从真实 CLI 编译、审阅、发布，经并行 MCP/HTTP、模型决策和双人审批，在最终读取期间强杀服务。恢复后检查调用次数、表单、审计链及 trace 父子关系 |
| PostgreSQL 多实例 | 异机抢占、接管、隔离 | `tests.test_postgres_jobs` 用两个独立服务实例、连接池和本地目录检验工作区隔离、调度接管、LISTEN/NOTIFY、通知游标与分批保留 |
| Linux Docker | 从镜像安装至持久化恢复 | 固定快照 `e75ccdd` 在独立 Linux VM 内通过 19 项检查，含断网导出 OpenAPI、恢复后审批、定时任务暂停与恢复 |
| 浏览器筛选交互 | 计划预计延迟改善 >20 倍 | Chromium 158 加载同一份 400 次运行的快照。三个独立浏览器进程各交替运行七轮，合并 21 轮后，逐键输入到下一可绘制帧的中位数为 19.05→8.55 ms（2.23 倍）。首键到匹配行为 360.9→149.0 ms（2.42 倍），末键到匹配行为 8.1→7.3 ms。可见延迟未达 20 倍。运行 `node scripts/bench_workspace.mjs 2a432eb` 可复测 |

工作区用已显示字段建立索引。筛选词扩展时只检查上次命中的行，共有前缀或不变的结果集可以跳过表格更新。一次 14 键输入的脚本时间从本轮改动前的 9.14 降至 2.27 ms，主线程时间从 26.97 降至 17.41 ms。同期工作区逐键帧延迟为 8.30→8.55 ms。SSE 投票到达时仍可继续填写另一位审批人的草稿，浏览器回归也覆盖了滚轮、中文输入法组合以及一次输入 32 KiB 文本后清除筛选。

每次独立复测先预热两轮。三组末键到匹配行的中位数分别为 6.5→14.0、8.6→7.0、7.6→7.3 ms，第一组仍有回退。同页空闲时连续 91 个动画帧的间隔为 16.6–16.8 ms。逐键指标包括输入落在两个帧之间的等待，以本次旧版 19.05 ms 为基准，20 倍要求该中位数低于 0.96 ms。首键指标还包含 14 个字符间固定的 8 ms 击键间隔。另记的 `settled_ms` 包含匹配后再等一帧的观测耗时。[本次逐轮数据与帧间隔](benchmarks/workspace-filter-followup.json) · [此前三组逐轮数据](benchmarks/workspace-filter.json)

恢复测试删除了等待审批运行的状态和查询投影，从追加事件与持久检查点恢复，再执行审批、重启并与原终态核对。历史三库升级时会建立首个可回放的检查点。升级前未记录的中间状态无法重建。

在 `1c19d35` 冻结树上，五轮存储门槛全部通过，中位数为 1,241.58 runs/s、0.38571 ms 快照、0.00958 ms 空载调度。真实 HTTP 测得 1,043.11 次触发/秒、读取 P99 3.07 ms、取消 P99 15.74 ms，零次 429。四路 100 ms 并行请求为 155.28 ms，超过本地 150 ms 门槛。另三轮为 153.52、157.69 和 152.63 ms。后续改动将同一运行存储对象的并发写入排队，本地排队与数据库争用共用原先的等待期限。五轮扇出中位数依次为 122.48、121.52、123.35、124.54、123.21 ms。每次运行均保留 31 次写事务。五轮全部通过，接入吞吐 1,344–1,490 次/秒，读取和取消的 P99 分别不超过 4.05 和 16.57 ms，均无 429。

另测了三个会随历史数据量增长的操作。对 1,000 个已发布版本，发布目标预检从 11.81 ms 降到 8.27 ms。对 100 个已完成审计修复的中断运行，每个带 50 条历史事件，核对一页从 401 次 SQL 读取和 100 次完整运行解码降到两次读取、零次完整运行解码。对 73 个真实触发的运行，离线保留与升级各做五轮后，两者的中位数分别从 149.3 降到 118.8 ms、从 136.1 降到 123.0 ms。每次操作都完整验证两份新建备份，恢复时再验证一次来源，前后返回的操作报告字节摘要一致。

15 步基准使用描述性节点，执行器在下一个有外部效果的步骤或终态批量提交它们的事件。SQLite 数字来自 macOS arm64、Python 3.14.2 与 SQLite 3.51.3。HTTP 触发测量的是服务返回持久化接收回执的速率。端到端用例在本地启动模型及 MCP 协议对端，能复现返回值、延迟与进程中断。配置可见 [执行与恢复指南](durable-execution.md) 和 [运行时可观测性](observability.md)。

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
| macOS Python 3.10 与 Linux Python 3.12，Git tree `e75ccdd` | 两端各通过 2,747 项，分别用时 62.27 秒和 93.13 秒，各跳过 8 项 |
| 离线 wheel 与 Docker，Git tree `e75ccdd` | SHA-256 为 `19e3ffa265eda37814f41f2610e72d1dc0d1963000cfc51a0979f18f485869f3`。资格验收 65.52 秒，SBOM 含 26 项依赖。Quickstart 23/23，Docker 19/19，安装态浏览器与企业 E2E 均通过。使用同一 wheel 断网重建并启动的镜像，导出 OpenAPI 的 SHA-256 与本地安装结果一致 |
| macOS 与 GitHub Actions，提交 `31a53b6` | macOS Python 3.14 全套执行 2,738 项，跳过 5 项，共 71.33 秒。托管环境的两个 Python 3.14 分片均通过，合并其下载的覆盖率文件得到 7,681/9,436 个分支（81.401%）。发行包、安装态浏览器、PostgreSQL 和 Docker 检查通过。Python 3.12 的一个强杀恢复用例达到 30 秒总期限，整轮失败。[任务与日志](https://github.com/pearjelly/skill2workflow/actions/runs/47602004793) |
| GitHub Actions，提交 `782334b` | 18/18，含 Python 3.10、3.12、3.14、真实 PostgreSQL、Linux Docker、安装态浏览器和企业场景。两份分片合并后，覆盖 7,657/9,402 个分支（81.440%）。发行资格、浏览器和企业场景各自使用本地 wheelhouse 和 `--no-index` 安装同一只 wheel，其 SHA-256 为 `05ac29ffa6a8e73ae37a889adbe2f224f8328011ebcf984b0a9582e000ea99e3`。该 wheel 含 209 个文件，wheelhouse 含 26 项依赖。[CI 运行](https://github.com/pearjelly/skill2workflow/actions/runs/47602902099) |
| macOS 与 GitHub Actions，提交 `15ce276` | 本地全套 2,716 项，跳过 5 项，59.39 秒。托管环境的 Python 3.12 分片报告两个 SQLite 连接并发首次发布失败，覆盖汇总随之跳过。Linux 复测在第 239 轮定位到两个连接同时将新数据库切到 WAL 时，SQLite 直接返回 BUSY。修订后，2 个并发连接的 700 轮与 6 个连接的 150 轮均通过。[CI 日志](https://github.com/pearjelly/skill2workflow/actions/runs/47604601492) |
| macOS 与 GitHub Actions，提交 `fa6f4d9` | 修复新数据库并发切换 WAL 后，本地全套 2,723 项，跳过 7 项，59.76 秒。Linux 三进程同时发布同一版本，连续 140 轮各只写入一份版本和一条发布审计。托管 CI 18/18，通过真实 PostgreSQL、Docker 与离线安装态测试，覆盖 7,582/9,300 个分支（81.527%）。下载并复核的 Linux wheel SHA-256 为 `179475895ac943b59a6d3dc96d110ae55a17ad243f4d790506a41b85a0bdfa88`，共 211 个文件、26 项依赖。[CI 日志](https://github.com/pearjelly/skill2workflow/actions/runs/47605247241) |
| macOS 与 GitHub Actions，提交 `0f2fa28` | 本地全套执行 2,729 项，跳过 7 项，63.10 秒。独立进程在写就绪日志时收到 SIGTERM，验证日志按顺序记录 ready、draining 和 stopped，正常退出。托管 CI 18/18，覆盖 7,500/9,198 个分支（81.539%）。下载并核对的 Linux wheel 有 212 个文件，SHA-256 为 `279a6e5b06eb28b638fa0f46e2fd1024bc6ec3d62130a7b95f8e7f5a49cc1058`，离线 wheelhouse 有 26 项依赖。[CI 日志](https://github.com/pearjelly/skill2workflow/actions/runs/47606885559) |
| macOS 与 GitHub Actions，提交 `b59d1e5` | 本地全套执行 2,736 项，跳过 7 项，72.41 秒。最低版本 61 项、Linux 160 项均通过。托管 CI 18/18，覆盖 7,465/9,138 个分支（81.692%）。已下载验证 Linux wheel 的 SHA-256 为 `f929aa832c245dfc9d73671b7ac125dd39946546c5421dd7c89534e2869a0ca4`，内有 212 个文件，wheelhouse 另含 26 份依赖。[CI 日志](https://github.com/pearjelly/skill2workflow/actions/runs/47608756500) |
| macOS 与 GitHub Actions，提交 `1c19d35` | 本地全量 2,729 项、跳过 7 项、59.31 秒，离线安装验收通过。最低版本 159 项，Linux 192 项。托管 Python 3.10 第一次在取消测试的 SIGTERM 退出期限失败，覆盖汇总随之跳过。相同提交完整重跑 18/18 通过，覆盖 7,441/9,104 个分支（81.733%）。已核对下载的 Linux wheel，SHA-256 为 `be9a4736bfdbea2356d0095c4582d80af0fb3b844a0c0f775e21b86eb0f020d5`，212 个文件、另有 26 份依赖。[首次记录](https://github.com/pearjelly/skill2workflow/actions/runs/47609259833/attempts/1) · [第二次记录](https://github.com/pearjelly/skill2workflow/actions/runs/47609259833/attempts/2) |
| PostgreSQL | 两个独立服务进程或实例使用同一 PostgreSQL，验证主备触发与审批、相互取消、工作区隔离、接管与在线保留。对应专项 5 项全过 |

E2E 模型与 MCP 使用本地协议对端。进程强杀、网络、数据库、浏览器、审计和 trace 均在实际运行中验证。对锁争用或机器负载敏感的微基准应保留原始多轮结果。

## 规模与整条 CI 耗时

在 `1c19d35`，`src` 42,160 行、`web` 9,359 行、`schemas` 18,351 行、`scripts` 13,899 行、`tests` 71,269 行。源码较基线净减 5,288 行，目标为 16,000 行。核心合计 51,519 行，限额 18,500 行。五个目录合计 155,038 行，限额 50,000 行。运行 `python scripts/refactor_gates.py --require-size` 可复查，同一命令附加 `--coverage coverage.json` 可验证分支比例。


同一计数口径下，工作区前端的构成如下。浏览器使用本地构建产物，wheel 随附 7 个前端文件。安装后可离线打开工作区。

| `web` 内容 | `e75ccdd` | `2066850` |
| --- | ---: | ---: |
| 手写 TS、样式、HTML 与 JSON 数值解析器 | 3,083 | 3,063 |
| TS 测试 | 192 | 217 |
| 构建与包配置 | 83 | 90 |
| Vite 生成的应用 JS 和 CSS | 1,868 | 1,896 |
| 可独立缓存的第三方 JS | 2,606 | 2,606 |
| 第三方许可 | 71 | 71 |
| npm 锁文件 | 1,318 | 1,318 |
| **合计** | **9,221** | **9,261** |

`2066850` 的节点菜单从各版本 DSL schema 生成。安装版 Chromium 验证了 0.1、0.2、0.3 三版菜单，在控制台入口确认只请求监控数据，随后编辑、预检并验证原稿、HTTP 修订、拓扑修订和坏图恢复四对下载。选择保留现稿时，新增的节点仍可继续编辑。

`2a432eb` 的 GitHub Actions push CI 历时 297 秒，对应提速 50% 的上限为 148.5 秒。合入前的 PR 另跑 release-preflight，两个工作流从同时创建到最后完成共 309 秒。`782334b` 的 push CI 从 03:22:17 UTC 创建至 03:24:36 完成，共 139 秒，较基线缩短 158 秒（53.2%）。`fa6f4d9` 从 03:50:21 UTC 创建至 03:52:33 完成，共 132 秒，较基线缩短 165 秒（55.6%）。`0f2fa28` 从 04:10:30 UTC 创建至 04:12:29 完成，共 119 秒，比基线缩短 178 秒（59.9%）。最近一次 `b59d1e5` 从 04:32:59 UTC 到 04:35:23，共 144 秒，较基线缩短 153 秒（51.5%）。以上均取整条成功工作流的创建到完成时间。[144 秒 push](https://github.com/pearjelly/skill2workflow/actions/runs/47608756500) · [119 秒 push](https://github.com/pearjelly/skill2workflow/actions/runs/47606885559) · [132 秒 push](https://github.com/pearjelly/skill2workflow/actions/runs/47605247241) · [重构后 push](https://github.com/pearjelly/skill2workflow/actions/runs/47602902099) · [基线 push](https://github.com/pearjelly/skill2workflow/actions/runs/47527955380) · [基线 PR CI](https://github.com/pearjelly/skill2workflow/actions/runs/47527472402) · [基线 PR 发行检查](https://github.com/pearjelly/skill2workflow/actions/runs/47527472530)

`1c19d35` 的第二次尝试从 04:48:53 UTC 到 04:51:19，用时 146 秒。从首次创建到重跑完成一共 724 秒。该提交计入重跑记录。[两次执行记录](https://github.com/pearjelly/skill2workflow/actions/runs/47609259833)
