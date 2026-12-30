<div align="center">

<img src="assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf：传引用，不传大表

**让同机 Python 进程通过强校验 JSON 引用交接定长数值表，把原始数据移出 Agent 上下文与 MCP 消息。**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](pyproject.toml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](LICENSE)

[English](README.md) · 简体中文 · [线协议规范 (`AGBUF001`)](PROTOCOL.md) · [集成指南](docs/cookbook.md) · [原生加速包](native/README.md) · [性能基准](benchmarks/README.zh-CN.md) · [验证与保障](verification/README.zh-CN.md) · [安全策略](SECURITY.md)

</div>

AgentBuf 是一个零第三方依赖的 Python 3.11+ 库（`dependencies = []`），用于在 macOS 和 Linux 的共享本地目录间交接定长数值表（请求耗时、金融行情、传感器采样、评测指标），也可通过内存缓冲接口在任意 Python 3.11+ 平台交接。

生产者将只读小端二进制表（`AGBUF001`）写入共享目录，只传递一条紧凑的 5 键 JSON `Reference`。消费端按自己独立声明的 `expected_schema` 打开文件，在读取第 0 行前核对列名、类型、顺序、声明单位、推导字节长度、有限 IEEE 754 浮点与全量 SHA-256。另有可选 C++23 加速包 `agentbuf-native`，仓库 [examples/mcp_server.py](examples/mcp_server.py) 提供纯标准库常驻 stdio MCP 参考服务。

> 如果第一个工具已经知道下一步所需的摘要，直接返回摘要即可；如果两个工具运行在同一个 Python 进程内，直接传内存对象即可。

## 快速上手

从 PyPI 安装（无需模型或 API Key）：

```sh
python3 -m venv .venv
.venv/bin/pip install agentbuf
# 或使用 uv：uv pip install agentbuf
# 可选 C++23 原生加速包：pip install agentbuf agentbuf-native
```

### 1. macOS / Linux 共享文件交接（`publish` / `open_verified`）

本地一次跑通正常交接与声明单位不匹配拒绝：

```python
from tempfile import TemporaryDirectory
from agentbuf import StructureError, dump_ref, open_verified, publish

# 生产者写出 0o400 只读文件，传递紧凑 UTF-8 JSON 引用
schema = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))  # 189 B UTF-8 JSON bytes

    # 消费者独立提供可信 root 与 expected_schema
    expected = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert batch[0][0] == 9007199254740993
        print(f"{len(batch)} rows, {sum(batch.column('elapsed'))} ms")

    # 若上游把声明单位从 "ms" 改为 "us"，消费端在读取第 0 行前拒绝
    us_schema = (("id", "q", "index"), ("elapsed", "i", "us"), ("score", "d", "ratio"))
    bad_msg = dump_ref(publish(root, "demo_us.bin", us_schema, rows))
    try:
        open_verified(root, bad_msg, expected_schema=expected)
    except StructureError as exc:
        print(f"rejected: {exc.code}")
# Output:
# 2 rows, 59 ms
# rejected: schema_mismatch
```

发布前需先创建 `root` 下的父目录。生产与消费进程需共享挂载的 `root` 目录、具备读取 `0o400` 文件的权限（通常同 UID），且底层文件系统支持硬链接（`os.link`）。在高延迟云盘上执行同机临时交接时，可传 `sync=False`（或将 `root` 放在 `/dev/shm` 等 `tmpfs`），仍保留 `0o400`、排他硬链接提交与完整消费端校验。目标已存在时抛 `FileExistsError`；在所有读者关闭 `Batch` 前请保持文件不变。

### 2. 内存缓冲交接（`pack_rows` / `read_buffer`）

不依赖 POSIX 文件系统，适用于任意 Python 3.11+ 环境（含 Windows）或独立字节通道：

```python
from agentbuf import dump_ref, pack_rows, read_buffer

schema = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)  # 183 B UTF-8 JSON bytes（path 为 null）

expected = (("id", "q", "index"), ("elapsed", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert sum(batch.column("elapsed")) == 59
```

