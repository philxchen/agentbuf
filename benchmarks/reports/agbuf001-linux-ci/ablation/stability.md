## Benchmark Stability & Paired Summary


### Micro-Ablation Stability (`Intel(R) Xeon(R) 6973P-C`, pinned_cpu=0)
- Warmup rounds: `1`, `/proc/stat` steal%: `{'stages': 0.0, 'ipc': 0.0, 'concurrency': 0.0}`, max stage IQR: `20.56%`

| Kind | Rows | Pure Pack (ms) | Auto Pack (ms) | Resident Pack (ms) | Pure Read (ms) | Auto Read (ms) | Resident Read (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| small | 100000 | 17.0768 | 4.7356 | 4.6051 | 0.9162 | 0.923 | 0.9139 |
| mixed | 100000 | 32.702 | 5.9748 | 5.8822 | 4.9371 | 1.4006 | 1.3962 |
- `agent-ablation-pure`: `native=False`, `warmup_rounds=1`, `steal_pct=0.0%`, `max_pipeline_iqr=1440.38%`
- `agent-ablation-native`: `native=True`, `warmup_rounds=1`, `steal_pct=0.0%`, `max_pipeline_iqr=22.67%`

### Jitter Warnings (0)
- None (all monitored drift, IQR, and steal checks within thresholds).
