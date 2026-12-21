#pragma once
// Pure, Python-free C++23 numeric, bounds, and validation primitives for AgentBuf.
// Shared directly between _native.cpp and verification/fuzz_native.cpp.

#include <algorithm>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <utility>

#if defined(__FAST_MATH__) || (__FINITE_MATH_ONLY__ > 0)
#error "AgentBuf requires strict floating point"
#endif
static_assert(std::endian::native == std::endian::little);
static_assert(sizeof(double) == 8 && std::numeric_limits<double>::is_iec559);

namespace agentbuf::kernels {

inline constexpr std::size_t kHeaderSize = 40;
inline constexpr std::size_t kMaxCols = 256;
inline constexpr std::size_t kMaxStride = 2048;
inline constexpr std::size_t kColumnChunkRows = 4096;
inline constexpr std::size_t kVerifyChunkBytes = std::size_t{1} << 20;
inline constexpr std::uint64_t kNonFiniteDoubleMask = 0x7FF0000000000000ULL;

inline std::size_t code_width(char code) noexcept {
    switch (code) {
        case 'b': return 1;
        case 'h': return 2;
        case 'i': return 4;
        case 'q':
        case 'd': return 8;
        default: return 0;
    }
}

inline std::ptrdiff_t compute_stride(const char *codes, std::size_t width) noexcept {
    if (!codes || width == 0 || width > kMaxCols) return -1;
    std::size_t stride = 0;
    for (std::size_t i = 0; i < width; ++i) {
        const std::size_t w = code_width(codes[i]);
        if (w == 0) return -1;
        stride += w;
    }
    return static_cast<std::ptrdiff_t>(stride);
}

template <class T>
inline bool put_int(char *&out, long long n) noexcept {
    if (!std::in_range<T>(n)) return false;
    T value = static_cast<T>(n);
    std::memcpy(out, &value, sizeof value);
    out += sizeof value;
    return true;
}

inline bool is_finite_double_bits(std::uint64_t bits) noexcept {
    return (bits & kNonFiniteDoubleMask) != kNonFiniteDoubleMask;
}

inline bool is_finite_double(double d) noexcept {
    return is_finite_double_bits(std::bit_cast<std::uint64_t>(d));
}

inline bool put_finite_double(char *&out, double d) noexcept {
    const auto bits = std::bit_cast<std::uint64_t>(d);
    if (!is_finite_double_bits(bits)) return false;
    std::memcpy(out, &bits, 8);
    out += 8;
    return true;
}

inline bool validate_double_offsets(
    const char *raw_offs,
    std::size_t off_bytes,
    std::size_t stride,
    std::uint16_t *offs_out,
    std::size_t &ndoubles_out
) noexcept {
    if (!raw_offs || !offs_out || stride < 8 || stride > kMaxStride || off_bytes == 0 ||
        (off_bytes & 1u) != 0 || off_bytes > kMaxCols * 2) {
        return false;
    }
    const std::size_t ndoubles = off_bytes / 2;
    for (std::size_t i = 0; i < ndoubles; ++i) {
        std::uint16_t v = 0;
        std::memcpy(&v, raw_offs + 2 * i, 2);
        if (static_cast<std::size_t>(v) > stride - 8) return false;
        offs_out[i] = v;
    }
    ndoubles_out = ndoubles;
    return true;
}

inline bool all_finite_doubles_scan(
    const char *buf,
    std::size_t len,
    std::size_t stride,
    const std::uint16_t *offs,
    std::size_t ndoubles
) noexcept {
    if (stride == 0 || stride > kMaxStride || ndoubles == 0 || !offs || (len % stride) != 0) {
        return false;
    }
    if (len == 0) return true;
    if (!buf) return false;
    const char *ptr = buf;
    const char *end = buf + len;
    if (ndoubles == 1) {
        const std::size_t off = offs[0];
        if (off > stride || stride - off < 8) return false;
        for (; ptr < end; ptr += stride) {
            std::uint64_t bits = 0;
            std::memcpy(&bits, ptr + off, 8);
            if (!is_finite_double_bits(bits)) return false;
        }
        return true;
    }
    for (std::size_t i = 0; i < ndoubles; ++i) {
        if (offs[i] > stride || stride - offs[i] < 8) return false;
    }
    for (; ptr < end; ptr += stride) {
        for (std::size_t i = 0; i < ndoubles; ++i) {
            std::uint64_t bits = 0;
            std::memcpy(&bits, ptr + offs[i], 8);
            if (!is_finite_double_bits(bits)) return false;
        }
    }
    return true;
}

inline bool validate_scan_columns(
    const char *raw_offs,
    std::size_t off_bytes,
    const char *raw_codes,
    std::size_t ncols,
    std::size_t stride,
    std::uint16_t *offs_out
) noexcept {
    if (!raw_offs || !raw_codes || !offs_out || ncols == 0 || ncols > kMaxCols ||
        off_bytes != ncols * 2 || stride == 0 || stride > kMaxStride) {
        return false;
    }
    for (std::size_t i = 0; i < ncols; ++i) {
        std::uint16_t v = 0;
        std::memcpy(&v, raw_offs + 2 * i, 2);
        const std::size_t w = code_width(raw_codes[i]);
        if (w == 0 || static_cast<std::size_t>(v) > stride ||
            w > stride - static_cast<std::size_t>(v)) {
            return false;
        }
        offs_out[i] = v;
    }
    return true;
}

inline bool init_batch_capacity(
    std::size_t max_rows,
    std::size_t prefix_len,
    std::size_t stride,
    std::size_t max_ssize,
    std::size_t &cap_rows_out,
    std::size_t &cap_bytes_out
) noexcept {
    if (stride == 0 || stride > kMaxStride || max_rows == 0 || prefix_len > max_ssize) return false;
    const std::size_t cap_rows = max_rows < 1024 ? max_rows : 1024;
    if (cap_rows > (max_ssize - prefix_len) / stride) return false;
    cap_rows_out = cap_rows;
    cap_bytes_out = prefix_len + cap_rows * stride;
    return true;
}

inline bool next_growth_rows(
    std::size_t cap_rows,
    std::size_t max_rows,
    std::size_t prefix_len,
    std::size_t stride,
    std::size_t max_ssize,
    std::size_t &next_rows_out,
    std::size_t &next_bytes_out
) noexcept {
    if (stride == 0 || stride > kMaxStride || prefix_len > max_ssize || cap_rows >= max_rows) {
        return false;
    }
    const std::size_t next_rows = cap_rows <= max_rows / 4 ? cap_rows * 4 : max_rows;
    if (next_rows <= cap_rows) return false;
    if (next_rows > (max_ssize - prefix_len) / stride) return false;
    next_rows_out = next_rows;
    next_bytes_out = prefix_len + next_rows * stride;
    return true;
}

inline bool validate_column_iter_bounds(
    std::size_t col_offset, char code, std::size_t stride, std::size_t &elem_size_out
) noexcept {
    const std::size_t elem_size = code_width(code);
    if (elem_size == 0 || stride == 0 || stride > kMaxStride || col_offset > stride ||
        elem_size > stride - col_offset) {
        return false;
    }
    elem_size_out = elem_size;
    return true;
}

inline bool check_iter_chunk_bounds(
    std::size_t next_byte,
    std::size_t view_len,
    std::size_t take,
    std::size_t stride,
    std::size_t col_offset,
    std::size_t elem_size
) noexcept {
    if (stride == 0 || elem_size == 0 || next_byte > view_len) return false;
    if (take > (view_len - next_byte) / stride) return false;
    if (col_offset > stride || elem_size > stride - col_offset) return false;
    return true;
}

inline bool check_scan_chunk_bounds(
    std::size_t next_byte, std::size_t view_len, std::size_t take, std::size_t stride
) noexcept {
    if (stride == 0 || next_byte > view_len) return false;
    if (take > (view_len - next_byte) / stride) return false;
    return true;
}

inline void copy_column_chunk(
    const char *view_buf,
    std::size_t next_byte,
    std::size_t col_offset,
    std::size_t stride,
    std::size_t elem_size,
    std::size_t take,
    char *dst
) noexcept {
    if (take == 0) return;
    const char *src = view_buf + next_byte + col_offset;
    if (stride == elem_size) {
        std::memcpy(dst, src, take * elem_size);
        return;
    }
    for (std::size_t i = 0; i < take; ++i) {
        std::memcpy(dst + i * elem_size, src + i * stride, elem_size);
    }
}

inline bool scan_target_rows(
    std::size_t stride,
    std::size_t count,
    std::size_t max_ssize,
    std::size_t &chunk_rows_out,
    std::size_t &alloc_bytes_out
) noexcept {
    if (stride == 0 || stride > kMaxStride) return false;
    std::size_t target_rows = 65536 / stride;
    if (target_rows < 64) target_rows = 64;
    if (target_rows > 2048) target_rows = 2048;
    const std::size_t alloc_rows = std::min(count, target_rows);
    if (alloc_rows > max_ssize / stride) return false;
    chunk_rows_out = target_rows;
    alloc_bytes_out = alloc_rows * stride;
    return true;
}

}  // namespace agentbuf::kernels
