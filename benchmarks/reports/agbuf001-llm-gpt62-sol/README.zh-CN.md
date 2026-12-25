# AGBUF001 OpenAI `gpt-6.2-sol` 实时 LLM 闭环消融报告

[English](README.md) · 简体中文 · [校验清单](SHA256SUMS) · [真实随机套件摘要](realistic/llm_summary.md) · [默认套件摘要](default/llm_summary.md)

**归档 [agent_ablation.py](../../agent_ablation.py) `--mode llm` 通过 OpenAI Responses API（`/v1/responses`）调用 `gpt-6.2-sol`（`2026-12-24T23:54Z`–`23:59Z`，提交 `16c0048`，`macOS 27.3.1` arm64，`CPython 3.14.3`，`agentbuf-0.2.0` + `agentbuf-native-0.2.0`，默认 `reasoning_effort`）的实时对照数据，同时涵盖 `realistic`（固定种子非规律伪随机 + 静默单位漂移）与 `default`（等差数列 + 显式单位提示）两套任务。**

- **真实非规律随机数据（`realistic/`：`sum_100_random`、`sum_500_random`、`silent_unit_drift_100`）**：
  - **端到端提速 ~10×（500 行提速 `16.3×–16.7×`）**：在 `sum_500_random` 上，`gpt-6.2-sol` 硬算 500 个随机整数需要消耗 **`3,222–3,328` 个隐藏推理 token**，耗时高达 **`37,710.5 ms`**（`inline_csv`）与 **`38,630.5 ms`**（`inline_json_objects`）；而 `agentbuf_ref` 仅耗时 **`2,312.1 ms`**（其中本地 `publish` + `open_verified` + 求和仅 **`5.20 ms`**，**`0` 推理 token**）。三项均值从 **`20,568.8 ms` / `19,854.2 ms`** 降至 **`2,038.1 ms`**。
  - **总 Token 削减 `96.4%–97.4%`（500 行减少 `81.4×`）**：三项合计总 Token 从 **`13,665`**（`inline_csv`：`8,597` 输入 + `5,027` 推理）与 **`19,063`**（`inline_json_objects`：`14,182` 输入 + `4,839` 推理）降至 **`491`**（`agentbuf_ref`：`432` 输入 + `0` 推理）。
  - **100% 拦截静默 `ms` → `us` 单位漂移**：在 `silent_unit_drift_100`（上游静默改单位、CSV/JSON 线载荷无单位头）中，`gpt-6.2-sol` 花费 `880–1,174` 个推理 token 与 `11.8–14.9 s` 算出了精确放大 **1,000 倍** 的错误值 `482,647,965`（真值 `482,647.965 ms`，总准确率跌至 `66.7%`）；而 `agentbuf_ref` 在消费端 `open_verified()` 于 `3.62 ms` 内直接抛出 `StructureError("schema_mismatch")`（准确率 `100.0%`，陷阱拦截率 `100.0%`）。
- **同时归档 `default/` 与 `realistic/` 的方法论意义**：
  - 在原有 `default/` 套件（`elapsed = 0, 1, ..., N-1` 且 prompt 明文写明单位换算）中，强模型可直接套用闭式公式 `N(N-1)/2` 以 `0` 推理 token 拿满 `3/3`（此时 `agentbuf_ref` 仍削减 Prompt Tokens **`94.539%`** / **`96.808%`**：`429` vs `7,856` / `13,441`）。两套数据并列归档证明：合成等差样本会掩盖前沿推理模型的推理 token 爆炸问题，非规律随机数据立刻将其暴露出来。

---

## 1. 真实非规律随机套件（`realistic/`）

完整原始记录见 [realistic/llm_results.json](realistic/llm_results.json)。

### 1.1 按对照组汇总（3 任务 × 各 1 次实测）

| 对照组 | 准确率 | 幻觉率 | 静默单位错误率 | 陷阱拦截率 | Prompt Bytes | Prompt Tokens | Reasoning Tokens | Total Tokens | 本地 / 端到端均值 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 0/3 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 16,123 | 8,597 | 5,027 | 13,665 | 0.00 / 20,568.8 |
| `inline_json_objects` | 2/3 (66.7%) | 0/3 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 37,766 | 14,182 | 4,839 | 19,063 | 0.00 / 19,854.2 |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **0/3 (0.0%)** | **0/1 (0.0%)** | **1/1 (100.0%)** | **1,253** | **432** | **0** | **491** | **3.80 / 2,038.1** |

