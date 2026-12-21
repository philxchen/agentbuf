# M5.2 跨格式性能重测（纯 Python 与 `agentbuf-native`）

[English](README.md) · 简体中文 · [校验清单](SHA256SUMS) · [内存合并数据](combined-binary.csv) · [双进程交接合并数据](combined-handoff.csv)

**在当前最新版（M5.2，`0.1.0rc2.dev0`，基线提交 `342d93e`）上使用未修改的 [binary.py](../../binary.py) 和 [handoff.py](../../handoff.py) 重新跑完所有跨格式矩阵，每组 2 轮共 10 次独立子进程采样。**

- **内存 10 万行小整数**（打包 + 验收 + 单列求和）：AgentBuf 纯 Python 从 M2.1 的 `21.31 ms` 降至 **`15.30 ms`**；安装可选包 `agentbuf-native`（自动调度）降至 **`9.34 ms`**，总耗时快于 `struct`（`38.02 ms`）、Arrow IPC（`38.62 ms`）、Protobuf（`42.67 ms`）和 MessagePack（`70.66 ms`）。
- **双进程百万行文件交接**（进程启动到退出端到端）：AgentBuf 纯 Python 从 M3 的 `492.14 ms` 降至 **`407.42 ms`**；`agentbuf-native` 自动调度降至 **`304.87 ms`**（`publish` 仅 `83.26 ms`），快于 Arrow IPC（`647.18 ms`）、MessagePack（`874.12 ms`）、JSON 行数组（`1,049.45 ms`）和 JSON 对象数组（`1,612.36 ms`）。

2026-12-21（上海） · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · 交流供电 · 依赖版本：`msgpack 1.2.4`、`protobuf 7.37.1`、`pyarrow 26.0.1`、`numpy 2.5.5`。测量使用同源码纯 Python wheel（采样时 SHA-256 `188343152e06101257755c5304f3fb84feec450a609af5b08305ed0d3a3fd010`）与 `agentbuf-native` wheel（`b72350fc0795601897448e374ba3fcd6245eefb531c71c4f4cf7bdcc42f64c70`）。

## 1. 内存跨格式基准（`binary.py`）

分别在仅安装纯 Python wheel 的环境（[首轮](binary-pure/first/) / [复测](binary-pure/repeat/)）与同时安装 `agentbuf-native` 的环境（[首轮](binary-native/first/) / [复测](binary-native/repeat/)）各跑 10 轮。安装 `agentbuf-native` 时按默认 `NATIVE_THRESHOLD = 16,384` 自动调度：`<= 16,384` 行保持纯 Python 避免短进程动态库加载开销，大于 `16,384` 行自动切换 C++23 打包。下表其余四种格式数值取自 `native` 组 10 轮中位数（与 `pure` 组同项差值在 `~1.5%` 以内，完整两套数据见 [combined-binary.csv](combined-binary.csv)）。

### 10 万行小整数分阶段对比

| 实现 | 表 B | 引用 B | 打包 ms | 验收 ms | 求和 ms | 验收至求和 ms | 打包至求和 ms | 追加展开 ms | 峰值 RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf（纯 Python） | 1,700,095 | 237 | 9.386 | 0.575 | 5.297 | 5.889 | **15.301** | 4.592 | 63.3 |
| AgentBuf（自动原生） | 1,700,095 | 237 | 3.519 | 0.592 | 5.218 | 5.817 | **9.343** | 4.823 | 63.9 |
| `struct` | 1,700,000 | 235 | 35.157 | 0.536 | 2.315 | 2.851 | 38.015 | 4.532 | 67.1 |
| MessagePack | 1,184,805 | 236 | 34.906 | 34.268 | 1.714 | 35.923 | 70.658 | 0.178 | 61.6 |
| Protobuf | 961,616 | 236 | 38.020 | 3.629 | 1.032 | 4.667 | 42.670 | 6.083 | 85.2 |
| Arrow IPC | 1,700,576 | 234 | 37.958 | 0.605 | 0.042 | 0.655 | 38.624 | 4.393 | 109.8 |

### 各规模与数据分布总耗时（打包至求和，ms）

| 负载 | AgentBuf（纯） | AgentBuf（自动原生） | `struct` | MessagePack | Protobuf | Arrow IPC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 行小整数 | 0.063 | 0.062 | **0.056** | 0.092 | 0.089 | 0.194 |
| 1,000 行小整数 | **0.184** | 0.191 | 0.404 | 0.679 | 0.431 | 0.550 |
| 10,000 行小整数 | **1.585** | 1.604 | 3.786 | 7.161 | 4.705 | 4.832 |
| 100,000 行小整数 | 15.301 | **9.343** | 38.015 | 70.658 | 42.670 | 38.624 |
| 100,000 行混合浮点 | 35.712 | **13.221** | 44.390 | 78.875 | 49.261 | 43.684 |
| 100,000 行大整数 | 16.011 | **9.576** | 39.199 | 73.752 | 45.189 | 39.965 |