### 3. CLI 诊断与校验

安装 `agentbuf` 后，可直接在命令行检查 `AGBUF001` 文件头或执行完整 9 步校验：

```sh
python -m agentbuf inspect /path/to/demo.bin --ref /path/to/ref.json
python -m agentbuf verify /path/to/root /path/to/ref.json \
  --schema '[["id","q","index"],["elapsed","i","ms"],["score","d","ratio"]]'
```

### 4. 双进程管道与常驻 stdio MCP 参考服务（仅源码仓库提供）

多进程与 MCP 演示脚本位于仓库的 [examples/](examples/) 目录中：

- **双进程管道交接**（[examples/producer.py](examples/producer.py) | [examples/consumer.py](examples/consumer.py)）：管道中仅传输 `222 B` JSON 引用，`17,000,040 B` 二进制表留在共享目录（无需 API Key）：
  ```sh
  root=$(mktemp -d) && mkdir "$root/batches" "$root/runs"
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
    PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
  # Output: 1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
  ```
- **常驻 stdio MCP 参考服务**（[examples/mcp_server.py](examples/mcp_server.py)）：纯标准库 JSON-RPC 2.0 服务，在服务端托管的本地工作区暴露 `collect_telemetry`、`filter_telemetry`、`summarize_telemetry`、`inspect_workspace`、`prune_workspace`（请使用已安装 `agentbuf` 的 Python 解释器绝对路径）：
  ```json
  {
    "mcpServers": {
      "agentbuf": {
        "command": "/absolute/path/to/.venv/bin/python",
        "args": ["-B", "/absolute/path/to/agentbuf/examples/mcp_server.py", "--no-sync", "--max-workspace-files", "32"]
      }
    }
  }
  ```
  传 `--root /path/to/workspace` 可跨会话保留文件；需要逐文件 `fsync` 落盘时去掉 `--no-sync`。单次独立演示（含模拟上游 `ms` → `us` 契约拒绝）可运行 `examples/mcp_tools.py --rows 10000` 与 `examples/mcp_tools.py --rows 10000 --tamper-unit`。

## 工作流程：`collect → filter → summarize`

当上游工具先采完原始耗时、之后用户或模型才决定筛选条件（例如「只保留成功且耗时 `>= 250 ms` 的请求，再计算均值」）时，大模型只负责调度下一步调用哪个工具，真正打开本地二进制表并做筛选、切片、统计的是下游 Python 工具。下面用请求耗时演示这一模式（[examples/mcp_server.py](examples/mcp_server.py)）；`agentbuf` 核心库本身与业务无关，任何定长数值表都可以按同样方式交接。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/workflow-dark.svg">
  <img alt="AgentBuf 控制面与数据面分离工作流程：采集、筛选与汇总" src="assets/workflow-light.svg">
</picture>

该流程实际交换的控制面消息（二进制表留在本地共享目录：第 1 步 `170,040 B`，第 2 步 `42,540 B`）：

- **第 1 步（`218 B` 引用）**：`{"version":1,"path":"runs/run1.bin","schema":[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]],"rows":10000,"sha256":"86b117adac020eb393160c5ace1cef90b45f7db1e3b0371003bf8a5b751de968"}`
- **第 2 步（`225 B` 派生引用）**：`{"version":1,"path":"runs/run1_slow_ok.bin","schema":[["utc","q","unix_s"],["count","i","items"],["elapsed","i","ms"],["ok","b","bool"]],"rows":2500,"sha256":"ca6488a504010f878af559bfd16ead4144364f122053cbb4d8208c4ac27974f1"}`
- **第 3 步（返回给模型的最终摘要）**：`{"rows":2500,"selected_rows":2500,"total_elapsed_ms":937500,"mean_elapsed_ms":375.0,"min_elapsed_ms":251,"max_elapsed_ms":499,"ok_count":2500,"ok_rate":1.0,"sha256_prefix":"ca6488a504010f87"}`

