<div align="center">

<img src="assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf：传引用，不传大表

**把庞大的数值表移出 Agent 上下文与 MCP 消息。**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](LICENSE)

[English](README.md) · 简体中文 · [线协议规范 (`AGBUF001`)](PROTOCOL.md) · [原生加速包](native/README.md) · [性能基准](benchmarks/README.zh-CN.md) · [验证与保障](verification/README.zh-CN.md) · [安全策略](SECURITY.md) · [双进程示例](examples/)

</div>

不要把几百甚至上百万行数值表（计时采样、传感器读数、遥测指标）直接塞进大模型 Prompt 或进程管道——改为只传递一条紧凑的 5 键 JSON `Reference`。接收工具以只读方式打开二进制 `AGBUF001` 表，依次核对预期字段、声明单位、推导字节长度、IEEE 754 浮点有限性与全量 SHA-256 摘要后，才允许读取第一行数据。

AgentBuf 是一个零第三方依赖的 Python 3.11+ 库（`dependencies = []`），提供规范线协议、可选的 C++23 加速包 `agentbuf-native` 与常驻 stdio MCP 服务。在 OpenAI `gpt-6.2-sol` 遥测闭环实测中（[实测报告](benchmarks/reports/agbuf001-llm-gpt62-sol/README.zh-CN.md)），引用方案总消耗仅 **491 token**（内联 CSV/JSON 为 **13,665–19,063**），500 行端到端耗时 **2.31 s**（对比 **37.71–38.63 s**），并在本地 **3.62 ms** 内拦截了全部静默 `ms` → `us` 单位不匹配。

```text
生产者工具 ──写入并提交──▶ 共享文件（AGBUF001：40 B 头 + 小端行，0o400，os.link）
      │
      └──~222 B JSON Reference──▶ Agent / MCP / 管道（原始数组不进 Prompt）
                                       │
                                       ▼
消费者工具 ◀──独立核验── expected_schema + 声明单位 + 字节长度 + SHA-256 + 浮点有限性
                                       │
                                       ▼
                              只读 mmap 惰性扫描（O(1) 内存）──▶ 只向模型返回摘要或 .code 错误码
```

## Before / After：同一任务，两种交接方式

任务：对 500 行随机遥测数据的 `elapsed`（`ms`）列求和（`sum_500_random`，预期结果 `2618222`）。

**Before — 在 Prompt 中内联 JSON 对象（`26,532 B` / 共 `13,350` token / `gpt-6.2-sol` 耗时 `38.63 s`）：**

```json
[
  {"ts_ns":1700000001,"op":208,"elapsed":7949,"ok":0},
  {"ts_ns":1700000008,"op":58,"elapsed":8093,"ok":0},
  {"ts_ns":1700000017,"op":209,"elapsed":8294,"ok":1}
]
```
`... 还有 497 行` → 模型烧掉 `3,328` 个隐藏推理 token 才算出 `2618222`。

**After — 在 Prompt 中传递 `agentbuf_ref`（本次运行引用仅 `209 B` / 共 `164` token / 端到端 `2.31 s`）：**

```json
{"version":1,"path":"runs/timing.bin","schema":[["ts_ns","q","ns"],["op","h","id"],["elapsed","i","ms"],["ok","b","flag"]],"rows":500,"sha256":"124915b9b037ef1c0b55012d09c25d6aed7912ed530bd9ceea5b1c7bfedd4b75"}
```

`生产者` → `JSON 引用` → `消费者打开共享文件，校验 SHA-256 与 Schema（5.20 ms）` → `2618222`。

> **原始数据去了哪里？** `Reference` 只负责把大表移出上下文；接收工具仍需从共享目录（`open_verified`）或独立字节通道（`read_buffer`）读取二进制 `AGBUF001` 载荷（本例为 `8,540 B`）。

