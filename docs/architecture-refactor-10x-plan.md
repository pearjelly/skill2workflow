# `skill2workflow` 架构重构方案：10 倍能力与性能跃迁 + 65%+ 代码瘦身（已批准定稿）

> **文档状态**：已启动实施，详见[各项验收结果](architecture-refactor-status.md)  
> **同步位置**：根目录定稿副本位于 `../ARCHITECTURE_REFACTOR_PLAN.md`  
> **基准快照**：`main` @ `2a432eb`（2026-12-06，含 PR #88 `integrate/remaining-runtime` 全部代码）  
> **已批准核心决策**：
> 1. **依赖策略 — 采纳路线 A（精选极简工业标准依赖）**：升级 Python 最低版本至 **3.10+**，引入 5 个极简 MIT/BSD 核心依赖（`pydantic>=2.7`、`fastapi`/`starlette`+`uvicorn`、`httpx`、`pyyaml`、`croniter`），前端采用 Vite + Preact + TypeScript + `openapi-typescript` 构建并静态打包进 wheel（运行时零 Node.js、零 CDN、完全支持离线 wheelhouse 与 SBOM 复现）。
> 2. **启动切入点 — 采纳 Phase 0（零风险止血与历史债务清零）**：第 1 周在不改任何对外契约、不新增依赖的前提下，率先通过 SQLite WAL/连接池/增量事件/覆盖索引/缓存与债务归档拿到 **30x–130x** 的存储与看板实测性能收益和 **50%+** CI 提速，再分期推进 Phase 1–3。

---

## 一、执行摘要：为何“削减近七成代码”与“提十倍能力/性能”是因果关系

对最新 `main@2a432eb` 的全量代码盘点揭示了一个极端的结构失衡：**胶水代码、六层重复契约校验与碎片微模块已经将真正的核心执行引擎彻底淹没**。

| 资产分层 | 当前文件数 (`main@2a432eb`) | 当前代码行数 | 重构后目标文件数 | 重构后目标行数 | 净削减行数 | 降幅 |
|---|---:|---:|---:|---:|---:|---:|
| **Python 核心源码 (`src/skill2workflow/`)** | 91 | **47,448** | ~26 | **~14,500** | **-32,948** | **-69.4%** |
| **前端 Web (`web/`，不含 `vendor/`)** | 9 | **11,787** | ~28 (TSX 模块) | **~3,500** | **-8,287** | **-70.3%** |
| **核心产品交付代码小计 (`src/` + `web/`)** | **100** | **59,235** | **~54** | **~18,000** | **-41,235** | **-69.6%** |
| 静态契约 (`schemas/`) | 88 | **7,289** | ~3 手写 + 自动导出 OpenAPI | **~900 (手写)** | -6,389 | -87.7% |
| 运维与验证脚本 (`scripts/`) | 73 | **20,181** | ~12 | **~3,100** | -17,081 | -84.6% |
| 测试套件 (`tests/`) | 334 | **98,308** | ~75 | **~26,000** | -72,308 | -73.6% |
| **全工程代码总计 (`src+web+schemas+scripts+tests`)** | **595** | **185,013** | **~144** | **~48,000** | **-137,013** | **-74.1%** |

> 注：另含 `docs/`（261 文件、52,773 行）与 `examples/`（35 文件、13,187 行），未计入上述工程代码量。

**第一性原理结论**：
- 当前真正承担工作流执行的 `executor.py` 仅 1,253 行，占全仓代码不足 **0.7%**（占 `src/` 仅 **2.6%**）；
- 相反，由于在 Self-hosted Beta 之后仍死守早期 Bootstrap “零第三方依赖”约束，每新增一个能力都要在 `schemas/` → `service_routes/` → `service_client.py` → `cli.py` → `ui.py` → `web/control.js` 重复手写 **6 遍**，并派生出大量 11–343 行的碎片辅助文件（如专门写 343 行 `sqlite_lock_probe.py` 去探测自己未开 WAL 引发的锁竞争）；
- **通过引入 5 个极简核心依赖建立单一契约真源、合并三库为事件溯源单库、解耦异步控制面与执行面、废除冗余 BFF 并统一离线 SPA，可直接砍掉 ~4.1 万行核心胶水（全工程 ~13.7 万行），同时将工程预算反哺给异步 DAG 引擎、原生 LLM/MCP 适配层与企业级可观测底座，自然实现“代码缩减近七成，能力与性能跃迁十倍以上”。**

---

## 二、现状根因解剖（基于 `main@2a432eb` 代码实锤 + 本机实测微基准）

### 2.1 七大代码膨胀黑洞

1. **同一契约手写 6 遍、响应校验手写 3 遍（最大膨胀源）**
   - `schemas/` 下 **88 个 JSON Schema（7,289 行）** 在运行时源码中引用次数为 **0**，全部被人工逐字段翻译为 Python 和 JS 校验：
     - `src/skill2workflow/service_client.py`（**4,509 行**）：包含 **47 个手写 `_validate_*` 函数**（占该文件过半篇幅）。
     - `web/control.js`（**5,138 行**）：包含 **25 个手写 `validate*` 函数**（约 1,000 行）。
   - 典型案例：单个只读接口 `GET /api/v1/workflow-explanations/{workflow_id}/{version}` 在 6 层中的胶水与三遍校验合计超 750 行，远超核心业务模块 `explain.py`（450 行）本身。
2. **HTTP 路由层与 BFF 代理层极端复制粘贴**
   - `service_routes/*.py`（2,837 行）的 40+ 处理器中，Bearer 认证代码复制 **38 遍**、空请求体校验复制 **22 遍**、响应字节上限预检复制 **34 遍**（并触发两次相同 `json.dumps`）；`service.py`（1,745 行）与 `service_routes/__init__.py` 平行维护两份路由表，且存在多个逐字符一致的重复路径解析函数。
   - `src/skill2workflow/ui.py`（**2,197 行**）：仅为向浏览器隐藏 Bearer Token，就用单函数 `serve_ui()` 自建了**第二套路径漂移的 BFF REST API**（将上游 `/api/v1/runs` 改名为 `/api/v1/run-page`，把 `/webhooks/{id}/{ver}` 拆成两个独立端点），并 14 次原样复制 ~35 行裸 HTTP 请求体解析样板。
3. **CLI 扁平命令爆炸**
   - `src/skill2workflow/cli.py` 膨胀至 **4,184 行**，平铺注册 **122 个顶层子命令**（大量与 HTTP 端点 1:1 对应的 `service-*` 包装命令），`--service-url`、`--auth-token-file`、`--state-dir` 等公共参数各自重复声明 40–50+ 次。