*（模型实际看到什么取决于具体宿主和工作流；AgentBuf 将原始行保留在本地二进制文件而非工具返回载荷中。）*

## 为什么不直接传个临时文件路径？

自己写临时 JSON 文件并加上接收端校验同样能解决需求。AgentBuf 只是把这套本地交接封装成一个精简、可复用的 Fail-Closed 契约：

- **拦截上下游工具演进导致的声明字段与单位错配**：比如上游采集工具调整了列序、整型宽度，或把 `elapsed` 的声明单位从 `"ms"` 改为 `"us"`，而下游筛选工具（`min_elapsed_ms=250`）仍按 `"ms"` 预期。每个 AgentBuf 消费端独立声明 `expected_schema`，不匹配时在读取第 0 行前直接拒绝（`schema_mismatch`：`column 'elapsed' mismatch (unit expected 'ms', got 'us')`）。*（协议校验的是生产者声明的 schema 与单位；若上游只改数值、单位标签仍写 `"ms"`，协议无法反推物理量纲。）*
- **拦截半截写入、字节损坏与 `NaN` 污染**：`publish` 先写 `0o600` 排他临时文件、切为 `0o400`、`fsync`（默认 `sync=True`），再以排他 `os.link` 提交（不覆盖已有目标）；消费端在每次打开时校验推导字节长度（`40 + rows * W`）、40 字节 `AGBUF001` 头、有限 IEEE 754 `binary64` 与全量 SHA-256（大于 1 MiB 的文件在扫描后走只读 `mmap`）。
- **拦截路径穿越、FIFO 阻塞与并发清理 `SIGBUS`**：调用方独立传入可信 `root`；`open_verified` 以 `O_DIRECTORY | O_NOFOLLOW` 遍历目录、`O_RDONLY | O_NOFOLLOW | O_NONBLOCK` 打开并校验 `S_ISREG`；`prune` 在固定 `dir_fd` 内只做 `unlink` 淘汰，不原地截断在读 `mmap` 文件。

### 把自己的两个工具接进来（5 步所有权清单）

1. 由部署方或宿主进程创建并管理可信本地目录 `root`（绝不由模型输出决定 `root`）。
2. 工具 A 调用 `publish(root, rel_path, schema, rows)`，返回 `dump_ref(ref).decode("utf-8")`（或原始 `bytes`），不返回原始行。
3. 编排层将该 `Reference` 传给工具 B，不让模型拼写路径或改写 schema、摘要字段。
4. 工具 B 独立声明自己的 `expected_schema`，通过 `with open_verified(root, ref, expected_schema=...)` 打开，只返回新的派生引用或最终摘要。
5. 由部署方在所有下游任务完成后，通过会话临时目录或 `prune(root, ...)` 统一回收过期或超配额文件。

`FastMCP`、`PydanticAI`/`LangGraph`、可观测性封装与排障手册见 [docs/cookbook.md](docs/cookbook.md)（另提供面向 AI 编程助手的 [llms.txt](llms.txt) 与 [skills/agentbuf-integration/SKILL.md](skills/agentbuf-integration/SKILL.md)）。

## 何时不适合使用 AgentBuf

- 上游工具已经能给出下游所需的摘要：直接返回摘要，无需交接原始行。
- 两个工具在同一 Python 进程内：直接传递内存对象。
- 在我们的 macOS 100 行双进程基准中，纯 JSON 更快（`37.13 ms` vs `51.09 ms`）；小表或纯文本结论直接用 JSON 更简单。
- 百万级向量化列计算：若上下游已在运行 Arrow / NumPy / DuckDB，直接使用 Arrow IPC 或 Parquet 可免去 Python 逐行循环（macOS 100 万行 Arrow 列求和为 `0.176–0.201 ms` vs Python `sum()` `54.369 ms`）。
- 需要变长字符串、嵌套对象或跨语言 RPC：使用 Protobuf 或 JSON。
- 跨主机无共享目录或原生 Windows 文件交接：`open_verified` 依赖同机 POSIX 文件系统；请通过独立字节通道传输 `AGBUF001` 字节串并用 `read_buffer` 验收。

