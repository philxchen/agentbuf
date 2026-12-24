# AGBUF001 Linux 发布持久性与 `tmpfs` 基准报告（Run `51600696894`）

[English](README.md) · 简体中文 · [校验清单](SHA256SUMS) · [运行环境](environment.txt)

**归档 GitHub Actions `Linux benchmarks`（`suite=durability`）工作流 Run [`51600696894`](https://github.com/philxchen/agentbuf/actions/runs/51600696894)（`2026-12-24T14:05:36Z`–`14:06:18Z`，提交 `8e964f0`）的实测产物，在 `pure`、`auto` 与 `resident` 三档调度模式下，同机配对对比本地 `ext4`（`/dev/mapper/cow-root`）与 `/dev/shm`（`tmpfs`）上的 `publish(..., sync=True)` 与 `publish(..., sync=False)`，并测量冷启动导入延迟。**

> [!NOTE]
> 本次 GitHub 托管 `ubuntu-latest` 作业被调度至 **AWS** 运行器（`Intel(R) Xeon(R) 6975P-C`、`Linux 7.0.0-1021-aws`、`x86_64`、`glibc 2.43`、4 vCPU、`pinned_cpu=0`、`steal_pct=0.0%`、CPython `3.14.3`）。三组运行（`pure/`、`auto/`、`resident/`）均在同一主机上顺序完成，使用提交 `8e964f0` 构建的 wheel（升版前元数据为 `0.1.0`）。由于此前 v0.1.0 归档（[agbuf001-linux-ci](../agbuf001-linux-ci/README.zh-CN.md)，Run `50803247757`）运行在 Azure 虚拟盘（`Intel Xeon 6973P-C`），不同云宿主机之间不做合并或直接差值归因；下文全部加速比均严格同机配对。

- **常规磁盘 `sync=False` 基本追平 `tmpfs`（`/dev/shm`）**：在 `pure`、`auto`、`resident` 三档模式及 `100` 至 `1,000,000` 行全区间上，`ext4` 启用 `sync=False` 后与 `/dev/shm`（`tmpfs`）差距仅在 `0.01–0.20 ms` 内，无需额外依赖内存盘即可拿到 `95%–100%` 的 `tmpfs` 吞吐。
- **小中批量 `fsync` 占比与尾延迟**：即便在较快的 AWS 本地/overlay `ext4` 上，`100` 行时 `fsync` 仍占 `publish()` 耗时的 **`60.2%–67.5%`** 并导致 `20.6%–30.8%` 的 IQR 抖动（关闭 `sync` 后收敛至 `0.9%–9.1%`）；`resident` 模式下 `10,000` 行占 **`32.7%`**，`100,000` 行占 **`13.5%–17.0%`**。
- **常驻预热 `resident` vs. 懒加载 `auto`（`10,000` 行）**：在 `NATIVE_THRESHOLD = 16,384` 以下，常驻 `preload()` 使 `small 10,000` 的 `publish(..., sync=False)` 快 **3.1×**（`0.6170 ms` vs `auto` `1.9100 ms` / `pure` `1.9134 ms`），热交接（`publish` + `open_verified` + 列求和）从 `2.6070 ms` 降至 **`0.8978 ms`**。
- **冷启动导入开销**：本机裸 Python（`bare_python_no_pyc`）为 `8.46–8.71 ms`，`import agentbuf` 为 `28.40–28.67 ms`（净导入开销约 `19.9 ms`，IQR `0.26%–0.48%`），`agentbuf.preload()` 仅增加约 `1.0 ms`（`29.39–29.53 ms`）。

---

## 1. 冷启动与模块导入探针（`import_rounds=9`，中位数 ms）

| 探针 | `pure` ms（IQR %） | `auto` ms（IQR %） | `resident` ms（IQR %） |
| --- | ---: | ---: | ---: |
| `bare_python_no_pyc` | 8.714 (2.50%) | 8.467 (0.98%) | 8.458 (0.93%) |
| `import_agentbuf_no_pyc` | 28.673 (0.26%) | 28.404 (0.48%) | 28.445 (0.40%) |
| `import_agentbuf_pyc` | 28.785 (0.41%) | 28.364 (0.47%) | 28.384 (0.27%) |
| `import_and_preload_no_pyc` | — | 29.530 (0.57%) | 29.386 (0.59%) |

---

## 2. 同机配对 `publish()` 延迟（`rounds=5`，`warmup_rounds=1`）

完整分阶段中位数、p90、IQR 与原始样本见 [resident/summary.md](resident/summary.md)、[auto/summary.md](auto/summary.md) 与 [pure/summary.md](pure/summary.md)。

### 2.1 `resident` 模式（`preload=True`，C++23 原生）

| 负载 | 载荷 B / 引用 B | 峰值 RSS MiB | 磁盘 `sync=True` ms（IQR %） | 磁盘 `sync=False` ms（IQR %） | `sync=False` 加速 | `tmpfs` `sync=True` ms | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` 100 | 1,740 / 216 | 25.50–25.59 | 0.4653 (30.82%) | **0.1707** (3.56%) | **2.73x (-63.3%)** | 0.1569 | 0.1544 |
| `small` 10,000 | 170,040 / 218 | 27.33–27.34 | 0.9173 (3.51%) | **0.6170** (6.93%) | **1.49x (-32.7%)** | 0.6032 | 0.5944 |
| `small` 100,000 | 1,700,040 / 219 | 44.00–44.19 | 4.7320 (3.31%) | **4.0914** (2.70%) | **1.16x (-13.5%)** | 4.1247 | 4.0297 |
| `mixed` 100,000 | 2,500,040 / 241 | 46.28–46.55 | 6.0230 (3.71%) | **5.0006** (2.16%) | **1.20x (-17.0%)** | 4.8956 | 4.8002 |
| `small` 1,000,000 | 17,000,040 / 220 | 209.75–209.81 | 43.5814 (1.93%) | **39.8619** (0.56%) | **1.09x (-8.5%)** | 39.9530 | 40.1426 |

### 2.2 `auto` 模式（超过 `16,384` 行懒加载原生）

| 负载 | 载荷 B / 引用 B | 峰值 RSS MiB | 磁盘 `sync=True` ms | 磁盘 `sync=False` ms | `sync=False` 加速 | `tmpfs` `sync=True` ms | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` 100 | 1,740 / 216 | 23.89–23.90 | 0.4780 | **0.1902** | **2.51x (-60.2%)** | 0.1724 | 0.1734 |
| `small` 10,000 | 170,040 / 218 | 25.52–25.55 | 2.2513 | **1.9100** | **1.18x (-15.2%)** | 1.8851 | 1.8952 |
| `small` 100,000 | 1,700,040 / 219 | 44.16–44.27 | 6.1254 | **5.3229** | **1.15x (-13.1%)** | 5.2985 | 5.2298 |
| `mixed` 100,000 | 2,500,040 / 241 | 46.29–46.58 | 7.0850 | **6.1403** | **1.15x (-13.3%)** | 6.0846 | 5.9775 |
| `small` 1,000,000 | 17,000,040 / 220 | 209.74–209.82 | 44.5084 | **41.0498** | **1.08x (-7.8%)** | 40.9363 | 41.0236 |

### 2.3 `pure` 模式（仅 Python 标准库）

| 负载 | 载荷 B / 引用 B | 峰值 RSS MiB | 磁盘 `sync=True` ms | 磁盘 `sync=False` ms | `sync=False` 加速 | `tmpfs` `sync=True` ms | `tmpfs` `sync=False` ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `small` 100 | 1,740 / 216 | 26.80 | 0.5756 | **0.1871** | **3.08x (-67.5%)** | 0.1735 | 0.1723 |
| `small` 10,000 | 170,040 / 218 | 26.80 | 2.3559 | **1.9134** | **1.23x (-18.8%)** | 1.8701 | 1.9155 |
| `small` 100,000 | 1,700,040 / 219 | 42.70–42.84 | 18.0433 | **16.9303** | **1.07x (-6.2%)** | 16.9045 | 16.8885 |
| `mixed` 100,000 | 2,500,040 / 241 | 44.97–45.08 | 34.5563 | **33.3343** | **1.04x (-3.5%)** | 33.2182 | 33.2472 |
| `small` 1,000,000 | 17,000,040 / 220 | 208.43–208.53 | 174.0922 | **166.6699** | **1.04x (-4.3%)** | 166.2498 | 166.7613 |

---

## 3. 审计复验与测量口径

仅使用 Python 标准库即可核验归档校验清单、主机元数据与 `summarize_durability()` 不变量：

```sh
uv --no-cache run --no-project python -B -m unittest benchmarks/test_durability.py -v
```

- **字节与内存口径**：JSON 引用消息字节（`216–241 B`）与二进制载荷/文件字节（`1,740 B–17,000,040 B`）分开统计。Linux 内核 `ru_maxrss` 单位为 `KiB`，在 `raw.json` 中已换算为字节（`KiB * 1024`），并在 `summary.json` 与上表中折算为 `MiB`（区别于 macOS 原始字节口径）；`1,000,000` 行约 `209 MiB` 的峰值 RSS 包含基准驱动在内存中持有的 Python 输入行 `list`。
- **持久性语义**：`sync=False` 仅省略排他 `os.link` 提交前的 `os.fsync(fd)`，完整保留 `0o600` → `0o400` 权限、排他硬链接发布与消费端全量 SHA-256 + 有限双精度校验（所有分组在 `disk`/`tmpfs` 与 `sync=True`/`False` 下产出完全一致的 `sha256` 摘要）。需要断电落盘持久性时请保持默认 `sync=True`。
- **路径卫生处理**：为满足发布路径卫生检查（`scripts/check_release.py`），[environment.txt](environment.txt) 中的运行器临时 wheel 路径前缀已统一改写为 `$RUNNER_TEMP/wheels/`。
