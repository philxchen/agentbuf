# AgentBuf 100 行首次打包耗时

[English](README.md) · 简体中文 · 2026-12-21（上海） · Apple M4 Pro · CPython 3.14.3 · uv 0.14.0 · [M5.1 正式基准](../m5.1/README.zh-CN.md)

**100 行只打包一次时，纯 Python 方案最快。** Linux 的额外时间主要来自加载 C++ 扩展及其动态依赖。仅改变链接选项就把原生首调从 671.6 µs 降到 234.5 µs。纯 Python 检查摘要格式的实验从 165.1 µs 降到 131.1 µs。所有试验只修改临时副本，未改变发行包、生产代码或 M5.1 的测量数据。

## 单项对照

[汇总](summary.txt) · [诊断脚本](diagnose.py) · [输入和运行环境](linux-final/metadata.json)

每个系统两轮，每种方案 56 个独立进程，轮换并逆转顺序。单位 µs，每格为对应方案的中位数。稳定调用取每进程三组、每组 30 次打包的平均值的中位数，再跨进程取中位数。首次、第二次和稳定调用分别统计。

| 方案 | Linux 首次 | Linux 第二次 | Linux 稳定调用 | macOS 首次 |
| --- | ---: | ---: | ---: | ---: |
| 标准 Python | 165.1 | 44.1 | 32.4 | 138.1 |
| M5.1 转换行后调用探针 | 671.6 | 42.5 | 25.7 | 441.9 |
| 原探针提前加载，仅计打包 | 161.1 | 41.2 | 25.7 | 132.2 |
| 精简动态链接 | 234.5 | 40.2 | 25.5 | 443.8 |
| Python 改用等价字符检查 | 131.1 | 43.7 | 32.0 | 114.5 |
| 精简动态链接和字符检查 | 205.6 | 37.9 | 25.8 | 413.9 |