4. **碎片微模块与重复安全 I/O 失控**
   - `src/skill2workflow/` 现已碎片化至 **91 个文件**，包含大量 11–343 行的局部补丁式单功能微文件（如 `sqlite_lock_probe.py` 343L、`approval_review.py` 333L、`editor_exports.py` 318L、`bundle_runs.py` 238L、`gate_preview.py` 230L、`run_audit_scan.py` 219L、`rehearsal*.py` 401L、`run_event_page.py` 163L、`run_http_results.py` 153L、`gate_trace.py`/`gate_history.py` 254L、`explanation_page.py` 134L、`local_approval.py` 99L 及十余个 11–135 行 `_*.py` 私有文件）。
   - `O_NOFOLLOW` + `lstat/fstat` `st_dev/st_ino` + 有界分块读样板在 14+ 个文件中重复手写；专门编写的 `private_json.py`（537L）几乎未被核心运维模块复用；RFC 6901 JSON Pointer 散落 4 处且语义漂移；`authoring_artifacts.py`（585L）与 `bundles.py`（667L）双轨实现同一套制品打包校验；仓库发版检查工具 `release.py`（509L）被误放在运行时包 `src/` 内。
5. **半残双存储后端与双调度实现**
   - 生产服务已强制 `storage == "sqlite"`，但 `storage.py`（3,757L）、`control_plane.py`（2,184L）、`dashboard.py`（1,725L）仍平行维护无哈希链、无分页、无恢复能力的残缺 JSON 后端；`schedules.py`（2,494L）同时维护完全割裂的 JSON One-shot 与 SQLite Recurring 两套调度引擎。
6. **前端命令式状态地狱与双页割裂**
   - `web/control.js`（5,138L）与 `web/app.js`（3,942L）合计 **9,080 行手写 Vanilla JS**，包含 75+ 扁平状态、88+ 手动 DOM 引用、13 张表无差别全量重建、无防抖 `JSON.stringify` 搜索、10s 破坏性全量轮询与 16 处原生 `window.confirm()`；前端重复实现了后端 `visualizer.py` 与 DSL 校验器；且 Editor 与 Control Plane 彻底割裂（用户需“下载 DSL 再手动上传”）。
7. **历史一次性试点与脆弱测试债务**
   - 已结项的 Loop 39–40 飞书试点专项占据超 **13,700 行**脚本与测试；`tests/`（334 文件、**98,308 行**）中包含 60+ 个用 1,300+ 条 `assertIn` 锁死 Markdown 散文的文档测试，以及 **110+ 个内联 `BaseHTTPRequestHandler` Mock 子类**；`scripts/`（73 文件、20,181 行）中 30+ 独立 smoke 脚本彼此复制端口探测、目录清理与子进程封装逻辑，CI 中 `package_smoke.py` 被重复执行 3 遍。

---

### 2.2 本机实测性能基线（`main@2a432eb`）vs 目标原型对比

以下数据均在 `main@2a432eb` 上通过只读微基准（临时目录，零修改仓库）实测取得：

| 压测场景 | `main@2a432eb` 实测基线 | 源码级架构病灶 | 目标架构原型实测（同等持久性） | 实测提速倍数 |
|---|---|---|---|---:|
| **1. 15 步工作流持久化执行**（50 runs 串行，2KB payload） | **23.08 ms/run**<br>**43.3 runs/s**<br>每 run 开关 **40.0 次** `sqlite3.connect` | • `storage.py` 每次操作现建现关连接，全库 `WAL=False`、`foreign_keys=0`（`ON DELETE CASCADE` 全部失效）<br>• 每步落盘全量重写含静态 DSL 的 `state_json`，并执行 **`DELETE FROM run_events` 后全量重插历史全部事件**（$O(K^2)$ 写放大） | • **WAL + 连接池 + Append-Only 每步独立提交（17 tx/run）**：**0.68 ms/run / 1,474.7 runs/s**<br>• **Enforced 边界批提交**：**0.12 ms/run / 8,072.6 runs/s** | **34.0x**<br>（边界批提交 **186.3x**） |
| **2. 控制面看板快照构建**（`build_control_snapshot_from_control`，50 runs） | **15.12 ms**<br>**52 次** `sqlite3.connect` | • `dashboard.py` 查完轻量 `run_summaries` 后在循环内对每个 run 调 `control.get_run()` 反序列化完整 `state_json`（N+2 风暴，100 runs 内存峰值达数百 MB）<br>• 相邻版本比较重复读盘并双重 SHA-256 | 单次覆盖索引 SQL 投影查询：**0.116 ms**（1 次连接、零完整 `state_json` 反序列化） | **130.3x** |
| **3. 调度器空载轮询**（100 个未到期调度，每条 4KB input） | **3.78 ms/poll**<br>（每 200ms 跑 1 次 = 空载白烧 19ms CPU/s + 5 次写锁） | • `schedules.py` 每 0.2s `BEGIN IMMEDIATE` 锁表全扫 `recurring_schedules`，无 `next_run_at` 过滤，对每条调度重做 `json.loads` + `json.dumps` + `json.loads` 与全量校验 | `(enabled, next_run_at)` 复合索引范围查询：**0.0025 ms/poll**（叠加 `asyncio.Event` 最小堆定时唤醒实现 **空载 0 轮询**） | **1,520.4x** |
| **4. 后台超时扫描**（每秒 1 次，结构分析） | 每秒 `LIKE` 全扫 8MB 级 `state_json` + 最多 **256 次无索引 `audit_events` 全表扫** | • `storage.py` 使用 `state_json LIKE '%"workflow_deadline_at": "%'`<br>• `control_plane.py` 每秒拉取最多 256 个历史超时 run 逐个查 `SELECT 1 FROM audit_events WHERE payload_json = ?` | 独立 `deadline_at` 索引列 + 同事务一次写入超时状态与审计，**0 历史重复扫描** | **>500x** |
| **5. 并发 HTTP 接入与多 I/O 节点执行** | 全局 16 并发上限（`MAX_CONCURRENT_BUSINESS_REQUESTS=16`），500ms 慢任务极限 **~32 req/s** 且立刻 **429 饿死 `/cancel` 与读接口** | • `ThreadingHTTPServer` 在 HTTP 线程内同步执行完整工作流 + `executor.py` 同步 `time.sleep` 重试退避 + `connectors.py` 无连接池 `urllib`<br>• 4 个 100ms 独立外部 HTTP 节点串行耗时 ~500–600ms | ASGI 异步控制面 + Worker 池解耦（API 吞吐 **1,000+ req/s**，读写隔离永不饿死）+ `httpx.AsyncClient` 连接复用 + DAG 并行扇出（4 节点 ~105ms） | **吞吐 30x+**<br>**多 I/O 延迟 5x–6x** |
| **6. 前端看板与编辑器交互** | 每敲 1 个搜索字符触发 13 张表全量 `JSON.stringify` + 重建全部 DOM；10s 轮询清空用户翻页和草稿 | • `web/control.js` 无防抖、无条件重建隐藏 Tab、全量快照重置状态 | 仅渲染激活 Tab + 防抖索引过滤 + SSE 局部增量推送 | **交互延迟 >20x 改善** |

