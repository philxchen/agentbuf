# AGBUF001 Linux 常驻 stdio MCP 服务基准报告（Run `51618206358`）

[English](README.md) · 简体中文 · [校验清单](SHA256SUMS) · [运行环境](environment.txt)

**归档 GitHub Actions `Linux benchmarks`（`suite=mcp`）工作流 Run [`51618206358`](https://github.com/philxchen/agentbuf/actions/runs/51618206358)（`2026-12-24`，提交 `d2b6754`）在 Azure Linux 运行器（`AMD EPYC 7763 64-Core Processor`、`Linux 7.0.0-1024-azure`、`/dev/root ext4`、`CPython 3.14.3`、`taskset -c 0`、`steal_pct=0.0%`）上对 [examples/mcp_server.py](../../../examples/mcp_server.py) 执行真实 JSON-RPC 2.0 `collect_telemetry` + `summarize_telemetry` 双程交接的实测产物。**

- **常驻 stdio MCP vs. 冷启动双进程 MCP（`native-nosync`，`preload=True`，`sync=False`）**：保持 `examples/mcp_server.py` 常驻后，完整双工具 JSON-RPC 2.0 往返在 `100` 行提速 **`415.47×`**（`0.693 ms` vs `287.919 ms`），`10,000` 行提速 **`85.87×`**（`3.370 ms` vs `289.373 ms`），`100,000` 行提速 **`11.75×`**（`26.606 ms` vs `312.653 ms`），`1,000,000` 行提速 **`2.14×`**（`252.750 ms` vs `541.528 ms`）。
- **`100` 至 `1,000,000` 行控制面恒定字节**：共享二进制文件随行数从 `1,740 B` 线性增至 `17,000,040 B`，但 AgentBuf `Reference` 固定为 **`238–242 B`**，两轮完整 JSON-RPC 2.0 管道总流量固定为 **`1,163–1,194 B`**。
- **Azure 同机 `ext4` 上 `sync=False` 与 `agentbuf-native` 叠加收益**：常驻 MCP 下切换 `sync=True` → `sync=False`，`100` 行 `collect_telemetry` 耗时降 **`56.5%`**（`1.033 ms` → `0.449 ms`，双程快 `1.84×`），`10,000` 行降 **`27.2%`**（`2.913 ms` → `2.121 ms`）；启用 `agentbuf-native`（`native-nosync` vs `pure-nosync`）在 `10,000–1,000,000` 行再提速 **`2.06×–2.34×`**（100 万行 `252.750 ms` vs `592.121 ms`）。

---

## 1. 同机配对 MCP 双程延迟（`rounds=5`，`warmup_rounds=1`）

三组完整报告见 [native-nosync/summary.md](native-nosync/summary.md)、[native-sync/summary.md](native-sync/summary.md) 与 [pure-nosync/summary.md](pure-nosync/summary.md)。

| 行数 | 二进制载荷 B | 引用 B / 双程 RPC 线字节 B | `pure-nosync` 常驻 ms | `native-sync` 常驻 ms | `native-nosync` 常驻 ms（`collect` + `summarize`） | `native-nosync` 冷启动 2-Proc ms | 常驻加速比（`native-nosync`） |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1,740 | 238 / 1,163 | 0.764 | 1.278 | **0.693** (0.449 + 0.240) | 287.919 | **415.47x** |
| 10,000 | 170,040 | 240 / 1,180 | 6.952 | 4.590 | **3.370** (2.121 + 1.275) | 289.373 | **85.87x** |
| 100,000 | 1,700,040 | 241 / 1,187 | 60.553 | 28.717 | **26.606** (16.104 + 10.432) | 312.653 | **11.75x** |
| 1,000,000 | 17,000,040 | 242 / 1,194 | 592.121 | 270.913 | **252.750** (151.788 + 101.184) | 541.528 | **2.14x** |

---

## 2. 审计复验与测量口径

仅使用 Python 标准库即可校验归档清单与样本不变量：

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_mcp_handoff.py -v
```

- **受测 wheel**：在隔离的 `mcp-pure` 与 `mcp-native` 虚拟环境中安装的 `agentbuf-0.2.0-py3-none-any.whl` 与 `agentbuf_native-0.2.0-cp314-cp314-linux_x86_64.whl`（校验值见 [environment.txt](environment.txt)，路径前缀已按 `scripts/check_release.py` 规范统一为 `$RUNNER_TEMP/wheels/`）。
- **统计口径**：二进制载荷字节（`40 + 17 * rows`）、紧凑 JSON `Reference` 字节（`238–242 B`）与两轮完整 JSON-RPC 2.0 线字节（`1,163–1,194 B`）分开报告。`mcp_handoff.py` 测量含 `collect_telemetry` 数据生成与 `summarize_telemetry` `open_verified()` 聚合在内的端到端 wall time；单进程峰值 RSS 另见 [agbuf001-linux-ci](../agbuf001-linux-ci/README.zh-CN.md) 与 [agbuf001-linux-durability](../agbuf001-linux-durability/README.zh-CN.md)。
