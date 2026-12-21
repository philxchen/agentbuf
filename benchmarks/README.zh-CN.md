# AgentBuf 性能基准总览

[English](README.md) · 简体中文

本目录包含现行 `AGBUF001` 规范线协议的基准测试驱动、纯标准库审计工具、主机抖动分析器以及已验证的报告归档（`reports/agbuf001-cross-format/`、`reports/agbuf001-ablation/` 与 `reports/agbuf001-linux-ci/`）。

## 最新基准（`AGBUF001` 规范线协议 + 精简 TCB）

- **[AGBUF001 跨格式报告](reports/agbuf001-cross-format/README.zh-CN.md)**（[汇总内存 CSV](reports/agbuf001-cross-format/combined-binary.csv)、[汇总交接 CSV](reports/agbuf001-cross-format/combined-handoff.csv)）：在 Apple M4 Pro（`macOS 27.3` arm64、CPython `3.14.3`、每格 10 轮）的隔离 wheel 环境中运行 [binary.py](binary.py) 与 [handoff.py](handoff.py)，验证固化后的 `AGBUF001` 40 字节固定头、5 键 `version: 1` 引用与最小 TCB。
  - **10 万行小整数内存测试**（打包 + 验收 + 单列 `elapsed` 求和）：AgentBuf 纯 Python 为 **`18.295 ms`**（载荷 `1,700,040 B` + 引用 `208 B`、峰值 RSS `62.8 MiB`），自动原生（`agentbuf-native`）为 **`9.489 ms`**（峰值 RSS `63.2 MiB`），快于 `struct`（`38.864 ms`）、Arrow IPC（`40.124 ms`）、Protobuf（`44.174 ms`）与 MessagePack（`71.321 ms`）。
  - **100 万行双进程文件交接**（进程启动至退出端到端）：AgentBuf 纯 Python 为 **`414.74 ms`**（文件 `17,000,040 B` + 管道引用 `222 B`、消费者 RSS `43.2 MiB`），自动原生为 **`310.47 ms`**（其中发布 `87.42 ms`、消费者 RSS `43.2 MiB`），快于 Arrow IPC（`660.95 ms`、`84.3 MiB` RSS）、MessagePack（`900.40 ms`、`197.5 MiB` RSS）、JSON 行数组（`1,067.96 ms`、`236.9 MiB` RSS）与 JSON 对象数组（`1,624.11 ms`、`384.6 MiB` RSS）。
- **[AGBUF001 Agent 与系统微基准消融报告](reports/agbuf001-ablation/README.zh-CN.md)**（[稳定性摘要](reports/agbuf001-ablation/stability.md)）：在 Apple M4 Pro（`macOS 27.3` arm64、CPython `3.14.3`、每格 5 轮 + 1 次预热）的隔离 wheel 环境中实测 [agent_ablation.py](agent_ablation.py)（纯 Python 与原生 `--mode offline`）与 [micro_ablation.py](micro_ablation.py)（`pure`、`auto`、`resident`）。
  - **上下文体积降幅与 24 组异常拦截率**：`10,000–1,000,000` 行下传递 `207–222 B` 的 AgentBuf `Reference` 相比 CSV 与 JSON 对象数组分别削减上下文负载 **`99.900%–99.999%`** 与 **`99.960%–100.000%`**；24 组对抗向量中 AgentBuf 拦截 **`24/24`（`100.0%`）**，而朴素内联 CSV 仅拦截 **`3/16`（`18.8%`）**、朴素内联 JSON 仅 **`2/16`（`12.5%`）**、朴素引用 JSON 仅 **`2/8`（`25.0%`）**。10 万行本地工具流水线（原生环境）下 `agentbuf_buffer` 为 **`4.750 ms`**、`agentbuf_file` 为 **`10.941 ms`**（对比 JSON 对象 `68.734 ms`、CSV `76.524 ms`）。
  - **`publish()` 与冷启动瓶颈拆解**：10 万行 `small`（`auto`，`3.0667 ms`）中编码占 **`49.5%`**（`1.5191 ms`）、SHA-256 占 **`17.9%`**（`0.5477 ms`）、`fchmod`+`fsync`+`close` 占 **`11.4%`**（`0.3493 ms`）、`os.link`+`unlink` 占 **`10.9%`**（`0.3347 ms`）、写入刷新占 **`6.1%`**（`0.1862 ms`），而纯 Python 下编码占比高达 **`94.1%`**（总计 `12.8851 ms`）；100 万行（`auto`，`22.7650 ms`）下编码与 SHA-256 合计占 **`90.6%`**（`67.6%` + `23.0%`，`fsync` 仅 `1.2%`）；100 行小文件（`0.5218 ms`）则由 POSIX 元数据（`59.4%` 硬链接 + `15.0%` `fsync` + `15.6%` 写入）主导。10 万行 `mixed` 下 C++23 `all_finite_doubles` 将浮点校验从 `3.0305 ms` 降至 **`0.0271 ms`**（**112×**）。冷启动双进程文件 IPC（`auto`，`100–100,000` 行）中启动+导入+管道帧占端到端 **`78.4%–98.0%`**（`66.97–83.636 ms` vs 常驻进程 **`1.098–13.905 ms`**，提速 **6.0×–61.0×**；100 万行 `159.667 ms` vs **`88.659 ms`**）。
