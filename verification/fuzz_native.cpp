// Pure C++23 fuzz target executing the exact production _kernels.hpp primitives.
// Supports both libFuzzer (-DAGENTBUF_LIBFUZZER -fsanitize=fuzzer,address,undefined)
// and a standalone ASan+UBSan corpus/mutation runner on Apple Clang / GCC / Linux Clang.

#include <algorithm>
#include <bit>
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <limits>
#include <vector>

#include "../native/src/agentbuf_native/_kernels.hpp"

using namespace agentbuf::kernels;

namespace {

constexpr std::size_t kMaxSsize =
    static_cast<std::size_t>(std::numeric_limits<std::ptrdiff_t>::max());

struct Cursor {
    const std::uint8_t *ptr;
    std::size_t rem;

    std::uint8_t u8() {
        if (rem == 0) return 0;
        std::uint8_t v = *ptr++;
        --rem;
        return v;
    }

    std::uint16_t u16() {
        std::uint16_t v = 0;
        if (rem >= 2) {
            std::memcpy(&v, ptr, 2);
            ptr += 2;
            rem -= 2;
        } else {
            v = u8();
        }
        return v;
    }

    std::uint64_t u64() {
        std::uint64_t v = 0;
        const std::size_t n = std::min<std::size_t>(8, rem);
        if (n > 0) {
            std::memcpy(&v, ptr, n);
            ptr += n;
            rem -= n;
        }
        return v;
    }

