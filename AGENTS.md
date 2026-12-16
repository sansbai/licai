# AGENTS.md

流水账本 —— 本地运行的收支记账工具（FastAPI + SQLite + 原生前端），在 `v2` 分支上另有一个资金分析模块。运行方式和目录结构见 `README.md`。

## Agent skills

### Issue tracker

Issues 以 markdown 文件形式存放在 `.scratch/<feature>/` 下，不走远程平台。See `docs/agents/issue-tracker.md`.

### Triage labels

沿用五个标准角色，标签名与角色名一致。See `docs/agents/triage-labels.md`.

### Domain docs

单上下文布局：根目录一个 `GLOSSARY.md` 加 `docs/adr/`。See `docs/agents/domain.md`.
