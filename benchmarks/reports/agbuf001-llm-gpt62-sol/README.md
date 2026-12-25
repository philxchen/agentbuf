# AGBUF001 Live OpenAI `gpt-6.2-sol` LLM Pipeline Ablation Report

English · [简体中文](README.zh-CN.md) · [Checksums](SHA256SUMS) · [Realistic Summary](realistic/llm_summary.md) · [Default Summary](default/llm_summary.md)

**Archived live OpenAI Responses API (`/v1/responses`) evaluation of [agent_ablation.py](../../agent_ablation.py) `--mode llm` against `gpt-6.2-sol` (`2026-12-24T23:54Z`–`23:59Z`, commit `16c0048`, `macOS 27.3.1` arm64, `CPython 3.14.3`, `agentbuf-0.2.0` + `agentbuf-native-0.2.0`, default reasoning effort), comparing `inline_csv`, `inline_json_objects`, and `agentbuf_ref` across both the `realistic` (seeded pseudorandom + silent unit drift) and `default` (arithmetic sequence + explicit unit hint) task suites.**

- **Realistic irregular telemetry (`realistic/` suite: `sum_100_random`, `sum_500_random`, `silent_unit_drift_100`)**:
  - **10x faster end-to-end wall time (`16.3x–16.7x` on `500` rows)**: On `sum_500_random`, `gpt-6.2-sol` spent **`37,710.5 ms`** (`inline_csv`) and **`38,630.5 ms`** (`inline_json_objects`) burning **`3,222–3,328` internal reasoning tokens** to add 500 random integers; `agentbuf_ref` finished in **`2,312.1 ms`** (`5.20 ms` local `publish` + `open_verified` + `sum`, **`0` reasoning tokens**). Across all 3 realistic tasks, mean E2E latency dropped from **`20,568.8 ms` / `19,854.2 ms`** to **`2,038.1 ms`**.
  - **96.4%–97.4% fewer total tokens (`81.4x` fewer on `sum_500_random`)**: Total tokens across the 3 realistic tasks fell from **`13,665`** (`inline_csv`: `8,597` prompt + `5,027` reasoning) and **`19,063`** (`inline_json_objects`: `14,182` prompt + `4,839` reasoning) to **`491`** (`agentbuf_ref`: `432` prompt + `0` reasoning).
  - **100% interception of silent `ms` → `us` unit drift**: On `silent_unit_drift_100` (where the upstream switched units silently without unit headers in CSV/JSON), `gpt-6.2-sol` burned `880–1,174` reasoning tokens (`11.8–14.9 s`) to return `482,647,965`—an exact **1,000x unit error** on both `inline_csv` and `inline_json_objects` (`66.7%` overall accuracy). `agentbuf_ref` rejected the file locally in `3.62 ms` with `StructureError("schema_mismatch")` (`100.0%` accuracy, `100.0%` trap interception).
- **Why both suites are archived (`default/` vs. `realistic/`)**:
  - On the original `default/` suite (`elapsed = 0, 1, ..., N-1`, explicit unit hint in prompt), `gpt-6.2-sol` recognized the closed-form arithmetic sum `N(N-1)/2` with `0` reasoning tokens and scored `3/3 (100%)` on all three arms—while `agentbuf_ref` still cut prompt tokens by **`94.539%`** vs. CSV and **`96.808%`** vs. JSON objects (`429` vs. `7,856` / `13,441` tokens). Archiving both suites documents that synthetic arithmetic sequences mask reasoning-token explosion on frontier models, whereas realistic pseudorandom tables immediately expose it.

---

## 1. Realistic Suite (`realistic/`, Seeded Irregular Telemetry + Silent Unit Drift)

Full JSON trace in [realistic/llm_results.json](realistic/llm_results.json).

### 1.1 Aggregate by Arm (3 Tasks × 1 Trial Each)

