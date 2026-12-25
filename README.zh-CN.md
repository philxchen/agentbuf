<div align="center">

<img src="assets/logo.svg" width="128" height="128" alt="AgentBuf logo">

# AgentBuf

**在 Python 工具与 AI Agent 之间传递 222 字节 JSON 引用，而不是 50 MB 原始数组。**

[![PyPI](https://img.shields.io/pypi/v/agentbuf?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/agentbuf/)
[![CI](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/ci.yml)
[![Linux Benchmarks](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml/badge.svg)](https://github.com/philxchen/agentbuf/actions/workflows/benchmark.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/philxchen/agentbuf/badge)](https://scorecard.dev/viewer/?uri=github.com/philxchen/agentbuf)
[![Python 3.11-3.15](https://img.shields.io/badge/python-3.11--3.15-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20%28stdlib%29-00B8E6)](pyproject.toml)
[![Protocol AGBUF001 v1](https://img.shields.io/badge/wire-AGBUF001%20v1-FF7A1A)](PROTOCOL.md)
[![Verified: Z3 + Hypothesis + ASan](https://img.shields.io/badge/verified-Z3%20%2B%20Hypothesis%20%2B%20ASan-10B981)](verification/README.zh-CN.md)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0F172A)](LICENSE)

[English](README.md) · 简体中文 · [线协议规范 (`AGBUF001`)](PROTOCOL.md) · [原生加速包](native/README.md) · [性能基准](benchmarks/README.zh-CN.md) · [验证与保障](verification/README.zh-CN.md) · [安全策略](SECURITY.md) · [双进程示例](examples/) · [更新日志](CHANGELOG.md)

</div>

AgentBuf 是一个零第三方依赖的 Python 定长数值表二进制交接库。生产者将记录打包为规范的 `AGBUF001` 字节（40 字节固定头 + 连续小端行数据，存放在内存或硬链接提交的只读共享文件中），只向外发出一条 5 键 JSON `Reference`；消费者独立核对字段名、类型、顺序、单位、字节长度、IEEE 754 浮点有限性与全量 SHA-256 摘要后，才允许读取第一行数据。

## 为什么需要 AgentBuf

在多 Agent 调度、工具流水线或基准评估中直接通过 JSON 或 CSV 传递 10 万到 100 万行数值表（计时采样、传感器读数、指标明细），会遇到五个实际瓶颈（以下实测来自仓库 4 列计时样本，Apple M4 Pro，CPython 3.14.3，以及 OpenAI `gpt-6.2-sol` Responses API 实时闭环评测）：

| 直接传 JSON / CSV 的痛点 | AgentBuf 的做法 |
| --- | --- |
| 100 万行 JSON 对象数组会把管道或模型上下文撑大到 51.7 MB（CSV 为 20.7 MB） | 控制通道只传 222 字节 JSON `Reference`，数据本体留在共享文件或字节通道（1 万至 100 万行上下文负载削减 99.900%–99.999%） |
| 即便只传 100–500 行非规律随机表，内联 CSV/JSON 也会逼着 `gpt-6.2-sol` 烧掉 `13,665–19,063` 总 Token（含 `4,839–5,027` 隐藏推理 token），500 行耗时 `37.7–38.6 s` | 传递 `agentbuf_ref` 将总 Token 削减 **96.4%–97.4%**（仅 `491` token、**`0` 推理 token**），500 行端到端提速 **16.3x–16.7x**（`2.31 s`），并 **100%** 拦截静默 `ms` → `us` 单位漂移（[实测报告](benchmarks/reports/agbuf001-llm-gpt62-sol/README.zh-CN.md)） |
| 接收端 `json.loads()` 解析 100 万行对象会把峰值 RSS 推高到 384.6 MiB | 大于 1 MiB 的文件走只读 `mmap`，`column()` 与 `scan()` 按行惰性解包，额外内存 O(1)（100 万行消费者 RSS 为 43.2 MiB） |
| 单位篡改（`ms` 变 `us`）、`NaN` 混入、符号链接与截断文件容易漏过（朴素 CSV 仅拦截 3/16，朴素 JSON 仅 2/16，朴素引用 JSON 仅 2/8） | 消费者由本地传入 `expected_schema`，核验推导长度、有限双精度、POSIX `O_NOFOLLOW` 路径与全量 SHA-256（24/24 对抗样本全部拦截） |
| 列式原生框架需要安装第三方二进制包，且在小批次上仅启动就耗时 210–504 ms | `agentbuf` 纯 Python 3.11+ 标准库即可运行（`dependencies = []`），100 万行交接纯 Python 耗时 414.74 ms，安装可选 C++23 包 `agentbuf-native` 后降至 310.47 ms |

```text
生产者工具 ──写入并提交──▶ 共享文件（AGBUF001：40 B 头 + 小端行，0o400，os.link）
      │
      └──222 B JSON Reference──▶ Agent / 管道（上下文不出现原始数组）
                                       │
                                       ▼
消费者工具 ◀──独立核验── expected_schema + 单位 + 字节长度 + SHA-256 + 浮点有限性
                                       │
                                       ▼
                              只读 mmap 惰性扫描（O(1) 内存）──▶ 只向模型返回摘要或 .code 错误码
```

## 快速上手

从 PyPI 安装（零第三方运行时依赖；如需可选 C++23 加速可同时安装 `agentbuf-native`）：

```sh
uv pip install agentbuf
# 可选 C++23 原生加速包：
uv pip install agentbuf agentbuf-native
```

或在 Git 仓库根目录用 [uv](https://docs.astral.sh/uv/) 直接运行内存缓冲打包与验收（`pack_rows` + `read_buffer`）：

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B - <<'PY'
from agentbuf import dump_ref, pack_rows, read_buffer

# 生产者
schema = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
rows = [(9007199254740993, 42, -0.0), (-2, 17, 0.5)]
payload, ref = pack_rows(schema, rows)
message = dump_ref(ref)

# 消费者独立定义预期字段和单位
expected = (("id", "q", "index"), ("ms", "i", "ms"), ("score", "d", "ratio"))
with read_buffer(payload, message, expected_schema=expected) as batch:
    assert batch[0][0] == 9007199254740993
    print(f"{len(batch)} rows, {sum(batch.column('ms'))} ms")
PY
```

```text
2 rows, 59 ms
```

这段示例产生 80 字节的二进制表和 178 字节的 JSON 引用。跨进程传递内存批次时，由业务方通过自己的传输帧发送这两部分（合计 258 字节）。

### 在 macOS 和 Linux 上共享文件

当生产者和消费者共享本地目录时，消息通道只需传递一条 JSON 引用；每个消费者验收时仍会读取并校验完整文件。

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert sum(batch.column("ms")) == 59
```

调用方应独立指定可信 `root` 并提前建好父目录。`publish` 先写入 `0o600` 排他临时文件，切换为 `0o400`，在默认 `sync=True` 下调用 `fsync`，再通过 `os.link` 原子提交。在云盘上做同机临时交接时，可显式传入 `sync=False`（或把 `root` 放在 `/dev/shm` 等 `tmpfs` 上）以跳过文件 `fsync` 落盘屏障，同时保留 `0o400`、排他硬链接提交与消费端全量校验。目标已存在时抛出 `FileExistsError`，不会覆盖已有数据。如果提交后删除临时文件或关闭目录描述符失败，可从 `PublishCommittedError.ref` 获取已提交文件引用。所有读取方关闭 `Batch` 前请保持文件不变，清理周期由调用方管理。

### 双进程交接

将 [producer.py](examples/producer.py) 通过管道接到 [consumer.py](examples/consumer.py)。生产者只向 stdout 输出一条紧凑 JSON 引用；消费者从 stdin 读到 EOF，按本地指定的根目录、预期字段与任务行数（2 或 1,000,000）完成核验，只输出汇总结果。

```sh
root=$(mktemp -d)
mkdir "$root/batches" "$root/runs"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root"
PYTHONPATH=src uv --no-cache run --no-project python -B examples/producer.py --root "$root" --million |
  PYTHONPATH=src uv --no-cache run --no-project python -B examples/consumer.py --root "$root" --million
```

```text
2 rows, 59 ms
1000000 rows, sum(elapsed)=249500000 ms, sum(ok)=500000
```

两条命令通过管道分别传送 192 字节和 222 字节引用，并在 `$root` 下生成 `batches/demo.bin`（80 B）与 `runs/timing.bin`（17,000,040 B）。重复运行请新建目录。验收失败时消费者非零退出，只向 stderr 输出错误码或异常名。[test_handoff.py](tests/test_handoff.py) 覆盖了数据篡改、单位修改与行数不符等反例。

### MCP 常驻 stdio 服务与双工具交接

[mcp_server.py](examples/mcp_server.py) 是一个纯标准库常驻 Model Context Protocol (MCP) JSON-RPC 2.0 stdio 服务：启动时调用一次 `agentbuf.preload()`，在服务端独占工作区内暴露 5 个可组合工具（`collect_telemetry`、`filter_telemetry`、`summarize_telemetry`、`inspect_workspace`、`prune_workspace`），只通过上下文传递 ~230 字节 `Reference` 而避免原始大数组进入模型上下文，可直接挂载到支持 stdio MCP 的客户端：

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

传入 `--root /path/to/workspace` 可跨会话保留文件（省略时默认使用随进程退出自动清理的 `TemporaryDirectory`），传入 `--max-workspace-files` / `--max-workspace-bytes` 可自动执行防 `SIGBUS` 的只 `unlink` 淘汰，需要每文件 `fsync` 落盘时去掉 `--no-sync`。同一常驻会话内，`filter_telemetry` 与 `summarize_telemetry` 的 `reference` 支持原始 5 键紧凑 JSON 字符串、结构化 5 键 JSON 对象（免引号转义）或当前服务端签发的批句柄（`runs/<batch_id>.bin` / `<batch_id>`，免转录 64 位 `sha256` 且仍走完整 `open_verified()` 校验），并在报错时附带 `detail:` 诊断块；`prune_workspace` 同步返回有界 `remaining_paths`。如需单次独立演示，[mcp_tools.py](examples/mcp_tools.py) 演示了一次采集与汇总交接（支持 `--tamper-unit` 模拟 `ms` $\rightarrow$ `us` 单位漂移的 Fail-Closed 拦截）：

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B examples/mcp_tools.py --rows 1000000
PYTHONPATH=src uv --no-cache run --no-project python -B examples/mcp_tools.py --rows 1000 --tamper-unit
```

## 格式对比

下表汇总 4 列整数计时样本的实测对比（`Apple M4 Pro`、`macOS 27.3` arm64、`CPython 3.14.3`、每格 10 轮、未压缩载荷、开启完整验收）。完整数据集与方法见 [AGBUF001 跨格式报告](benchmarks/reports/agbuf001-cross-format/README.zh-CN.md) 与 [Linux CI 报告](benchmarks/reports/agbuf001-linux-ci/README.zh-CN.md)。

| 格式 | 运行时依赖 | 100 万行文件 / 引用大小 | 10 万行内存（打包+验收+求和） | 100 万行双进程交接 | 消费者 RSS（100 万行） | 内置结构、单位与 SHA-256 校验 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| **AgentBuf（纯 Python）** | 仅 Python 标准库 | 17,000,040 B / 222 B | 18.295 ms | 414.74 ms | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、有限 `d`） |
| **AgentBuf（自动原生）** | 标准库 + 可选 C++23 | 17,000,040 B / 222 B | **9.489 ms** | **310.47 ms** | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、有限 `d`） |
| JSON 行数组 | Python 标准库 | 22,670,001 B / 222 B | — | 1,067.96 ms | 236.9 MiB | 需自行封装校验 |
| JSON 对象数组 | Python 标准库 | 51,670,001 B / 222 B | — | 1,624.11 ms | 384.6 MiB | 需自行封装校验 |
| MessagePack | 第三方包 | 11,848,005 B / 222 B | 71.321 ms | 900.40 ms | 197.5 MiB | 需自行封装校验 |
| Protobuf | 第三方包 + 代码生成 | 961,616 B + 208 B（10 万小整数） | 44.174 ms | — | 85.3 MiB（10 万内存） | 需自行封装校验 |
| Apache Arrow IPC | 第三方原生包（`pyarrow`） | 17,035,712 B / 222 B | 40.124 ms | 660.95 ms | 84.3 MiB | 需自行封装校验 |

何时不适合使用 AgentBuf：若一次只传几十行或以文本结论为主，直接用 JSON 更快（macOS 100 行交接为 `37.13 ms` vs `51.09 ms`）；若上下游已在运行 Arrow 或 NumPy 向量化计算，Arrow IPC 可免去 Python 逐行解包（macOS 100 万行单/双列求和 `0.176–0.201 ms` vs Python 循环 `54.369 ms`）；若需要变长字符串、可选字段或跨语言 RPC，建议选择 Protobuf。

## 消费者如何验收

JSON 引用固定只有 5 个键：`version`（`1`）、`path`（内存批次为 `null`，文件为相对 POSIX 路径）、`schema`（1 至 256 个 `(字段名, 类型码, 单位)` 三元组，外层与内层均只接受精确 `tuple` 或 `list`）、`rows` 与 `sha256`（64 位小写十六进制）。

| 类型码 | 数值类型 | 字节数 |
| --- | --- | ---: |
| `b`、`h`、`i`、`q` | 有符号二进制补码整数 | 1、2、4、8 |
| `d` | 有限 IEEE 754 `binary64` 浮点数 | 8 |

整数列只接受范围内的内置 `int`。`d` 列接受有限内置 `float`，或可无损转成 `binary64` 的 `int`（`float(v) == v`）。编解码保留 `-0.0` 符号位与非正规数（`5e-324`），在输入输出两端均拒绝 `bool`、子类、`None`、`NaN` 与正负无穷。

`read_buffer` 与 `open_verified` 在返回 `Batch` 前按固定 9 步检查：调用参数、`expected_schema`、`parse_ref`（拒绝 UTF-8 BOM、重复 JSON 键与非常量）、传输 `path` 形状、`ref.schema == expected_schema`、推导长度 `40 + rows * W`、普通文件与大小匹配、40 字节 `AGBUF001` 头逐字节比对（`b"AGBUF001" + schema_sha256`），以及单遍分块计算 SHA-256 并检查浮点有限性（`IntegrityError("digest_mismatch")` 优先于 `ValueDomainError("nonfinite_double")`）。若生产者将单位从 `ms` 改为 `us` 并重算摘要，消费者会立即触发 `StructureError("schema_mismatch")`。

信任边界：SHA-256 依据可信引用检测数据是否被改写，本身不验证发送方身份。若攻击者可同时替换文件与引用，需在带外完成来源鉴权，并在读者持有 `Batch` 期间保持文件不被外部修改。

## API 速查

| 接口 | 行为 |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | 单遍读取 `rows` 并返回 `(bytes, Reference)`，遇第一条超限记录即停止。 |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | 核对内置 `bytes` 与内存 `Reference`（`path=None`）或原始 JSON `str`/`bytes`；传普通 `dict` 抛出 `TypeError`。 |
| `publish(root, path, schema, rows, *, sync=True)` | 在 `root` 下流式写出 `0o400` 只读文件，默认 `sync=True` 时执行 `fsync`，并以 `os.link` 提交。 |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | 以 `O_DIRECTORY \| O_NOFOLLOW` 遍历目录、`O_RDONLY \| O_NOFOLLOW \| O_NONBLOCK` 打开并校验 `S_ISREG`，全部通过才返回 `Batch`。 |
| `prune(root, directory=None, *, max_age_s=None, max_bytes=None, max_files=None, orphan_age_s=None)` | 在固定单个目录内只做 `unlink`（不原地截断）淘汰过期或超配额 `AGBUF001` 文件及显式超龄 `.agentbuf-*` 孤儿临时文件，不触发在读 `mmap` 的 `SIGBUS`。 |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | 在不可变引用与紧凑 UTF-8 JSON 间转换，解析时拒绝任意深度的重复键。 |
| `batch[i]` / `batch[start:stop]` | 返回单行元组或多行列表，支持负下标，拒绝 `bool`。 |
| `batch.column(name, *, start=None, stop=None)` | 按 O(1) 额外内存惰性产出单列标量。 |
| `batch.scan(columns=None, *, start=None, stop=None)` | 按字段原顺序惰性产出元组（`to_list(...)` 物化为列表）。 |
| `preload(*, required=False)` | 供常驻 worker 提前加载 `agentbuf-native`；缺失且 `required=True` 时抛出 `ImportError`。 |

建议用 `with` 管理 `Batch`。关闭后元信息（`schema`、`rows`、`nbytes`、`sha256`、`closed`）和 `len(batch)` 仍可读，再读数据或继续未完结的迭代器会抛出 `ValueError`。`agentbuf` 与 `agentbuf-native` 均内置 PEP 561 `py.typed` 静态类型标注。所有协议错误均继承自 `AgentBufError`，并带有 [PROTOCOL.md](PROTOCOL.md) 封闭表中的 31 个 `.code` 之一（`VersionError`、`StructureError`、`PathError`、`LimitError`、`IntegrityError`、`ValueDomainError`、`PublishCommittedError`）。

## 限制与非目标

- 内存批次（`pack_rows` / `read_buffer`）默认上限为 8 MiB（含 40 字节头），双方均可通过 `max_bytes` 调整。
- `parse_ref` 默认上限为 128 KiB UTF-8 JSON；schema 最多 256 列，规范 JSON 不超过 65,536 字节。
- `open_verified` 默认上限为 256 MiB（`max_bytes=None` 可取消上限）；大于 1 MiB 的文件走只读 `mmap`。`publish` 需要支持硬链接的本地文件系统。
- `AGBUF001` 核心非目标：变长字符串、嵌套对象、内置压缩、网络拉取与带外发送方鉴权。缺失值可通过显式有效性标志列（例如 `("score_valid", "b", "flag")`）表达；工作区回收由调用方按需通过 `prune()` 或会话级临时目录管理。

## 本地构建与安装

在 Git 仓库根目录使用 [uv](https://docs.astral.sh/uv/) 运行。`scripts/check_release.py` 会检查仓库文件卫生、在仓库外的临时环境中构建纯标准库 wheel 并跑完完整测试，最后把已验收的 wheel 复制到 `dist/`。如需大批量加速，可另外从 `native/` 构建可选的 `agentbuf-native` C++23 wheel（需要 C++23 编译器与对应 CPython 头文件）。

```sh
uv run --no-project python -B scripts/check_release.py
uv venv .venv
uv pip install --no-index --no-deps dist/agentbuf-0.2.0-py3-none-any.whl
# 可选 C++23 原生加速包：
uv build --no-build-isolation --wheel --out-dir dist native
uv pip install --no-index --no-deps dist/agentbuf_native-*.whl
.venv/bin/python -I -c 'import agentbuf; print(agentbuf.__file__)'
```

安装 `agentbuf-native` 后，16,384 行及以下批次仍走纯 Python 以避免短进程 `dlopen` 开销，更大批次自动懒加载 `_native`；常驻 worker 也可在启动时调用 `agentbuf.preload()` 为小批次启用原生路径。未安装原生包或无 GIL 构建自动使用纯 Python。[CI](.github/workflows/ci.yml) 覆盖 macOS 与 Linux 上的 CPython 3.11–3.15。

## 分阶段性能与消融结论

各阶段耗时拆解、主机抖动审计及汇总 CSV 见 [benchmarks/README.zh-CN.md](benchmarks/README.zh-CN.md)、[agbuf001-ablation](benchmarks/reports/agbuf001-ablation/README.zh-CN.md)、[agbuf001-linux-ci](benchmarks/reports/agbuf001-linux-ci/README.zh-CN.md)、[agbuf001-linux-durability](benchmarks/reports/agbuf001-linux-durability/README.zh-CN.md)、[agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.zh-CN.md) 与 [agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.zh-CN.md)。

Apple M4 Pro（CPython 3.14.3）实测重点：

- 10 万行 `small` 执行 `publish()` 时，`auto` 原生总耗时 `3.0667 ms`，其中编码占 49.5%（`1.5191 ms`）、SHA-256 占 17.9%（`0.5477 ms`）、`fchmod`+`fsync`+`close` 占 11.4%（`0.3493 ms`）、`os.link`+`unlink` 占 10.9%（`0.3347 ms`）、写入刷新占 6.1%（`0.1862 ms`），而纯 Python 下编码占 94.1%（总计 `12.8851 ms`）。100 万行（`22.7650 ms`）时编码（67.6%）与 SHA-256（23.0%）为主（`fsync` 1.2%、`link` 1.4%）；100 行小文件（`0.5218 ms`）主要由 POSIX 元数据（硬链接 59.4%、`fsync` 15.0%、写入 15.6%）决定。
- 10 万行 `mixed`（含 `d` 列）下，C++23 `all_finite_doubles` 把浮点有限性校验从 `3.0305 ms` 降到 `0.0271 ms`（112 倍）。
- 100–100,000 行冷启动双进程文件交接（`auto`）中，Python 启动、模块导入与管道帧占端到端时间的 78.4%–98.0%（冷启动 `66.970–83.636 ms` vs 常驻进程 `1.098–13.905 ms`，提速 6.0x–61.0x；100 万行为 `159.667 ms` vs `88.659 ms`）。

Linux CI（GitHub Actions x86_64，CPython 3.14.3）：

- 在 Azure `AMD EPYC 9V45`（Run `50803247757`，`clang 21.1.8`）上，`mincore` 验证冷读前 `0/4,151` 个 4-KiB 页驻留（验收 `48.998 ms`），热读前 `4,151/4,151` 页全量驻留（验收 `8.545 ms`）。10 万行小整数内存测试耗时 `20.499 ms`（纯 Python）/ `6.453 ms`（自动原生），对照 `struct`/Arrow/Protobuf/MessagePack 为 `46.563–79.836 ms`；100 万行双进程文件交接耗时 `636.75 ms`（纯 Python）/ `408.81 ms`（自动原生，`mmap` 单列扫描 `6.597 ms` vs 纯 Python `35.875 ms`），对照 MessagePack/Arrow/JSON 为 `1,147.19–2,373.74 ms`。
- 在 Azure `Intel Xeon 6973P-C`（Run `50803247757`）上，虚拟盘 `fsync` 占大批量 `publish()` 耗时的 70.1%–76.6%，且 `82.91 ms` 冷启动导入使常驻 worker 在 100–100,000 行快 14.7x–238.5x（`1.080–19.016 ms` vs `257.590–279.595 ms`）。
- 在 AWS `Intel Xeon 6975P-C`（`Linux 7.0.0-1021-aws`，Run `51600696894`，[agbuf001-linux-durability](benchmarks/reports/agbuf001-linux-durability/README.zh-CN.md)）上，`ext4` 启用 `publish(..., sync=False)` 后在 100–1,000,000 行全区间与 `/dev/shm`（`tmpfs`）差距仅 `0.01–0.20 ms`（`resident` 模式：100 行快 2.73x / -63.3% 且 IQR 从 30.8% 收敛至 3.6%，10k 行快 1.49x / -32.7%，100k 行快 1.16x–1.20x）；本机冷启动 `import agentbuf` 为 `28.40–28.67 ms`（较裸 Python 净增约 `19.9 ms`，`preload()` 仅增约 `1.0 ms`）。
- 在 Azure `AMD EPYC 7763`（`Linux 7.0.0-1024-azure`，Run `51618206358`，[agbuf001-linux-mcp](benchmarks/reports/agbuf001-linux-mcp/README.zh-CN.md)）上，常驻 `examples/mcp_server.py`（`preload=True`、`sync=False`）使双工具 JSON-RPC 2.0 往返在 100 行快 **415.47x**（`0.693 ms` vs `287.919 ms`）、1 万行快 **85.87x**（`3.370 ms`）、10 万行快 **11.75x**（`26.606 ms`）、100 万行快 **2.14x**（`252.750 ms`），且引用恒为 `238–242 B`。

### 真实 LLM Token 与延迟消融（`gpt-6.2-sol`）

通过 OpenAI Responses API（`/v1/responses`，默认 `reasoning_effort`，完整数据见 [agbuf001-llm-gpt62-sol](benchmarks/reports/agbuf001-llm-gpt62-sol/README.zh-CN.md)）在 `realistic` 套件（`sum_100_random`、`sum_500_random` 与静默单位漂移 `silent_unit_drift_100`）上实测：

| 对照组 | 准确率 | 静默 `ms`→`us` 漂移 | Prompt Tokens | Reasoning Tokens | Total Tokens | 端到端均值耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `inline_csv` | 2/3 (66.7%) | 静默错 1,000 倍 | 8,597 | 5,027 | 13,665 | 20.57 s |
| `inline_json_objects` | 2/3 (66.7%) | 静默错 1,000 倍 | 14,182 | 4,839 | 19,063 | 19.85 s |
| **`agentbuf_ref`** | **3/3 (100.0%)** | **100% 拦截（`schema_mismatch`）** | **432**（-95.0% / -97.0%） | **0** | **491**（**-96.4% / -97.4%**） | **2.04 s**（**9.7x–10.1x**） |

单看 `sum_500_random`，`agentbuf_ref` 本地打包+校验+求和仅 `5.20 ms`，总 Token 减少 **81.4x**（`164` vs JSON `13,350` / CSV `9,249`），端到端耗时提速 **16.3x–16.7x**（`2.31 s` vs `37.71–38.63 s`）。

## 测试与验证保障

运行纯标准库确定性测试与 3 项资源边界检查：

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

3 项边界脚本分别验证 8 MiB 内存预算、流式发布百万行与 256 MiB 稀疏文件边界、以及双进程管道各端导入后的 Python 分配峰值低于 8 MiB（进程峰值 RSS 在 macOS 单位为字节，Linux 为 KiB）。

[verification/](verification/README.zh-CN.md) 独立存放全部验证工具，确保 `agentbuf` 与 `agentbuf-native` 没有任何测试或求解器依赖：

| 验证层 | 脚本 | 覆盖范围 |
| --- | --- | --- |
| Z3 SMT 模型证明 | [formal_proofs.py](verification/formal_proofs.py) | 列偏移与步长边界（`1..256` 列、`u64` 不回绕、`1 MiB` 分块对齐）、`PY_SSIZE_T_MAX` 容量边界、IEEE 754 `binary64` 位掩码、9 步优先级、POSIX `sync`/提交持久性、`prune()` 防 `SIGBUS` 回收安全性、10 组反空洞负向变异与模型到代码核验 |
| Hypothesis 性质差分 | [test_properties.py](verification/test_properties.py) | 随机 Schema、混合迭代器、`NATIVE_THRESHOLD` 边界、6 个原生导出符号与纯 Python 逐字节等价性、31 个封闭 `.code` 错误码、`Batch`/`mmap` 关闭失效与 CPython 引用计数稳定 |
| 消毒器与 C++23 Fuzz | [run_sanitizers.py](verification/run_sanitizers.py)、[fuzz_native.cpp](verification/fuzz_native.cpp) | 使用 `-fsanitize=address,undefined` 编译测试 `_native.cpp`，并对共享生产头文件 [`_kernels.hpp`](native/src/agentbuf_native/_kernels.hpp) 执行模糊测试 |

Z3 证明针对协议数学与状态机模型，而非 CPython 或机器码的全程序证明；OS 内核/POSIX 文件系统语义、CPU 浮点硬件、CPython 运行时与标准库、带外发送方鉴权及 `Batch` 打开期间的外部并发写文件位于验证边界之外。复现命令见 [verification/README.zh-CN.md](verification/README.zh-CN.md)。

### 供应链与发布包验签

正式版本由带 SSH 签名的 `v*` 标签触发，通过无长期密钥的 OIDC Trusted Publishing（`pypi` 与 `pypi-native` 独立审批环境）发布至 PyPI，附带 PyPI PEP 740 Sigstore 透明日志证明、GitHub SLSA Build Provenance 证明及不可变 GitHub Release。可在本地独立核验下载的 `.whl` / `.tar.gz`：

```sh
# 1) 直接在线验证 PyPI PEP 740 Sigstore 来源证明
uvx pypi-attestations verify pypi --repository https://github.com/philxchen/agentbuf pypi:agentbuf-0.2.0-py3-none-any.whl

# 2) 验证 GitHub SLSA Build Provenance（适用于附带制品与 SHA256SUMS 的版本）
gh attestation verify agentbuf-*.whl --repo philxchen/agentbuf

# 3) 验证 Git 仓库中的 SSH 签名发布标签
git tag -v v0.2.0
```

完整威胁模型与验证说明见 [SECURITY.md](SECURITY.md)。

## 常见问题（FAQ）

**为什么不直接用 `pickle`、JSON 或 CSV？**
`pickle` 反序列化会执行任意代码，不能用于跨工具或 Agent 边界。JSON 与 CSV 没有二进制宽度、单位校验与 SHA-256 绑定，解析 100 万行时消费者 RSS 高达 236.9–384.6 MiB（AgentBuf 为 43.2 MiB）。

**如何表示缺失值或 `NaN`？**
`d` 列在编码与解码时都拒绝 `NaN` 和 `±Infinity`（`ValueDomainError`）。可增加一列有效性标志（例如 `("score_valid", "b", "flag")`），由消费方在汇总前过滤占位行。

**`open_verified` 如何防止路径穿越与命名管道阻塞？**
调用方独立传入可信 `root`。在任何路径规范化之前，`open_verified` 按 `/` 切分 `path`，拒绝空段、`.`、`..`、反斜杠、控制字符、孤立代理项和超过 255 UTF-8 字节的段，以 `O_DIRECTORY | O_NOFOLLOW` 逐级打开目录，再以 `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` 打开目标并在同一描述符上检查 `S_ISREG`。

## 许可证

基于 [Apache License 2.0](LICENSE) 协议开源。
