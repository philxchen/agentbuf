# AgentBuf 性能基准总览

[![Protocol AGBUF001 v1](https://img.shields.io/badge/wire-AGBUF001%20v1-FF7A1A)](../PROTOCOL.md)
[![SHA256SUMS Audited](https://img.shields.io/badge/archives-SHA256SUMS%20verified-10B981)](reports/agbuf001-cross-format/SHA256SUMS)
[![Linux Benchmarks](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml)

[English](README.md) · 简体中文 · [返回 README](../README.zh-CN.md)

本目录存放现行 `AGBUF001` 规范线协议的基准测试驱动、标准库审计脚本、主机抖动诊断工具，以及 `reports/` 下的只读基准归档。

## 已归档报告

| 归档目录 | 主机与工具链 | 测量范围 | 核心实测数据 |
| --- | --- | --- | --- |
| [agbuf001-cross-format](reports/agbuf001-cross-format/README.zh-CN.md)（[内存 CSV](reports/agbuf001-cross-format/combined-binary.csv)、[交接 CSV](reports/agbuf001-cross-format/combined-handoff.csv)） | Apple M4 Pro，macOS 27.3 arm64，CPython 3.14.3（每格 10 轮） | 隔离纯 Python 与原生 wheel 环境中的内存基准（`binary.py`）与双进程文件交接（`handoff.py`） | 10 万小整数内存：纯 Python 18.295 ms，自动原生 9.489 ms（`struct` 38.864 ms，Arrow IPC 40.124 ms，Protobuf 44.174 ms，MessagePack 71.321 ms）。100 万行交接：纯 Python 414.74 ms，自动原生 310.47 ms（Arrow IPC 660.95 ms，MessagePack 900.40 ms，JSON 行 1,067.96 ms，JSON 对象 1,624.11 ms） |
| [agbuf001-ablation](reports/agbuf001-ablation/README.zh-CN.md)（[稳定性摘要](reports/agbuf001-ablation/stability.md)） | Apple M4 Pro，macOS 27.3 arm64，CPython 3.14.3（5 轮 + 1 次预热） | 上下文体积、24 项对抗拦截、本地工具延迟（`agent_ablation.py`）与系统阶段及并发微基准（`micro_ablation.py`） | 1 万–100 万行引用字节数比 CSV 少 99.900%–99.999%（比 JSON 对象少 99.960%–100.000%），对抗拦截 24/24（CSV 3/16，JSON 2/16，朴素引用 JSON 2/8）。原生 `all_finite_doubles` 将 10 万行 `mixed` 浮点校验从 `3.0305 ms` 降至 `0.0271 ms`（112 倍）；100–10 万行常驻进程比冷启动快 6.0x–61.0x |
| [agbuf001-linux-ci](reports/agbuf001-linux-ci/README.zh-CN.md)（[内存 CSV](reports/agbuf001-linux-ci/combined-binary.csv)、[交接 CSV](reports/agbuf001-linux-ci/combined-handoff.csv)） | Linux 7.0.0-1024-azure x86_64，CPython 3.14.3，Ubuntu clang 21.1.8（Run `50803247757`，提交 `5013ecb`） | Wheel `mincore` 页驻留与跨格式对比（`AMD EPYC 9V45`）；Agent 与系统消融（`Intel Xeon 6973P-C`，`taskset -c 0`） | `mincore` 实测冷读前 0/4,151 页驻留（验收 48.998 ms），热读前 4,151/4,151 页驻留（验收 8.545 ms）。EPYC 上 10 万小整数内存 20.499 ms（纯 Python）/ 6.453 ms（自动原生）；100 万行交接 636.75 ms（纯 Python）/ 408.81 ms（自动原生，`mmap` 单列扫描 6.597 ms）。Xeon 上 Azure 虚拟盘 `fsync` 占大批量 `publish()` 的 70.1%–76.6%，`82.91 ms` 冷启动导入使常驻进程快 14.7x–238.5x |
| [agbuf001-linux-durability](reports/agbuf001-linux-durability/README.zh-CN.md)（[resident 摘要](reports/agbuf001-linux-durability/resident/summary.md)、[SHA256SUMS](reports/agbuf001-linux-durability/SHA256SUMS)） | Linux 7.0.0-1021-aws x86_64，`Intel Xeon 6975P-C`，CPython 3.14.3（Run `51600696894`，提交 `8e964f0`，`steal_pct=0.0%`） | 同机配对对比 `ext4` 与 `/dev/shm`（`tmpfs`）上的 `publish(..., sync=True)` 与 `sync=False` 及冷启动导入探针（`pure` / `auto` / `resident`） | 磁盘 `sync=False` 在 100–100 万行与 `tmpfs` 差距仅 `0.01–0.20 ms`（`resident`：100 行快 2.73x / -63.3% 且 IQR 30.8% → 3.6%，1 万行快 1.49x / -32.7%，10 万行快 1.16x–1.20x）；1 万行上常驻 `resident` 比懒加载 `auto` 快 3.1x（`0.617 ms` vs `1.910 ms`）；`import agentbuf` 为 `28.40–28.67 ms`（`preload()` +`1.0 ms`） |
| [agbuf001-linux-mcp](reports/agbuf001-linux-mcp/README.zh-CN.md)（[native-nosync 摘要](reports/agbuf001-linux-mcp/native-nosync/summary.md)、[SHA256SUMS](reports/agbuf001-linux-mcp/SHA256SUMS)） | Linux 7.0.0-1024-azure x86_64，`AMD EPYC 7763`，CPython 3.14.3（Run `51618206358`，提交 `d2b6754`，`taskset -c 0`，`steal_pct=0.0%`） | 常驻 stdio MCP 服务（`examples/mcp_server.py`）vs. 冷启动双进程 MCP（`100–100 万行`，`pure-nosync` / `native-sync` / `native-nosync`） | 常驻 `native-nosync` 将双工具 JSON-RPC 2.0 往返在 100 行提速 **415.47x**（`0.693 ms` vs `287.919 ms`），1 万行 **85.87x**（`3.370 ms`），10 万行 **11.75x**（`26.606 ms`），100 万行 **2.14x**（`252.750 ms`），引用固定 `238–242 B`（RPC 线字节 `1,163–1,194 B`）；Azure `sync=False` 降 100 行 `collect` 56.5% |
| [agbuf001-llm-gpt62-sol](reports/agbuf001-llm-gpt62-sol/README.zh-CN.md)（[真实随机摘要](reports/agbuf001-llm-gpt62-sol/realistic/llm_summary.md)、[SHA256SUMS](reports/agbuf001-llm-gpt62-sol/SHA256SUMS)） | OpenAI Responses API（`/v1/responses`），`gpt-6.2-sol`（默认推理），macOS 27.3.1 arm64，CPython 3.14.3（提交 `16c0048`） | 实时 LLM 流水线消融（`inline_csv`、`inline_json_objects`、`agentbuf_ref`），覆盖 `realistic`（伪随机 + 静默单位漂移）与 `default` 两套任务 | `realistic` 非规律样本下：`agentbuf_ref` 削减总 Token **96.4%–97.4%**（`491` vs `13,665` CSV / `19,063` JSON，消掉 `4,839–5,027` 推理 token），端到端均值提速 **9.7x–10.1x**（`2.04 s` vs `19.85–20.57 s`，500 行提速 `16.3x–16.7x`），并 **100%** 拦截静默 `ms`→`us` 单位漂移（CSV/JSON 100% 静默错 1,000 倍） |

## 套件构成

| 组件 | 用途 |
| --- | --- |
| [binary.py](binary.py) 与 [compare.py](compare.py) | 内存跨格式基准（`agentbuf`、`struct`、`msgpack`、`protobuf`、`arrow`）与标准库审计对比工具 |
| [handoff.py](handoff.py)、[handoff_worker.py](handoff_worker.py) 与 [audit_handoff.py](audit_handoff.py) | 双进程管道与文件交接基准（`agentbuf`、`json_objects`、`json_rows`、`msgpack`、`arrow`）与标准库审计工具 |
| [release.py](release.py) 与 [audit_release.py](audit_release.py) | 已安装 wheel 的 `mincore` 冷/热页缓存驻留基准 |
| [agent_ablation.py](agent_ablation.py) | Agent 流程消融：2x2 上下文体积、24 项异常拦截率、本地工具延迟与可选 `--mode llm` 实测 |
| [micro_ablation.py](micro_ablation.py) | 系统微基准消融：编码、SHA-256、`fsync`/`os.link`、冷热 `mmap`、常驻/冷启动 IPC 与并发扇出 |
| [durability.py](durability.py) | 同机配对对比本地/云盘与 `tmpfs`（`/dev/shm`）上的 `publish(..., sync=True)` 与 `sync=False`，并测冷导入耗时 |
| [mcp_handoff.py](mcp_handoff.py) | 常驻 stdio MCP 服务（`examples/mcp_server.py`）与冷启动单次子进程在 100–1,000,000 行上的 JSON-RPC 2.0 端到端延迟对比 |
| [audit_jitter.py](audit_jitter.py) | 主机稳定性遥测（`/proc/stat` steal%、绑核）、分位数/IQR 统计与配对漂移审计 |

## 审计与复现

仅使用 Python 标准库即可校验归档清单、样本不变量、汇总中位数与驱动测试：

```sh
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
uv --no-cache run --no-project python -B benchmarks/compare.py
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py --pooled
uv --no-cache run --no-project python -B benchmarks/audit_jitter.py --ablation-dir benchmarks/reports/agbuf001-ablation
uv --no-cache run --no-project python -B benchmarks/audit_release.py benchmarks/reports/agbuf001-linux-ci/wheel-residency
```

将新测试结果写入受 `.gitignore` 忽略的 `benchmarks/results/`：

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/binary-agbuf001
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/binary-agbuf001

PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/handoff.py --cpu "Apple M4 Pro" --out benchmarks/results/handoff-agbuf001
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/handoff-agbuf001

PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/agent_ablation.py --mode offline --out benchmarks/results/agent-ablation
uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/micro_ablation.py --out benchmarks/results/micro-ablation
PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/durability.py --dispatch auto --out benchmarks/results/durability
PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/mcp_handoff.py --no-sync --out benchmarks/results/mcp-handoff
# 实时 OpenAI Responses API 闭环评测（需在环境变量中配置 OPENAI_API_KEY）：
PYTHONPATH=src uv --no-cache run --no-project --python 3.14.3 python -B benchmarks/agent_ablation.py --mode llm --provider openai --model gpt-6.2-sol --task-suite realistic --out benchmarks/results/llm-realistic
```

如需复现与 [agbuf001-cross-format](reports/agbuf001-cross-format/README.zh-CN.md) 一致的隔离安装包数据，先运行 `scripts/check_release.py` 构建纯标准库 wheel（可选再构建 `native/` wheel），安装到独立虚拟环境后不设 `PYTHONPATH` 直接使用该环境的 Python 运行 [binary.py](binary.py)、[handoff.py](handoff.py) 或 [release.py](release.py)。

## 测量边界

- 每次试验都启动独立子进程（`binary.py` 计时前先用 16 行预热；`handoff.py` 每对样本启动独立的生产者与消费者进程），各轮按固定种子打乱顺序。
- `binary.py` 排除解释器启动与模块导入开销，分开测量 `pack`、`verify`、`sum` 与 `expand`；`handoff.py` 同时记录分阶段耗时以及启动生产者到消费者退出的端到端 wall time。
- 仅 AgentBuf 执行完整公共协议（`Reference` 不可变对象、防重复键与 BOM 解析、POSIX `dir_fd`/`O_NOFOLLOW`/`O_NONBLOCK` 路径防护、`0o400` + `fsync` + `os.link` 提交与 SHA-256 + 浮点有限性扫描）。对照组适配器在合成样本上补做同等级 schema、值域、有限性与 SHA-256 校验，并在计时外验证 20 组错误样本拒收。
- 所有数据未压缩；引用字节数（`~205–230 B`）与载荷/文件字节数（`1,740 B–17,000,040 B`）分开统计。进程峰值 RSS（`ru_maxrss`）在 CSV/JSON 中统一换算为字节（macOS 为 `bytes`，Linux 为 `KiB * 1024`），Markdown 表格统一折算为 `MiB`。除非显式配置凭据运行 `agent_ablation.py --mode llm`，否则未测量物理磁盘 I/O、网络传输与模型 Token 开销。