    std::vector<char> bytes(std::size_t max_len) {
        std::size_t n = std::min(max_len, rem);
        std::vector<char> out(n);
        if (n > 0) {
            std::memcpy(out.data(), ptr, n);
            ptr += n;
            rem -= n;
        }
        return out;
    }
};

// Partition input into kTotal independent slices when large, or staggered views when small,
// so later kernel steps are never starved by earlier steps.
Cursor sub_cursor(const std::uint8_t *data, std::size_t size, std::size_t stage, std::size_t total) {
    if (!data || size == 0) return Cursor{nullptr, 0};
    if (size >= total * 32) {
        const std::size_t begin = (stage * size) / total;
        const std::size_t end = ((stage + 1) * size) / total;
        return Cursor{data + begin, end - begin};
    }
    const std::size_t begin = (stage * size) / total;
    return Cursor{data + begin, size - begin};
}

inline void check_abort(bool cond) {
    if (!cond) __builtin_trap();
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data, std::size_t size) {
    constexpr std::size_t kStages = 7;

    // 1. code_width & compute_stride on arbitrary byte lengths (0..300)
    {
        Cursor cur = sub_cursor(data, size, 0, kStages);
        const char raw_code = static_cast<char>(cur.u8());
        const std::size_t cw = code_width(raw_code);
        check_abort(cw == 0 || cw == 1 || cw == 2 || cw == 4 || cw == 8);

        const std::size_t width_len = cur.u16() % 300;
        auto codes_vec = cur.bytes(width_len);
        const std::ptrdiff_t stride_res =
            compute_stride(codes_vec.empty() ? nullptr : codes_vec.data(), codes_vec.size());
        if (codes_vec.empty() || codes_vec.size() > kMaxCols) {
            check_abort(stride_res == -1);
        } else if (stride_res != -1) {
            check_abort(stride_res >= 1 && static_cast<std::size_t>(stride_res) <= kMaxStride);
        }
    }

    // 2. put_int<int8/16/32/64>
    {
        Cursor cur = sub_cursor(data, size, 1, kStages);
        char int_buf[8]{};
        const long long n = static_cast<long long>(cur.u64());
        char *p1 = int_buf;
        const bool ok1 = put_int<std::int8_t>(p1, n);
        check_abort(ok1 == (n >= -128 && n <= 127));
        check_abort(p1 == int_buf + (ok1 ? 1 : 0));

        char *p2 = int_buf;
        const bool ok2 = put_int<std::int16_t>(p2, n);
        check_abort(ok2 == (n >= -32768 && n <= 32767));
        check_abort(p2 == int_buf + (ok2 ? 2 : 0));

        char *p4 = int_buf;
        const bool ok4 = put_int<std::int32_t>(p4, n);
        check_abort(ok4 == (n >= -2147483648LL && n <= 2147483647LL));
        check_abort(p4 == int_buf + (ok4 ? 4 : 0));

        char *p8 = int_buf;
        const bool ok8 = put_int<std::int64_t>(p8, n);
        check_abort(ok8 && p8 == int_buf + 8);
    }

    // 3. IEEE 754 bitmask equivalence & put_finite_double
    {
        Cursor cur = sub_cursor(data, size, 2, kStages);
        const std::uint64_t bits = cur.u64();
        const bool exp_all_ones = ((bits >> 52) & 0x7FFULL) == 0x7FFULL;
        const bool mask_nonfinite = (bits & kNonFiniteDoubleMask) == kNonFiniteDoubleMask;
        check_abort(exp_all_ones == mask_nonfinite);
        check_abort(is_finite_double_bits(bits) == !exp_all_ones);
        const double d = std::bit_cast<double>(bits);
        char dbl_buf[8]{};
        char *pd = dbl_buf;
        const bool ok_d = put_finite_double(pd, d);
        check_abort(ok_d == !exp_all_ones);
        check_abort(pd == dbl_buf + (ok_d ? 8 : 0));
    }

    // 4. validate_double_offsets & all_finite_doubles_scan (raw fuzzed + structured multi-column)
    {
        Cursor cur = sub_cursor(data, size, 3, kStages);
        // 4a. Unconstrained raw fuzzing of validate_double_offsets + payload
        const std::size_t off_bytes = cur.u16() % 600;
        const std::size_t raw_stride = cur.u16() % 2600;
        auto offs_raw = cur.bytes(off_bytes);
        std::uint16_t offs[kMaxCols]{};
        std::size_t ndoubles = 0;
        if (validate_double_offsets(
                offs_raw.empty() ? nullptr : offs_raw.data(),
                offs_raw.size(),
                raw_stride,
                offs,
                ndoubles
            )) {
            check_abort(ndoubles >= 1 && ndoubles <= kMaxCols);
            for (std::size_t i = 0; i < ndoubles; ++i) {
                check_abort(static_cast<std::size_t>(offs[i]) + 8 <= raw_stride);
            }
            const std::size_t payload_len = cur.u16() % 4096;
            auto payload = cur.bytes(payload_len);
            const bool scan_ok = all_finite_doubles_scan(
                payload.empty() ? nullptr : payload.data(),
                payload.size(),
                raw_stride,
                offs,
                ndoubles
            );
            if ((payload.size() % raw_stride) != 0) {
                check_abort(!scan_ok);
            }
        }

        // 4b. Structured multi-double scan guaranteeing valid offsets so multi-column scan is hot
        if (cur.rem >= 8) {
            const std::size_t stride = 8 + (cur.u16() % (kMaxStride - 7));
            const std::size_t nd = 1 + (cur.u8() % std::min<std::size_t>(kMaxCols, stride / 8));
            std::vector<char> struct_offs(nd * 2);
            for (std::size_t i = 0; i < nd; ++i) {
                const std::uint16_t off = static_cast<std::uint16_t>(cur.u16() % (stride - 7));
                std::memcpy(struct_offs.data() + 2 * i, &off, 2);
            }
            std::uint16_t parsed_offs[kMaxCols]{};
            std::size_t parsed_nd = 0;
            const bool valid_ok = validate_double_offsets(
                struct_offs.data(), struct_offs.size(), stride, parsed_offs, parsed_nd
            );
            check_abort(valid_ok && parsed_nd == nd);
            const std::size_t nrows = cur.u8() % 8;
            const std::size_t plen = nrows * stride;
            std::vector<char> pbuf(plen, 0);
            const std::size_t avail = std::min(plen, cur.rem);
            if (avail > 0) {
                std::memcpy(pbuf.data(), cur.ptr, avail);
            }
            bool ref_finite = true;
            for (std::size_t r = 0; r < nrows && ref_finite; ++r) {
                for (std::size_t c = 0; c < parsed_nd; ++c) {
                    std::uint64_t b = 0;
                    std::memcpy(&b, pbuf.data() + r * stride + parsed_offs[c], 8);
                    if (((b >> 52) & 0x7FFULL) == 0x7FFULL) {
                        ref_finite = false;
                        break;
                    }
                }
            }
            const bool actual_finite = all_finite_doubles_scan(
                pbuf.empty() ? nullptr : pbuf.data(), plen, stride, parsed_offs, parsed_nd
            );
            check_abort(actual_finite == ref_finite);
        }
    }

    // 5. validate_scan_columns (raw fuzzed + structured near-boundary offsets)
    {
        Cursor cur = sub_cursor(data, size, 4, kStages);
        const std::size_t ncols = cur.u16() % 300;
        const std::size_t off_bytes = cur.u16() % 600;
        const std::size_t raw_stride = cur.u16() % 2600;
        auto offs_raw = cur.bytes(off_bytes);
        auto scan_codes = cur.bytes(ncols);
        std::uint16_t offs[kMaxCols]{};
        if (validate_scan_columns(
                offs_raw.empty() ? nullptr : offs_raw.data(),
                offs_raw.size(),
                scan_codes.empty() ? nullptr : scan_codes.data(),
                scan_codes.size(),
                raw_stride,
                offs
            )) {
            check_abort(scan_codes.size() >= 1 && scan_codes.size() <= kMaxCols);
            check_abort(offs_raw.size() == scan_codes.size() * 2);
            for (std::size_t i = 0; i < scan_codes.size(); ++i) {
                const std::size_t w = code_width(scan_codes[i]);
                check_abort(w > 0 && static_cast<std::size_t>(offs[i]) + w <= raw_stride);
            }
        }

        // Structured valid scan columns up to kMaxStride
        if (cur.rem >= 4) {
            constexpr char kCodes[5] = {'b', 'h', 'i', 'q', 'd'};
            const std::size_t stride = 8 + (cur.u16() % (kMaxStride - 7));
            const std::size_t sn = 1 + (cur.u8() % kMaxCols);
            std::vector<char> s_offs(sn * 2);
            std::vector<char> s_codes(sn);
            for (std::size_t i = 0; i < sn; ++i) {
                s_codes[i] = kCodes[cur.u8() % 5];
                const std::size_t w = code_width(s_codes[i]);
                const std::uint16_t v = static_cast<std::uint16_t>(cur.u16() % (stride - w + 1));
                std::memcpy(s_offs.data() + 2 * i, &v, 2);
            }
            check_abort(
                validate_scan_columns(s_offs.data(), s_offs.size(), s_codes.data(), sn, stride, offs)
            );
        }
    }

    // 6. init_batch_capacity & next_growth_rows overflow safety (including near PTRDIFF_MAX)
    {
        Cursor cur = sub_cursor(data, size, 5, kStages);
        const std::size_t max_rows = static_cast<std::size_t>(cur.u64());
        const std::size_t prefix_len = static_cast<std::size_t>(cur.u64());
        const std::size_t stride = cur.u16() % (kMaxStride + 2);
        std::size_t cap_rows = 0;
        std::size_t cap_bytes = 0;
        if (init_batch_capacity(max_rows, prefix_len, stride, kMaxSsize, cap_rows, cap_bytes)) {
            check_abort(cap_rows >= 1 && cap_rows <= max_rows && cap_rows <= 1024);
            check_abort(cap_bytes <= kMaxSsize && cap_bytes >= prefix_len);
            check_abort((cap_bytes - prefix_len) / stride == cap_rows);

            std::size_t next_rows = 0;
            std::size_t next_bytes = 0;
            if (next_growth_rows(
                    cap_rows, max_rows, prefix_len, stride, kMaxSsize, next_rows, next_bytes
                )) {
                check_abort(next_rows > cap_rows && next_rows <= max_rows);
                check_abort(next_bytes <= kMaxSsize && next_bytes >= prefix_len);
                check_abort((next_bytes - prefix_len) / stride == next_rows);
            }
        }
        const std::size_t near_prefix = kMaxSsize - (cur.u16() % 4096);
        const std::size_t near_stride = (cur.u16() % kMaxStride) + 1;
        const std::size_t near_max = (cur.u16() % 4096) + 1;
        if (init_batch_capacity(
                near_max, near_prefix, near_stride, kMaxSsize, cap_rows, cap_bytes
            )) {
            check_abort(cap_bytes <= kMaxSsize);
            std::size_t next_rows = 0;
            std::size_t next_bytes = 0;
            if (next_growth_rows(
                    cap_rows, near_max, near_prefix, near_stride, kMaxSsize, next_rows, next_bytes
                )) {
                check_abort(next_bytes <= kMaxSsize);
            }
        }
    }

    // 7. ColumnIter & ScanIter bounds + copy_column_chunk across full 1..kMaxStride (2048)
    {
        Cursor cur = sub_cursor(data, size, 6, kStages);
        const std::size_t stride = (cur.u16() % kMaxStride) + 1;
        const std::size_t col_offset = cur.u16() % kMaxStride;
        const char code = static_cast<char>(cur.u8());
        std::size_t elem_size = 0;
        const bool bounds_ok = validate_column_iter_bounds(col_offset, code, stride, elem_size);

        // Arbitrary size_t check (overflow guards)
        const std::size_t arb_next = static_cast<std::size_t>(cur.u64());
        const std::size_t arb_len = static_cast<std::size_t>(cur.u64());
        const std::size_t arb_take = static_cast<std::size_t>(cur.u64());
        (void)check_iter_chunk_bounds(arb_next, arb_len, arb_take, stride, col_offset, elem_size);
        (void)check_scan_chunk_bounds(arb_next, arb_len, arb_take, stride);

        // Exact buffer copy under ASan + UBSan (raw fuzz bounds)
        const std::size_t view_len = cur.u16() % 8192;
        const std::size_t next_byte = cur.u16() % 8192;
        const std::size_t take = (cur.u16() % kColumnChunkRows) + 1;
        auto view_buf = cur.bytes(view_len);
        if (bounds_ok &&
            check_iter_chunk_bounds(next_byte, view_buf.size(), take, stride, col_offset, elem_size)) {
            std::vector<char> dst(take * elem_size, 0);
            copy_column_chunk(
                view_buf.data(), next_byte, col_offset, stride, elem_size, take, dst.data()
            );
        }

        // Structured valid copy_column_chunk exercising exact end-of-buffer across 1..kMaxStride
        if (cur.rem >= 4) {
            constexpr char kCodes[5] = {'b', 'h', 'i', 'q', 'd'};
            const char s_code = kCodes[cur.u8() % 5];
            const std::size_t s_elem = code_width(s_code);
            const std::size_t s_stride = s_elem + (cur.u16() % (kMaxStride - s_elem + 1));
            const std::size_t s_off = cur.u16() % (s_stride - s_elem + 1);
            const std::size_t s_take = 1 + (cur.u8() % 8);
            const std::size_t s_next = cur.u8() % 32;
            const std::size_t exact_len = s_next + s_take * s_stride;
            std::vector<char> s_view(exact_len, 0x5A);
            const std::size_t avail = std::min(exact_len, cur.rem);
            if (avail > 0) std::memcpy(s_view.data(), cur.ptr, avail);
            std::size_t s_elem_out = 0;
            check_abort(validate_column_iter_bounds(s_off, s_code, s_stride, s_elem_out));
            check_abort(check_iter_chunk_bounds(s_next, exact_len, s_take, s_stride, s_off, s_elem_out));
            std::vector<char> s_dst(s_take * s_elem_out, 0);
            copy_column_chunk(s_view.data(), s_next, s_off, s_stride, s_elem_out, s_take, s_dst.data());
            for (std::size_t r = 0; r < s_take; ++r) {
                check_abort(
                    std::memcmp(
                        s_dst.data() + r * s_elem_out,
                        s_view.data() + s_next + r * s_stride + s_off,
                        s_elem_out
                    ) == 0
                );
            }
        }

        std::size_t chunk_rows = 0;
        std::size_t alloc_bytes = 0;
        const std::size_t huge_stride = static_cast<std::size_t>(cur.u64());
        const std::size_t huge_count = static_cast<std::size_t>(cur.u64());
        if (scan_target_rows(huge_stride, huge_count, kMaxSsize, chunk_rows, alloc_bytes)) {
            check_abort(chunk_rows >= 64 && chunk_rows <= 2048);
            check_abort(alloc_bytes <= kMaxSsize && alloc_bytes <= 131072);
        }
    }

    return 0;
}

#ifndef AGENTBUF_LIBFUZZER

namespace {

inline std::uint64_t splitmix64(std::uint64_t &state) noexcept {
    std::uint64_t z = (state += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

}  // namespace

int main(int argc, char **argv) {
    std::size_t iterations = 50000;
    if (argc > 1) {
        long long parsed = std::atoll(argv[1]);
        if (parsed > 0) iterations = static_cast<std::size_t>(parsed);
    }

    // Deterministic edge seeds
    const std::vector<std::vector<std::uint8_t>> seeds = {
        {},
        {0},
        std::vector<std::uint8_t>(64, 0x00),
        std::vector<std::uint8_t>(64, 0xFF),
        std::vector<std::uint8_t>(512, 'd'),
        std::vector<std::uint8_t>(8192, 0xA5),
        {1, 0, 1, 0, 'b', 0, 0, 0, 0, 0, 0, 0, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xF0, 0x7F},
        {0, 1, 0, 0, 'q', 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x7F},
    };

    for (const auto &seed : seeds) {
        LLVMFuzzerTestOneInput(seed.data(), seed.size());
    }

    std::uint64_t rng = 0xA6B0F0012026ULL;
    std::vector<std::uint8_t> buf;
    for (std::size_t iter = 0; iter < iterations; ++iter) {
        const std::size_t len = static_cast<std::size_t>(splitmix64(rng) % 8192);
        buf.resize(len);
        for (std::size_t i = 0; i < len; i += 8) {
            const std::uint64_t v = splitmix64(rng);
            const std::size_t n = std::min<std::size_t>(8, len - i);
            std::memcpy(buf.data() + i, &v, n);
        }
        // Inject structured code mutations into stage-0/stage-4 bytes periodically
        if (len >= 64 && (iter % 4) == 0) {
            const std::uint8_t codes[5] = {'b', 'h', 'i', 'q', 'd'};
            for (std::size_t j = 3; j < std::min<std::size_t>(len / 7, 300); ++j) {
                buf[j] = codes[splitmix64(rng) % 5];
            }
        }
        LLVMFuzzerTestOneInput(buf.data(), buf.size());
    }

    std::cout << "fuzz_native: passed " << seeds.size() << " edge seeds + " << iterations
              << " mutated inputs under ASan+UBSan\n";
    return 0;
}

#endif  // AGENTBUF_LIBFUZZER
