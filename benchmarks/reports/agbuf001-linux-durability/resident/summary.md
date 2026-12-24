# Publish Durability (`sync=True` vs `sync=False`) & `tmpfs` Benchmark

- **Host**: `Intel(R) Xeon(R) 6975P-C` · `Linux-7.0.0-1021-aws-x86_64-with-glibc2.43` · `CPython 3.14.3`
- **Dispatch**: `resident` (native installed: `True`) · rounds=`5` (warmup=`1`) · pinned_cpu=`0`
- **Filesystems**: `disk` (`ext4`), `tmpfs` (`tmpfs`)
- **Host stability**: `steal_pct=0.0%`, `loadavg=[1.01025390625, 0.47265625, 0.1845703125]`

## Cold Startup & Import

| Probe | Median ms | p10 ms | p90 ms | IQR % |
| --- | ---: | ---: | ---: | ---: |
| `bare_python_no_pyc` | 8.458 | 8.396 | 8.544 | 0.93% |
| `import_agentbuf_no_pyc` | 28.445 | 28.294 | 28.618 | 0.40% |
| `import_agentbuf_pyc` | 28.384 | 28.327 | 28.459 | 0.27% |
| `import_and_preload_no_pyc` | 29.386 | 29.284 | 29.631 | 0.59% |

## Paired `publish()` Latency (`sync=True` vs `sync=False` vs `tmpfs`)

| Workload | Payload B / Ref B | Disk `sync=True` ms | Disk `sync=False` ms | `sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` Speedup | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mixed` 100,000 | 2,500,040 / 241 | 6.0230 | 5.0006 | 1.2x (17.0%) | 4.8956 | 1.23x | 4.8002 |
| `small` 100 | 1,740 / 216 | 0.4653 | 0.1707 | 2.73x (63.3%) | 0.1569 | 2.97x | 0.1544 |
| `small` 10,000 | 170,040 / 218 | 0.9173 | 0.6170 | 1.49x (32.7%) | 0.6032 | 1.52x | 0.5944 |
| `small` 100,000 | 1,700,040 / 219 | 4.7320 | 4.0914 | 1.16x (13.5%) | 4.1247 | 1.15x | 4.0297 |
| `small` 1,000,000 | 17,000,040 / 220 | 43.5814 | 39.8619 | 1.09x (8.5%) | 39.9530 | 1.09x | 40.1426 |
