# Developer Announcement

This page contains copy-paste-ready developer promotion assets for `skill2workflow`.

## Repository Description

```text
Compile Agent SKILL.md files into testable, auditable workflow artifacts.
```

## Tagline Options

```text
From Agent Skills to testable workflow artifacts.
```

```text
Turn SKILL.md capability docs into runnable workflow harnesses.
```

```text
Clone it, run the tests, compile a Skill, inspect the workflow.
```

## Short English Post

```text
I am building skill2workflow, an open-source Python harness that compiles Agent SKILL.md files into controlled workflow artifacts.

The current loop is intentionally small and runnable:

SKILL.md -> Skill IR -> Workflow DSL -> local executor -> run log

It can parse skills, validate Workflow DSL, pause at human gates, resume runs, persist JSON or SQLite state, render LiteGraph-compatible graphs, publish immutable local workflow versions, and inspect audit trails.

The project is pre-alpha, but the contribution surface is already concrete: parser coverage, workflow node types, validator rules, executor policies, connectors, LiteGraph write-back, and real-world example workflows.

If you are interested in agent tooling, workflow runtimes, or turning prompt-like capability docs into testable artifacts, feedback and contributors are welcome.
```

## Short Chinese Post

```text
我在做一个开源项目 skill2workflow：把 Agent 的 SKILL.md 能力说明编译成可测试、可验证、可恢复、可审计的工作流工件。

当前闭环很小，但能跑：

SKILL.md -> Skill IR -> Workflow DSL -> 本地执行器 -> 运行日志

它已经支持解析 Skill、生成和校验 Workflow DSL、human gate 暂停/恢复、JSON/SQLite 状态持久化、LiteGraph 可视化、本地发布不可变 workflow version、审计日志和示例工作流。

项目还处于 pre-alpha，更像一个给开发者拆解和贡献的 harness。适合切入的地方包括 parser 覆盖、workflow node 类型、validator、executor policy、connector、LiteGraph 编辑器和真实场景 examples。

如果你对 Agent tooling、workflow runtime，或者把提示词/能力说明变成可测试工件感兴趣，欢迎试跑和提建议。
```

## Suggested Links

- Repository: `https://github.com/pearjelly/skill2workflow`
- Contributor guide: `CONTRIBUTING.md`
- Example workflows: `docs/examples.md`
- Roadmap: `ROADMAP.md`
- Stability boundaries: `docs/stability.md`

## Suggested Visual

Use `docs/assets/skill2workflow-editor.jpg` for developer channels because it shows the LiteGraph-compatible workflow editor and HTTP connector inspector. Use `docs/assets/skill2workflow-system-design.svg` for architecture-oriented posts.

## Copy Boundaries

- Say the project is pre-alpha or bootstrap-stage when maturity matters.
- Say Workflow DSL is the execution truth source.
- Say LiteGraph is an editor/view, not the runtime authority.
- Do not claim hosted control plane, RBAC, IAM, distributed scheduling, enterprise credential management, or production readiness.