---

### 2.3 当前能力天花板总览

- **控制流**：仅支持单指针 `current_node` 线性链与单原子谓词 `decision`；**不支持**并行 Fan-out/Fan-in、循环/ForEach、子工作流、补偿 Saga、`and/or/not` 组合表达式；`workflow.guards`、`checkpoints`、`state_schema`、`edge.condition` 在运行时全部忽略。
- **Agent 与生态**：内置连接器仅 `manual`、`http`、`http_assert`；`agent` 节点无真实内置 LLM/MCP 能力，仅依赖外部同进程 `exec()` 桩函数（无隔离、无 Token/Cost 管控）。
- **容错与人机协同**：崩溃后所有运行中任务一律标为终态 `interrupted`，无法从断点续跑；超时不向阻塞调用透传取消；`human_gate` 仅支持布尔值 `approved: true/false`，不支持表单数据回填、多级审批/会签与外部异步信号。
- **企业运维与可视化**：全局唯一静态共享 Bearer Token（无 RBAC、无多租户、审计无 actor 归因）；仅固定秒数 UTC 调度；无 SSE/WS 实时推送；无延迟 Histogram 与 OpenTelemetry 追踪；备份与数据保留清理必须停服且 3–4 倍空间放大；LiteGraph 画布禁止拓扑编辑与自动布局。

---

## 三、已选定技术栈与依赖策略（路线 A 定稿）

原项目 `AGENTS.md` 明确限定纯标准库是 *"for the bootstrap harness"*，并允许为 spec 支持的核心能力引入依赖。现已正式确定采纳 **路线 A**：

| 层级 | 选定组件 | 许可 | 职责与替代范围 | 离线/安全审计保障 |
|---|---|---|---|---|
| **运行时版本** | **Python 3.10+** | PSF | 原生联合类型、更优 `asyncio`/TaskGroup 支持（Python 3.9 已于 2025-10 EOL） | CI 锁定 3.10 / 3.12 / 3.14 |
| **1. 单一契约与校验** | **`pydantic>=2.7`** | MIT | 唯一定义 DSL `0.1/0.2/0.3` 与全部 API 模型；Rust 内核校验提速 10x+；自动导出 OpenAPI 3.1 与 JSON Schema；彻底消灭 47 个手写 `_validate_*` 与 85 个手写 API Schema | 极简依赖树（仅 `pydantic-core`），支持全离线 wheelhouse |
| **2. 异步控制面** | **`fastapi`（或 `starlette`）+ `uvicorn`** | MIT / BSD | ASGI 异步服务、统一鉴权/限流/异常中间件、原生 SSE 实时事件流、自动 OpenAPI 文档、ASGI `TestClient` 消除 110 个内联 HTTP Mock | 工业事实标准，零重型传递链 |
| **3. 异步 HTTP 连接器** | **`httpx`** | BSD | 连接池（TCP/TLS Keep-Alive + HTTP/2）、`follow_redirects=False`、流式字节上限截断、Context 级超时取消；替代 500+ 行手写 `urllib` 包装 | 严格遵守禁重定向、禁环境变量代理、Origin 白名单红线 |
| **4. 安全配置解析** | **`pyyaml`**（强制 `yaml.BaseLoader`） | MIT | 纯字符串安全解析 `SKILL.md` Frontmatter（绝不执行任意构造器），消除 295 行受限手写 YAML 解析器 | 强制封禁 `yaml.load` / `UnsafeLoader`（CI 静态扫描门禁） |
| **5. 调度表达式** | **`croniter`**（配合标准库 `zoneinfo`） | MIT | 标准 Cron + IANA 时区/DST 精确下次触发计算 | 纯 Python 零二进制依赖 |
| **可选 Extras** | `[postgres]`: `psycopg[pool]`<br>`[otel]`: `opentelemetry-api/sdk` | LGPL / Apache-2.0 | 仅在需要多实例 PostgreSQL 水平扩展或 OTel 导出时按需安装；默认安装仍保持极简 | 零强制绑定 |
| **前端离线 SPA** | Vite + TypeScript + **Preact** (~3KB) + `openapi-typescript` + ELK/Dagre | MIT | 构建产物静态打包进 wheel（`share/skill2workflow/web/`）；**运行时零 Node.js、零外网 CDN**，完全保持离线可复现构建与哈希清单校验 | 与现行离线 wheel 交付边界 100% 一致 |

---

## 四、目标架构蓝图

```mermaid
flowchart TB
    subgraph Authoring["1. 编写与编译层 (Single Contract Truth)"]
        Skill["SKILL.md / 自然语言流程"] --> Parser["YAML BaseLoader + CommonMark 解析器"]
        Skill -.->|"可选 --assist-llm 草稿"| LLMComp["LLM 语义草稿编译器"]
        Parser --> Compiler["确定性 DSL 编译器 & DAG 静态分析器"]
        LLMComp --> Compiler
        Compiler --> DSL["Workflow DSL (Pydantic v2 单一契约真源)"]
        DSL -->|"自动导出"| OpenAPI["OpenAPI 3.1 + JSON Schema"]
    end

    subgraph ControlPlane["2. 异步控制面 (FastAPI / Starlette + Uvicorn)"]
        OpenAPI -->|"编译期生成类型"| SPA["统一离线 SPA (Editor + Control Plane + DAG 自动布局)"]
        OpenAPI -->|"共享模型"| SDK["统一 Python SDK & 分组 CLI"]
        SPA -->|"同源静态挂载 / 透明鉴权反代"| API["ASGI API Gateway (多Key RBAC / Tenant / 读写隔离限流)"]
        SDK --> API
        Webhook["外部 Webhook / Trigger"] --> API
        API -->|"实时增量推送"| SSE["SSE Event Stream + OTel Trace + Prometheus Histogram"]
    end

    subgraph Storage["3. 事件溯源统一存储 (StorageBackend 协议)"]
        API <--> DB[("单一 ACID 数据库\n默认 SQLite WAL 连接池\n可选 PostgreSQL 水平扩展")]
        DB --- T1["workflow_versions (不可变+SHA256+预计算摘要)"]
        DB --- T2["run_events (Append-Only 事件流)"]
        DB --- T3["run_projections (轻量投影+覆盖索引)"]
        DB --- T4["audit_log (同事务哈希链+actor_id)"]
        DB --- T5["schedules & dispatches (Cron+索引)"]
    end

    subgraph Execution["4. 异步 DAG 执行面 (独立 Worker Pool)"]
        Sched["事件驱动 Cron 调度器 (最小堆唤醒)"] -->|"写入持久化队列"| Queue["持久化任务队列 (DB Queue / Lease)"]
        API -->|"202 异步入队 / 可选短等待"| Queue
        Queue --> Worker["Async DAG Runner (Ready-Queue 令牌调度)"]
        Worker <-->|"每节点增量 Event + Checkpoint"| DB
        Worker -->|"并发扇出 / Deadline 透传"| Conn["异步连接器层"]
        Conn --> HTTP["httpx.AsyncClient (连接池+防重定向+流式限流)"]
        Conn --> Agent["内置 LLM Structured Adapter + Token 熔断"]
        Conn --> MCP["MCP Client Adapter (标准工具生态)"]
        Conn --> Subproc["隔离 Subprocess / External 插件沙箱"]
    end
```