## Agent 实测对比（`gpt-6.2-sol`）

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/llm-benchmark-dark.svg">
  <img alt="AgentBuf 与内联 CSV/JSON 在 OpenAI gpt-6.2-sol 上的对比" src="assets/llm-benchmark-light.svg">
</picture>

基于 OpenAI Responses API（`/v1/responses`，默认 `reasoning_effort`，commit `16c0048`）在 `realistic` 套件（`sum_100_random`、`sum_500_random` 与静默单位漂移 `silent_unit_drift_100`）上的实测结果：

| 对照组 | 准确率 | 静默 `ms`→`us` 漂移 | Prompt Tokens | Reasoning Tokens | Total Tokens | 端到端均值耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 静默错 1,000 倍 | 8,597 | 5,027 | 13,665 | 20.57 s |
| `inline_json_objects` | 2/3 (66.7%) | 静默错 1,000 倍 | 14,182 | 4,839 | 19,063 | 19.85 s |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **本地拦截（`schema_mismatch`）** | **432**（-95.0% / -97.0%） | **0** | **491**（**-96.4% / -97.4%**） | **2.04 s**（**9.7x–10.1x**） |

- **为什么必须测随机表**：在等差数列 `0..N-1`（`default` 套件）上，`gpt-6.2-sol` 会直接套用求和公式且 `0` 推理 token（即便如此 `agentbuf_ref` 仍减少 `94.5%–96.8%` Prompt token）；换成真实非规律随机数后，推理 token 暴涨与静默单位陷阱立刻暴露。
- **复现与审计**：完整数据与边界见 [agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.zh-CN.md) 与 [agent_ablation.py](benchmarks/agent_ablation.py)（`--mode offline` 无需 API Key 即可本地运行；`unittest benchmarks/test_ablations.py` 可核对所有归档汇总）。

## 快速上手

从 PyPI 安装（零第三方运行时依赖；如需可选 C++23 加速可同时安装 `agentbuf-native`）：

```sh
uv pip install agentbuf
# 可选 C++23 原生加速包：
uv pip install agentbuf agentbuf-native
```

### 1. 内存缓冲交接（`pack_rows` / `read_buffer`）

```python
from agentbuf import dump_ref, pack_rows, read_buffer

# 生产者
schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)  # 178 B JSON

# 消费者独立定义预期字段和单位
expected = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert batch[0][0] == 9007199254740993
    print(f"{len(batch)} rows, {sum(batch.column('ms'))} ms")
# 输出: 2 rows, 59 ms
```

### 2. 在 macOS 和 Linux 上共享文件（`publish` / `open_verified`）

