# Publish Durability (`sync=True` vs `sync=False`) & `tmpfs` Benchmark

- **Host**: `Intel(R) Xeon(R) 6975P-C` · `Linux-7.0.0-1021-aws-x86_64-with-glibc2.43` · `CPython 3.14.3`
- **Dispatch**: `auto` (native installed: `True`) · rounds=`5` (warmup=`1`) · pinned_cpu=`0`
- **Filesystems**: `disk` (`ext4`), `tmpfs` (`tmpfs`)
- **Host stability**: `steal_pct=0.0%`, `loadavg=[1.015625, 0.43505859375, 0.1650390625]`

## Cold Startup & Import

| Probe | Median ms | p10 ms | p90 ms | IQR % |
| --- | ---: | ---: | ---: | ---: |
| `bare_python_no_pyc` | 8.467 | 8.440 | 8.663 | 0.98% |
| `import_agentbuf_no_pyc` | 28.404 | 28.265 | 28.592 | 0.48% |
| `import_agentbuf_pyc` | 28.364 | 28.243 | 28.534 | 0.47% |
| `import_and_preload_no_pyc` | 29.530 | 29.394 | 29.671 | 0.57% |

## Paired `publish()` Latency (`sync=True` vs `sync=False` vs `tmpfs`)

| Workload | Payload B / Ref B | Disk `sync=True` ms | Disk `sync=False` ms | `sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` Speedup | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mixed` 100,000 | 2,500,040 / 241 | 7.0850 | 6.1403 | 1.15x (13.3%) | 6.0846 | 1.16x | 5.9775 |
| `small` 100 | 1,740 / 216 | 0.4780 | 0.1902 | 2.51x (60.2%) | 0.1724 | 2.77x | 0.1734 |
| `small` 10,000 | 170,040 / 218 | 2.2513 | 1.9100 | 1.18x (15.2%) | 1.8851 | 1.19x | 1.8952 |
| `small` 100,000 | 1,700,040 / 219 | 6.1254 | 5.3229 | 1.15x (13.1%) | 5.2985 | 1.16x | 5.2298 |
| `small` 1,000,000 | 17,000,040 / 220 | 44.5084 | 41.0498 | 1.08x (7.8%) | 40.9363 | 1.09x | 41.0236 |
