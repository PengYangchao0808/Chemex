# ChemEx V2 评测脚手架（Stage 3）

`benchmarks/eval_chemex.py` 是公开数据集与本地指标共用的可复现入口（`chemex/benchmarks/eval_chemex.py` 为同一快照，便于随 chemex 子仓提交）。

```powershell
.venv\Scripts\python.exe -X utf8 benchmarks\eval_chemex.py local --out docs\reports\chemex_v2_phase2_20261218\benchmark_results.json
.venv\Scripts\python.exe -X utf8 benchmarks\eval_chemex.py manifest --out docs\reports\chemex_v2_phase2_20261218\benchmark_download_manifest.json
.venv\Scripts\python.exe -X utf8 benchmarks\eval_chemex.py all --out-dir docs\reports\chemex_v2_phase2_20261218
# 有外部 gold/pred JSONL 后：
.venv\Scripts\python.exe -X utf8 benchmarks\eval_chemex.py score --gold gold.jsonl --pred pred.jsonl --out score.json
```

输入 JSONL 每行至少有 `reaction_id`（或 `label`）与 `time_h` / `temperature_c` / `yield_value` 中的字段；slot-level `(label, value)` 的 P/R/F1 由 `score` 计算。

公开数据状态（2026-12-18）：
- OpenChemIE 注释（HF `Ozymandias314/OpenChemIEData`）已下载：78 figures / 1007 detailed reactions / Reaxys 21 DOI×2679 reactions；现有文件没有 condition/yield 标签，因此该项报告为 `not_scored`，不捏造 P/R/F1。
- MERMaid-100（Zenodo 14917752）只有 DOI 清单/提取字典/prompts，不含 PDF；本次文件下载 Zenodo 返回 403/429。清单与 blocker 在 `benchmark_download_manifest.json`。
- 本地可复算的 W217 condition/yield P/R/F1、W440 HRMS 审计、5 篇全合成和 10 篇氧化腈指标在 `docs/reports/chemex_v2_phase2_20261218/benchmark_results.json` 与 `stage3_report.md`。