## 性能基准与边界

所有归档报告均附带原始采样数据、主机环境说明、`SHA256SUMS` 与纯标准库审计测试（`unittest discover -s benchmarks`）。引用字节数、二进制文件/载荷字节数与进程峰值 RSS（`MiB`）始终分开列示。

### 100 万行双进程文件交接（`Apple M4 Pro`）

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/handoff-1m-dark.svg">
  <img alt="Apple M4 Pro 上 100 万行双进程交接延迟与消费者峰值 RSS" src="assets/handoff-1m-light.svg">
</picture>

4 列整数计时样本实测（`Apple M4 Pro`、`macOS 27.3` arm64、`CPython 3.14.3`、每格 10 轮、未压缩载荷、开启完整消费端验收；分阶段拆解、Linux CI 与 `mincore` 页驻留检查见 [agbuf001-cross-format](benchmarks/reports/agbuf001-cross-format/README.zh-CN.md) 与 [benchmarks/README.zh-CN.md](benchmarks/README.zh-CN.md)）：

| 格式 | 运行时依赖 | 100 万行文件 / 管道引用 | 10 万行内存（打包+验收+求和） | 100 万行双进程交接 | 消费者峰值 RSS（100 万行） | 内置结构、单位与 SHA-256 校验 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **AgentBuf（纯 Python）** | 仅 Python 标准库 | 17,000,040 B / 222 B | 18.295 ms | 414.74 ms | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、有限 `d`） |
| **AgentBuf（自动原生）** | 标准库 + 可选 C++23 | 17,000,040 B / 222 B | **9.489 ms** | **310.47 ms** | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、有限 `d`） |
| JSON 行数组 | Python 标准库 | 22,670,001 B / 222 B | — | 1,067.96 ms | 236.9 MiB | 需自行封装校验 |
| JSON 对象数组 | Python 标准库 | 51,670,001 B / 222 B | — | 1,624.11 ms | 384.6 MiB | 需自行封装校验 |
| MessagePack | 第三方包 | 11,848,005 B / 222 B | 71.321 ms | 900.40 ms | 197.5 MiB | 需自行封装校验 |
| Protobuf | 第三方包 + 代码生成 | 961,616 B + 208 B（10 万小整数） | 44.174 ms | — | 85.3 MiB（10 万内存） | 需自行封装校验 |
| Apache Arrow IPC | 第三方原生包（`pyarrow`） | 17,035,712 B / 222 B | 40.124 ms | 660.95 ms | 84.3 MiB | 需自行封装校验 |

### 其他归档基准报告

- 常驻 vs 冷启动 stdio MCP 服务（[agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.zh-CN.md)，Azure Linux `AMD EPYC 7763`，`native-nosync`）：保持 `examples/mcp_server.py` 常驻可消除每次调用的 Python 进程启动与导入开销（100 行常驻 `0.693 ms` vs 冷启动双进程 `287.919 ms`；1 万行 `3.370 ms` vs `289.373 ms`；10 万行 `26.606 ms` vs `312.653 ms`；100 万行 `252.750 ms` vs `541.528 ms`）；数据文件从 `1,740 B` 增至 `17,000,040 B` 时，控制面引用保持 `238–242 B`（两轮完整 JSON-RPC 线字节 `1,163–1,194 B`）。
- 发布持久性与 `tmpfs`（`/dev/shm`）（[agbuf001-linux-durability](benchmarks/reports/agbuf001-linux-durability/README.zh-CN.md)，AWS Linux `Intel Xeon 6975P-C`）：同机配对测量 `ext4` 与 `/dev/shm` 上 `sync=True` / `sync=False` 延迟与尾抖动。
- 离线上下文体积与对抗用例（[agbuf001-ablation](benchmarks/reports/agbuf001-ablation/README.zh-CN.md)）：`10–1M` 行上下文体积对照、24 项预设对抗用例（AgentBuf 24/24 均符合预期 Fail-Closed 行为）与 `publish()`/`open_verified()` 分阶段耗时。无需 API Key 即可运行 `benchmarks/agent_ablation.py --mode offline` 复现。
- LLM 工作流归档案例（[agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.zh-CN.md)）：OpenAI `gpt-6.2-sol` 每任务单次运行案例，记录内联整表路径与工具侧引用处理路径的端到端 API Token 用量与延迟差异（反映完整执行路径差异，不能单独归因给 AgentBuf 二进制编码）。