- **[AGBUF001 Linux CI 报告（Run 50803247757）](reports/agbuf001-linux-ci/README.zh-CN.md)**（[汇总内存 CSV](reports/agbuf001-linux-ci/combined-binary.csv)、[汇总交接 CSV](reports/agbuf001-linux-ci/combined-handoff.csv)）：基于提交 `5013ecb` 在 `Linux 7.0.0-1024-azure`（`x86_64`、CPython `3.14.3`、Ubuntu `clang 21.1.8`）完成全部 3 组 CI 基准作业：
  - **Wheel 页缓存驻留与跨格式对比（`AMD EPYC 9V45 96-Core Processor`，每格 10 轮）**：`mincore` 实测 `17,000,040 B` 文件冷读前 **`0 / 4,151`** 个 4-KiB 页驻留（验收 `48.998 ms`）、热读前 **`4,151 / 4,151`** 页全量驻留（验收 `8.545 ms`）。10 万行小整数内存测试中 AgentBuf 纯 Python 耗时 **`20.499 ms`**、自动原生耗时 **`6.453 ms`**，快于 `struct`（`46.563 ms`）、Arrow IPC（`47.854 ms`）、Protobuf（`51.642 ms`）与 MessagePack（`79.836 ms`）；100 万行双进程文件交接中 AgentBuf 纯 Python 端到端耗时 **`636.75 ms`**、自动原生耗时 **`408.81 ms`**（发布 `215.40 ms`，`mmap` 单列扫描 `6.597 ms` vs 纯 Python `35.875 ms`），快于 MessagePack（`1,147.19 ms`）、Arrow IPC（`1,148.33 ms`）、JSON 行数组（`1,428.05 ms`）与 JSON 对象数组（`2,373.74 ms`）。
  - **Agent 与系统微基准消融（`Intel Xeon 6973P-C`，`taskset -c 0`）**：10 万行本地工具流水线（原生环境）下 `agentbuf_buffer` 为 **`7.976 ms`**、`agentbuf_file` 为 **`17.292 ms`**（对比 JSON 对象 `105.664 ms`、CSV `110.585 ms`）。Azure 虚拟盘 `fsync` 主导大批量 `publish()`（`auto` 10 万行占 `10.0220 ms` 的 **`70.1%`**，100 万行占 `144.6026 ms` 的 **`76.6%`**），且单进程 `82.91 ms` 冷启动导入使常驻文件 IPC 比冷启动快 **14.7×–238.5×**（`100–100,000` 行 `1.080–19.016 ms` vs `257.590–279.595 ms`）。

## 套件结构