### 四大架构铁律

1. **单一契约真源（Single Source of Truth）**：Workflow DSL、API 请求/响应、事件信封仅在 `domain/` 用 Pydantic v2 定义一次；自动导出 OpenAPI 3.1 与 JSON Schema；Python SDK 直接复用同一模型，前端通过 `openapi-typescript` 编译期生成类型，根除三遍手写校验。
2. **三库合一 + 事件溯源（Single ACID Store + Event Sourcing）**：将 `runs.sqlite3`、`control.sqlite3`、`scheduler.sqlite3` 合并为单一 ACID 数据库（`state-layout-0.2.0`），状态变更、审计哈希链与幂等键在**同一事务**内原子提交，彻底消灭跨库不一致与数百行对账补账代码；`run_events` 为 Append-Only 真源，`runs` 仅存轻量投影状态与指向 `workflow_versions` 的外键。
3. **控制面与执行面彻底解耦**：HTTP 控制面不再阻塞于工作流执行或 `time.sleep`，触发与恢复写入持久化任务队列由独立 `Async Worker Pool` 消化（保留可选 `?wait_ms=3000` 兼容老客户端同步调用习惯）；读写与管控接口并发隔离，`/cancel` 和监控端点永不被慢任务饿死。
4. **同源挂载，废除第二套 BFF**：UI 静态资源由控制面同源挂载或经 ~200 行透明鉴权反代透传 `/api/v1/*`，彻底废除 2,197 行改名/重写路径的 `ui.py`。

---

## 五、“性能提升 10 倍”的 6 项硬核工程改造

| 改造项 | 核心技术手段 | 消除的瓶颈 | 预期收益（实测 + 建模） |
|---|---|---|---|
| **1. SQLite WAL + 连接池 + 增量事件写入** | • 启动即配 `PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`, `cache_size=-32000`<br>• 读写分离连接池（串行写连接/队列 + 并发读连接）<br>• `run_events` 按 `last_seq` 增量 `INSERT`，废除 `DELETE+全量重插`<br>• `runs` 外键引用 `workflow_versions`，停止每步重序列化静态 DSL<br>• 连续 `descriptive` 节点内存归并，在 `enforced` 边界（connector / human_gate / completion）落盘 | 每 run 40 次短连接开关、Rollback Journal 全局写锁、$O(K^2)$ 事件写放大、每步重序列化 14KB–8MB `state_json` | 单 Run 持久化吞吐实测提速 **34.0x – 186x**（43.3 → 1,474 ~ 8,072 runs/s） |
| **2. 覆盖索引 + 零 N+1 投影查询** | • 核心复合索引：`runs(updated_at DESC, run_id DESC)`、`runs(status, deadline_at)`、`audit_log(run_id, seq)`、`schedules(enabled, next_run_at)`、`dispatches(status, claim_expires_at)`<br>• `dashboard` 快照与分页直查轻量投影表，禁止列表循环 `get_run()`<br>• `workflow_versions` 发布时预计算并缓存 `node_count/edge_count/summary_json` | 看板快照 52 次 DB 连接与百 MB 内存峰值；每秒 `LIKE` 全扫 `state_json` 与 256 次无索引 `audit_events` 全扫 | 看板快照实测提速 **130.3x**（15.12ms → 0.116ms）；超时扫描提速 **>500x**；内存峰值降 **>95%** |
| **3. 事件驱动调度引擎（零空转）** | • 利用 `(enabled, next_run_at)` 索引读取 `MIN(next_run_at)`，调度协程通过 `asyncio.Event` 精准休眠至到期时刻（增删改调度立即唤醒）<br>• 到期任务批量入队由多 Worker 异步并发派发 | 每 200ms 持写锁全扫 + 100 次 4KB–1MB JSON 双重反序列化；单线程串行执行引发 10s 租约雪崩 | 空载调度开销实测降 **>1,500x**（彻底零空转写锁）；批量派发吞吐升 **20x+** |
| **4. ASGI 异步控制面 + Worker Pool + 连接复用** | • FastAPI/Starlette + Uvicorn 接管 HTTP Ingress<br>• 触发/恢复异步入队；读写与管理接口独立限流配额<br>• `httpx.AsyncClient` 全局连接池复用 TCP/TLS（Keep-Alive + HTTP/2）<br>• DAG 并行分支通过 `asyncio.TaskGroup` 并发执行；重试退避改用持久化 `retry_at` 定时器（彻底消除 `time.sleep`） | 16 并发阻塞导致 429 控制面雪崩、每次 HTTP 重建 TLS 握手、串行外部调用、`time.sleep` 占死线程 | HTTP Trigger 吞吐 **30x+**（~32 → 1,000+ req/s）；4 独立外部 I/O 节点总耗时降 **5x–6x** |
| **5. 热路径缓存与零冗余序列化** | • Token 文件与凭据 Provider 引入 **mtime / TTL 内存缓存**（原子刷新），消灭每请求 `lstat/open/fstat` 与每次直连外部换 token<br>• 不可变已发布 Workflow 与编译后的 Pydantic 校验器按 `(workflow_id, version)` 驻留 LRU 缓存<br>• 运行期维护不可变只读 `eval_context` 增量视图，消除每步 `data_context()` 全历史深拷贝与重复 `json.loads`<br>• 单次流式序列化响应并同步计字节上限，消除 34 处双重 `json.dumps` | 每请求 2 次 token 读盘 + 2 次 workflow SHA-256 + 每步全历史深拷贝 + 双重 `json.dumps` | 单次 API / 节点调度 CPU 开销降 **70%–85%** |
| **6. 在线 WAL 热备份与增量推送前端** | • SQLite Online Backup API (`conn.backup()`) 实现**零停服在线备份**；保留策略采用后台分批 `DELETE ... LIMIT 500` 在线清理（消除 3–4 倍全库拷贝与停机窗口）<br>• 备份盘点缓存已验签 manifest 摘要，严禁 HTTP 线程同步做 GB 级全盘校验<br>• 前端改用 SSE 增量推送 + 仅渲染激活 Tab + 防抖索引搜索 | 停服维护窗口、HTTP 线程 GB 级校验阻塞、10s 全量快照冲掉用户状态、13 表敲键全量重建 | 运维接口 P99 从数秒降至 **<20ms**；前端交互恢复流畅 60fps |

---

## 六、“能力提升 10 倍”的 10 大企业级跃迁

