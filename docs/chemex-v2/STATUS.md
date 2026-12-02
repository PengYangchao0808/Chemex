# ChemEx v0.2.0 — 波次状态板

> **状态文件约定（重要）**：每个任务**不要**改本文件。请在
> `docs/chemex-v2/status/<TASK_ID>.md` 写自己的小节（例：`status/W0-A.md`），
> 由 Lead 在波次集成时汇总到本文件。这样可以并行写入而不冲突。

## 集成请求

> 需要修改别人写作用域的文件时，在这里追加一行：
> `- [W1-A] 需要 apps/web/src/main.tsx：注册 /reactions 路由`

（空）

## Wave 0 · 契约与脚手架

- [x] W0-A 契约落盘 —— JS 28/28、PY 22/22，V1 四 schema 字节未变（见 `status/W0-A.md`）
- [x] W0-B 构建脚手架 —— web build/test 4 绿、CLI 五子命令、V1 286 未退化（见 `status/W0-B.md`）

## Wave 1 · 本地核心闭环

- [ ] W1-A 本地服务
- [ ] W1-B 审核工作台
- [ ] W1-C DSH 桥

## Wave 2 · 绘图/编辑/剪贴板/OCSR

- [ ] W2-A 绘图与对齐
- [ ] W2-B Ketcher
- [ ] W2-C 剪贴板
- [ ] W2-D OCSR

## Wave 3 · 公网与回流

- [ ] W3-A 云端状态
- [ ] W3-B 云端 UI
- [ ] W3-C 发布与补丁回流

## V1 基线锁定值（Lead 实测 2026-12-01）

| 套件 | 命令 | 基线 |
|---|---|---|
| JS 契约+审核 | `node --test tests/contracts tests/review` | 105 pass |
| UI 单元 | `node --test "tests/ui/*.test.mjs"` | 38 pass |
| Python | `python -m pytest tests/chemistry tests/skill tests/regression -q` | 143 pass |
| **合计** | | **286 pass / 0 fail / 0 skip** |