| 组件 | 用途 |
| --- | --- |
| [binary.py](binary.py) 与 [compare.py](compare.py) | 内存跨格式基准（`agentbuf`、`struct`、`msgpack`、`protobuf`、`arrow`）与标准库审计对比工具 |
| [handoff.py](handoff.py)、[handoff_worker.py](handoff_worker.py) 与 [audit_handoff.py](audit_handoff.py) | 双进程管道与文件交接基准（`agentbuf`、`json_objects`、`json_rows`、`msgpack`、`arrow`）与标准库审计工具 |
| [release.py](release.py) 与 [audit_release.py](audit_release.py) | 已安装 wheel 的 `mincore` 冷/热页缓存驻留验收基准 |
| [agent_ablation.py](agent_ablation.py) | Agent 流程消融：2×2 上下文体积、24 项异常拦截率、本地工具延迟与可选 `--mode llm` 实测 |
| [micro_ablation.py](micro_ablation.py) | 系统微基准消融：编解码、SHA-256、`fsync`/`os.link`、冷热 `mmap`、常驻/冷启动 IPC 与并发扇出/流水线 |
| [audit_jitter.py](audit_jitter.py) | 主机稳定性遥测（`/proc/stat` steal%、绑核）、分位数/IQR 统计与配对漂移审计 |
| [reports/agbuf001-cross-format/](reports/agbuf001-cross-format/README.zh-CN.md) | 已归档的 `AGBUF001` 跨格式基准数据与 `SHA256SUMS` 清单 |
| [reports/agbuf001-ablation/](reports/agbuf001-ablation/README.zh-CN.md) | 已归档的 `AGBUF001` Agent 与系统微基准消融报告及 `SHA256SUMS` 清单 |
| [reports/agbuf001-linux-ci/](reports/agbuf001-linux-ci/README.zh-CN.md) | 已归档的 GitHub Actions Run `50803247757` Linux CI 基准报告及 `SHA256SUMS` 清单 |

## 审计与复现

仅使用 Python 标准库即可校验已归档的 `AGBUF001` 报告、SHA-256 清单、样本不变量、汇总中位数与基准驱动自测：

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/compare.py
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py --pooled
uv --no-cache run --no-project python -B benchmarks/audit_jitter.py --ablation-dir benchmarks/reports/agbuf001-ablation
uv --no-cache run --no-project python -B benchmarks/audit_release.py benchmarks/reports/agbuf001-linux-ci/wheel-residency
```

使用当前源码或已安装 wheel 复跑 `AGBUF001` 基准（输出目录放在 `.gitignore` 忽略的 `benchmarks/results/` 下）：

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/binary-agbuf001
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/binary-agbuf001

PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/handoff.py --cpu "Apple M4 Pro" --out benchmarks/results/handoff-agbuf001
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/handoff-agbuf001

PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/agent_ablation.py --mode offline --out benchmarks/results/agent-ablation
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/micro_ablation.py --out benchmarks/results/micro-ablation
```

如需复现与 [AGBUF001 跨格式报告](reports/agbuf001-cross-format/README.zh-CN.md) 一致的隔离安装包测量，先运行 `scripts/check_release.py` 构建纯标准库 wheel（可选再构建 `native/` wheel），安装到仓库外隔离虚拟环境后不设 `PYTHONPATH` 直接使用该虚拟环境的 Python 运行 [binary.py](binary.py)、[handoff.py](handoff.py) 或 [release.py](release.py)。

## 测量边界与口径说明

- 每个样本均启动独立子进程并按固定种子随机打乱每轮执行顺序（`binary.py` 在计时前先用 16 行预热；`handoff.py` 每对样本启动独立的生产者与消费者进程）。
- `binary.py` 排除解释器启动与模块导入时间，分阶段测量打包、验收、单列求和与全表展开；`handoff.py` 同时记录各阶段耗时以及从启动生产者到消费者退出的端到端 wall time。
- 仅 AgentBuf 走完整公共协议（`Reference` 不可变对象、防重复键与 BOM 校验、POSIX `dir_fd`/`O_NOFOLLOW`/`O_NONBLOCK` 路径防护、`0o400` + `fsync` + `os.link` 提交与 SHA-256 + 浮点有限性扫描）。对照组（`struct`、`msgpack`、`protobuf`、`arrow`、`json_rows`、`json_objects`）在基准适配器内对合成样本补做同等级范围/有限性/schema/摘要校验，并在计时外验证全部 20 组错误样本拒绝通过。
- 所有数据均未压缩；JSON 引用消息字节数（`~205–230 B`）与二进制载荷/文件字节数（`1,740 B–17,000,040 B`）分开统计。进程峰值 RSS（`ru_maxrss`）在 CSV/JSON 中统一换算为字节（macOS 为 `bytes`，Linux 为 `KiB * 1024`），报告表格换算为 `MiB`。除非显式配置凭据运行 `agent_ablation.py --mode llm`，否则未测量物理磁盘 I/O、网络传输与模型 Token 开销。
