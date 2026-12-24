# Publish Durability (`sync=True` vs `sync=False`) & `tmpfs` Benchmark

- **Host**: `Intel(R) Xeon(R) 6975P-C` · `Linux-7.0.0-1021-aws-x86_64-with-glibc2.43` · `CPython 3.14.3`
- **Dispatch**: `pure` (native installed: `False`) · rounds=`5` (warmup=`1`) · pinned_cpu=`0`
- **Filesystems**: `disk` (`ext4`), `tmpfs` (`tmpfs`)
- **Host stability**: `steal_pct=0.0%`, `loadavg=[1.02294921875, 0.39501953125, 0.1455078125]`

## Cold Startup & Import

| Probe | Median ms | p10 ms | p90 ms | IQR % |
| --- | ---: | ---: | ---: | ---: |
| `bare_python_no_pyc` | 8.714 | 8.448 | 8.804 | 2.50% |
| `import_agentbuf_no_pyc` | 28.673 | 28.600 | 28.863 | 0.26% |
| `import_agentbuf_pyc` | 28.785 | 28.577 | 28.883 | 0.41% |

## Paired `publish()` Latency (`sync=True` vs `sync=False` vs `tmpfs`)

| Workload | Payload B / Ref B | Disk `sync=True` ms | Disk `sync=False` ms | `sync=False` Speedup | `tmpfs` `sync=True` ms | `tmpfs` Speedup | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mixed` 100,000 | 2,500,040 / 241 | 34.5563 | 33.3343 | 1.04x (3.5%) | 33.2182 | 1.04x | 33.2472 |
| `small` 100 | 1,740 / 216 | 0.5756 | 0.1871 | 3.08x (67.5%) | 0.1735 | 3.32x | 0.1723 |
| `small` 10,000 | 170,040 / 218 | 2.3559 | 1.9134 | 1.23x (18.8%) | 1.8701 | 1.26x | 1.9155 |
| `small` 100,000 | 1,700,040 / 219 | 18.0433 | 16.9303 | 1.07x (6.2%) | 16.9045 | 1.07x | 16.8885 |
| `small` 1,000,000 | 17,000,040 / 220 | 174.0922 | 166.6699 | 1.04x (4.3%) | 166.2498 | 1.05x | 166.7613 |