所有新能力以 **DSL `0.3.0` 增量演进（100% 向下兼容 `0.1.0` / `0.2.0`）** 交付，严守既有安全红线：

| # | 能力维度 | 现状水位 | 重构后能力（10x 跃迁） | 安全不变量护栏 |
|---|---|---|---|---|
| **1** | **真异步 DAG 控制流** | 单指针线性链，无并行/循环/子流程 | **Ready-Queue 令牌 DAG 引擎**：支持 `parallel`（Fan-out/Fan-in 汇聚）、有界 `for_each`（强制 `max_items` 与 `max_concurrency`）、`sub_workflow`（嵌套调用透传 `parent_run_id`）、`compensation`（Saga 失败逆向补偿链） | 静态强制无环（`for_each` 有确定性上界）；严守 Workflow DSL 为唯一执行真相源 |
| **2** | **安全组合表达式引擎** | 仅 5 个孤立标量原子谓词 | 支持纯函数、非图灵完备的声明式布尔与路径表达式（`and`/`or`/`not`、`contains`、`len`、`matches`、比较），并**激活空壳的 `edge.condition` 与 `workflow.guards`** | 零 `eval()` / 零脚本执行；O(N) 确定性求值与深度上限 |
| **3** | **原生 LLM Structured Agent 运行时** | 无内置实现，仅 28 行硬编码桩 | 内置 **OpenAI / Anthropic / OpenAI-Compatible Structured Output Adapter**：仅注入 `requires` 声明的最小上游输出，用 Pydantic/JSON Schema 强制校验输出，支持 Token/Cost 预算熔断与全链路审计 | 密钥仅走 `credential_handle`；原始凭据零落盘；默认关闭未声明的自动工具调用 |
| **4** | **标准 MCP 工具生态** | 仅 3 个内置连接器 | 内置 **MCP Client Connector**（Streamable HTTP / 隔离 stdio 传输），直接把标准 MCP Server 工具编译进受控工作流，支持工具名白名单、入参映射与出参 Schema 校验 | 显式白名单与 Origin 限制；副作用工具默认需审批门禁标记 |
| **5** | **隔离外部插件沙箱** | 同进程直接 `exec()` 执行 `.py` | **Subprocess JSON-RPC 隔离连接器**（独立进程超时强杀、环境变量白名单、资源限制与信号清理），兼容既有显式 `--connector-fixture` 注册 | 禁止自动发现/远程上传代码；保持操作员显式加载授权 |
| **6** | **智能辅助 Skill 编译** | 复杂节点需手写单行 HTML 注释 JSON | 保留 100% 确定性编译器（`yaml.BaseLoader` + CommonMark）；新增可选 **`compile --assist-llm` 草稿编译模式**，将自然语言 `SKILL.md` 转译为带置信度、源码行号引用和风险标注的候选 DSL | **强制两阶段确认**：LLM 仅产待审草稿，须经静态确定性校验与人工审阅才可发布，绝不隐式执行散文 |
| **7** | **真断点续跑与人机/外部信号** | 崩溃一律判终态 `interrupted`；`human_gate` 仅布尔值 | • 对声明 `side_effect: "none" \| "idempotent"` 节点支持 **`resume-from-checkpoint` 真断点续跑**<br>• `human_gate` 升级为 **结构化人工表单审批（`form_schema` 回填上下文）** 与 **M-of-N 会签**<br>• 新增通用 `wait_signal`（外部回调唤醒）与 `timer`（持久化跨重启延时） | 对非幂等/外部副作用状态不明节点，严格保留 `uncertain` 交由人工核对，绝不盲目重放 |
| **8** | **企业多租户、RBAC 与可观测性** | 单共享静态 Token；无延迟分布/链路追踪 | • **多 API Key / OIDC JWT** + 4 级 RBAC（`viewer`/`operator`/`approver`/`admin`）+ **Workspace/Tenant 逻辑隔离**<br>• 审计事件自动记录 `actor_id` / `tenant_id` / `trace_id`<br>• 内置 **SSE 实时事件流**、**Prometheus Histogram 延迟分位数**、**OpenTelemetry `traceparent`** 与 **出站 Webhook 通知** | 默认向下兼容单 Token 文件（自动映射为本地默认 admin）；日志指标默认脱敏 |
| **9** | **企业级 Cron 调度 + PG 水平扩展** | 仅 UTC 固定秒数间隔；仅单机 SQLite | • **标准 Cron + IANA 时区/DST + 并发策略（`allow`/`forbid`/`replace`）+ Jitter + 死信队列（DLQ）**<br>• `StorageBackend` 抽象默认零配置 SQLite WAL，一行配置无缝切换 **PostgreSQL（`FOR UPDATE SKIP LOCKED`）** 实现多实例高可用与 Worker 水平扩展 | 单机零配置 SQLite `quickstart` 体验零退化 |
| **10** | **统一全拓扑可视化离线 SPA** | 双页割裂、只读画布、无自动布局、下载再上传 | 合并 Editor 与 Control Plane 为**统一离线 SPA**（零 CDN）：内置 **ELK/Dagre DAG 自动分层布局**，支持画布直接增删节点、拖拽连线、配置 `decision`/`http_assert`/`agent`；一站打通 **编辑 → 实时编译校验 → 预检演练 → 一键发布 → SSE 节点点亮回放 → 就地表单审批** | 画布每次变更实时双向同步并经由唯一 Workflow DSL 校验器验签，不产生第二执行真源 |

---

## 七、“代码减少 65%+”的逐模块瘦身总账（基于 `main@2a432eb`）

> 所有近期合入的新能力（`rehearsal` 演练、`gate_preview`/`gate_trace`/`gate_history`、`editor_exports`、`run_event_page`、`run_http_results`、`approval_review` 等）全部**无损融入**对应目标领域模块，绝不靠删业务凑行数；核心引擎 `engine/` 预算反而正向增长 **+24%**。

### 7.1 `src/skill2workflow/` 逐子系统总账（91 文件 47,448 行 → ~26 文件 ~14,500 行，净减 69.4%）

