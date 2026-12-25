# AgentBuf 验证与安全保障套件

[![Z3 SMT](https://img.shields.io/badge/Z3%20SMT-12%20theorems%20%2B%2010%20mutations-059669)](formal_proofs.py)
[![Hypothesis](https://img.shields.io/badge/Hypothesis-differential%20%2B%2031%20codes-00B8E6)](test_properties.py)
[![ASan + UBSan](https://img.shields.io/badge/C%2B%2B23-ASan%20%2B%20UBSan%20%2B%20fuzzer-FF7A1A)](run_sanitizers.py)

[English](README.md) · 简体中文 · [返回 README](../README.zh-CN.md)

本目录将 AgentBuf 的验证工具链（`z3-solver`、`hypothesis`、ASan/UBSan 扩展插桩测试与纯 C++23 fuzz 目标）与运行时包完全隔离。`agentbuf` 与 `agentbuf-native` 均不依赖 `verification/` 中的任何内容，两个 wheel 包也绝不包含 `verification/` 中的任何文件。

## 分层保障架构

### 1. 受限作用域形式化模型证明（`verification/formal_proofs.py`）

使用 Z3 SMT 对否定后的安全性质求解 `UNSAT`，证明精确整数算术、64 位位向量、IEEE 754 `FPSort(11, 53)` 及状态机迁移模型上的核心协议不变量。脚本内置 10 组负向变异自检，刻意破坏协议常量、IEEE 掩码、分块对齐、增长守卫、校验优先级、`sync=True` 刷盘约束、提交后回滚约束以及 `prune()` 对非目标/在写临时文件的保护，要求 Z3 返回 `SAT` 反例；模型到代码一致性检查会从 Z3 提取见证并在真实运行的纯 Python `agentbuf` 与 `agentbuf-native` 上核验输出。

### 2. 基于性质的测试与差分对比（`verification/test_properties.py`）

Hypothesis 随机生成合法和对抗 Schema（`1..256` 列、Unicode 标识符及特殊单位）、混合行迭代器（`tuple`、`list`、生成器、自定义可迭代对象）、`NATIVE_THRESHOLD`（`16,384`）边界、全部 6 个 `_NATIVE_EXPORTS` 符号以及畸形 JSON/二进制/路径输入。测试强制核对纯 Python 与 C++23 原生扩展的逐字节与异常等价性、所有失败均落入 [PROTOCOL.md](../PROTOCOL.md) 的 31 个封闭 `AgentBufError` 错误码、`Batch` 关闭后迭代器失效、`mmap` 释放及 CPython 引用计数稳定。

### 3. 内存安全消毒器与 C++23 模糊测试（`verification/fuzz_native.cpp`、`verification/run_sanitizers.py`）

`verification/fuzz_native.cpp` 直接 `#include` 与 `_native.cpp` 共用的生产头文件 [`native/src/agentbuf_native/_kernels.hpp`](../native/src/agentbuf_native/_kernels.hpp)，不复制任何核函数逻辑。`verification/run_sanitizers.py` 在临时虚拟环境中启用 ASan + UBSan（`-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer`）编译 `_native.cpp`，运行原生包测试、差分/调度测试及压力边界测试，并编译执行 `fuzz_native.cpp`（工具链具备 `libFuzzer` 时执行 `-fsanitize=fuzzer,address,undefined`，并始终执行确定性 ASan+UBSan 语料与变异器）。

### 4. 确定性标准库与资源边界回归（`tests/`、`native/tests/`、`scripts/check_release.py`）

覆盖固定协议向量、POSIX 符号链接/FIFO/套接字/硬链接竞争、8 MiB / 256 MiB / `tracemalloc` 资源边界检查及外部干净环境 wheel 审计。

## 协议性质与保障层映射表

| `PROTOCOL.md` 安全/正确性性质 | Z3 模型证明 | Hypothesis 性质 | ASan+UBSan / C++ Fuzz | 确定性标准库测试 |
| --- | --- | --- | --- | --- |
| Schema 宽度 `1..256`、`uint16_t` 偏移（`<= 2040`）、`stride <= 2048` | `T1.1`、`MUT1` | `test_differential_*` | `fuzz_native.cpp`（`compute_stride`、`validate_*`） | `tests/test_codec.py`、`native/tests/test_agentbuf_native.py` |
| 字节预算精确性与 `u64` 无回绕溢出 | `T1.2a`、`T1.2b`、`MUT2` | `test_differential_*` | `fuzz_native.cpp`（`init_batch_capacity`） | `tests/test_codec.py`、`tests/check_memory_limit.py`、`tests/check_storage_limit.py` |
| `1 MiB` 分块校验对齐（`chunk_size % stride == 0`）与 `ScanIter` `128 KiB` 上限 | `T1.3`、`T1.5`、`MUT3` | `test_native_threshold_boundary_parity` | `fuzz_native.cpp`（`scan_target_rows`）、`run_sanitizers.py` | `tests/test_reference.py`、`native/tests/test_agentbuf_native.py` |
| C++23 扩容、指针与截断缓冲区边界（`PY_SSIZE_T_MAX`） | `T1.4a`、`T1.4b`、`T1.5`、`MUT4`、`MUT5` | `test_native_threshold_boundary_parity` | `run_sanitizers.py` + `fuzz_native.cpp` | `native/tests/test_agentbuf_native.py` |
| IEEE 754 `binary64` 位掩码等价性、`-0.0` 与次正规数（`5e-324`）保留 | `T2.1`、`MUT6` | `test_differential_*`、`test_adversarial_buffer_*` | `fuzz_native.cpp` + `test_rejects_flush_on_import` | `tests/test_codec.py`、`native/tests/test_agentbuf_native.py` |
| 有符号补码整数域（`b`/`h`/`i`/`q`）与严格类型隔离 | `T2.2` | `test_differential_*` | `fuzz_native.cpp`（`put_int`） | `tests/test_codec.py`、`native/tests/test_agentbuf_native.py` |
| 9 步失败闭合校验优先级（`header > digest > nonfinite_double`） | `T3.1`、`MUT7`、`M2C` | `test_adversarial_*` | `run_sanitizers.py`（`test_differential`） | `tests/test_reference.py`、`tests/test_handoff.py` |
| 31 个封闭 `AgentBufError` 错误码与严格 JSON 解析 | `T3.1`、`M2C` | `test_adversarial_parse_ref_*`、`test_adversarial_buffer_*` | `run_sanitizers.py` | `tests/test_reference.py`（`test_error_contract`） |
| 纯 Python 与 C++23 在全部 6 个 `_NATIVE_EXPORTS` 上的逐字节等价 | `M2C` | `test_differential_*`、`test_all_six_native_exports_exercised` | `run_sanitizers.py` | `tests/test_dispatch.py`、`tests/test_differential.py`、`native/tests/` |
| POSIX 路径隔离、`sync=True`/`False` 提交语义、提交前清理、`FileExistsError` 与 `PublishCommittedError` 持久性 | `T3.2`、`MUT8`、`MUT9`、`M2C` | `test_adversarial_buffer_and_path_*`、`test_batch_lifecycle_*` | —（纯 Python POSIX 层） | `tests/test_storage.py` |
| 只 `unlink` 的 `prune()` 回收、在读 `mmap` 防 `SIGBUS` 及非 `AGBUF001`/活跃临时文件保护 | `T3.3`、`MUT10`、`M2C` | `test_batch_lifecycle_*` | —（纯 Python POSIX 层） | `tests/test_storage.py`、`tests/test_mcp_server.py` |
| `Batch` 关闭失效、`mmap` 释放与 CPython 引用计数稳定性 | — | `test_batch_lifecycle_*`、`test_native_refcount_stability` | `run_sanitizers.py` | `tests/test_batch.py`、`native/tests/test_agentbuf_native.py` |
| 零第三方运行时依赖与零 `verification/` 打包污染 | — | — | — | `scripts/check_release.py`、CI wheel 审计 |

## 信任假设与范围外边界

`formal_proofs.py` 证明的是协议算术、IEEE 754 `binary64` 位掩码、9 步校验优先级与 POSIX 发布/提交状态机模型，而不是对 CPython 解释器、标准库或 C++ 编译器生成机器码的全程序机械化证明。Hypothesis、ASan/UBSan 与模糊测试在有限预算与样本空间内检查内存安全与差分一致性，并不等同于穷尽所有输入的形式化证明。

以下假设位于验证边界之外：

- 操作系统内核、虚拟内存（`mmap`）与 POSIX 文件系统语义（`O_NOFOLLOW`、`O_DIRECTORY`、`os.link`、`fsync`）。
- 硬件、内存及 CPU IEEE 754 浮点单元本身的正确性（除严格编译选项和 `PyInit__native` 导入时次正规数检测外）。
- CPython 运行时、Python 标准库（`json`、`hashlib`、`struct`）及 C++ 工具链的正确性。
- 发送方身份鉴权与密钥分发：SHA-256 仅相对于可信 `Reference` 检测数据篡改；若攻击者可同时替换引用与载荷，必须在带外完成来源认证。
- 任意消费者 `Batch` 打开期间的并发外部文件修改。

## 复现命令

在仓库根目录使用 [uv](https://docs.astral.sh/uv/) 运行：

```sh
# 1. Z3 形式化证明、10 组负向变异与模型到代码一致性核验
uv run --frozen --script verification/formal_proofs.py --require-native

# 2. Hypothesis 基于性质的差分测试与封闭错误码检验
uv run --frozen --script verification/test_properties.py --examples 200 --require-native

# 3. ASan + UBSan 插桩 _native 扩展测试与 C++23 核模糊测试
uv run --no-project python -B verification/run_sanitizers.py --fuzz-iters 50000

# 4. 核心标准库回归与仓库外干净环境 wheel 验收
PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
uv --no-cache run --no-project python -B scripts/check_release.py
```
