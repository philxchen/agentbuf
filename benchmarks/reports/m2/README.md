# AgentBuf 跨格式内存基准复测

2026-12-20 · Apple M4 Pro · macOS 27.3 arm64 · CPython 3.14.3 · 交流供电，低电量模式关闭。

两次完整运行各覆盖 5 种实现、6 种负载、5 轮，每次 150 个独立子进程，均通过 20 项拒绝检查和 M1 对比审计。下表逐指标取合并后 10 个原始样本的中位数。总耗时从打包到验收和求和结束，单独测量的全表展开不计入总耗时。各阶段中位数相加可能与总耗时中位数不同。

## 10 万行小整数

| 实现 | 表 B | 引用 B | 打包 ms | 验收并求和 ms | 总耗时 ms | 峰值 RSS MiB |
|---|---:|---:|---:|---:|---:|---:|
| AgentBuf | 1,700,095 | 237 | 39.19 | 7.12 | 46.50 | 61.2 |
| struct | 1,700,000 | 235 | 34.16 | 2.77 | 36.86 | 67.2 |
| MessagePack | 1,184,805 | 236 | 32.57 | 33.98 | 66.63 | 61.7 |
| Protobuf | 961,616 | 236 | 36.06 | 4.51 | 40.59 | 85.2 |
| Arrow IPC | 1,700,576 | 234 | 36.40 | 0.65 | 37.06 | 110.4 |

## AgentBuf 各负载总耗时

| 负载 | 行数 | M1 ms | 首次 ms | 复核 ms | 合并 ms | 较 M1 |
|---|---:|---:|---:|---:|---:|---:|
| 小整数 | 100 | 0.1378 | 0.1175 | 0.1106 | 0.1140 | -17.3% |
| 小整数 | 1,000 | 0.5506 | 0.5062 | 0.5119 | 0.5091 | -7.5% |
| 小整数 | 10,000 | 4.7650 | 4.6212 | 4.6810 | 4.6511 | -2.4% |
| 小整数 | 100,000 | 47.0238 | 45.5588 | 46.8595 | 46.4979 | -1.1% |
| 混合浮点 | 100,000 | 55.8717 | 54.2497 | 54.5315 | 54.5019 | -2.5% |
| 大整数 | 100,000 | 47.4025 | 47.6834 | 47.3089 | 47.4961 | +0.2% |

首轮 100 行 AgentBuf 全表展开的相对变化较大，因此复跑了整个矩阵。该项展开中位数按 M1、首次、复核依次为 8.125 µs、11.167 µs、7.625 µs。各次运行使用相同随机种子。没有预设回归阈值，后台负载未控制，历史耗时差异不能单独归因于 M2。

10 万行大整数的全表展开在两次运行中分别比基线多用 5.9% 和 5.7% 的时间，合并后由 12.85 ms 升至 13.59 ms。该项与单列求和分开计时。

## 测量边界与记录

测量时使用 M2 工作树，运行时源码和基准脚本逐文件匹配提交 `026727878dc1c7cca705d563db22be166a6773f3`。两次运行前后均核对源码哈希。依赖为 msgpack 1.2.4、protobuf 7.37.1、pyarrow 26.0.1 和 numpy 2.5.5。计时不含启动、导入和输入生成。struct 已知字段偏移，Arrow 使用原生归约，MessagePack 在验收时构造元组。各适配器的检查范围见[基准说明](../../README.md)。

表和引用为逻辑字节数。未通过管道或网络传输表数据，未测文件读写、mmap、模型 Token 或 Linux。峰值 RSS 包括解释器、输入、缓冲和展开输出。macOS 原始值以字节计，Linux 以 KiB 计，CSV 统一为字节。

[10 轮汇总](combined-10.csv) · [M1 基线](../../baselines/m1/medians.csv) · [源码哈希](source.sha256)

- 首次 2026-12-20T22:28:34+08:00 至 2026-12-20T22:29:17+08:00 · [原始样本](first/samples.csv) · [中位数](first/medians.csv) · [环境](first/metadata.json)
- 复核 2026-12-20T22:29:20+08:00 至 2026-12-20T22:31:09+08:00 · [原始样本](repeat/samples.csv) · [中位数](repeat/medians.csv) · [环境](repeat/metadata.json)

在仓库根目录执行以下命令，可核对本次测量的源码并分别审计两组存档。后续版本若修改源码，请在上述提交对应的代码版本中核对哈希。两组均与 M1 的计时代码、平台、Python、依赖版本和逻辑字节数一致。

```sh
shasum -a 256 -c benchmarks/reports/m2/source.sha256
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/reports/m2/first
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/reports/m2/repeat
```

以下命令记录这两次运行。再次测量时请另选输出目录保留已有结果。

```sh
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/m2-20261220-2228
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/m2-20261220-2228
PYTHONPATH=src uv --no-cache run --python 3.14.3 --script benchmarks/binary.py --repeats 5 --out benchmarks/results/m2-20261220-2228-repeat
uv --no-cache run --no-project python -B benchmarks/compare.py benchmarks/results/m2-20261220-2228-repeat
```