这是基于 `627541f` 的独立复测，与 M5.1 的原始样本分开统计。使用与 M5.1 相同的[打包计时区间](../../release.py#L83-L104)。四个整数列，100 行，载荷 1,795 B，引用 231 B。包括消费生成器、布局与值域检查、编码、SHA-256、构造及序列化引用。只在内存中生成，没有传输表或引用，没有测量 Token。编译、解释器启动、导入 agentbuf、读回验收和求和均在打包计时之外。首次指新解释器第一次调用，不涉及清空文件缓存。

- [探针注入点](../m5/evaluate.py#L51-L61)在编码器内部执行延迟导入。单独测得的导入耗时中位数为 519.1 µs，占原生首调用时约 77%。把该导入挪到计时前，用户看到的打包时间约 161.1 µs。但逐样本将预加载与首调相加再取中位数，仍需 681.5 µs。分项中位数不能直接相加。
- Linux AArch64 为 OrbStack 中的 Ubuntu 24.04.5，Clang 18.1.3。原构建的 ELF 依赖含 libstdc++、libm、libgcc_s、libc。进程映射前后对比显示，除了探针还新加载了 libstdc++ 和 libgcc_s。加 `-Wl,--as-needed` 后，这个探针不再有直接的 DT_NEEDED 条目，单独导入降至 80.7 µs，首调下降 65.1%，56 对均改善。macOS 27.3 arm64、Apple Clang 21.0.0 使用 `-Wl,-dead_strip_dylibs` 后去掉了 libc++ 依赖，只有 26/56 对更快，中位数反而增加 0.4%。不同链接器、已加载的库、硬件和数据形状都会影响结果。
- [Reference 校验](../../../src/agentbuf/reference.py#L42-L58)还会重建布局并首次编译摘要格式正则。Linux 原探针额外插入计时的 12 个进程中，导入中位数为 526.1 µs，生成及写入行扣除导入后为 41.8 µs，摘要计算为 13.7 µs，摘要格式检查为 41.3 µs。实验保留 SHA-256 及精确内置 str 类型检查，仅把正则替换为先检查长度等于 64，再检查没有任何字符落在 `0123456789abcdef` 之外。两种系统各有 56,848 个对照输入全部一致。纯 Python 首调分别改善 20.6% 和 17.1%。这项收益主要出现在首次调用。
- 第一轮诊断中仅分段计时的 regex 字段曾被读回验收的第二次校验覆盖。第二轮修正为保留首次值。分段结论只使用第二轮，主表只合并未插入分段计时的样本。实验没有绕过校验或预先创建引用。

## 何时能摊回成本

[批量对照脚本](sweep.py) · [Linux 样本](linux/sweep.csv) · [macOS 样本](mac/sweep.csv)

每个规模在 12 组新解释器中测试。三种实现的六种顺序各两次，逐批核对独立 struct 编码摘要。下表为 Linux 打包累计耗时，单位 µs。重复 100 行批次在同一进程内连续执行，包含该进程的首调。各累计点来自相同进程，彼此相关。

| 形状 | Python | 原生原版 | 原生精简链接 | 精简链接快于 Python |
| --- | ---: | ---: | ---: | ---: |
| 单次 100 行 | 172.3 | 676.6 | 239.1 | 0/12 |
| 单次 1,000 行 | 346.8 | 770.7 | 360.9 | 7/12 |
| 单次 2,000 行 | 549.8 | 906.1 | 467.5 | 11/12 |
| 单次 4,000 行 | 937.9 | 1,157.1 | 722.0 | 12/12 |
| 10 批 × 100 行 | 490.7 | 938.7 | 499.2 | 2/12 |
| 20 批 × 100 行 | 808.1 | 1,181.8 | 749.0 | 10/12 |
| 40 批 × 100 行 | 1,460.9 | 1,719.5 | 1,267.3 | 12/12 |

Linux 精简版在单批 1,000 至 2,000 行之间出现中位数反转，macOS 在 4,000 至 8,000 行之间反转。不能直接硬编码统一阈值。短命小批任务优先用纯 Python，长期进程可在空闲时预热并复用。任何自动分派策略仍须遵守单遍读取、预算与异常顺序，不能为了估算大小耗尽迭代器。

## 复核

CSV 以 LF 换行归档，数值和元数据原样保留。脚本整理了导入顺序和元数据字典写法。[复测补丁](measured.patch)可在临时副本上还原实测脚本，再用[首轮补丁](initial.patch)还原旧计时逻辑。[回归测试](../../test_first_call.py)在临时目录中用 Git 复原并核对两轮脚本摘要，同时复算汇总并检查篡改的样本会被拒绝。

在仓库根目录运行，每次测量使用新目录。有原生编译的命令需要对应平台的 Clang、Python 头文件和 readelf 或 otool。两轮中的每轮都对三个改动版本运行 67 项核心测试，两个改动的原生版本另跑 7 项专项与直接数值检查。无跳过。这组计时只使用 CPython 3.14.3，未修改 wheel。

```sh
set -eu
d=benchmarks/reports/m5.1-first-call
uv run --no-project --python 3.14.3 python -B -m unittest discover -s benchmarks -p test_first_call.py -v
uv run --no-project --python 3.14.3 python -B "$d/summarize.py"
uv run --no-project --python 3.14.3 python -B "$d/check_hex.py"
uv run --no-project --python 3.14.3 python -B "$d/diagnose.py" --audit "$d/linux-final"
uv run --no-project --python 3.14.3 python -B "$d/diagnose.py" --audit "$d/mac-final"
mkdir -p benchmarks/results
out=$(mktemp -d benchmarks/results/first-call-XXXXXXXX)
uv run --no-project --python 3.14.3 python -B "$d/diagnose.py" "$out/check"
uv run --no-project --python 3.14.3 python -B "$d/sweep.py" "$out/sweep.csv"
```

[Linux 首轮](linux/raw.csv) · [Linux 复测](linux-final/raw.csv) · [macOS 首轮](mac/raw.csv) · [macOS 复测](mac-final/raw.csv) · [校验清单](SHA256SUMS)
