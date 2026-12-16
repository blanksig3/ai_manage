---
scope: human-readme
status: active
owner: user
created: 2026-08-31
updated: 2026-11-24
review_after: 2027-09-01
source: 2026-09-02 通用合并版
---

# 全局 AI 协作规则

这是面向人阅读的入口。强制执行入口是 [CLAUDE.md](CLAUDE.md)。

本规则库是本机唯一的全局规则，Claude 和 Codex 共用：用户级 `~/.claude/CLAUDE.md` 和 `~/.codex/AGENTS.md` 各只保存一句指向 [CLAUDE.md](CLAUDE.md)，项目自己的 `CLAUDE.md` / `AGENTS.md` 只管自己的项目。

核心流程只有一条：

`用户请求 → 复述范围 → 任务设计清单 → 四维路由/联动图 → 备份 → 受控操作 → 节点与边验证 → 最终完成清单 → 结果报告`

按问题进入：

- 规则模块与读取路由：[memory/README.md](memory/README.md)
- 五类业务的通用小票模板字段接口（不是原票字段清单）：[通用小票字段约定.md](通用小票字段约定.md)
- 清单填写载体：[templates/README.md](templates/README.md)
- 设计依据与证据原则：[sources/依据_理论与实践.md](sources/依据_理论与实践.md)
- 动态状态与最近验证：[STATE.md](STATE.md)
- 本库的改动历史与回退点：[变更记录.md](变更记录.md)
- 文档完整性检查：[tools/check_docs.ps1](tools/check_docs.ps1)

本库不使用 git。改动前按 [备份规则](memory/02_操作与变更控制.md#备份铁律) 仅保存受改文件的回退内容，改完在 [变更记录.md](变更记录.md) 记一条。

检查器用法：

- `powershell -File tools/check_docs.ps1` 全库检查
- `powershell -File tools/check_docs.ps1 -SelfTest` 反例自检
- `powershell -File tools/check_docs.ps1 -AsOf 2027-06-01` 按指定日期判断复审到期

## DeepSeek (DSH) 默认增强

本库随包的安装助手 `tools/install-dsh-purge.ps1` 给 DeepSeek (DSH) 装上 dsh-purge：装 `dsh-purge-community` 到 `dsh-tui` profile、固定 `DSH_BASE` / `PURGE_PROFILE_DIR` / `DSH_PROFILE`、再调插件自带的 apply 打宿主补丁。`安装.ps1` 部署完规则后自动调用它，右键启动器在 DSH 每次启动前补查一次；单独重跑加 `-DryRun` 只看计划。

## Antigravity 单例看门狗与跨 AI 同事子代理

- `tools/agy_peer_subagent.py` 负责让 Antigravity (`agy`) 的每个对话与一个独立的 Codex (`gpt-6.3-astra / max`) 对话 1 对 1 永久绑定（名称严格保持为 `<当前对话名称>-agy同事版`，按名称自动查找已有对话并调用、没有则自动创建并同步标题，也可通过 `peer_ai_binding` / `codex resume` 打开独立窗口），默认继承 `7899` 本地代理或直连，并遵循“个人自用、禁止过度设计”规则。
- `tools/agy_watchdog.py` 负责 Antigravity (`agy`) 的多窗口单实例防闪退守护。右键启动器选 `4`（Antigravity）并选完代理或直连、确认 `agy.exe` 正常拉起后，自动在独立终端窗口启动单例看门狗；已有看门狗在守护时不重复开窗。看门狗只对真实闪退的对话按原对话或新窗口恢复，当所有 Antigravity 窗口正常关闭后，看门狗终端自动正常退出。
