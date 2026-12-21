# AgentBuf 性能基准总览

[English](README.md) · 简体中文

本目录包含跨格式基准驱动、安装包与页缓存基准、纯标准库审计工具以及只读保留的各阶段性能归档（`m1` 至 `agbuf001-cross-format`）。

## 最新基准（`AGBUF001` 规范线协议 + 精简 TCB）

- **[AGBUF001 跨格式重跑报告](reports/agbuf001-cross-format/README.zh-CN.md)**（[汇总内存 CSV](reports/agbuf001-cross-format/combined-binary.csv)、[汇总交接 CSV](reports/agbuf001-cross-format/combined-handoff.csv)）：在 Apple M4 Pro（`macOS 27.3` arm64、CPython `3.14.3`、每格 10 轮）的隔离 wheel 环境中重跑 [binary.py](binary.py) 与 [handoff.py](handoff.py)，全面验证固化后的 `AGBUF001` 40 字节固定头、5 键 `version: 1` 引用与精简后的最小 TCB（已移除 `exec()`、全局布局缓存、`fast_json` 与 `make_ref`）。
  - **10 万行小整数内存测试**（打包 + 验收 + 单列 `elapsed` 求和）：AgentBuf 纯 Python 为 **`18.295 ms`**（载荷 `1,700,040 B` + 引用 `208 B`、峰值 RSS `62.8 MiB`），自动原生（`agentbuf-native`）为 **`9.489 ms`**（峰值 RSS `63.2 MiB`），快于 `struct`（`38.864 ms`）、Arrow IPC（`40.124 ms`）、Protobuf（`44.174 ms`）与 MessagePack（`71.321 ms`）。
  - **100 万行双进程文件交接**（进程启动至退出端到端）：AgentBuf 纯 Python 为 **`414.74 ms`**（文件 `17,000,040 B` + 管道引用 `222 B`、消费者 RSS `43.2 MiB`），自动原生为 **`310.47 ms`**（其中发布 `87.42 ms`、消费者 RSS `43.2 MiB`），快于 Arrow IPC（`660.95 ms`、`84.3 MiB` RSS）、MessagePack（`900.40 ms`、`197.5 MiB` RSS）、JSON 行数组（`1,067.96 ms`、`236.9 MiB` RSS）与 JSON 对象数组（`1,624.11 ms`、`384.6 MiB` RSS）。

## 归档索引

`reports/` 与 `baselines/` 下的历史 `ISRROW01` 归档均只读保留供纵向对比：

| 阶段 | 范围与内容 | 平台 / Python | 归档链接 |
| --- | --- | --- | --- |
| **AGBUF001 跨格式** | 40B 固定头 + 5 键 JSON 引用；纯 Python 与自动原生 vs. `struct`/JSON/MessagePack/Protobuf/Arrow IPC | Apple M4 Pro, CPython 3.14.3 | [agbuf001-cross-format](reports/agbuf001-cross-format/README.zh-CN.md) |
| **M5.2 跨格式** | 线协议固化前 `ISRROW01` 纯 Python 与自动原生跨格式矩阵 | Apple M4 Pro, CPython 3.14.3 | [m5.2-cross-format](reports/m5.2-cross-format/README.zh-CN.md) |
| **M5.2 三层调度** | `NATIVE_THRESHOLD = 16,384`、`preload()` 与 100 行冷/热调用（`ISRROW01`） | Apple M4 Pro, CPython 3.14.3 | [m5.2](reports/m5.2/README.zh-CN.md) |
| **M5.1 / M5.1 首调 / M5** | 独立 C++23 探针在 Linux AArch64 与 macOS arm64 的评估 | Linux AArch64 & Apple M4 Pro | [m5.1](reports/m5.1/README.zh-CN.md) · [m5.1-first-call](reports/m5.1-first-call/README.zh-CN.md) · [m5](reports/m5/README.md) |
| **M4.2 消融实验** | 逐模块纯 Python 优化消融对比（`ISRROW01`） | Apple M4 Pro, CPython 3.14.3 | [m4.2](reports/m4.2/README.md) |
| **M4 / M4.1 安装包基准** | 已安装 wheel 在 macOS 与 Linux 上的 `mincore` 冷/热页缓存对比 | macOS arm64 & Linux x86-64/AMD | [m4](reports/m4/README.md) · [m4.1](reports/m4.1/README.md) |
| **M3 双进程交接** | 首批双进程文件发布、验收与跨格式对比 | Apple M4 Pro, CPython 3.14.3 | [m3](reports/m3/README.md) |
| **M2 / M2.1 内存与文件** | 校验 `Struct` 整数打包优化与百万行文件补测 | Apple M4 Pro, CPython 3.14.3 | [m2.1](reports/m2.1/README.md) · [m2](reports/m2/README.md) |
| **M1 内存基线** | 初始未优化版本 `3b906d5` 的内存跨格式基线 | Apple M4 Pro, CPython 3.14.3 | [baselines/m1](baselines/m1/metadata.json) |

