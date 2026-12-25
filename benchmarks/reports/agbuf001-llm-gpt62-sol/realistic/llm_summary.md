# Live LLM Pipeline Ablation (`openai` / `gpt-6.2-sol`)

| Arm | Accuracy | Hallucination | Unit Error (Trap) | Trap Interception | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean E2E ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 0/3 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 8,597 | 5,027 | 13,665 | 20568.8 |
| `inline_json_objects` | 2/3 (66.7%) | 0/3 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 14,182 | 4,839 | 19,063 | 19854.2 |
| `agentbuf_ref` | 3/3 (100.0%) | 0/3 (0.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 432 | 0 | 491 | 2038.1 |

- **Prompt token reduction vs. CSV / JSON objects**: `94.975%` / `96.954%`
- **Total token reduction vs. CSV / JSON objects**: `96.407%` / `97.424%`