## 协议格式、验收流水线与边界

JSON 引用固定只有 5 个键：`version`（`1`）、`path`（内存批次为 `null`，文件为相对 POSIX 路径）、`schema`（1 至 256 个 `(字段名, 类型码, 单位)` 三元组，外层与内层均只接受精确 `tuple` 或 `list`）、`rows` 与 `sha256`（64 位小写十六进制）。

| 类型码 | 数值类型 | 字节数 |
| --- | --- | ---: |
| `b`、`h`、`i`、`q` | 有符号二进制补码整数 | 1、2、4、8 |
| `d` | 有限 IEEE 754 `binary64` 浮点数 | 8 |

- 严格值域：整数列只接受范围内的内置 `int`；`d` 列接受有限内置 `float` 或 `float(v) == v` 的 `int`。保留 `-0.0` 与非正规数（`5e-324`），输入输出两端均拒绝 `bool`、子类、`None`、`NaN` 与正负无穷。
- 9 步验收流水线：`read_buffer` 与 `open_verified` 按固定顺序核对调用参数、`expected_schema`、`parse_ref`（拒绝 BOM、重复键与 `NaN`/`Infinity`）、`path` 匹配、`ref.schema == expected_schema`、推导字节数（`40 + rows * W`）、普通文件与大小、40 字节 `AGBUF001` 头，以及单遍分块 SHA-256 与浮点有限性（`IntegrityError("digest_mismatch")` 优先于 `ValueDomainError("nonfinite_double")`）。
- 信任边界：SHA-256 依据可信引用检测篡改，不验证发送方身份。若攻击者可同时替换文件与引用，需在带外鉴权，并在读者持有 `Batch` 期间保持文件不变。
- 默认上限与非目标：内存批次默认 8 MiB（`pack_rows` / `read_buffer`），`parse_ref` 默认 128 KiB，`open_verified` 默认 256 MiB（大于 1 MiB 扫描后走只读 `mmap`）。核心非目标：变长字符串、嵌套对象、内置压缩、网络传输与带外鉴权。缺失值可通过显式标志列（如 `("score_valid", "b", "flag")`）表示。

## API 速查

| 接口 | 行为 |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | 单遍读取 `rows` 并返回 `(bytes, Reference)`，遇第一条超限记录即停止。 |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | 核对内置 `bytes` 与内存 `Reference`（`path=None`）或原始 JSON `str`/`bytes`；传普通 `dict` 抛出 `TypeError`。 |
| `publish(root, path, schema, rows, *, sync=True)` | 在 `root` 下流式写出 `0o400` 只读文件，默认 `sync=True` 时执行 `fsync`，并以 `os.link` 提交。 |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | 以 `O_DIRECTORY \| O_NOFOLLOW` 遍历目录、`O_RDONLY \| O_NOFOLLOW \| O_NONBLOCK` 打开并校验 `S_ISREG`，全部通过才返回 `Batch`。 |
| `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` | 在固定单个目录内只做 `unlink` 淘汰过期或超配额 `AGBUF001` 文件及超龄 `.agentbuf-*` 孤儿文件，不触发在读 `mmap` 的 `SIGBUS`。 |
| `dump_ref(ref) -> bytes` / `parse_ref(raw, *, max_ref_bytes=131_072)` | 序列化为紧凑 UTF-8 JSON `bytes`（需 `str` 时调 `.decode("utf-8")`），或严格解析 JSON 并拒绝任意深度重复键。 |
| `batch[i]` / `batch[start:stop]` | 返回单行元组或多行列表，支持负下标，拒绝 `bool`。 |
| `batch.column(name, *, start=None, stop=None)` | 按 O(1) 额外内存惰性产出单列标量。 |
| `batch.scan(columns=None, *, start=None, stop=None)` | 按字段原顺序惰性产出元组（`to_list(...)` 物化为列表）。 |
| `preload(*, required=False)` | 供常驻 worker 提前加载 `agentbuf-native`；缺失且 `required=True` 时抛出 `ImportError`。 |

