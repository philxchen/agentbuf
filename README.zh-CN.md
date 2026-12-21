# AgentBuf：面向 Python 工具与 AI Agent 的定长数值表二进制交接协议

[English](README.md) · 简体中文

**零第三方依赖的 Python 定长数值表安全交接与二进制序列化库。** 生产者将定长数值记录打包为规范的 `AGBUF001` 字节（固定 40 字节头部 + 连续小端行数据，内存缓冲或硬链接提交的共享只读文件），只把一条紧凑的 5 键 JSON `Reference` 交给消费者；消费者独立核对字段名、类型、顺序、单位、字节长度、IEEE 754 有限性与全量 SHA-256 摘要后，才允许读取第一行数据。

**开发版 `0.1.0rc2.dev0` · Python 3.11–3.15 · macOS 与 Linux · 纯标准库 wheel（`agentbuf`）+ 可选 C++23 原生加速（`agentbuf-native`）**

[规范线协议与固定向量（AGBUF001）](PROTOCOL.md) · [AGBUF001 跨格式基准](benchmarks/reports/agbuf001-cross-format/README.zh-CN.md) · [Agent 与系统消融报告](benchmarks/reports/agbuf001-ablation/README.zh-CN.md) · [Linux CI 基准报告](benchmarks/reports/agbuf001-linux-ci/README.zh-CN.md) · [性能基准总览](benchmarks/README.zh-CN.md) · [双进程示例](examples/) · [开源许可证（Apache-2.0）](LICENSE) · [GitHub 仓库](https://github.com/philxchen/agentbuf) · [问题反馈](https://github.com/philxchen/agentbuf/issues)

---

## 目录

- [为什么使用 AgentBuf](#为什么使用-agentbuf)
- [本地构建与安装](#本地构建与安装)
- [快速上手](#快速上手)
- [在 macOS 和 Linux 上共享文件](#在-macos-和-linux-上共享文件)
- [与 JSON、MessagePack、Protobuf、Arrow IPC 对比](#与-jsonmessagepackprotobufarrow-ipc-对比)
- [消费者如何验收](#消费者如何验收)
- [API 速查](#api-速查)
- [限制、适用范围与非目标](#限制适用范围与非目标)
- [运行测试](#运行测试)
- [验证与安全保障](#验证与安全保障)
- [性能](#性能)
- [常见问题（FAQ）](#常见问题faq)
- [许可证](#许可证)

## 为什么使用 AgentBuf

在本地多 Agent 协作、工具进程流水线与评估脚本中，工具之间经常需要交换计时采样、传感器数据、批量指标等定长数值表。如果直接通过 JSON 管道或模型上下文传递大表，会造成传输体积膨胀、接收端反序列化内存峰值过高，也缺少单位与整批完整性约束。

AgentBuf 将**轻量的控制引用**与**定长二进制表本体**分离：

- **AI Agent 按引用交接（Pass-by-Reference）**：生产者将大表写入共享文件或字节通道，仅把约 178–222 字节的 5 键 JSON `Reference` 交给调度器或下游工具；消费者独立验收并按列计算后，只向模型返回汇总结果或错误码。在 `10,000–1,000,000` 行 4 列计时表上，传递 `207–222 B` 引用相比内联 CSV / JSON 对象数组可将上下文负载字节数降低 **`99.900%–99.999%`** / **`99.960%–100.000%`**，并在 24 组对抗向量中实现 **`24/24`（`100.0%`）** 拦截（对比朴素内联 CSV `3/16` `18.8%`、朴素内联 JSON `2/16` `12.5%` 与朴素引用 JSON `2/8` `25.0%`）。
- **纯 Python 标准库零依赖**：`agentbuf` wheel（`py3-none-any`）仅依赖 Python 3.11+ 标准库，不引入第三方二进制依赖，适合干净虚拟环境、沙箱工具和容器部署。
- **字段、类型、单位与 SHA-256 强验收**：`read_buffer` 和 `open_verified` 强制由接收端传入 `expected_schema`，核对字段名、顺序、类型码和单位（例如 `ms` 改为 `us` 立即触发 `StructureError`），再完成全量摘要与浮点有限性扫描。
- **只读 `mmap` 与 O(1) 常数空间扫描**：大于 1 MiB 的文件使用只读内存映射打开，`batch.column(...)` 与 `batch.scan(...)` 按行惰性解包，避免一次性构造整表 Python 对象。
- **硬链接原子提交防覆盖**：`publish` 流式写入排他临时文件，落盘 `fsync` 并设为 `0o400` 只读权限后通过 `os.link` 提交，目标已存在时抛出 `FileExistsError` 而不静默覆盖。
- **可选 C++23 三层加速调度**：安装可选包 `agentbuf-native` 后，超过 `16,384` 行或显式调用 `agentbuf.preload()` 时自动切换原生打包路径，同时保持与纯 Python 逐字节一致和 IEEE 754 次正规数精度。

## 本地构建与安装

在 Git 仓库根目录用 [uv](https://docs.astral.sh/uv/) 运行。第一条命令在仓库外的临时环境构建并验收纯标准库 wheel，全部通过后将同一份文件复制到 `dist/`。如需启用大批量或常驻进程的原生加速，可另行从 `native/` 构建并安装独立可选包 `agentbuf-native`（需要 C++23 编译器及匹配的 CPython 头文件；大于 `16,384` 行时自动懒加载，或在常驻进程显式调用 `agentbuf.preload()`；未安装或在无 GIL 构建下自动回退纯 Python）。

```sh
uv run --no-project python -B scripts/check_release.py
uv venv .venv
uv pip install --no-index --no-deps dist/agentbuf-0.1.0rc2.dev0-py3-none-any.whl
# 可选 C++23 原生加速包：
uv build --no-build-isolation --wheel --out-dir dist native
uv pip install --no-index --no-deps dist/agentbuf_native-*.whl
.venv/bin/python -I -c 'import agentbuf; print(agentbuf.__file__)'
```

[CI](.github/workflows/ci.yml) 配置覆盖 macOS 与 Linux 上的 CPython 3.11–3.15。安装包无需第三方库或 AgentBuf 原生扩展。示例和基准脚本保留在仓库中。

## 快速上手

在仓库根目录用 [uv](https://docs.astral.sh/uv/) 运行以下示例，直接加载源码演示内存缓冲打包与验收（`pack_rows` + `read_buffer`）。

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

这组数据生成 **80 字节的二进制表**和 **178 字节的 JSON 引用**。跨进程时，调用方需要通过自己的通道传送两部分，合计 258 字节，另计传输封装。示例在单进程内运行，没有网络传输。

## 在 macOS 和 Linux 上共享文件

沿用上例的 `schema`、`rows` 和消费者独立定义的 `expected`。消息通道只需传递 JSON 引用，每个消费者验收时仍会读取完整文件。

```python
from tempfile import TemporaryDirectory
from agentbuf import dump_ref, open_verified, publish

with TemporaryDirectory() as root:
    message = dump_ref(publish(root, "demo.bin", schema, rows))
    with open_verified(root, message, expected_schema=expected) as batch:
        assert sum(batch.column("ms")) == 59
```

调用方应独立指定可信根目录，提前创建父目录。发布时分块写入临时文件，通过硬链接提交。目标已存在会触发 `FileExistsError`。如果提交后删除临时文件名或关闭目录描述符失败，可从 `PublishCommittedError.ref` 取得已发布文件的引用。所有消费者关闭批次前，调用方须保证文件内容不变，并自行管理保留期。

### 双进程交接

在仓库根目录运行下面的命令。[生产者](examples/producer.py)只向标准输出写入一条紧凑的 JSON 引用。[消费者](examples/consumer.py)从标准输入读到 EOF，按本地指定的根目录和预期字段验收，只输出汇总结果。示例还会独立核对任务要求的行数（2 或 1,000,000）。两端分别传入 `--million` 可切换到百万行计时样本。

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

两个示例分别向管道写入 192 和 222 字节的引用。共享目录 `$root` 下保留 80 字节的 `batches/demo.bin` 和 17,000,040 字节的 `runs/timing.bin`。重复演示请使用新目录。验收失败时消费者以非零状态退出，只向标准错误写入原因。可在[交接测试](tests/test_handoff.py)中查看数据、单位和行数被篡改的样本。

## 与 JSON、MessagePack、Protobuf、Arrow IPC 对比

下表汇总了基于 4 列整数计时样本的最新实测对比（Apple M4 Pro、CPython 3.14.3、未压缩数据、开启完整验收检查，基于规范线协议 `AGBUF001` 与 5 键 `version: 1` 引用），完整条件见 [AGBUF001 跨格式报告](benchmarks/reports/agbuf001-cross-format/README.zh-CN.md)、[Linux CI 基准报告](benchmarks/reports/agbuf001-linux-ci/README.zh-CN.md) 与 [性能基准总览](benchmarks/README.zh-CN.md)（Linux CI `AMD EPYC 9V45` 下自动原生 10 万行小整数为 `6.453 ms`，100 万行交接为 `408.81 ms`）。

| 格式 | 运行时依赖 | 100 万行文件 / 引用体积 | 100 万行双进程中位耗时 | 消费者峰值 RSS | 内置单位与 SHA-256 验收 | 适用场景 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| **AgentBuf（`AGBUF001`）** | Python 标准库（可选 C++23 扩展） | 17,000,040 B / 222 B | 414.74 ms（纯 Python）；310.47 ms（自动原生） | 43.2 MiB | 是（`schema_mismatch`、`digest_mismatch`、浮点有限性） | 零依赖 Python 工具与 AI Agent 定长数值表安全交接 |
| **JSON 行数组** | Python 标准库 | 22,670,001 B / 222 B | 1,067.96 ms | 236.9 MiB | 需自行封装校验 | 极小批次（`<= 100` 行）、文本与嵌套结构 |
| **JSON 对象数组** | Python 标准库 | 51,670,001 B / 222 B | 1,624.11 ms | 384.6 MiB | 需自行封装校验 | 小规模自描述记录或人工排查 |
| **MessagePack** | 第三方包 | 11,848,005 B / 222 B | 900.40 ms | 197.5 MiB | 需自行封装校验 | 100–10,000 行通用紧凑二进制数据 |
| **Protobuf** | 第三方包 + 代码生成 | 961,616 B + 208 B（10 万小整数）；2,000,224 B 合计（10 万 64 位大整数） | — | 85.3 MiB（10 万内存） | 需自行封装校验 | 跨语言 RPC、可变长 varint 与可选字段演进 |
| **Apache Arrow IPC** | 第三方原生包（`pyarrow`） | 17,035,712 B / 222 B | 660.95 ms | 84.3 MiB | 需自行封装校验 | 原生列式向量计算（单/双列原生求和 0.176–0.201 ms，高于进程启动开销） |

如果数据只有几十行或以文本结论为主，直接使用 JSON 即可；如果上下游已经在用 Arrow 或 NumPy 向量化内核，直接使用 Arrow IPC 更合适。AgentBuf 填补的是两者之间的空白：无需安装第三方依赖，即可在工具和 Agent 之间低内存、强校验地交接定长数值表。

## 消费者如何验收

JSON 引用固定包含 5 个键：`version`、`path`、`schema`、`rows` 和 `sha256`。每个字段由 `(字段名, 类型码, 单位)` 三项组成（外层和每列均仅接受精确 `tuple` 或 `list`）。

| 类型码 | 值 | 字节数 |
| --- | --- | ---: |
| `b`、`h`、`i`、`q` | 有符号整数 | 1、2、4、8 |
| `d` | 有限的 IEEE 754 双精度浮点数 | 8 |

整数列只接受范围内的内置 `int`。浮点列也接受能无损转换的整数。编解码会保留零的正负号和非正规数，拒绝布尔值、`None`、NaN 和正负无穷。

`read_buffer` 和 `open_verified` 先用消费者的字段定义核对引用，再检查推导总长度（`40 + rows * W`）与固定 40 字节 `AGBUF001` 头部（魔数 + `schema_sha256`），最后扫描整批数据，验证摘要和浮点值的有限性。如果生产者把单位从 `ms` 改成 `us`，即使新摘要与数据一致，仍会触发 `StructureError`，错误码为 `schema_mismatch`。

**信任边界**　消费者可以用可信引用中的 SHA-256 摘要检测数据变化。能同时替换引用和数据的人也能重新计算摘要。需要确认来源时，请另行验证发送方身份，并在读取期间保持共享文件不被外部截断或修改。

## API 速查

| 调用 | 行为 |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | 单遍读取记录，返回 `(bytes, Reference)`。 |
| `publish(root, path, schema, rows)` | 创建只读文件，返回带相对路径的引用。 |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | 接受文件引用或原始 JSON，拒绝根目录以下的符号链接和非普通文件。 |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | 在不可变引用与紧凑 UTF-8 JSON 之间转换。解析时拒绝重复键。 |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | 数据必须是内置 `bytes`。引用支持 `path=None` 的内存 `Reference` 或原始 JSON 字符串、字节串。直接传字典会触发 `TypeError`。 |
| `batch[i]` / `batch[start:stop]` | 返回单行元组或多行列表，支持负下标。 |
| `batch.column(name, *, start=None, stop=None)` | 逐个返回单列标量，额外空间为常数级。 |
| `batch.scan(columns=None, *, start=None, stop=None)` | 按字段原顺序逐行返回元组。需要列表时使用 `to_list`。 |
| `preload(*, required=False)` | 供常驻 worker 预加载可选 C++23 包 `agentbuf-native`（返回 `bool`；缺失且 `required=True` 时抛出 `ImportError`）。 |

建议用 `with` 管理批次。关闭后仍可读取元数据和行数，读取数据或继续未结束的迭代器会触发 `ValueError`。所有协议异常统一继承自 `AgentBufError` 并携带 `.code`（`VersionError`、`StructureError`、`PathError`、`LimitError`、`IntegrityError`、`ValueDomainError`、`PublishCommittedError`）。

## 限制、适用范围与非目标

- `pack_rows` 和 `read_buffer` 默认每批最多 **8 MiB**，包含头部。双方可分别用 `max_bytes` 调整预算。打包读到第一条超限记录时立即抛出 `LimitError`，不会落盘。
- `parse_ref` 默认最多接受 **128 KiB** 的 UTF-8 JSON。字段数为 1 至 256 个，字段定义编码后最多 65,536 字节。
- 规范的 `version: 1` JSON 引用与固定 40 字节头部的小端二进制布局 `AGBUF001` 见[规范线协议](PROTOCOL.md)、[固定字节向量](tests/vectors.py)和[验收测试](tests/test_reference.py)。
- `open_verified` 默认每个文件最多 **256 MiB**，传入 `max_bytes=None` 可取消限制。超过 **1 MiB** 时使用只读内存映射。发布需要支持硬链接的本地文件系统。
- **v0.1 非目标**：变长字符串、嵌套对象、内置压缩、网络拉取、发送方身份鉴权及共享文件自动过期清理。

## 运行测试

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

第二条命令验证 8 MiB 内存边界，第三条命令流式发布百万行数据，再用稀疏文件验证 256 MiB 读取边界。第四条命令用管道连接两个进程，检查各自导入模块后由 `tracemalloc` 跟踪的 Python 分配峰值是否低于 8 MiB。三项资源检查均报告进程峰值 RSS。macOS 的单位为字节，Linux 的单位为 KiB。批次大小预算不包含解释器和内存分配开销。

## 验证与安全保障

AgentBuf 将全部验证工具链隔离在 [`verification/`](verification/README.zh-CN.md) 目录中，不向 `agentbuf` 或 `agentbuf-native` 引入任何运行时或打包依赖。完整性质映射与复现命令见 [verification/README.zh-CN.md](verification/README.zh-CN.md)（[English](verification/README.md)）：

- **受限作用域 Z3 模型证明（`verification/formal_proofs.py`）**：证明协议算术与状态机模型不变量（`1..256` 列偏移 `<= 2040` 与 `stride <= 2048`、字节预算下界与 `u64` 无回绕、`1 MiB` 分块对齐、C++23 `PY_SSIZE_T_MAX` 扩容与迭代器边界、IEEE 754 `binary64` 位掩码等价性与 `-0.0`/次正规数保留、`b/h/i/q` 有符号整数域、9 步失败闭合校验优先级及 POSIX 硬链接原子提交/清理边界），并配备 8 组反空洞负向变异检验与模型到代码一致性核验。
- **Hypothesis 性质与差分测试（`verification/test_properties.py`）**：覆盖随机 Schema、混合行流、`NATIVE_THRESHOLD`（`16,384`）阈值边界、全部 6 个 `_NATIVE_EXPORTS` 符号、纯 Python 与原生逐字节等价性、31 个封闭 `AgentBufError` 错误码强制检查、`Batch`/`mmap` 关闭失效与 CPython 引用计数稳定性。
- **ASan + UBSan 与纯 C++23 模糊测试（`verification/run_sanitizers.py`、`verification/fuzz_native.cpp`）**：以 `-fsanitize=address,undefined` 编译测试 `_native.cpp`，并通过与 `_native.cpp` 共用的生产头文件 [`_kernels.hpp`](native/src/agentbuf_native/_kernels.hpp) 运行 `fuzz_native.cpp`。
- **范围外信任边界**：Z3 证明针对协议数学与状态机模型，而非 CPython 解释器或编译器机器码的机械化全程序证明；OS 内核与 POSIX 文件系统语义、硬件/FPU 本身可靠性、CPython 运行时正确性、发送方身份鉴权及批次打开期间的外部并发文件篡改位于验证边界之外。

## 性能

[AGBUF001 跨格式基准](benchmarks/reports/agbuf001-cross-format/README.zh-CN.md)基于固化后的规范线协议与最小 TCB 跑完了完整 `binary.py` 与 `handoff.py` 矩阵（Apple M4 Pro、CPython 3.14.3，每组 10 轮）。在 10 万行小整数内存测试（打包、验收与单列求和）中，AgentBuf 纯 Python 耗时 **18.295 ms**、自动原生耗时 **9.489 ms**，快于 `struct`（`38.864 ms`）、Arrow IPC（`40.124 ms`）、Protobuf（`44.174 ms`）和 MessagePack（`71.321 ms`）；在 100 万行双进程文件交接中，AgentBuf 端到端耗时 **414.74 ms**（纯 Python）与 **310.47 ms**（自动原生），快于 Arrow IPC（`660.95 ms`）、MessagePack（`900.40 ms`）、JSON 行数组（`1,067.96 ms`）与 JSON 对象数组（`1,624.11 ms`）。

消融基准、主机抖动审计与复现命令见 [benchmarks/README.zh-CN.md](benchmarks/README.zh-CN.md) 与 [AGBUF001 Agent 与系统微基准消融报告](benchmarks/reports/agbuf001-ablation/README.zh-CN.md)：

- **`publish()` 耗时构成（`auto` 原生 vs. 纯 Python）**：10 万行 `small`（`auto`，`3.0667 ms`）中行编码占 `49.5%`（`1.5191 ms`）、SHA-256 占 `17.9%`（`0.5477 ms`）、`fchmod`+`fsync`+`close` 占 `11.4%`（`0.3493 ms`）、`os.link`+`unlink` 占 `10.9%`（`0.3347 ms`）、写入刷新占 `6.1%`（`0.1862 ms`），而纯 Python 下行编码占比达 `94.1%`（总计 `12.8851 ms`）；100 万行（`auto`，`22.7650 ms`）下编码（`67.6%`）与 SHA-256（`23.0%`）占主体（`fsync` `1.2%`、`link` `1.4%`）；100 行小文件（`0.5218 ms`）则由 POSIX 元数据（`59.4%` 硬链接 + `15.0%` `fsync` + `15.6%` 写入）主导。10 万行 `mixed` 下 C++23 `all_finite_doubles` 将浮点校验从 `3.0305 ms` 降至 `0.0271 ms`（**112×**）。
- **冷启动子进程 vs. 常驻进程（`auto`）**：在 `100–100,000` 行双进程冷启动文件交接中，Python 启动、模块导入与管道帧占端到端总耗时的 `78.4%–98.0%`（`66.97–83.636 ms` vs. 常驻进程 `1.098–13.905 ms`，提速 **6.0×–61.0×**；100 万行 `159.667 ms` vs. `88.659 ms`）。
- **Linux CI 实测归档（[Run `50803247757`](benchmarks/reports/agbuf001-linux-ci/README.zh-CN.md)，`Linux 7.0.0-1024-azure` x86_64、CPython 3.14.3）**：在 `AMD EPYC 9V45` 上，`mincore` 实测冷读 `0 / 4,151` 个 4-KiB 页驻留（验收 `48.998 ms`）、热读 `4,151 / 4,151` 页驻留（验收 `8.545 ms`）；10 万行小整数内存耗时 **`20.499 ms`**（纯 Python）/ **`6.453 ms`**（自动原生），快于 `struct`/Arrow/Protobuf/MessagePack（`46.563–79.836 ms`）；100 万行文件交接耗时 **`636.75 ms`**（纯 Python）/ **`408.81 ms`**（自动原生，其中 `mmap` 单列扫描 `6.597 ms`），快于 MessagePack/Arrow/JSON（`1,147.19–2,373.74 ms`）。在 `Intel Xeon 6973P-C` 上，Azure 虚拟盘 `fsync` 占大批量 `publish()` 的 `70.1%`–`76.6%`，且 `82.91 ms` 冷启动导入使常驻进程在 `100–100,000` 行快 **14.7×–238.5×**。

需要控制内存时使用 `column` 或 `scan`；连续切片和 `to_list` 直接解包为列表，会一次性分配所选的全部行。

## 常见问题（FAQ）

### 为什么不直接在工具或 Agent 之间传 JSON、CSV 或 `pickle`？

JSON 和 CSV 没有内建的定长二进制边界、单位校验或 SHA-256 绑定，接收端解析 100 万行 JSON 数组时消费者峰值 RSS 高达 `236.9–384.6 MiB`（AgentBuf 为 `43.2 MiB`）。`pickle` 在反序列化时会执行任意对象构造代码，不适合跨工具边界。AgentBuf 只在严格字段与范围校验后读取被动定长数值字节。

### 如何表示缺失值或 NaN？

`d` 列在编码与解码时都严格拒绝 `NaN` 和 `±Infinity`（`ValueDomainError`）。缺失值应使用独立的有效性标志列（例如 `("score_valid", "b", "flag")`），由上层统计逻辑过滤占位行。

### 可选的 `agentbuf-native` C++23 扩展何时生效？

`agentbuf` 纯 Python wheel 无需任何原生依赖即可完整运行。当系统中同时安装了 `agentbuf-native` 时，`16,384` 行及以下批次仍走纯 Python 以免除 `dlopen` 启动开销；超过 `16,384` 行自动懒加载 `_native`，常驻进程也可在启动时调用 `agentbuf.preload()` 预加载。

### `open_verified` 如何防御路径穿越与符号链接攻击？

调用方必须独立指定可信 `root` 目录。`open_verified` 在任何路径规范化之前先按 `/` 切分相对 `path`，拒绝空段、`.`、`..`、反斜杠与控制字符，逐级以 `O_DIRECTORY | O_NOFOLLOW` 打开目录，再以 `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` 打开目标并检验 `S_ISREG`，防止 FIFO 命名管道或设备文件阻塞读端。

## 许可证

本项目采用 [Apache License 2.0](LICENSE) 开源许可证。
