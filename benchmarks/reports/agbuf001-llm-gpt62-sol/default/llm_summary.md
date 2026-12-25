# Live LLM Pipeline Ablation (`openai` / `gpt-6.2-sol`)

| Arm | Accuracy | Hallucination | Unit Error (Trap) | Trap Interception | Prompt Tokens | Reasoning Tokens | Total Tokens | Mean E2E ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 3/3 (100.0%) | 0/3 (0.0%) | 0/1 (0.0%) | 0/1 (0.0%) | 7,856 | 0 | 7,890 | 2507.6 |
| `inline_json_objects` | 3/3 (100.0%) | 0/3 (0.0%) | 0/1 (0.0%) | 0/1 (0.0%) | 13,441 | 0 | 13,475 | 1944.5 |
| `agentbuf_ref` | 3/3 (100.0%) | 0/3 (0.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 429 | 0 | 487 | 2594.4 |

- **Prompt token reduction vs. CSV / JSON objects**: `94.539%` / `96.808%`
- **Total token reduction vs. CSV / JSON objects**: `93.828%` / `96.386%`
