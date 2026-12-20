# M3 双进程文件交接基准

2026-12-21（上海） · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · 交流供电，低电量模式关闭

**百万行从启动到两个进程退出，AgentBuf 中位耗时 492 ms。** 生产者从 Python 整数元组生成器发布文件，消费者验收后先算单列，再算两列。AgentBuf 发布用时最短，Arrow IPC 的原生列聚合最快。100 行和 1 万行时，启动和导入占比较高，JSON 行数组、MessagePack 的总耗时都低于 AgentBuf。

## 全流程耗时

同一[测量代码](../../handoff.py)运行两次，每次 5 轮，每轮按固定种子打乱 20 个组合。每个样本新建一对进程，共 200 对。表中每格为 10 个原始样本的中位数，单位为毫秒。

| 实现 | 100 行 | 1 万行 | 10 万行 | 100 万行 |
|---|---:|---:|---:|---:|
| AgentBuf | 42.03 | 44.85 | 91.26 | 492.14 |
| JSON 对象数组 | 32.48 | 47.83 | 190.49 | 1,613.62 |
| JSON 行数组 | 32.02 | 42.22 | 131.78 | 1,033.63 |
| MessagePack | 34.05 | 41.30 | 117.22 | 856.68 |
| Arrow IPC | 120.63 | 122.88 | 163.15 | 557.83 |

## 百万行分项

| 实现 | 发布 ms | 全量验收 ms | 单列 ms | 两列 ms | 生产者 RSS MiB | 消费者 RSS MiB |
|---|---:|---:|---:|---:|---:|---:|
| AgentBuf | 234.41 | 12.08 | 68.019 | 134.804 | 25.4 | 41.4 |
| JSON 对象数组 | 748.35 | 738.12 | 20.205 | 39.622 | 29.4 | 383.0 |
| JSON 行数组 | 472.20 | 458.09 | 16.203 | 33.632 | 26.2 | 235.3 |
| MessagePack | 423.59 | 333.51 | 16.225 | 31.495 | 25.9 | 195.7 |
| Arrow IPC | 431.49 | 6.26 | 0.196 | 0.182 | 65.0 | 78.2 |

单列先求 `elapsed` 合计，随后两列分别重算 `elapsed` 和 `ok`，所以总耗时包含三次列求和。第二次测量可复用已初始化的计算内核和缓存。示例程序只做后两次求和。每次均核对 249,500,000 ms 和 500,000 两个结果。阶段计时不含解释器启动和显式预导入。全流程还包括进程启动、导入、消息传递、输出测量值及退出。各列独立取中位数。

| 实现 | 共享文件 B | 引用管道 B |
|---|---:|---:|
| AgentBuf | 17,000,095 | 264 |
| JSON 对象数组 | 51,670,001 | 268 |
| JSON 行数组 | 22,670,001 | 265 |
| MessagePack | 11,848,005 | 263 |
| Arrow IPC | 17,035,712 | 261 |

文件列记录单份文件的逻辑长度，发布后立即读取并验收全文。管道列记录生产者 stdout 到消费者 stdin 实际收发的字节数。五种方式都只发送引用。测量工具另行采集计时与校验信息。RSS 包含解释器、依赖、缓冲区与驻留映射页，按进程取峰值，macOS 原始单位为 B，Linux 为 KiB，CSV 统一存 B。未清空页缓存，后台负载未控制，未测冷盘、物理磁盘流量、网络或模型 Token。

## 可比范围

- [数据生成器](../../binary.py)的 `small` 输入含时间戳、计数、耗时和状态，四列均为整数。所有发布路径都含生成、类型和范围检查、编码、SHA-256、写文件、只读权限、fsync、硬链接提交和引用序列化。数据未压缩。
- AgentBuf 使用公开的 `publish` 和 `open_verified`。其他[适配器](../../handoff_worker.py)每批处理最多 8,192 行，按预设路径读文件，核对规范引用、字段、单位、行数、长度、摘要和整数类型。每次运行额外检查 20 个错误引用。仅 AgentBuf 实现完整的 v1 协议和路径检查。
- JSON 和 MessagePack 在验收时构建 Python 对象。Arrow 读取映射的 IPC 流并使用原生求和。AgentBuf 对大于 1 MiB 的文件使用只读映射，取列时逐行解包。数字包含相应的验证、数据表示及库初始化成本。已有列式数据、复用进程或只做聚合时，应重新测量。

## 证据与复现

测量提交为 `618f4c9869d6b85dc7932dd2366dc53e06d9854a`。两次运行的源码指纹、环境、文件与引用大小及每个组合的文件摘要一致。

- 首次运行的[样本](samples.csv)、[中位数](medians.csv)、[环境与校验值](metadata.json)
- 复测的[样本](repeat/samples.csv)、[中位数](repeat/medians.csv)、[环境与校验值](repeat/metadata.json)

从仓库根目录审计两份归档，输出合并后的 20 组中位数。审计仅依赖标准库。

```sh
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py --pooled
uv --no-cache run --no-project python -B -m unittest discover -s benchmarks -v
```

复跑需使用空闲的新输出目录。将 CPU 参数替换为实测机器型号。脚本在独立 uv 环境中安装固定版本的可选依赖。

```sh
PYTHONPATH=src UV_CACHE_DIR=.uv-cache uv run --python 3.14.3 --script benchmarks/handoff.py --cpu 'Apple M4 Pro' --out benchmarks/results/m3-new
uv --no-cache run --no-project python -B benchmarks/audit_handoff.py benchmarks/results/m3-new
```
