# AgentBuf

[English](README.md) · 简体中文

AgentBuf 用于在 Python 工具之间交换定长数值表。生产者把记录打包成二进制数据和一条 JSON 引用。消费者用自己预先定义的字段和单位验收整批数据，通过后才能读取第一行。

**M5.2 · 开发版 0.1.0rc2.dev0 · Python 3.11+ · macOS 和 Linux · 纯标准库 wheel + 可选 `agentbuf-native` C++23 扩展**

如果两个工具共享目录或已有传输字节的通道，又需要严格核对字段名、类型、顺序和单位，就可以使用 AgentBuf。例如，计时工具把测量记录交给统计工具，后者核对单位、计算总耗时，只把汇总结果返回给模型。

[协议规范与固定向量](PROTOCOL.md) · [M5.2 性能与三层调度基准](benchmarks/reports/m5.2/README.zh-CN.md)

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

[CI](.github/workflows/ci.yml) 配置覆盖两个系统上的 CPython 3.11–3.15。安装包无需第三方库或 AgentBuf 原生扩展。示例和基准脚本保留在仓库中。

## 快速上手

在仓库根目录用 [uv](https://docs.astral.sh/uv/) 运行以下示例，直接加载源码。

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

## 消费者如何验收

JSON 引用包含引用版本、二进制格式、有序字段定义、行数、字节数和 SHA-256 摘要。每个字段由 `(字段名, 类型码, 单位)` 三项组成。

| 类型码 | 值 | 字节数 |
| --- | --- | ---: |
| `b`、`h`、`i`、`q` | 有符号整数 | 1、2、4、8 |
| `d` | 有限的 IEEE 754 双精度浮点数 | 8 |

整数列只接受范围内的内置 `int`。浮点列也接受能无损转换的整数。编解码会保留零的正负号和非正规数，拒绝布尔值、`None`、NaN 和正负无穷。

`read_buffer` 和 `open_verified` 先用消费者的字段定义核对引用，再检查总长度和规范头部，最后扫描整批数据，验证摘要和浮点值的有限性。如果生产者把单位从 `ms` 改成 `us`，即使新摘要与数据一致，仍会触发 `StructureError`，错误码为 `schema_mismatch`。

**信任边界**　消费者可以用可信引用中的 SHA-256 摘要检测数据变化。能同时替换引用和数据的人也能重新计算摘要。需要确认来源时，请另行验证发送方身份。

## API 速查

| 调用 | 行为 |
| --- | --- |
| `pack_rows(schema, rows)` | 单遍读取记录，返回 `(bytes, Reference)`。 |
| `publish(root, path, schema, rows)` | 创建只读文件，返回带相对路径的引用。 |
| `open_verified(root, ref, expected_schema=...)` | 接受文件引用或原始 JSON，拒绝根目录以下的符号链接和非普通文件。 |
| `dump_ref(ref)` / `parse_ref(raw)` | 在不可变引用与紧凑 UTF-8 JSON 之间转换。解析时拒绝重复键。 |
| `read_buffer(payload, ref, expected_schema=...)` | 数据必须是内置 `bytes`。引用支持不带路径的 `Reference` 或原始 JSON 字符串、字节串。直接传字典会触发 `TypeError`。 |
| `batch[i]` / `batch[start:stop]` | 返回单行元组或多行列表，支持负下标。 |
| `batch.column("ms")` | 逐个返回单列标量，额外空间为常数级。 |
| `batch.scan(["id", "score"])` | 按字段原顺序逐行返回元组。需要列表时使用 `to_list`。 |
| `preload(*, required=False)` | 供常驻 worker 预加载可选 C++23 包 `agentbuf-native`（返回 `bool`；缺失且 `required=True` 时抛出 `ImportError`）。 |

建议用 `with` 管理批次。关闭后仍可读取元数据和行数，读取数据或继续未结束的迭代器会触发 `ValueError`。

## 限制和适用范围

- `pack_rows` 和 `read_buffer` 默认每批最多 **8 MiB**，包含头部。双方可分别用 `max_bytes` 调整预算。打包读到第一条超限记录时立即抛出 `LimitError`，不会落盘。
- `parse_ref` 默认最多接受 **128 KiB** 的 UTF-8 JSON。字段数为 1 至 256 个，字段定义编码后最多 65,536 字节。
- 引用 v1 与小端二进制布局 `ISRROW01` 独立版本化。可查阅[固定字节向量](tests/vectors.py)和[验收测试](tests/test_reference.py)。
- `open_verified` 默认每个文件最多 **256 MiB**，传入 `max_bytes=None` 可取消限制。超过 **1 MiB** 时使用只读内存映射。发布需要支持硬链接的本地文件系统。

## 运行测试

```sh
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_memory_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_storage_limit.py
PYTHONPATH=src uv --no-cache run --no-project python -B tests/check_handoff.py
```

第二条命令验证 8 MiB 内存边界，第三条命令流式发布百万行数据，再用稀疏文件验证 256 MiB 读取边界。第四条命令用管道连接两个进程，检查各自导入模块后由 `tracemalloc` 跟踪的 Python 分配峰值是否低于 8 MiB。三项资源检查均报告进程峰值 RSS。macOS 的单位为字节，Linux 的单位为 KiB。批次大小预算不包含解释器和内存分配开销。

## 性能

[M5.2 基准报告](benchmarks/reports/m5.2/README.zh-CN.md)在 Apple M4 Pro（CPython 3.14.3）上对比了 `ace3751` 基线与 M5.2 纯 Python、自动三层调度和常驻预加载表现。纯 Python 100 行生成器打包（`pack_rows` + `dump_ref`）在首调（`159.42 µs -> 66.94 µs`）、次调（`49.42 µs -> 22.62 µs`）与稳态（`33.72 µs -> 15.56 µs`）分别提速 **58.0%**、**54.2%** 和 **53.9%**；安装 `agentbuf-native` 后，十万行混合型打包分别降至 `4.187 ms`（自动，−85.9%）与 `3.337 ms`（常驻，−88.7%）。

[M4.2 消融实验](benchmarks/reports/m4.2/README.md)逐个回退优化过的模块，测量每项改动的影响。需要控制内存时使用 `column` 或 `scan`。连续切片和 `to_list` 直接解包为列表，会一次性分配所选的全部行。

[M4 基准](benchmarks/reports/m4/README.md)直接测量已安装的 wheel，覆盖 100 行、距离 8 MiB 上限仅差 16 字节的内存批次和百万行文件。每次文件验收前检查冷、热缓存的页面驻留状态，并单独计时全表展开。以下跨格式对比沿用各自的历史版本与负载。

[双进程文件基准](benchmarks/reports/m3/README.md)中，AgentBuf 交接百万行合成整数记录，从进程启动、发布、验收、三次列求和到退出的中位耗时为 **492 ms**。100 行和 1 万行时，JSON 行数组和 MessagePack 的全流程耗时更低。每个组合在 Apple M4 Pro 上测量 10 次。

在 Apple M4 Pro 上，M2.1 对 10 万条计时记录的打包中位耗时从 39.19 ms 降至 **14.10 ms**，打包、验收和单列求和总耗时为 **21.31 ms**。增加一个浮点字段后，打包耗时较 M2 下降 9.1%。这些数字仅计内存操作。

[M2.1 跨格式结果与百万行文件补测](benchmarks/reports/m2.1/README.md) · [M2 复测](benchmarks/reports/m2/README.md) · [M1 基线与测量方法](benchmarks/RESULTS.zh-CN.md)