- 在 `mixed`（加 1 列 `d` 浮点）10 万行下，AgentBuf 纯 Python 打包耗时 `26.470 ms`，自动原生降至 **`3.967 ms`**（该耗时已包含该进程内首次懒加载原生扩展的 `dlopen` 开销；若为常驻 worker 预调用 `agentbuf.preload()`，参考 [M5.2 报告](../m5.2/README.zh-CN.md) 10 万行 `mixed` 打包为 `3.337 ms`，`small` 为 `2.954 ms`）。
- 已有列式批次反复聚合时，Arrow IPC 的原生 `pc.sum` 消费阶段（`0.655 ms` 含校验）仍最快；当工作流包含从 Python 元组打包时，AgentBuf（含原生扩展）在 1,000 行至 100,000 行及混合浮点/大整数下总耗时最低。
- 载荷与引用总字节与历史一致：10 万行 `small` / `large` 为 `1,700,332 B`，`mixed` 为 `2,500,376 B`。

## 2. 双进程文件交接跨格式基准（`handoff.py`）

分别在纯 Python 环境（[首轮](handoff-pure/first/) / [复测](handoff-pure/repeat/)）与 `agentbuf-native` 自动调度环境（[首轮](handoff-native/first/) / [复测](handoff-native/repeat/)）各跑 10 轮（每套 200 对独立进程）。下表其余四种格式数值取自 `native` 组 10 轮中位数（完整数据见 [combined-handoff.csv](combined-handoff.csv)）。

### 全流程端到端耗时（进程启动至退出，ms）

| 实现 | 100 行 | 1 万行 | 10 万行 | 100 万行 |
| --- | ---: | ---: | ---: | ---: |
| AgentBuf（纯 Python） | 49.83 | 53.05 | 91.30 | 407.42 |
| AgentBuf（自动原生） | 48.14 | 53.08 | **81.43** | **304.87** |
| JSON 对象数组 | **31.80** | 48.71 | 190.28 | 1,612.36 |
| JSON 行数组 | 32.45 | 42.92 | 133.75 | 1,049.45 |
| MessagePack | 34.67 | **42.68** | 118.70 | 874.12 |
| Arrow IPC | 194.76 | 200.44 | 242.66 | 647.18 |

### 百万行分项耗时、字节数与双进程峰值 RSS

| 实现 | 文件 B | 引用 B | 发布 ms | 全量验收 ms | 单列 ms | 两列 ms | 端到端 ms | 生产者 RSS MiB | 消费者 RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf（纯 Python） | 17,000,095 | 264 | 189.01 | 12.59 | 53.890 | 105.544 | 407.42 | 27.3 | 43.3 |
| AgentBuf（自动原生） | 17,000,095 | 264 | **83.26** | 11.17 | 53.624 | 106.017 | **304.87** | 27.5 | 43.4 |
| JSON 对象数组 | 51,670,001 | 268 | 748.10 | 745.29 | 20.707 | 40.010 | 1,612.36 | 29.2 | 382.9 |
| JSON 行数组 | 22,670,001 | 265 | 474.74 | 465.71 | 16.632 | 33.788 | 1,049.45 | 26.1 | 235.2 |
| MessagePack | 11,848,005 | 263 | 431.94 | 340.40 | 16.608 | 32.357 | 874.12 | 26.4 | 196.5 |
| Arrow IPC | 17,035,712 | 261 | 440.70 | **6.40** | **0.197** | **0.178** | 647.18 | 70.8 | 84.2 |

- 100 行与 1 万行端到端耗时主要受 Python 进程启动与模块导入成本主导，JSON 行数组与 MessagePack 总耗时更低；从 10 万行开始，AgentBuf 无论纯 Python 还是自动原生均为全流程最快。
- 在百万行下，AgentBuf 消费者通过只读 `mmap` 逐行投影，消费者峰值 RSS 为 `43.3–43.4 MiB`（JSON 对象数组需在内存构造 Python 字典列表，峰值 RSS 达 `382.9 MiB`）。
- 两种交接均未清空页缓存（发布后立即读取），未测物理磁盘流量、网络传输或模型 Token。

## 3. 审计与复现

从仓库根目录运行标准库审计测试，可验证本归档全部校验和、`compare.py` 审计、1600 次双进程交接样本及合并中位数：

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

分别审计各分项存档：

```sh
for d in binary-pure/first binary-pure/repeat binary-native/first binary-native/repeat; do
  uv --no-cache run --no-project python -B benchmarks/compare.py "benchmarks/reports/m5.2-cross-format/$d"
done
for d in handoff-pure/first handoff-pure/repeat handoff-native/first handoff-native/repeat; do
  uv --no-cache run --no-project python -B benchmarks/audit_handoff.py "benchmarks/reports/m5.2-cross-format/$d"
done
```