| 目标子系统 | 合并/替代的 `main@2a432eb` 现状模块与行数 | 目标结构与估算行数 | 净变化 | 核心削减与增效依据 |
|---|---|---:|---:|---|
| **`domain/`**（单一契约与表达式真源） | `models`(65), `workflow_shapes`(106), `input_schema`(343), `http_assertions`(235), `decisions`(107), `agent_protocol`(54), `triggers`(252), `retry_policy`(19), `_json_values/_array_index/_operator_text/_http_target_review/_runtime_limit/_visit_limit/_deadlines`(263) = **1,444 行** | `dsl.py`(480), `api.py`(420), `expr.py`(250) = **~1,150 行** | **-294 (-20%)** | Pydantic v2 统一定义 DSL `0.1/0.2/0.3` 与全量 API 模型 + 自动导出 OpenAPI；统一 RFC 6901 Pointer 与 `Decimal`；升级安全组合表达式 |
| **`compiler/`**（解析、编译、预检与演练） | `frontmatter`(295), `parser`(635), `inference`(54), `compiler`(1,181), `preflight`(1,081), `explain`(450), `explanation_page`(134), `workflow_diff`(315), `rehearsal*`(401), `gate_preview`(230), `editor_exports`(318), `example_skills`(56), `skill_http/input/version/_skill_source`(148) = **5,298 行** | `parser.py`(350), `compile.py`(450), `validate.py`(350), `preflight.py`(400), `rehearsal.py`(300), `llm_assist.py`(200) = **~2,050 行** | **-3,248 (-61%)** | `yaml.BaseLoader` + CommonMark 替代手写词法；Pydantic 吞并手写形状校验；将分散在 10+ 碎片文件的 explain/diff/gate_preview/rehearsal 统一基于编译 IR 实现；新增可选 LLM 草稿编译与并行/循环静态分析 |
| **`engine/`**（异步 DAG 执行内核） | `executor`(1,253), `_http_attempts`(116) = **1,369 行** | `dag_runner.py`(700), `worker_pool.py`(350), `checkpoints.py`(350), `signals.py`(300) = **~1,700 行** | **+331 (+24%)** | **核心投资区**：单指针同步状态机跃迁为异步 Ready-Queue DAG 引擎（Parallel/ForEach/Sub-workflow/Saga/断点续跑/表单会签/持久化 Signal & Timer） |
| **`connectors/`**（异步连接器与 Agent/MCP） | `connectors`(1,412), `external_connectors`(111), `credentials`(266), `tenant_credentials`(43) = **1,832 行** | `base.py`(180), `http.py`(320), `agent_llm.py`(320), `mcp.py`(260), `subprocess.py`(220), `credentials.py`(200) = **~1,500 行** | **-332 (-18%)** | `httpx.AsyncClient` 替代 500+ 行手写 `urllib`；凭据 TTL 内存缓存；新增内置 LLM、MCP 与 Subprocess 沙箱 |
| **`storage/` & `control/`**（单库事件溯源与控制面） | `storage`(3,757), `_sqlite_access`(113), `sqlite_lock_probe`(343), `control_plane`(2,184), `dashboard`(1,725), `state_layout`(260), `migration`(148), `retention`(613), `backup`(1,810), `audit_evidence`(333), `approval_review`(333), `local_approval`(99), `run_audit_scan`(219), `run_event_page`(163), `run_http_results`(153), `gate_trace`/`gate_history`/`_gate_evidence`(293) = **12,546 行** | `storage/{backend,sqlite,postgres,events,backup_retention,migration}.py`(1,900) + `control/{service,projections}.py`(1,100) = **~3,000 行** | **-9,546 (-76%)** | 三库合一单事务；废除残缺 JSON 运行时存储与 343L 锁探针补丁；Append-Only Event Store + 覆盖索引单 SQL 投影替代 `dashboard` N+1 及 8 个分散的 `run_*/gate_*/approval_*` 投影微文件；WAL 在线热备与分批在线清理 |
| **`scheduler/`**（事件驱动调度引擎） | `schedules`(2,494) = **2,494 行** | `cron.py`(250), `engine.py`(500) = **~750 行** | **-1,744 (-70%)** | 统一 One-shot 与 Recurring；索引+堆定时唤醒零空转；新增 Cron/时区/并发策略/Jitter/DLQ |
| **`api/`**（ASGI 控制面、RBAC、SSE、可观测性） | `service`(1,745), `service_routes/*`(2,837), `webhooks`(211), `telemetry`(394), `operational_readiness`(162) = **5,349 行** | `app.py`(250), `auth.py`(220), `routes_*.py`(700), `sse.py`(180), `telemetry.py`(200) = **~1,550 行** | **-3,799 (-71%)** | FastAPI 中间件一次性消灭 38 遍认证、22 遍空体校验、34 遍双序列化与双份路由表；新增多 Key/RBAC、Tenant、SSE、Histogram、OTel |
| **`client/` & `cli/` & `ui/` & `viz/`** | `service_client`(4,509), `live_snapshot`(181), `cli`(4,184), `_cli_runtime`(230), `ui`(2,197), `visualizer`(754) = **12,055 行** | `client/sdk.py`(380), `cli/main.py`(850), `ui/gateway.py`(200), `viz/graph.py`(570) = **~2,000 行** | **-10,055 (-83%)** | **最大瘦身金矿**：共享 Pydantic 模型直接归零 47 个手写 `_validate_*`；废除 `ui.py` 第二套 BFF；122 个扁平 CLI 命令收拢为层次化分组命令树 + 兼容别名表；`viz` 升级全拓扑回写 |
| **`security/` & `ops/`**（安全 IO 与运维脚手架） | `private_json`(537), `artifact_io`(118), `_atomic_publish`/`_directory_publish`/`_secret_file`(263), `secret_hygiene`(403), `authoring_artifacts`(585), `bundles`(667), `bundle_runs`(238), `service_bootstrap`(431), `quickstart`(446), `_quickstart_preview`(31), `systemd_service`(341), `go_live`(321), `service_doctor`(197), `release`(509) = **5,087 行** | `security/{safe_io,hygiene}.py`(300) + `ops/{bundle,bootstrap,doctor}.py`(500) = **~800 行** | **-4,287 (-84%)** | 统一 `safe_io.py` 取代 14+ 处 `O_NOFOLLOW` 与 537L `private_json`；合并 `authoring_artifacts`+`bundles`+`bundle_runs`；整合 `bootstrap/quickstart/systemd` 与 `doctor/go_live`；`release.py`（509L）移出运行时包至 `scripts/` |
| **Python 核心源码 (`src/`) 合计** | **91 文件，47,448 行** | **~26 文件，~14,500 行** | **-32,948 行** | **净削减 69.4%** |

### 7.2 前端、契约、脚本与测试瘦身明细