- **Prompt Token 降幅（vs CSV / JSON 对象）**：**`94.975%`** / **`96.954%`**
- **Total Token 降幅（vs CSV / JSON 对象）**：**`96.407%`** / **`97.424%`**

### 1.2 分任务明细（`realistic/`）

| 任务 | 对照组 | 判定结果 | Prompt Tokens | Reasoning Tokens | Total Tokens | 本地 ms | 端到端 ms |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| `sum_100_random` | `inline_csv` | 正确（`494050`） | 1,242 | 631 | 1,886 | 0.00 | 9,142.2 |
| `sum_100_random` | `inline_json_objects` | 正确（`494050`） | 2,037 | 631 | 2,681 | 0.00 | 9,131.4 |
| `sum_100_random` | **`agentbuf_ref`** | **正确（`494050`）** | **139** | **0** | **158** | **2.57** | **1,618.4** |
| `sum_500_random` | `inline_csv` | 正确（`2618222`） | 6,013 | 3,222 | 9,249 | 0.00 | 37,710.5 |
| `sum_500_random` | `inline_json_objects` | 正确（`2618222`） | 10,008 | 3,328 | 13,350 | 0.00 | 38,630.5 |
| `sum_500_random` | **`agentbuf_ref`** | **正确（`2618222`）** | **144** | **0** | **164** | **5.20** | **2,312.1** |
| `silent_unit_drift_100` | `inline_csv` | **1,000 倍单位错误**（`482647965` vs `482647.965`） | 1,342 | 1,174 | 2,530 | 0.00 | 14,853.6 |
| `silent_unit_drift_100` | `inline_json_objects` | **1,000 倍单位错误**（`482647965` vs `482647.965`） | 2,137 | 880 | 3,032 | 0.00 | 11,800.8 |
| `silent_unit_drift_100` | **`agentbuf_ref`** | **已拦截（`schema_mismatch`）** | **149** | **0** | **169** | **3.62** | **2,183.8** |

---

## 2. 默认等差套件（`default/`，`0..N-1` + 显式单位提示）

完整原始记录见 [default/llm_results.json](default/llm_results.json)。

| 对照组 | 准确率 | 陷阱拦截率 | Prompt Bytes | Prompt Tokens | Reasoning Tokens | Total Tokens | 本地 / 端到端均值 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 3/3 (100.0%) | 0/1 (0.0%) | 14,658 | 7,856 | 0 | 7,890 | 0.00 / 2,507.6 |
| `inline_json_objects` | 3/3 (100.0%) | 0/1 (0.0%) | 36,301 | 13,441 | 0 | 13,475 | 0.00 / 1,944.5 |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **1/1 (100.0%)** | **1,250** | **429** | **0** | **487** | **3.04 / 2,594.4** |

- **Prompt Token 降幅（vs CSV / JSON 对象）**：**`94.539%`** / **`96.808%`**（`sum_500`：`139` vs `5,552` / `9,547`，降幅 **`97.496%`** / **`98.544%`**）。

---

## 3. 审计复验与测量口径

仅使用 Python 标准库即可校验归档校验清单与 `_summarize_llm_trials()` 汇总不变量：

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_ablations.py -v
```

- **样本规模与口径**：每套任务发 9 次真实 API 请求（`3 任务 × 3 组`，每格 1 次，OpenAI Responses API `/v1/responses`，默认 `reasoning_effort`，归档文件不含任何凭据）。端到端延迟受实时 API 负载影响；全部 Token 计费口径（`input_tokens`、`output_tokens`、`reasoning_tokens`）直接取自 OpenAI 响应 `usage` 字段。
- **字节区分**：Prompt 字节（`agentbuf_ref` 每轮含指令与已验证工具摘要仅 `415–418 B`，内联 CSV/JSON 表为 `2,086–26,532 B`）与共享磁盘上的二进制 `AGBUF001` 文件大小（`100` 行 `1,740 B`、`500` 行 `8,540 B`）分开统计。
