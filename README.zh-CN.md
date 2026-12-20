# AgentBuf

[English](README.md) · 简体中文

AgentBuf 用于在 Python 工具之间交换定长数值表。生产者把记录打包成二进制数据和一条 JSON 引用。消费者用自己预先定义的字段和单位验收整批数据，通过后才能读取第一行。

**M2 · 内存与本地共享文件 · Python 3.11+ · 运行时仅依赖标准库**

如果两个工具共享目录或已有传输字节的通道，又需要严格核对字段名、类型、顺序和单位，就可以使用 AgentBuf。例如，计时工具把测量记录交给统计工具，后者核对单位、计算总耗时，只把汇总结果返回给模型。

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

调用方应独立指定可信根目录，提前创建父目录。发布时逐行写入临时文件，通过硬链接提交。目标已存在会触发 `FileExistsError`。如果提交后清理临时文件失败，可从 `PublishCommittedError.ref` 取得已发布文件的引用。所有消费者关闭批次前，调用方须保证文件内容不变，并自行管理保留期。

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
```

第二条命令验证 8 MiB 内存边界，第三条命令流式发布百万行数据，再用稀疏文件验证 256 MiB 读取边界。两者均报告进程峰值 RSS。macOS 的单位为字节，Linux 的单位为 KiB。批次大小预算不包含解释器和内存分配开销。

## 性能基线

[M1 基准报告](benchmarks/RESULTS.zh-CN.md) 对比了 AgentBuf、Python struct、MessagePack、Protobuf 和 Arrow IPC 在六组模拟数据上的表现。Apple M4 Pro 上，AgentBuf 对 10 万条计时记录打包、验收并求和的中位耗时为 **47.02 ms**。若已有打包好的数据，验收与求和耗时 **7.37 ms**。两项均只计内存操作。

[查看中位数](benchmarks/baselines/m1/medians.csv) · [复跑与对比](benchmarks/RESULTS.zh-CN.md#可复现性与边界)

[M2 内存基准复测](benchmarks/reports/m2/README.md) 共记录 300 个样本。10 万条计时记录的打包、验收和求和总耗时中位数为 **46.50 ms**。计时范围不含文件发布与内存映射。