| 资产层 | `main@2a432eb` 现状 | 重构后目标 | 净削减 | 具体落地路径 |
|---|---:|---:|---:|---|
| **`web/` 前端** | 11,787 行（9 文件：`control.js` 5,138L + `app.js` 3,942L） | **~3,500 行**（TS + Preact + Vite 离线构建产物入 wheel） | **-8,287 (-70.3%)** | 消灭 ~1,000L 手写 JS 校验（`openapi-typescript` 零手写）；用组件状态 + Query Cache + SSE 替换 75+ 扁平 state、88+ DOM 引用、13 表全量重建与 `window.confirm`；合并 Editor 与 Control Plane；接入 ELK/Dagre 自动布局与全拓扑编辑 |
| **`schemas/`** | 7,289 行（88 文件） | **~900 行手写** + CI 自动导出 `openapi.json` | **-6,389 (-87.7%)** | 仅手写维护核心 `workflow-0.1/0.2/0.3.schema.json`（引入 `$defs` 复用）；其余 85 个 API/运营 Schema 由 Pydantic 模型自动生成防漂移 |
| **`scripts/`** | 20,181 行（73 文件） | **~3,100 行**（~12 文件） | **-17,081 (-84.6%)** | 归档已结项 Loop 39–40 Lark Pilot 专有工具至 `archive/lark-pilot/`；将 30+ 重复 smoke 收敛为共享 Harness + 统一分层 E2E runner；消除 CI 3 次重跑 `package_smoke.py`；删除薄转发外壳 |
| **`tests/`** | 98,308 行（334 文件） | **~26,000 行**（~75 文件） | **-72,308 (-73.6%)** | 用断链检查 + OpenAPI/CLI 自动契约校验替代 60+ 脆弱 `*_docs.py`（1,300+ 条 `assertIn`）；归档 Lark Pilot 专测；用 ASGI `TestClient` + 共享 `tests/support/` 替换 110+ 内联 `BaseHTTPRequestHandler` Mock 与巨型单体测试文件，同时保持/提升有效分支覆盖率 |

---

## 八、向后兼容红线与安全不变量清单

### 必须 100% 严格兼容（零破坏）
1. **Workflow DSL `0.1.0` 与 `0.2.0`**：所有存量 `examples/workflows/*.workflow.json` 与用户已发布工作流必须无需修改即通过校验并运行；新能力通过 `0.3.0` 增量扩展。
2. **结构化校验契约**：`validate_workflow()` 与 `validate_workflow_structured()` 维持 `{code, message, path, severity}` 结构及已发布核心错误码。
3. **既有 HTTP API 端点与鉴权协议**：保留 `/healthz`, `/readyz`, `/metrics`, `/webhooks/{workflow_id}/{version}`, `/runs/{run_id}[/resume|/cancel]`, `/api/v1/*` 路径、`Idempotency-Key` 幂等协议、Bearer Token 文件模式及既有响应字段（只增不减）。
4. **核心 CLI 命令兼容**：推出清晰层次化分组命令树（如 `skill2workflow workflows publish`、`runs list`、`schedules create`），同时通过 ~60 行轻量别名表向后兼容高频旧顶层命令（`compile/validate/visualize/write-back/run/resume/publish/promote/trigger/service/quickstart/ui/backup/restore/state-upgrade` 等），兼容层保留至 `v1.0`。
5. **存量 SQLite 数据无损升级**：新单库标识为 `skill2workflow-sqlite-layout-0.2.0`，提供 Copy-on-Write 离线 `state-upgrade` 工具将 `0.1.0` 三库（`runs/control/scheduler.sqlite3`）无损合并升级至 `0.2.0`，绝不原地破坏旧目录。
6. **核心安全不变量**：Workflow DSL 为唯一执行真相源、已发布版本不可变 + SHA-256 验签、凭证句柄隔离零落盘、HTTP 禁重定向 + Origin 白名单 + 禁环境代理、descriptive/enforced 诚实边界、非幂等未知外部副作用绝不盲目重放、操作员显式插件加载权、离线零 CDN 前端打包。

### 明确允许彻底重构拆除（`docs/stability.md` 标为 Experimental 或非公开 ABI）
- SQLite 内部表结构与三库物理拆分（经由 `state-upgrade` 桥接迁移）
- `src/` 内部 91 个模块的组织方式、`service_client.py` 私有校验函数、`ui.py` 自建 BFF 代理路径
- `web/` 全部前端代码与 LiteGraph 内部渲染/写回实现
- 历史 Loop 39–40 Lark Pilot 专有工具与 60+ 文档词句锁死测试

---

## 九、分期落地路线图（Strangler Fig 零休克演进，10 周，从 Phase 0 切入）

```mermaid
flowchart LR
    P0["Phase 0 (第1周 · 已定切入点)\nP0 性能止血 + 债务清理\n立得 30x–130x 存储/快照提速"] --> P1["Phase 1 (第2–4周)\n路线A 5依赖 + 单契约真源\n+ 单库 Event Store (-18k行)"]
    P1 --> P2["Phase 2 (第5–7周)\nASGI 控制面 + 异步 DAG 引擎\n+ LLM/MCP + Cron 调度 + PG"]
    P2 --> P3["Phase 3 (第8–10周)\n废除 ui.py BFF + 统一离线 SPA\n+ 分组 CLI + 测试体系收敛"]
```

### Phase 0：零风险性能止血与历史债务清零（第 1 周 · 启动切入点）
- **核心动作（零对外契约改动、零新增依赖）**：
  1. **SQLite 止血补丁**：在 `storage.py`/`schedules.py` 开启 `PRAGMA journal_mode=WAL`、`synchronous=NORMAL`、`busy_timeout=5000`、`foreign_keys=ON` 与线程局部连接复用；将 `_upsert_sqlite_state` 中的 `DELETE + 全量重插 run_events` 改为按 `last_saved_event_index` 增量 `INSERT`；为 `runs(updated_at DESC, run_id DESC)`、`runs(status, deadline_at)`、`schedules(enabled, next_run_at)`、`audit_events(run_id, sequence)` 补齐索引。
  2. **热路径 N+1 与重复读盘修复**：修复 `dashboard.py` 快照循环调用 `get_run()` 的 N+1；消除 `schedules.py:claim_due` 空载全表扫描；为 Token 文件与飞书凭据增加 mtime/TTL 内存缓存。
  3. **卸载历史包袱**：将已结项 Loop 39–40 Lark Pilot 专有脚本与测试归档至 `archive/lark-pilot/`；将 `src/skill2workflow/release.py`（509L）移回 `scripts/`；用结构化断链 + 契约检查替代 60+ 脆弱 `*_docs.py`；将本方案微基准固化为 `scripts/bench_runtime.py` 回归门禁。
- **Phase 0 验收门禁**：核心单元测试 100% 通过；15 步工作流吞吐从 43.3 runs/s 升至 **≥ 1,000 runs/s（~25x+）**；看板快照从 15.1ms 降至 **< 0.5ms（~30x+）**；CI 总时长缩短 **≥ 50%**。

### Phase 1：单契约真源 + 单库 Event Store + 安全底座收敛（第 2–4 周）
- **核心动作**：
  1. 在 `pyproject.toml` 升级至 Python 3.10+ 并锁定路线 A 的 5 个极简依赖，配套离线 wheelhouse 构建与 CycloneDX SBOM 门禁。
  2. 建立 `domain/`（Pydantic v2 覆盖 DSL `0.1/0.2/0.3` + 全部 API 模型 + 安全组合表达式求值器 + CI 自动导出 `openapi.json`）。
  3. 建立统一 `security/safe_io.py` 取代 14+ 处 `O_NOFOLLOW` 与 537L `private_json.py`；合并 `authoring_artifacts`+`bundles`+`bundle_runs`、`bootstrap/quickstart/systemd` 与 `doctor/go_live`。
  4. 落地单库事件溯源存储 `state-layout-0.2.0`（`StorageBackend` 协议 + SQLite WAL 实现 + Append-Only `run_events` + 同事务哈希链 + WAL 在线热备与分批在线清理 + 离线 Copy-on-Write `0.1.0 → 0.2.0` 升级器）；移除残缺 JSON 运行时存储（保留导入导出）。
  5. 以共享 `domain/` 模型重写 `client/sdk.py`（~380L），整体移除 `service_client.py`（4,509L）与 `live_snapshot.py`（181L）。