建议用 `with` 管理 `Batch`。`agentbuf` 与 `agentbuf-native` 均内置 PEP 561 `py.typed`。所有协议错误均继承自 `AgentBufError`，并带有 [PROTOCOL.md](PROTOCOL.md) 封闭表中的 31 个 `.code` 之一。

## 测试、构建与供应链验签

- 纯标准库测试与 3 项资源边界检查：
  ```sh
  PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
  PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
  ```
- 隔离 wheel 构建与可选 C++23 原生包构建：
  ```sh
  uv run --no-project python -B scripts/check_release.py
  uv build --no-build-isolation --wheel --out-dir dist native
  ```
  安装 `agentbuf-native` 后，16,384 行及以下批次仍走纯 Python 以避免短进程 `dlopen` 开销；更大批次自动懒加载 `_native`，或由常驻 worker 调用 `agentbuf.preload()`。[CI](.github/workflows/ci.yml) 覆盖 macOS 与 Linux 上的 CPython 3.11–3.15。
- 形式化与差分验证（[verification/README.zh-CN.md](verification/README.zh-CN.md)）：发布包零测试/求解器依赖；`verification/` 独立提供 Z3 SMT 模型证明（`formal_proofs.py`）、Hypothesis 纯 Python 与原生差分测试（`test_properties.py`）以及 ASan/UBSan + C++23 模糊测试（`run_sanitizers.py`、`fuzz_native.cpp`）。
- 供应链溯源（[SECURITY.md](SECURITY.md)）：正式版本由 SSH 签名标签通过无长期密钥的 OIDC Trusted Publishing 发布，附带 PyPI PEP 740 Sigstore 证明（`uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.2-py3-none-any.whl`）与 GitHub SLSA Build Provenance（`gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf`）。

## 常见问题（FAQ）

**为什么不直接用 `pickle`、JSON 或 CSV？**
`pickle` 反序列化会执行任意代码。JSON 与 CSV 没有二进制宽度、声明单位校验与 SHA-256 绑定；在我们的 macOS 100 万行双进程基准中，JSON 行数组与对象数组的消费者峰值 RSS 高达 `236.9–384.6 MiB`（AgentBuf 为 `43.2 MiB`）。

**如何表示缺失值或 `NaN`？**
`d` 列在编码与解码时都拒绝 `NaN` 和 `±Infinity`（`ValueDomainError`）。可增加有效性标志列（如 `("score_valid", "b", "flag")`），消费前过滤占位行。

**`open_verified` 如何防止路径穿越与命名管道阻塞？**
调用方独立传入可信 `root`。`open_verified` 在规范化前按 `/` 切分 `path`，拒绝空段、`.`、`..`、反斜杠、控制字符、孤立代理项与超过 255 字节的段，以 `O_DIRECTORY | O_NOFOLLOW` 逐级打开目录，再以 `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` 打开目标并校验 `S_ISREG`。

## 许可证

基于 [Apache License 2.0](LICENSE) 协议开源。· [参与贡献](CONTRIBUTING.md) · [更新日志](CHANGELOG.md)