## 审计与复现

仅使用 Python 标准库即可校验全部已归档报告的 SHA-256 清单、样本不变量与汇总中位数：

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/compare.py
```

使用当前 `AGBUF001` 源码或已安装 wheel 复跑内存与双进程基准（输出目录放在 `.gitignore` 忽略的 `benchmarks/results/` 下；注意 `compare.py` 无参数用于核对 M1 历史基线，`compare.py <dir>` 按 M1 的 `ISRROW01` 字节口径做同比，而对 `AGBUF001` 新结果应使用 `compare.audit(...)` 或 `audit_handoff.py` 校验）：

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/binary-agbuf001
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/handoff.py --cpu "Apple M4 Pro" --out benchmarks/results/handoff-agbuf001
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/handoff-agbuf001
```

如需复现与 [AGBUF001 跨格式报告](reports/agbuf001-cross-format/README.zh-CN.md) 一致的隔离安装包测量，先运行 `scripts/check_release.py` 构建纯标准库 wheel（可选再构建 `native/` wheel），安装到仓库外隔离虚拟环境后不设 `PYTHONPATH` 直接使用该虚拟环境的 Python 运行 `benchmarks/binary.py`、`benchmarks/handoff.py` 或 `benchmarks/release.py`。

## M1 内存基线快照（`3b906d5`，历史 `ISRROW01` 口径）

2026-12-20 在 Apple M4 Pro（`macOS 27.3` arm64、CPython `3.14.3`）记录于 [baselines/m1/samples.csv](baselines/m1/samples.csv) 与 [baselines/m1/medians.csv](baselines/m1/medians.csv)（`150` 条逐次记录、`30` 组中位数；10 万行小整数中位数如下）：

| 实现 | 数据 B | 引用 B | 打包 ms | 验收 ms | 单列求和 ms | 验收至求和 ms | 打包至求和 ms | 追加展开 ms | 峰值 RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| AgentBuf（`3b906d5`） | 1,700,095 | 237 | 39.83 | 0.57 | 6.74 | 7.37 | 47.02 | 12.04 | 61.1 |
| struct | 1,700,000 | 235 | 34.39 | 0.54 | 2.30 | 2.88 | 37.19 | 4.43 | 67.0 |
| MessagePack | 1,184,805 | 236 | 32.84 | 32.25 | 1.56 | 33.81 | 66.66 | 0.15 | 61.5 |
| Protobuf | 961,616 | 236 | 37.36 | 3.58 | 0.97 | 4.54 | 41.77 | 5.89 | 85.1 |
| Arrow IPC | 1,700,576 | 234 | 36.82 | 0.58 | 0.038 | 0.62 | 37.45 | 4.06 | 109.6 |

## 测量边界与口径说明

- 每个样本均启动独立子进程并按固定种子随机打乱每轮执行顺序（`binary.py` 在计时前先用 16 行预热；`handoff.py` 每对样本启动独立的生产者与消费者进程）。
- `binary.py` 排除解释器启动与模块导入时间，分阶段测量打包、验收、单列求和与全表展开；`handoff.py` 同时记录各阶段耗时以及从启动生产者到消费者退出的端到端 wall time。
- 仅 AgentBuf 走完整公共协议（`Reference` 不可变对象、防重复键与 BOM 校验、POSIX `dir_fd`/`O_NOFOLLOW`/`O_NONBLOCK` 路径防护、`0o400` + `fsync` + `os.link` 提交与 SHA-256 + 浮点有限性扫描）。对照组（`struct`、`msgpack`、`protobuf`、`arrow`、`json_rows`、`json_objects`）在基准适配器内对合成样本补做同等级范围/有限性/schema/摘要校验，并在计时外验证全部 20 组错误样本拒绝通过。
- 所有数据均未压缩；JSON 引用消息字节数（`~205–230 B`）与二进制载荷/文件字节数（`1,740 B–17,000,040 B`）分开统计。进程峰值 RSS（`ru_maxrss`）在 CSV 中统一换算为字节（macOS 为 `bytes`，Linux 为 `KiB * 1024`），报告表格换算为 `MiB`。未测量物理磁盘 I/O、网络传输与模型 Token 开销。
