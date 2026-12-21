# AgentBuf：面向 Python 工具与 AI Agent 的定长数值表二进制交接协议

[English](README.md) · 简体中文

**零第三方依赖的 Python 定长数值表安全交接与二进制序列化库。** 生产者将定长数值记录打包为规范的 `ISRROW01` 字节（内存缓冲或硬链接提交的共享只读文件），只把一条紧凑的 JSON `Reference` 交给消费者；消费者独立核对字段名、类型、顺序、单位、字节长度、IEEE 754 有限性与全量 SHA-256 摘要后，才允许读取第一行数据。

**M5.2 · 开发版 `0.1.0rc2.dev0` · Python 3.11–3.15 · macOS 与 Linux · 纯标准库 wheel（`agentbuf`）+ 可选 C++23 原生加速（`agentbuf-native`）**

[二进制协议与固定向量](PROTOCOL.md) · [M5.2 调度基准](benchmarks/reports/m5.2/README.zh-CN.md) · [M5.2 跨格式基准](benchmarks/reports/m5.2-cross-format/README.zh-CN.md) · [双进程示例](examples/) · [GitHub 仓库](https://github.com/philxchen/agentbuf) · [问题反馈](https://github.com/philxchen/agentbuf/issues)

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
- [性能](#性能)
- [常见问题（FAQ）](#常见问题faq)

## 为什么使用 AgentBuf

在本地多 Agent 协作、工具进程流水线与评估脚本中，工具之间经常需要交换计时采样、传感器数据、批量指标等定长数值表。如果直接通过 JSON 管道或模型上下文传递大表，会造成传输体积膨胀、接收端反序列化内存峰值过高，也缺少单位与整批完整性约束。

AgentBuf 将**轻量的控制引用**与**定长二进制表本体**分离：

- **AI Agent 按引用交接（Pass-by-Reference）**：生产者将大表写入共享文件或字节通道，仅把约 200–264 字节的 JSON `Reference` 交给调度器或下游工具；消费者独立验收并按列计算后，只向模型返回汇总结果或错误码。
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

这组数据生成 **110 字节的二进制表**和 **203 字节的 JSON 引用**。跨进程时，调用方需要通过自己的通道传送两部分，合计 313 字节，另计传输封装。示例在单进程内运行，没有网络传输。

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

两个示例分别向管道写入 229 和 264 字节的引用。共享目录 `$root` 下保留 110 字节的 `batches/demo.bin` 和 17,000,095 字节的 `runs/timing.bin`。重复演示请使用新目录。验收失败时消费者以非零状态退出，只向标准错误写入原因。可在[交接测试](tests/test_handoff.py)中查看数据、单位和行数被篡改的样本。

## 与 JSON、MessagePack、Protobuf、Arrow IPC 对比

下表汇总了基于 4 列整数计时样本（Apple M4 Pro、CPython 3.14.3、未压缩数据、开启完整验收检查）的实测差异与定位边界，完整条件见 [M5.2 跨格式基准](benchmarks/reports/m5.2-cross-format/README.zh-CN.md)、[M5.2 调度基准](benchmarks/reports/m5.2/README.zh-CN.md)、[M3 双进程基准](benchmarks/reports/m3/README.md)与 [M1/M2.1 内存基准](benchmarks/README.md)。

| 格式 | 运行时依赖 | 100 万行文件 / 引用体积 | 100 万行双进程中位耗时 | 消费者峰值 RSS | 内置单位与 SHA-256 验收 | 适用场景 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| **AgentBuf（`ISRROW01`）** | Python 标准库（可选 C++23 扩展） | 17,000,095 B / 264 B | 407.42 ms（纯 Python）；304.87 ms（自动原生） | 43.3–43.4 MiB | 是（`schema_mismatch`、`digest_mismatch`、浮点有限性） | 零依赖 Python 工具与 AI Agent 定长数值表安全交接 |
| **JSON 行数组** | Python 标准库 | 22,670,001 B / 265 B | 1,049.45 ms | 235.2 MiB | 需自行封装校验 | 极小批次（`<= 100` 行）、文本与嵌套结构 |
| **JSON 对象数组** | Python 标准库 | 51,670,001 B / 268 B | 1,612.36 ms | 382.9 MiB | 需自行封装校验 | 小规模自描述记录或人工排查 |
| **MessagePack** | 第三方包 | 11,848,005 B / 263 B | 874.12 ms | 196.5 MiB | 需自行封装校验 | 100–10,000 行通用紧凑二进制数据 |
| **Protobuf** | 第三方包 + 代码生成 | 961,616 B + 236 B（10 万小整数）；2,000,253 B 合计（10 万 64 位大整数，M1/M2.1） | — | 85.2 MiB（10 万内存） | 需自行封装校验 | 跨语言 RPC、可变长 varint 与可选字段演进 |
| **Apache Arrow IPC** | 第三方原生包（`pyarrow`） | 17,035,712 B / 261 B | 647.18 ms | 84.2 MiB | 需自行封装校验 | 原生列式向量计算（单/双列原生求和 0.178–0.197 ms，高于进程启动开销） |

如果数据只有几十行或以文本结论为主，直接使用 JSON 即可；如果上下游已经在用 Arrow 或 NumPy 向量化内核，直接使用 Arrow IPC 更合适。AgentBuf 填补的是两者之间的空白：无需安装第三方依赖，即可在工具和 Agent 之间低内存、强校验地交接定长数值表。

## 消费者如何验收

JSON 引用包含引用版本、二进制格式、有序字段定义、行数、字节数和 SHA-256 摘要。每个字段由 `(字段名, 类型码, 单位)` 三项组成。

| 类型码 | 值 | 字节数 |
| --- | --- | ---: |
| `b`、`h`、`i`、`q` | 有符号整数 | 1、2、4、8 |
| `d` | 有限的 IEEE 754 双精度浮点数 | 8 |

整数列只接受范围内的内置 `int`。浮点列也接受能无损转换的整数。编解码会保留零的正负号和非正规数，拒绝布尔值、`None`、NaN 和正负无穷。

`read_buffer` 和 `open_verified` 先用消费者的字段定义核对引用，再检查总长度和规范头部，最后扫描整批数据，验证摘要和浮点值的有限性。如果生产者把单位从 `ms` 改成 `us`，即使新摘要与数据一致，仍会触发 `StructureError`，错误码为 `schema_mismatch`。

**信任边界**　消费者可以用可信引用中的 SHA-256 摘要检测数据变化。能同时替换引用和数据的人也能重新计算摘要。需要确认来源时，请另行验证发送方身份，并在读取期间保持共享文件不被外部截断或修改。

## API 速查

| 调用 | 行为 |
| --- | --- |
| `pack_rows(schema, rows, *, max_bytes=8_388_608)` | 单遍读取记录，返回 `(bytes, Reference)`。 |
| `publish(root, path, schema, rows)` | 创建只读文件，返回带相对路径的引用。 |
| `open_verified(root, ref, *, expected_schema, max_bytes=268_435_456)` | 接受文件引用或原始 JSON，拒绝根目录以下的符号链接和非普通文件。 |
| `dump_ref(ref)` / `parse_ref(raw, *, max_ref_bytes=131_072)` | 在不可变引用与紧凑 UTF-8 JSON 之间转换。解析时拒绝重复键。 |
| `read_buffer(payload, ref, *, expected_schema, max_bytes=8_388_608)` | 数据必须是内置 `bytes`。引用支持不带路径的 `Reference` 或原始 JSON 字符串、字节串。直接传字典会触发 `TypeError`。 |
| `batch[i]` / `batch[start:stop]` | 返回单行元组或多行列表，支持负下标。 |
| `batch.column(name, *, start=None, stop=None)` | 逐个返回单列标量，额外空间为常数级。 |
| `batch.scan(columns=None, *, start=None, stop=None)` | 按字段原顺序逐行返回元组。需要列表时使用 `to_list`。 |
| `preload(*, required=False)` | 供常驻 worker 预加载可选 C++23 包 `agentbuf-native`（返回 `bool`；缺失且 `required=True` 时抛出 `ImportError`）。 |

建议用 `with` 管理批次。关闭后仍可读取元数据和行数，读取数据或继续未结束的迭代器会触发 `ValueError`。所有协议异常统一继承自 `AgentBufError` 并携带 `.code`（`VersionError`、`StructureError`、`PathError`、`LimitError`、`IntegrityError`、`ValueDomainError`、`PublishCommittedError`）。

## 限制、适用范围与非目标

- `pack_rows` 和 `read_buffer` 默认每批最多 **8 MiB**，包含头部。双方可分别用 `max_bytes` 调整预算。打包读到第一条超限记录时立即抛出 `LimitError`，不会落盘。
- `parse_ref` 默认最多接受 **128 KiB** 的 UTF-8 JSON。字段数为 1 至 256 个，字段定义编码后最多 65,536 字节。
- 引用 v1 与小端二进制布局 `ISRROW01` 独立版本化。可查阅[协议规范](PROTOCOL.md)、[固定字节向量](tests/vectors.py)和[验收测试](tests/test_reference.py)。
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

## 性能

[M5.2 跨格式基准](benchmarks/reports/m5.2-cross-format/README.zh-CN.md)在 `0.1.0rc2.dev0`（Apple M4 Pro、CPython 3.14.3，每组 10 轮）重跑了完整 `binary.py` 与 `handoff.py` 矩阵。在 10 万行小整数内存测试（打包、验收与单列求和）中，AgentBuf 纯 Python 耗时 **15.301 ms**、自动原生耗时 **9.343 ms**，快于 `struct`（`38.015 ms`）、Arrow IPC（`38.624 ms`）、Protobuf（`42.670 ms`）和 MessagePack（`70.658 ms`）；在 100 万行双进程文件交接中，AgentBuf 端到端耗时 **407.42 ms**（纯 Python）与 **304.87 ms**（自动原生），快于 Arrow IPC（`647.18 ms`）、MessagePack（`874.12 ms`）、JSON 行数组（`1,049.45 ms`）与 JSON 对象数组（`1,612.36 ms`）。

[M5.2 基准报告](benchmarks/reports/m5.2/README.zh-CN.md)在 Apple M4 Pro（CPython 3.14.3）上对比了 `ace3751` 基线与 M5.2 纯 Python、自动三层调度和常驻预加载表现。纯 Python 100 行生成器打包（`pack_rows` + `dump_ref`）在首调（`159.42 µs -> 66.94 µs`）、次调（`49.42 µs -> 22.62 µs`）与稳态（`33.72 µs -> 15.56 µs`）分别提速 **58.0%**、**54.2%** 和 **53.9%**；安装 `agentbuf-native` 后，十万行混合型打包分别降至 `4.187 ms`（自动，−85.9%）与 `3.337 ms`（常驻，−88.7%）。

[M4.2 消融实验](benchmarks/reports/m4.2/README.md)逐个回退优化过的模块，测量每项改动的影响。需要控制内存时使用 `column` 或 `scan`。连续切片和 `to_list` 直接解包为列表，会一次性分配所选的全部行。

[M4 基准](benchmarks/reports/m4/README.md)直接测量已安装的 wheel，覆盖 100 行、距离 8 MiB 上限仅差 16 字节的内存批次和百万行文件。每次文件验收前检查冷、热缓存的页面驻留状态，并单独计时全表展开。以下跨格式对比沿用各自的历史版本与负载。

[双进程文件基准](benchmarks/reports/m3/README.md)中，AgentBuf 交接百万行合成整数记录，从进程启动、发布、验收、三次列求和到退出的中位耗时为 **492 ms**。100 行和 1 万行时，JSON 行数组和 MessagePack 的全流程耗时更低。每个组合在 Apple M4 Pro 上测量 10 次。

在 Apple M4 Pro 上，M2.1 对 10 万条计时记录的打包中位耗时从 39.19 ms 降至 **14.10 ms**，打包、验收和单列求和总耗时为 **21.31 ms**。增加一个浮点字段后，打包耗时较 M2 下降 9.1%。这些数字仅计内存操作。

[M2.1 跨格式结果与百万行文件补测](benchmarks/reports/m2.1/README.md) · [M2 复测](benchmarks/reports/m2/README.md) · [M1 基线与测量方法](benchmarks/RESULTS.zh-CN.md)

## 常见问题（FAQ）

### 为什么不直接在工具或 Agent 之间传 JSON、CSV 或 `pickle`？

JSON 和 CSV 没有内建的定长二进制边界、单位校验或 SHA-256 绑定，接收端解析 100 万行 JSON 数组时消费者峰值 RSS 高达 `235.2–382.9 MiB`（AgentBuf 为 `43.3–43.4 MiB`）。`pickle` 在反序列化时会执行任意对象构造代码，不适合跨工具边界。AgentBuf 只在严格字段与范围校验后读取被动定长数值字节。

### 如何表示缺失值或 NaN？

`d` 列在编码与解码时都严格拒绝 `NaN` 和 `±Infinity`（`ValueDomainError`）。缺失值应使用独立的有效性标志列（例如 `("score_valid", "b", "flag")`），由上层统计逻辑过滤占位行。

### 可选的 `agentbuf-native` C++23 扩展何时生效？

`agentbuf` 纯 Python wheel 无需任何原生依赖即可完整运行。当系统中同时安装了 `agentbuf-native` 时，`16,384` 行及以下批次仍走纯 Python 以免除 `dlopen` 启动开销；超过 `16,384` 行自动懒加载 `_native`，常驻进程也可在启动时调用 `agentbuf.preload()` 预加载。

### `open_verified` 如何防御路径穿越与符号链接攻击？

调用方必须独立指定可信 `root` 目录。`open_verified` 在任何路径规范化之前先按 `/` 切分相对 `path`，拒绝空段、`.`、`..`、反斜杠与控制字符，逐级以 `O_DIRECTORY | O_NOFOLLOW` 打开目录，再以 `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` 打开目标并检验 `S_ISREG`，防止 FIFO 命名管道或设备文件阻塞读端。