当生产者和消费者共享本地目录时，消息通道只需传递一条 JSON 引用；每个消费者验收时仍会读取并校验完整文件。

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert sum(batch.column("ms")) == 59
```

调用方应独立指定可信 `root` 并提前建好父目录。`publish` 先写入 `0o600` 排他临时文件，切换为 `0o400`，在默认 `sync=True` 下调用 `fsync`，再通过 `os.link` 原子提交。在云盘上做同机临时交接时，可显式传入 `sync=False`（或把 `root` 放在 `/dev/shm` 等 `tmpfs` 上），同时保留 `0o400`、排他硬链接提交与消费端全量校验。目标已存在时抛出 `FileExistsError`，所有读者关闭 `Batch` 前请保持文件不变。

### 3. 双进程管道交接

将 [producer.py](examples/producer.py) 通过管道接到 [consumer.py](examples/consumer.py)。管道分别传送 `192 B`（2 行）与 `222 B`（100 万行，磁盘文件 `17,000,040 B`）：

```sh
root=$(mktemp -d) && mkdir "$root/batches" "$root/runs"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
# 输出: 1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
```

验收失败时消费者非零退出，只向 stderr 输出错误码或异常名。[test_handoff.py](tests/test_handoff.py) 覆盖了数据篡改、单位修改与行数不符等反例。

## 让 MCP 服务保持常驻预热

[mcp_server.py](examples/mcp_server.py) 是一个纯标准库常驻 Model Context Protocol (MCP) JSON-RPC 2.0 stdio 服务：启动时调用一次 `agentbuf.preload()`，在服务端独占工作区内暴露 5 个可组合工具（`collect_telemetry`、`filter_telemetry`、`summarize_telemetry`、`inspect_workspace`、`prune_workspace`）：

```json
{
  "mcpServers": {
    "agentbuf": {
      "command": "python3",
      "args": ["-B", "examples/mcp_server.py", "--no-sync", "--max-workspace-files", "32"]
    }
  }
}
```

典型调用闭环中，`collect_telemetry` 写出二进制表后只向模型返回 `238–242 B` 的 `Reference`（或同会话批句柄）；`filter_telemetry` 与 `summarize_telemetry` 接收该引用，执行完整 `open_verified()` 校验后只返回汇总结果。

在 Linux Azure `AMD EPYC 7763`（`native-nosync`，[agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.zh-CN.md)）上，常驻 MCP 服务消除了每次调用的 Python 启动与导入开销：

| 行数 | 冷启动双进程 MCP | 常驻 MCP (`mcp_server.py`) | 加速比 |
| ---: | ---: | ---: | ---: |
| 100 | 287.919 ms | 0.693 ms | **415.47x** |
| 10,000 | 290.068 ms | 3.370 ms | **86.07x**（中位数 85.87x） |
| 100,000 | 312.607 ms | 26.606 ms | **11.75x** |
| 1,000,000 | 540.916 ms | 252.750 ms | **2.14x** |

*（传入 `--root /path/to/workspace` 可跨会话保留文件，需要每文件 `fsync` 落盘时去掉 `--no-sync`；单次独立演示可运行 [mcp_tools.py](examples/mcp_tools.py) 并加 `--tamper-unit` 观察 `ms` → `us` 拦截。）*

## 百万行交接性能与内存

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/handoff-1m-dark.svg">
  <img alt="Apple M4 Pro 上 100 万行双进程交接延迟与消费者峰值 RSS" src="assets/handoff-1m-light.svg">
</picture>

下表汇总 4 列整数计时样本的实测对比（`Apple M4 Pro`、`macOS 27.3` arm64、`CPython 3.14.3`、每格 10 轮、未压缩载荷、开启完整验收）。完整数据集、Linux CI 结果、`mincore` 驻留校验、`sync=False` 与 `/dev/shm` 对比以及分阶段耗时拆解见 [agbuf001-cross-format](benchmarks/reports/agbuf001-cross-format/README.zh-CN.md) 与 [benchmarks/README.zh-CN.md](benchmarks/README.zh-CN.md)。

| 格式 | 运行时依赖 | 100 万行文件 / 引用大小 | 10 万行内存（打包+验收+求和） | 100 万行双进程交接 | 消费者 RSS（100 万行） | 内置结构、单位与 SHA-256 校验 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **AgentBuf（纯 Python）** | 仅 Python 标准库 | 17,000,040 B / 222 B | 18.295 ms | 414.74 ms | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、有限 `d`） |
| **AgentBuf（自动原生）** | 标准库 + 可选 C++23 | 17,000,040 B / 222 B | **9.489 ms** | **310.47 ms** | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、有限 `d`） |
| JSON 行数组 | Python 标准库 | 22,670,001 B / 222 B | — | 1,067.96 ms | 236.9 MiB | 需自行封装校验 |
| JSON 对象数组 | Python 标准库 | 51,670,001 B / 222 B | — | 1,624.11 ms | 384.6 MiB | 需自行封装校验 |
| MessagePack | 第三方包 | 11,848,005 B / 222 B | 71.321 ms | 900.40 ms | 197.5 MiB | 需自行封装校验 |
| Protobuf | 第三方包 + 代码生成 | 961,616 B + 208 B（10 万小整数） | 44.174 ms | — | 85.3 MiB（10 万内存） | 需自行封装校验 |
| Apache Arrow IPC | 第三方原生包（`pyarrow`） | 17,035,712 B / 222 B | 40.124 ms | 660.95 ms | 84.3 MiB | 需自行封装校验 |

**何时不适合使用 AgentBuf**：若一次只传几十行或以文本结论为主，直接用 JSON 更快（macOS 100 行交接为 `37.13 ms` vs `51.09 ms`）；若上下游已在运行 Arrow 或 NumPy 向量化计算，Arrow IPC 可免去 Python 逐行解包（macOS 100 万行单/双列求和 `0.176–0.201 ms` vs Python 循环 `54.369 ms`）；若需要变长字符串、可选字段或跨语言 RPC，建议选择 Protobuf。

## 协议格式、验收流水线与边界

JSON 引用固定只有 5 个键：`version`（`1`）、`path`（内存批次为 `null`，文件为相对 POSIX 路径）、`schema`（1 至 256 个 `(字段名, 类型码, 单位)` 三元组，外层与内层均只接受精确 `tuple` 或 `list`）、`rows` 与 `sha256`（64 位小写十六进制）。

| 类型码 | 数值类型 | 字节数 |
| --- | --- | ---: |
| `b`、`h`、`i`、`q` | 有符号二进制补码整数 | 1、2、4、8 |
| `d` | 有限 IEEE 754 `binary64` 浮点数 | 8 |

- **严格值域**：整数列只接受范围内的内置 `int`；`d` 列接受有限内置 `float` 或 `float(v) == v` 的 `int`。保留 `-0.0` 与非正规数（`5e-324`），输入输出两端均拒绝 `bool`、子类、`None`、`NaN` 与正负无穷。
- **9 步验收流水线**：`read_buffer` 与 `open_verified` 按固定顺序核对调用参数、`expected_schema`、`parse_ref`（拒绝 BOM、重复键与 `NaN`/`Infinity`）、`path` 匹配、`ref.schema == expected_schema`、推导字节数（`40 + rows * W`）、普通文件与大小、40 字节 `AGBUF001` 头，以及单遍分块 SHA-256 与浮点有限性（`IntegrityError("digest_mismatch")` 优先于 `ValueDomainError("nonfinite_double")`）。在对抗测试中，AgentBuf 拦截了 **24/24** 异常样本（朴素 CSV `3/16`，朴素 JSON `2/16`，朴素引用 JSON `2/8`）。
- **信任边界**：SHA-256 依据可信引用检测篡改，不验证发送方身份。若攻击者可同时替换文件与引用，需在带外鉴权，并在读者持有 `Batch` 期间保持文件不变。
- **默认上限与非目标**：内存批次默认 8 MiB（`pack_rows` / `read_buffer`），`parse_ref` 默认 128 KiB，`open_verified` 默认 256 MiB（大于 1 MiB 走只读 `mmap`）。核心非目标：变长字符串、嵌套对象、内置压缩、网络传输与带外鉴权。缺失值可通过显式标志列（如 `("score_valid", "b", "flag")`）表示。

## API 速查

| 接口 | 行为 |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | 单遍读取 `rows` 并返回 `(bytes, Reference)`，遇第一条超限记录即停止。 |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | 核对内置 `bytes` 与内存 `Reference`（`path=None`）或原始 JSON `str`/`bytes`；传普通 `dict` 抛出 `TypeError`。 |
| `publish(root, path, schema, rows, *, sync=True)` | 在 `root` 下流式写出 `0o400` 只读文件，默认 `sync=True` 时执行 `fsync`，并以 `os.link` 提交。 |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | 以 `O_DIRECTORY \| O_NOFOLLOW` 遍历目录、`O_RDONLY \| O_NOFOLLOW \| O_NONBLOCK` 打开并校验 `S_ISREG`，全部通过才返回 `Batch`。 |
| `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` | 在固定单个目录内只做 `unlink` 淘汰过期或超配额 `AGBUF001` 文件及超龄 `.agentbuf-*` 孤儿文件，不触发在读 `mmap` 的 `SIGBUS`。 |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | 在不可变引用与紧凑 UTF-8 JSON 间转换，解析时拒绝任意深度的重复键。 |
| `batch[i]` / `batch[start:stop]` | 返回单行元组或多行列表，支持负下标，拒绝 `bool`。 |
| `batch.column(name, *, start=None, stop=None)` | 按 O(1) 额外内存惰性产出单列标量。 |
| `batch.scan(columns=None, *, start=None, stop=None)` | 按字段原顺序惰性产出元组（`to_list(...)` 物化为列表）。 |
| `preload(*, required=False)` | 供常驻 worker 提前加载 `agentbuf-native`；缺失且 `required=True` 时抛出 `ImportError`。 |

建议用 `with` 管理 `Batch`。`agentbuf` 与 `agentbuf-native` 均内置 PEP 561 `py.typed`。所有协议错误均继承自 `AgentBufError`，并带有 [PROTOCOL.md](PROTOCOL.md) 封闭表中的 31 个 `.code` 之一。

## 测试、构建与供应链验签

- **纯标准库测试与 3 项资源边界检查**：
  ```sh
  PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
  ```
- **隔离 wheel 构建与可选 C++23 原生包构建**：
  ```sh
  uv run --no-project python -B scripts/check_release.py
  uv build --no-build-isolation --wheel --out-dir dist native
  ```
  安装 `agentbuf-native` 后，16,384 行及以下批次仍走纯 Python 以避免短进程 `dlopen` 开销；更大批次自动懒加载 `_native`，或由常驻 worker 调用 `agentbuf.preload()`。[CI](.github/workflows/ci.yml) 覆盖 macOS 与 Linux 上的 CPython 3.11–3.15。
- **形式化与差分验证**（[verification/README.zh-CN.md](verification/README.zh-CN.md)）：发布包零测试/求解器依赖；`verification/` 独立提供 Z3 SMT 模型证明（`formal_proofs.py`）、Hypothesis 纯 Python 与原生差分测试（`test_properties.py`）以及 ASan/UBSan + C++23 模糊测试（`run_sanitizers.py`、`fuzz_native.cpp`）。
- **供应链溯源**（[SECURITY.md](SECURITY.md)）：正式版本由 SSH 签名标签通过无长期密钥的 OIDC Trusted Publishing 发布，附带 PyPI PEP 740 Sigstore 证明（`uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.0-py3-none-any.whl`）与 GitHub SLSA Build Provenance（`gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf`）。

## 常见问题（FAQ）

**为什么不直接用 `pickle`、JSON 或 CSV？**
`pickle` 反序列化会执行任意代码。JSON 与 CSV 没有二进制宽度、单位校验与 SHA-256 绑定，100 万行时消费者 RSS 高达 `236.9–384.6 MiB`（AgentBuf 为 `43.2 MiB`）。

**如何表示缺失值或 `NaN`？**
`d` 列在编码与解码时都拒绝 `NaN` 和 `±Infinity`（`ValueDomainError`）。可增加有效性标志列（如 `("score_valid", "b", "flag")`），消费前过滤占位行。

**`open_verified` 如何防止路径穿越与命名管道阻塞？**
调用方独立传入可信 `root`。`open_verified` 在规范化前按 `/` 切分 `path`，拒绝空段、`.`、`..`、反斜杠、控制字符、孤立代理项与超过 255 字节的段，以 `O_DIRECTORY | O_NOFOLLOW` 逐级打开目录，再以 `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` 打开目标并校验 `S_ISREG`。

## 许可证

基于 [Apache License 2.0](LICENSE) 协议开源。· [更新日志](CHANGELOG.md)
