# AGBUF001 跨格式重跑性能基准（纯 Python 与 `agentbuf-native`）

[English](README.md) · 简体中文 · [校验清单](SHA256SUMS) · [汇总内存 CSV](combined-binary.csv) · [汇总交接 CSV](combined-handoff.csv)

**基于固化后的规范线协议 `AGBUF001`（`version: 1`、固定 40 字节头、5 键 JSON 引用、精简后的最小 TCB）重跑完整 [binary.py](../../binary.py) 与 [handoff.py](../../handoff.py) 跨格式矩阵，每组收集 10 轮独立子进程样本（每模式各跑首轮 5 次与复测 5 次）。**

- **10 万行小整数内存测试**（打包 + 验收 + 单列求和）：AgentBuf 纯 Python 为 **`18.295 ms`**，自动原生调度（`agentbuf-native`）为 **`9.489 ms`**，快于 `struct`（`38.864 ms`）、Arrow IPC（`40.124 ms`）、Protobuf（`44.174 ms`）与 MessagePack（`71.321 ms`）。
- **100 万行双进程文件交接**（进程启动至退出端到端）：AgentBuf 纯 Python 为 **`414.74 ms`**，自动原生调度为 **`310.47 ms`**（其中发布 `87.42 ms`），快于 Arrow IPC（`660.95 ms`）、MessagePack（`900.40 ms`）、JSON 行数组（`1,067.96 ms`）与 JSON 对象数组（`1,624.11 ms`）。

2026-12-21（上海）· Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · 对比依赖：`msgpack 1.2.4`、`protobuf 7.37.1`、`pyarrow 26.0.1`、`numpy 2.5.5`。所有适配器统一使用 5 键 `version: 1` JSON 引用格式（无 `ref_version`/`format`/`nbytes` 字段）。

## 1. 内存跨格式基准（`binary.py`）

分别在仅安装纯 Python wheel 的环境（[首轮](binary-pure/first/) / [复测](binary-pure/repeat/)）与同时安装 `agentbuf-native` 的环境（[首轮](binary-native/first/) / [复测](binary-native/repeat/)）各跑 10 轮。默认 `NATIVE_THRESHOLD = 16,384`：`<= 16,384` 行保持纯 Python，`> 16,384` 行自动懒加载 C++23 打包。下表其余四种格式数值取自 `native` 组 10 轮中位数（完整两套数据见 [combined-binary.csv](combined-binary.csv)）。

### 10 万行小整数分阶段耗时

| 实现 | 载荷 B | 引用 B | 打包 ms | 验收 ms | 求和 ms | 验收+求和 ms | 打包至求和 ms | 展开 ms | 峰值 RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf（纯 Python） | 1,700,040 | 208 | 12.456 | 0.571 | 5.280 | 5.860 | **18.295** | 5.195 | 62.8 |
| AgentBuf（自动原生） | 1,700,040 | 208 | 3.585 | 0.573 | 5.430 | 5.994 | **9.489** | 5.260 | 63.2 |
| `struct` | 1,700,000 | 208 | 35.940 | 0.555 | 2.352 | 2.924 | 38.864 | 4.903 | 67.2 |
| MessagePack | 1,184,805 | 208 | 34.603 | 34.961 | 1.735 | 36.682 | 71.321 | 0.216 | 61.7 |
| Protobuf | 961,616 | 208 | 39.436 | 3.665 | 1.043 | 4.707 | 44.174 | 6.065 | 85.3 |
| Arrow IPC | 1,700,576 | 208 | 39.452 | 0.638 | 0.052 | 0.689 | 40.124 | 4.502 | 109.9 |

### 不同规模与分布全流程耗时（打包至求和，ms）

| 负载 | AgentBuf（纯 Python） | AgentBuf（自动原生） | `struct` | MessagePack | Protobuf | Arrow IPC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 行小整数 | 0.101 | 0.092 | **0.067** | 0.103 | 0.088 | 0.232 |
| 1,000 行小整数 | 0.276 | **0.256** | 0.403 | 0.705 | 0.456 | 0.554 |
| 10,000 行小整数 | 2.001 | **1.910** | 3.895 | 7.388 | 4.693 | 5.008 |
| 100,000 行小整数 | 18.295 | **9.489** | 38.864 | 71.321 | 44.174 | 40.124 |
| 100,000 行混合浮点 | 35.439 | **13.821** | 45.315 | 79.352 | 50.882 | 44.997 |
| 100,000 行 64 位大整数 | 19.032 | **10.214** | 40.120 | 75.101 | 47.264 | 40.947 |

- 在 10 万行 `mixed`（加 1 列 `d` 浮点）下，AgentBuf 纯 Python 打包耗时 `26.308 ms`，自动原生降至 **`4.463 ms`**（含该进程首次懒加载原生扩展的 `dlopen` 开销）。
- 10 万行 `small`/`large` 载荷与引用合计 `1,700,248 B`，`mixed` 合计 `2,500,270 B`。

## 2. 双进程文件交接跨格式基准（`handoff.py`）