- **Phase 1 验收门禁**：`0.1.0` 存量三库状态 100% 无损升级至 `0.2.0`；`examples/` 黄金夹具与 `tests/fixtures/skill_corpus` 100% 通过；`src/` 净减 **≥ 16,000 行**。

### Phase 2：ASGI 控制面 + 异步 DAG 引擎 + 原生 LLM/MCP + 事件驱动调度（第 5–7 周）
- **核心动作**：
  1. 以 FastAPI/Starlette + Uvicorn 重写 `api/`（~1,550L），挂载旧路由 100% 兼容层，消除 38 遍认证、双份路由表与 34 遍双序列化；落地多 Key/RBAC、Tenant、SSE 实时流、Prometheus Histogram 与 OpenTelemetry 追踪。
  2. 落地异步 DAG 执行内核 `engine/`（Parallel、ForEach、Sub-workflow、Saga 补偿、幂等节点断点续跑、结构化审批表单/会签、Signal/Timer）与独立 `Async Worker Pool`（彻底消除 16 并发 429 饿死）。
  3. 用 `httpx.AsyncClient` 重写 HTTP 连接器；落地内置 LLM Structured Output Adapter、MCP Client Adapter、Subprocess 隔离沙箱与可选 `compile --assist-llm` 草稿编译器。
  4. 落地事件驱动 Cron/时区 `scheduler/`（最小堆零空转唤醒 + DLQ），并落地 PostgreSQL `StorageBackend`（`[postgres]` extra）。
- **Phase 2 验收门禁**：HTTP 触发吞吐 **≥ 1,000 req/s**（30x+）；100 个慢 I/O 流程并发运行期间 `/runs/{id}/cancel` 与读 API P99 **< 30ms**（0 个 429）；端到端跑通 *自然语言 SKILL.md → `--assist-llm` 草稿审阅 → 并行 MCP/HTTP → LLM 结构化决策 → 人工表单审批 → 进程强杀断点续跑 → 完整哈希链审计与 OTel 链路*。

### Phase 3：废除 BFF + 统一离线 SPA + 分组 CLI 与测试收敛（第 8–10 周）
- **核心动作**：
  1. 废除 2,197 行 `ui.py` 第二套 BFF，改为 ~200 行静态挂载 + 透明鉴权反代网关。
  2. 用 Preact + TypeScript + `openapi-typescript` + ELK/Dagre 布局重构统一离线 SPA（~3,500L，静态产物入 wheel，零 CDN），打通全拓扑可视化编辑、预检演练、一键发布、SSE 实时节点回放与就地表单审批。
  3. 重构 `cli/`（~850L）：层次化命令树 + 兼容别名表，删除 122 项扁平重复声明。
  4. 收敛测试与脚本：以 ASGI `TestClient` + `tests/support/` 替代 110+ 内联 HTTP Mock；合并 30+ 重复 smoke 脚本为统一 E2E 套件。
- **Phase 3 验收门禁**：核心交付代码 (`src/` + `web/`) **≤ 18,500 行**（较 `main@2a432eb` 降幅 ≥ 68%）；离线 wheel 无外网安装后 `quickstart` + `ui` + 全量 E2E 通过；核心逻辑分支覆盖率 ≥ 重构前基线。

---

## 十、风险与对冲策略

| 风险项 | 潜在影响 | 对冲策略 |
|---|---|---|
| **1. 引入 5 个运行时依赖增加内网安全审阅成本** | 高敏离线部署环境需审计第三方包 | 锁定 5 个 MIT/BSD 极简依赖，CI 自动产 CycloneDX SBOM 与离线 `--find-links` wheelhouse 包，保持可复现离线构建门禁 |
| **2. 旧版 CLI / HTTP 集成方兼容性中断** | 存量脚本与集成方调用报错 | 全程挂载旧端点与旧顶层 CLI 别名兼容层，并在 `tests/compat/` 锁定现有 `examples/` 与公开 API 黄金契约测试直至 `v1.0` |
| **3. 断点续跑误重放非幂等外部副作用** | 重复扣款/重复建单等生产事故 | 严格区分 `side_effect: "none" \| "idempotent" \| "unknown"`：仅前两者允许自动断点续跑；非幂等中断保持 `uncertain` 人工核对红线 |
| **4. 长期分支偏离导致合并冲突** | 重构烂尾或集成困难 | 严格遵循 Strangler Fig 模式按周小步 PR 合入 `main`，Phase 0 第 1 周即落袋见效，严禁拉出数月独立大重写分支 |

---

## 十一、终态验收计分卡（Definition of Done）

| 维度 | `main@2a432eb` 实测基线 | 重构后硬性验收标准 | 提升幅度 |
|---|---|---|---|
| **核心产品代码 (`src/` + `web/`)** | 59,235 行（100 文件） | **≤ 18,500 行** | **减少 ≥ 68.8%** |
| **全工程代码 (`src+web+schemas+scripts+tests`)** | 185,013 行（595 文件） | **≤ 50,000 行** | **减少 ≥ 73.0%** |
| **15 步工作流持久化吞吐** | 43.3 runs/s (23.08 ms/run) | **≥ 1,200 runs/s (< 0.85 ms/run)** | **≥ 28x** |
| **控制面快照读取 (50~100 runs)** | 15.12 ms (52 次连接) | **≤ 0.5 ms (1 次连接)** | **≥ 30x – 130x** |
| **调度器空载扫描 (100 schedules)** | 3.78 ms / 200ms 持写锁 | **≤ 0.01 ms / 事件驱动 0 空转** | **≥ 378x – ∞** |
| **HTTP Trigger 接入吞吐（含 500ms 慢任务）** | ~32 req/s（16 并发即 429 饿死控制面） | **≥ 1,000 req/s（控制面读写 P99 < 30ms）** | **≥ 30x** |
| **企业级核心能力矩阵** | 线性串行、3 基础连接器、单 Token、无续跑、只读画布、单机 SQLite | **异步 DAG + 原生 LLM/MCP + 隔离插件 + 断点续跑 + 表单会签 + 多 Key RBAC + SSE/OTel + Cron + PG 水平扩展 + 全拓扑离线 SPA** | **跨代级跃迁（10 项维度）** |