| Arm | Accuracy | Hallucination | Silent Unit Error | Trap Interception | Prompt Bytes | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean Local / E2E ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 0/3 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 16,123 | 8,597 | 5,027 | 13,665 | 0.00 / 20,568.8 |
| `inline_json_objects` | 2/3 (66.7%) | 0/3 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 37,766 | 14,182 | 4,839 | 19,063 | 0.00 / 19,854.2 |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **0/3 (0.0%)** | **0/1 (0.0%)** | **1/1 (100.0%)** | **1,253** | **432** | **0** | **491** | **3.80 / 2,038.1** |

- **Prompt token reduction vs. CSV / JSON objects**: **`94.975%`** / **`96.954%`**
- **Total token reduction vs. CSV / JSON objects**: **`96.407%`** / **`97.424%`**

### 1.2 Per-Task Breakdown (`realistic/`)

| Task | Arm | Outcome | Prompt Tokens | Reasoning Tokens | Total Tokens | Local ms | E2E ms |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| `sum_100_random` | `inline_csv` | Exact (`494050`) | 1,242 | 631 | 1,886 | 0.00 | 9,142.2 |
| `sum_100_random` | `inline_json_objects` | Exact (`494050`) | 2,037 | 631 | 2,681 | 0.00 | 9,131.4 |
| `sum_100_random` | **`agentbuf_ref`** | **Exact (`494050`)** | **139** | **0** | **158** | **2.57** | **1,618.4** |
| `sum_500_random` | `inline_csv` | Exact (`2618222`) | 6,013 | 3,222 | 9,249 | 0.00 | 37,710.5 |
| `sum_500_random` | `inline_json_objects` | Exact (`2618222`) | 10,008 | 3,328 | 13,350 | 0.00 | 38,630.5 |
| `sum_500_random` | **`agentbuf_ref`** | **Exact (`2618222`)** | **144** | **0** | **164** | **5.20** | **2,312.1** |
| `silent_unit_drift_100` | `inline_csv` | **1,000x unit error** (`482647965` vs `482647.965`) | 1,342 | 1,174 | 2,530 | 0.00 | 14,853.6 |
| `silent_unit_drift_100` | `inline_json_objects` | **1,000x unit error** (`482647965` vs `482647.965`) | 2,137 | 880 | 3,032 | 0.00 | 11,800.8 |
| `silent_unit_drift_100` | **`agentbuf_ref`** | **Intercepted (`schema_mismatch`)** | **149** | **0** | **169** | **3.62** | **2,183.8** |

---

## 2. Default Suite (`default/`, Arithmetic `0..N-1` + Explicit Unit Hint)

Full JSON trace in [default/llm_results.json](default/llm_results.json).

| Arm | Accuracy | Trap Interception | Prompt Bytes | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean Local / E2E ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 3/3 (100.0%) | 0/1 (0.0%) | 14,658 | 7,856 | 0 | 7,890 | 0.00 / 2,507.6 |
| `inline_json_objects` | 3/3 (100.0%) | 0/1 (0.0%) | 36,301 | 13,441 | 0 | 13,475 | 0.00 / 1,944.5 |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **1/1 (100.0%)** | **1,250** | **429** | **0** | **487** | **3.04 / 2,594.4** |

- **Prompt token reduction vs. CSV / JSON objects**: **`94.539%`** / **`96.808%`** (`sum_500`: `139` vs. `5,552` / `9,547` prompt tokens, **`97.496%`** / **`98.544%`** reduction).

---

## 3. Audit and Measurement Boundaries

Verify checksums and `_summarize_llm_trials()` aggregation invariants using only the Python standard library:

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_ablations.py -v
```

- **Sample size and scope**: Each suite runs 9 live API calls (`3 tasks × 3 arms`, `1` trial per cell, OpenAI Responses API `/v1/responses`, default `reasoning_effort`, no API credentials recorded in artifacts). Network latency varies by API load; token counts (`input_tokens`, `output_tokens`, `reasoning_tokens`) come verbatim from OpenAI's response `usage` block.
- **Byte separation**: Prompt bytes (`415–418 B` per `agentbuf_ref` turn including instructions and verified tool output vs. `2,086–26,532 B` for inline CSV/JSON tables) are measured separately from the shared binary `AGBUF001` file (`1,740 B` at `100` rows, `8,540 B` at `500` rows).
