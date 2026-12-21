## Benchmark Stability & Paired Summary


### Micro-Ablation Stability (`Apple M4 Pro`, pinned_cpu=None)
- Warmup rounds: `1`, `/proc/stat` steal%: `{'stages': None, 'ipc': None, 'concurrency': None}`, max stage IQR: `28.13%`

| Kind | Rows | Pure Pack (ms) | Auto Pack (ms) | Resident Pack (ms) | Pure Read (ms) | Auto Read (ms) | Resident Read (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| small | 100000 | 11.8381 | 2.0116 | 2.2899 | 0.5778 | 0.5415 | 0.5705 |
| mixed | 100000 | 25.3268 | 2.4422 | 2.3427 | 3.9191 | 0.828 | 0.8226 |
- `agent-ablation-pure`: `native=False`, `warmup_rounds=1`, `steal_pct=None%`, `max_pipeline_iqr=62.71%`
- `agent-ablation-native`: `native=True`, `warmup_rounds=1`, `steal_pct=None%`, `max_pipeline_iqr=42.04%`

### Jitter Warnings (0)
- None (all monitored drift, IQR, and steal checks within thresholds).