分别在纯 Python wheel 环境（[首轮](handoff-pure/first/) / [复测](handoff-pure/repeat/)）与 `agentbuf-native` 自动调度环境（[首轮](handoff-native/first/) / [复测](handoff-native/repeat/)）各跑 10 轮（每套 200 对独立进程）。下表其余四种格式数值取自 `native` 组 10 轮中位数（完整数据见 [combined-handoff.csv](combined-handoff.csv)）。

### 各规模端到端总耗时（进程启动至退出，ms）

| 实现 | 100 行 | 10,000 行 | 100,000 行 | 1,000,000 行 |
| --- | ---: | ---: | ---: | ---: |
| AgentBuf（纯 Python） | 52.04 | 55.28 | 94.20 | 414.74 |
| AgentBuf（自动原生） | 51.09 | 54.29 | **84.46** | **310.47** |
| JSON 对象数组 | **37.13** | 53.27 | 200.23 | 1,624.11 |
| JSON 行数组 | 37.76 | **47.22** | 141.89 | 1,067.96 |
| MessagePack | 39.07 | 47.81 | 126.72 | 900.40 |
| Arrow IPC | 210.46 | 215.94 | 254.71 | 660.95 |

### 100 万行分阶段耗时、字节体积与峰值进程 RSS

| 实现 | 文件体积 B | 管道引用 B | 发布 ms | 验收 ms | 单列求和 ms | 双列求和 ms | 端到端 ms | 生产者 RSS MiB | 消费者 RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf（纯 Python） | 17,000,040 | 222 | 192.73 | 11.88 | 54.312 | 105.985 | 414.74 | 26.9 | 43.2 |
| AgentBuf（自动原生） | 17,000,040 | 222 | **87.42** | 11.76 | 54.369 | 106.072 | **310.47** | 27.1 | 43.2 |
| JSON 对象数组 | 51,670,001 | 222 | 759.09 | 745.48 | 21.205 | 40.791 | 1,624.11 | 30.6 | 384.6 |
| JSON 行数组 | 22,670,001 | 222 | 482.63 | 474.15 | 17.078 | 34.816 | 1,067.96 | 27.6 | 236.9 |
| MessagePack | 11,848,005 | 222 | 439.65 | 347.27 | 16.694 | 33.160 | 900.40 | 27.5 | 197.5 |
| Arrow IPC | 17,035,712 | 222 | 447.10 | **6.46** | **0.201** | **0.176** | 660.95 | 70.9 | 84.3 |

- 在 100 万行规模下，AgentBuf 的只读 `mmap` 按列投影将消费者峰值 RSS 保持在 `43.2 MiB`，远低于 JSON 对象数组（`384.6 MiB`）、JSON 行数组（`236.9 MiB`）、MessagePack（`197.5 MiB`）与 Arrow IPC（`84.3 MiB`）。
- 测量条件为写入完成后立即读取，未控制操作系统页缓存；未测量物理磁盘 I/O、网络传输与模型 Token。

## 3. 与历史 `m5.2-cross-format` 的协议与 TCB 差异

- **线协议收敛**：由 `ISRROW01`（变长 `L` + 二进制内嵌 JSON schema，4 列 `BASE` 头部 `95 B`、6/7 键 `ref_version`/`format`/`nbytes` 引用 `237–264 B`）切换为 `AGBUF001`（固定 `40 B` 头部 `AGBUF001 + schema_sha256`、固定 5 键 `version: 1` 与 `path: str | null` 引用 `208–222 B`）。
- **TCB 收缩**：移除了 `exec()` 整数打包代码生成、全局 `id()`/值布局缓存、手写 `fast_json`、`make_ref` 绕过构造、`_schema_sequence` 子类兼容与 `default_budget` 捷径；保留 `agentbuf-native` 三层调度（`NATIVE_THRESHOLD = 16,384` / `preload()`）与 `Batch._unpack`。
- **RSS 单位说明**：CSV 以字节记录进程峰值 RSS（macOS 取 `ru_maxrss` 字节，Linux 为 `KiB * 1024`），报告表格换算为 `MiB`（`bytes / 1048576`）。未测量模型 Token 与物理磁盘/网络 I/O。

## 4. 审计复验

仅使用 Python 标准库即可校验全部 SHA-256 清单、`compare.py` 不变量、全部 400 对双进程交接记录与汇总中位数：

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

逐组直接校验单个系列：

```sh
for d in binary-pure/first binary-pure/repeat binary-native/first binary-native/repeat; do
  uv --no-cache run --no-project python -B -c "import sys; from pathlib import Path; sys.path.insert(0, 'benchmarks'); import compare; compare.audit(Path('benchmarks/reports/agbuf001-cross-format/$d'))"
done
for d in handoff-pure/first handoff-pure/repeat handoff-native/first handoff-native/repeat; do
  uv --no-cache run --no-project python -B benchmarks/audit_handoff.py "benchmarks/reports/agbuf001-cross-format/$d"
done
```
