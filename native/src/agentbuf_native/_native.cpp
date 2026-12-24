// Lean C++23 acceleration kernels for AgentBuf. Never alters wire layout or float semantics.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <type_traits>

#include "_kernels.hpp"

#ifdef Py_GIL_DISABLED
#error "Only evaluate with the GIL enabled"
#endif
static_assert(sizeof(Py_ssize_t) == sizeof(std::ptrdiff_t) && std::is_signed_v<Py_ssize_t>);
static_assert(static_cast<std::size_t>(PY_SSIZE_T_MAX) ==
              static_cast<std::size_t>(std::numeric_limits<std::ptrdiff_t>::max()));

namespace {

using namespace agentbuf::kernels;

struct BufferGuard {
    Py_buffer view{};
    bool active = false;

    bool acquire(PyObject *obj) {
        if (PyObject_GetBuffer(obj, &view, PyBUF_SIMPLE) < 0) return false;
        active = true;
        return true;
    }

    ~BufferGuard() {
        if (active) PyBuffer_Release(&view);
    }
};

struct MemGuard {
    char *ptr = nullptr;

    explicit MemGuard(std::size_t bytes) : ptr(static_cast<char *>(PyMem_Malloc(bytes))) {}

    bool grow(std::size_t bytes) {
        char *next = static_cast<char *>(PyMem_Realloc(ptr, bytes));
        if (!next) return false;
        ptr = next;
        return true;
    }

    ~MemGuard() { PyMem_Free(ptr); }
};

inline PyObject *decode_scalar(const char *p, char code) {
    switch (code) {
        case 'b': {
            std::int8_t v;
            std::memcpy(&v, p, 1);
            return PyLong_FromLong(v);
        }
        case 'h': {
            std::int16_t v;
            std::memcpy(&v, p, 2);
            return PyLong_FromLong(v);
        }
        case 'i': {
            std::int32_t v;
            std::memcpy(&v, p, 4);
            return PyLong_FromLong(v);
        }
        case 'q': {
            std::int64_t v;
            std::memcpy(&v, p, 8);
            return PyLong_FromLongLong(v);
        }
        case 'd': {
            double v;
            std::memcpy(&v, p, 8);
            return PyFloat_FromDouble(v);
        }
        default:
            PyErr_SetString(PyExc_ValueError, "invalid type code");
            return nullptr;
    }
}

inline bool encode_row(
    const char *codes, Py_ssize_t width, PyObject *row, char *out, int &py_err
) {
    py_err = 0;
    const bool is_tuple = PyTuple_CheckExact(row);
    if (!is_tuple && !PyList_CheckExact(row)) return false;
    const Py_ssize_t nitems = is_tuple ? PyTuple_GET_SIZE(row) : PyList_GET_SIZE(row);
    if (nitems != width) return false;
    for (Py_ssize_t i = 0; i < width; ++i) {
        PyObject *cell = is_tuple ? PyTuple_GET_ITEM(row, i) : PyList_GET_ITEM(row, i);
        char code = codes[i];
        if (code == 'd') {
            double d;
            if (PyFloat_CheckExact(cell)) {
                d = PyFloat_AS_DOUBLE(cell);
            } else if (PyLong_CheckExact(cell)) {
                PyObject *converted = PyNumber_Float(cell);
                if (!converted) {
                    if (PyErr_ExceptionMatches(PyExc_OverflowError)) {
                        PyErr_Clear();
                        return false;
                    }
                    py_err = 1;
                    return false;
                }
                d = PyFloat_AS_DOUBLE(converted);
                int exact = PyObject_RichCompareBool(cell, converted, Py_EQ);
                Py_DECREF(converted);
                if (exact < 0) {
                    py_err = 1;
                    return false;
                }
                if (!exact) return false;
            } else {
                return false;
            }
            if (!put_finite_double(out, d)) return false;
            continue;
        }
        if (!PyLong_CheckExact(cell)) return false;
        int overflow = 0;
        long long n = PyLong_AsLongLongAndOverflow(cell, &overflow);
        if (n == -1 && PyErr_Occurred()) {
            py_err = 1;
            return false;
        }
        if (overflow) return false;
        bool fits = false;
        switch (code) {
            case 'b': fits = put_int<std::int8_t>(out, n); break;
            case 'h': fits = put_int<std::int16_t>(out, n); break;
            case 'i': fits = put_int<std::int32_t>(out, n); break;
            case 'q': fits = put_int<std::int64_t>(out, n); break;
            default: return false;
        }
        if (!fits) return false;
    }
    return true;
}

inline bool batch_is_open(PyObject *open_flag) {
    return PyList_CheckExact(open_flag) && PyList_GET_SIZE(open_flag) == 1 &&
           PyList_GET_ITEM(open_flag, 0) == Py_True;
}

inline bool validate_codes_and_stride(
    PyObject *codes_obj, PyObject *stride_obj, const char *&codes, Py_ssize_t &width, std::size_t &stride
) {
    width = PyBytes_GET_SIZE(codes_obj);
    codes = PyBytes_AS_STRING(codes_obj);
    const Py_ssize_t stride_arg = PyLong_AsSsize_t(stride_obj);
    if (stride_arg == -1 && PyErr_Occurred()) return false;
    const std::ptrdiff_t expected = compute_stride(codes, static_cast<std::size_t>(width));
    if (expected <= 0 || stride_arg != static_cast<Py_ssize_t>(expected)) {
        PyErr_SetString(PyExc_ValueError, "invalid schema stride");
        return false;
    }
    stride = static_cast<std::size_t>(expected);
    return true;
}

inline PyObject *build_pack_result(
    const char *buf, std::size_t offset, std::size_t count, PyObject *fallback
) {
    PyObject *data = PyBytes_FromStringAndSize(buf, static_cast<Py_ssize_t>(offset));
    if (!data) {
        Py_XDECREF(fallback);
        return nullptr;
    }
    PyObject *count_obj = PyLong_FromSsize_t(static_cast<Py_ssize_t>(count));
    if (!count_obj) {
        Py_DECREF(data);
        Py_XDECREF(fallback);
        return nullptr;
    }
    PyObject *res = fallback ? PyTuple_Pack(3, data, count_obj, fallback)
                             : PyTuple_Pack(2, data, count_obj);
    Py_DECREF(data);
    Py_DECREF(count_obj);
    Py_XDECREF(fallback);
    return res;
}

template <bool OwnedRow, class NextRowFn>
PyObject *pack_rows_impl(
    const char *codes,
    Py_ssize_t width,
    std::size_t stride,
    std::size_t max_rows,
    const char *prefix,
    std::size_t prefix_len,
    NextRowFn next_row
) {
    if (max_rows == 0) {
        return build_pack_result(prefix, prefix_len, 0, nullptr);
    }
    constexpr auto kMaxSsize = static_cast<std::size_t>(PY_SSIZE_T_MAX);
    std::size_t cap_rows = 0;
    std::size_t cap_bytes = 0;
    if (!init_batch_capacity(max_rows, prefix_len, stride, kMaxSsize, cap_rows, cap_bytes)) {
        PyErr_NoMemory();
        return nullptr;
    }
    MemGuard buf(cap_bytes);
    if (!buf.ptr) {
        PyErr_NoMemory();
        return nullptr;
    }
    if (prefix_len) std::memcpy(buf.ptr, prefix, prefix_len);
    std::size_t offset = prefix_len;
    std::size_t count = 0;
    PyObject *fallback = nullptr;

    while (count < max_rows) {
        if ((count & 4095) == 4095 && PyErr_CheckSignals() < 0) return nullptr;
        PyObject *row = next_row(count);
        if (!row) {
            if (OwnedRow && PyErr_Occurred()) return nullptr;
            break;
        }
        if (count == cap_rows) {
            std::size_t next_rows = 0;
            std::size_t next_bytes = 0;
            if (!next_growth_rows(cap_rows, max_rows, prefix_len, stride, kMaxSsize, next_rows, next_bytes) ||
                !buf.grow(next_bytes)) {
                if constexpr (OwnedRow) Py_DECREF(row);
                PyErr_NoMemory();
                return nullptr;
            }
            cap_rows = next_rows;
            cap_bytes = next_bytes;
        }
        int py_err = 0;
        if (!encode_row(codes, width, row, buf.ptr + offset, py_err)) {
            if (py_err) {
                if constexpr (OwnedRow) Py_DECREF(row);
                return nullptr;
            }
            fallback = OwnedRow ? row : Py_NewRef(row);
            break;
        }
        if constexpr (OwnedRow) Py_DECREF(row);
        offset += stride;
        ++count;
    }
    return build_pack_result(buf.ptr, offset, count, fallback);
}

// --- Shared GC hooks for ColumnIter and ScanIter ---

template <class IterObj>
int iter_traverse(IterObj *self, visitproc visit, void *arg) {
    Py_VISIT(Py_TYPE(self));
    Py_VISIT(self->data);
    Py_VISIT(self->open_flag);
    return 0;
}

template <class IterObj>
int iter_clear(IterObj *self) {
    Py_CLEAR(self->data);
    Py_CLEAR(self->open_flag);
    return 0;
}

template <class IterObj>
void iter_dealloc(IterObj *self) {
    PyTypeObject *tp = Py_TYPE(self);
    PyObject_GC_UnTrack(self);
    iter_clear(self);
    PyMem_Free(self->buf);
    self->buf = nullptr;
    tp->tp_free(reinterpret_cast<PyObject *>(self));
    Py_DECREF(tp);
}

template <class IterObj>
inline bool iter_check_open(IterObj *self) {
    if (!self->data) return false;
    if (!batch_is_open(self->open_flag)) {
        Py_CLEAR(self->data);
        PyErr_SetString(PyExc_ValueError, "batch is closed");
        return false;
    }
    return true;
}

// --- ColumnIter ---

struct ColumnIterObject {
    PyObject_HEAD
    PyObject *data;
    PyObject *open_flag;
    std::size_t col_offset;
    std::size_t stride;
    std::size_t next_byte;
    std::size_t remaining;
    std::size_t elem_size;
    std::size_t buf_pos;
    std::size_t buf_len;
    char *buf;
    char type_code;
};

static PyTypeObject *ColumnIterType = nullptr;
static PyTypeObject *ScanIterType = nullptr;

PyObject *column_iter_iternext(ColumnIterObject *self) {
    if (!iter_check_open(self)) return nullptr;
    if (self->buf_pos == self->buf_len) {
        if (self->remaining == 0) {
            Py_CLEAR(self->data);
            return nullptr;
        }
        const std::size_t take = std::min(self->remaining, kColumnChunkRows);
        BufferGuard guard;
        if (!guard.acquire(self->data)) return nullptr;
        if (guard.view.len < 0) {
            PyErr_SetString(PyExc_ValueError, "invalid buffer length");
            return nullptr;
        }
        if (!check_iter_chunk_bounds(
                self->next_byte,
                static_cast<std::size_t>(guard.view.len),
                take,
                self->stride,
                self->col_offset,
                self->elem_size
            )) {
            PyErr_SetString(PyExc_ValueError, "batch buffer truncated");
            return nullptr;
        }
        copy_column_chunk(
            static_cast<const char *>(guard.view.buf),
            self->next_byte,
            self->col_offset,
            self->stride,
            self->elem_size,
            take,
            self->buf
        );
        self->next_byte += take * self->stride;
        self->remaining -= take;
        self->buf_pos = 0;
        self->buf_len = take;
    }
    return decode_scalar(self->buf + (self->buf_pos++) * self->elem_size, self->type_code);
}

PyType_Slot column_iter_slots[] = {
    {Py_tp_dealloc, reinterpret_cast<void *>(iter_dealloc<ColumnIterObject>)},
    {Py_tp_traverse, reinterpret_cast<void *>(iter_traverse<ColumnIterObject>)},
    {Py_tp_clear, reinterpret_cast<void *>(iter_clear<ColumnIterObject>)},
    {Py_tp_iter, reinterpret_cast<void *>(PyObject_SelfIter)},
    {Py_tp_iternext, reinterpret_cast<void *>(column_iter_iternext)},
    {0, nullptr},
};

PyType_Spec column_iter_spec = {
    "agentbuf_native._native.ColumnIter",
    sizeof(ColumnIterObject),
    0,
    Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    column_iter_slots,
};

// --- ScanIter ---

struct ScanIterObject {
    PyObject_HEAD
    PyObject *data;
    PyObject *open_flag;
    std::size_t stride;
    std::size_t next_byte;
    std::size_t remaining;
    std::size_t chunk_rows;
    std::size_t buf_pos;
    std::size_t buf_len;
    Py_ssize_t ncols;
    char *buf;
    std::uint16_t offsets[256];
    char codes[256];
};

PyObject *scan_iter_iternext(ScanIterObject *self) {
    if (!iter_check_open(self)) return nullptr;
    if (self->buf_pos == self->buf_len) {
        if (self->remaining == 0) {
            Py_CLEAR(self->data);
            return nullptr;
        }
        const std::size_t take = std::min(self->remaining, self->chunk_rows);
        BufferGuard guard;
        if (!guard.acquire(self->data)) return nullptr;
        if (guard.view.len < 0) {
            PyErr_SetString(PyExc_ValueError, "invalid buffer length");
            return nullptr;
        }
        if (!check_scan_chunk_bounds(
                self->next_byte, static_cast<std::size_t>(guard.view.len), take, self->stride
            )) {
            PyErr_SetString(PyExc_ValueError, "batch buffer truncated");
            return nullptr;
        }
        const std::size_t copy_bytes = take * self->stride;
        std::memcpy(self->buf, static_cast<const char *>(guard.view.buf) + self->next_byte, copy_bytes);
        self->next_byte += copy_bytes;
        self->remaining -= take;
        self->buf_pos = 0;
        self->buf_len = take;
    }
    const char *row_ptr = self->buf + (self->buf_pos++) * self->stride;
    PyObject *tup = PyTuple_New(self->ncols);
    if (!tup) return nullptr;
    for (Py_ssize_t i = 0; i < self->ncols; ++i) {
        PyObject *item = decode_scalar(row_ptr + self->offsets[i], self->codes[i]);
        if (!item) {
            Py_DECREF(tup);
            return nullptr;
        }
        PyTuple_SET_ITEM(tup, i, item);
    }
    return tup;
}

PyType_Slot scan_iter_slots[] = {
    {Py_tp_dealloc, reinterpret_cast<void *>(iter_dealloc<ScanIterObject>)},
    {Py_tp_traverse, reinterpret_cast<void *>(iter_traverse<ScanIterObject>)},
    {Py_tp_clear, reinterpret_cast<void *>(iter_clear<ScanIterObject>)},
    {Py_tp_iter, reinterpret_cast<void *>(PyObject_SelfIter)},
    {Py_tp_iternext, reinterpret_cast<void *>(scan_iter_iternext)},
    {0, nullptr},
};

PyType_Spec scan_iter_spec = {
    "agentbuf_native._native.ScanIter",
    sizeof(ScanIterObject),
    0,
    Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    scan_iter_slots,
};

}  // namespace

static PyObject *pack_record(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 2 || !PyBytes_CheckExact(args[0])) Py_RETURN_NONE;
    const Py_ssize_t width = PyBytes_GET_SIZE(args[0]);
    const char *codes = PyBytes_AS_STRING(args[0]);
    const std::ptrdiff_t stride = compute_stride(codes, static_cast<std::size_t>(width));
    if (stride <= 0) Py_RETURN_NONE;
    char row_buf[kMaxCols * 8];
    int py_err = 0;
    if (!encode_row(codes, width, args[1], row_buf, py_err)) {
        if (py_err) return nullptr;
        Py_RETURN_NONE;
    }
    return PyBytes_FromStringAndSize(row_buf, static_cast<Py_ssize_t>(stride));
}

// pack_batch(codes: bytes, stride: int, it: iterator, max_rows: int, prefix: bytes)
static PyObject *pack_batch(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 5 || !PyBytes_CheckExact(args[0]) || !PyLong_CheckExact(args[1]) ||
        !PyLong_CheckExact(args[3]) || !PyBytes_CheckExact(args[4])) {
        PyErr_SetString(PyExc_TypeError, "invalid pack_batch arguments");
        return nullptr;
    }
    const char *codes = nullptr;
    Py_ssize_t width = 0;
    std::size_t stride = 0;
    if (!validate_codes_and_stride(args[0], args[1], codes, width, stride)) return nullptr;
    PyObject *it = args[2];
    if (!PyIter_Check(it)) {
        PyErr_SetString(PyExc_TypeError, "expected an iterator");
        return nullptr;
    }
    const Py_ssize_t max_rows = PyLong_AsSsize_t(args[3]);
    if (max_rows < 0) {
        if (PyErr_Occurred()) return nullptr;
        PyErr_SetString(PyExc_ValueError, "negative max_rows");
        return nullptr;
    }
    return pack_rows_impl<true>(
        codes,
        width,
        stride,
        static_cast<std::size_t>(max_rows),
        PyBytes_AS_STRING(args[4]),
        static_cast<std::size_t>(PyBytes_GET_SIZE(args[4])),
        [it](std::size_t) { return PyIter_Next(it); }
    );
}

// pack_seq(codes: bytes, stride: int, seq: list|tuple, start_idx: int, max_rows: int, prefix: bytes)
static PyObject *pack_seq(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 6 || !PyBytes_CheckExact(args[0]) || !PyLong_CheckExact(args[1]) ||
        !PyLong_CheckExact(args[3]) || !PyLong_CheckExact(args[4]) || !PyBytes_CheckExact(args[5])) {
        PyErr_SetString(PyExc_TypeError, "invalid pack_seq arguments");
        return nullptr;
    }
    const char *codes = nullptr;
    Py_ssize_t width = 0;
    std::size_t stride = 0;
    if (!validate_codes_and_stride(args[0], args[1], codes, width, stride)) return nullptr;
    PyObject *seq = args[2];
    const bool is_list = PyList_CheckExact(seq);
    if (!is_list && !PyTuple_CheckExact(seq)) {
        PyErr_SetString(PyExc_TypeError, "expected exact list or tuple");
        return nullptr;
    }
    const Py_ssize_t start_idx = PyLong_AsSsize_t(args[3]);
    const Py_ssize_t max_rows = PyLong_AsSsize_t(args[4]);
    if (start_idx < 0 || max_rows < 0) {
        if (PyErr_Occurred()) return nullptr;
        PyErr_SetString(PyExc_ValueError, "negative index or max_rows");
        return nullptr;
    }
    const Py_ssize_t seq_len = is_list ? PyList_GET_SIZE(seq) : PyTuple_GET_SIZE(seq);
    const Py_ssize_t avail = start_idx < seq_len ? seq_len - start_idx : 0;
    const Py_ssize_t take = avail < max_rows ? avail : max_rows;
    return pack_rows_impl<false>(
        codes,
        width,
        stride,
        static_cast<std::size_t>(take),
        PyBytes_AS_STRING(args[5]),
        static_cast<std::size_t>(PyBytes_GET_SIZE(args[5])),
        [seq, is_list, start_idx](std::size_t count) -> PyObject * {
            const Py_ssize_t idx = start_idx + static_cast<Py_ssize_t>(count);
            if (is_list) {
                return idx < PyList_GET_SIZE(seq) ? PyList_GET_ITEM(seq, idx) : nullptr;
            }
            return PyTuple_GET_ITEM(seq, idx);
        }
    );
}

// all_finite_doubles(chunk: bytes|memoryview, stride: int, double_offsets: bytes) -> bool
static PyObject *all_finite_doubles(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 3 || !PyLong_CheckExact(args[1]) || !PyBytes_CheckExact(args[2])) {
        PyErr_SetString(PyExc_TypeError, "invalid all_finite_doubles arguments");
        return nullptr;
    }
    const Py_ssize_t stride = PyLong_AsSsize_t(args[1]);
    if (stride < 8 || stride > static_cast<Py_ssize_t>(kMaxStride)) {
        if (PyErr_Occurred()) return nullptr;
        PyErr_SetString(PyExc_ValueError, "invalid stride");
        return nullptr;
    }
    std::uint16_t offs[kMaxCols];
    std::size_t ndoubles = 0;
    if (!validate_double_offsets(
            PyBytes_AS_STRING(args[2]),
            static_cast<std::size_t>(PyBytes_GET_SIZE(args[2])),
            static_cast<std::size_t>(stride),
            offs,
            ndoubles
        )) {
        PyErr_SetString(PyExc_ValueError, "invalid double_offsets");
        return nullptr;
    }

    BufferGuard guard;
    if (!guard.acquire(args[0])) return nullptr;
    if (guard.view.len < 0 || (guard.view.len % stride) != 0) {
        PyErr_SetString(PyExc_ValueError, "unaligned chunk");
        return nullptr;
    }
    const bool finite = all_finite_doubles_scan(
        static_cast<const char *>(guard.view.buf),
        static_cast<std::size_t>(guard.view.len),
        static_cast<std::size_t>(stride),
        offs,
        ndoubles
    );
    return PyBool_FromLong(finite);
}

// iter_column(data, open_flag, col_offset, type_code_ord, stride, start_byte, count)
static PyObject *iter_column(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 7 || !PyList_CheckExact(args[1]) || !PyLong_CheckExact(args[2]) ||
        !PyLong_CheckExact(args[3]) || !PyLong_CheckExact(args[4]) ||
        !PyLong_CheckExact(args[5]) || !PyLong_CheckExact(args[6])) {
        PyErr_SetString(PyExc_TypeError, "invalid iter_column arguments");
        return nullptr;
    }
    const Py_ssize_t col_offset = PyLong_AsSsize_t(args[2]);
    const long code_ord = PyLong_AsLong(args[3]);
    const Py_ssize_t stride = PyLong_AsSsize_t(args[4]);
    const Py_ssize_t start_byte = PyLong_AsSsize_t(args[5]);
    const Py_ssize_t count = PyLong_AsSsize_t(args[6]);
    if (PyErr_Occurred()) return nullptr;
    if (code_ord < 0 || code_ord > 127) {
        PyErr_SetString(PyExc_ValueError, "invalid type code");
        return nullptr;
    }
    const char code = static_cast<char>(code_ord);
    std::size_t elem_size = 0;
    if (stride <= 0 || col_offset < 0 || start_byte < 0 || count < 0 ||
        !validate_column_iter_bounds(
            static_cast<std::size_t>(col_offset), code, static_cast<std::size_t>(stride), elem_size
        )) {
        PyErr_SetString(PyExc_ValueError, "invalid column bounds");
        return nullptr;
    }

    const std::size_t alloc_rows = std::min(static_cast<std::size_t>(count), kColumnChunkRows);
    char *buf = alloc_rows > 0 ? static_cast<char *>(PyMem_Malloc(alloc_rows * elem_size)) : nullptr;
    if (alloc_rows > 0 && !buf) {
        PyErr_NoMemory();
        return nullptr;
    }

    auto *self = PyObject_GC_New(ColumnIterObject, ColumnIterType);
    if (!self) {
        PyMem_Free(buf);
        return nullptr;
    }
    self->data = Py_NewRef(args[0]);
    self->open_flag = Py_NewRef(args[1]);
    self->col_offset = static_cast<std::size_t>(col_offset);
    self->stride = static_cast<std::size_t>(stride);
    self->next_byte = static_cast<std::size_t>(start_byte);
    self->remaining = static_cast<std::size_t>(count);
    self->elem_size = elem_size;
    self->buf_pos = 0;
    self->buf_len = 0;
    self->buf = buf;
    self->type_code = code;
    PyObject_GC_Track(self);
    return reinterpret_cast<PyObject *>(self);
}

// iter_scan(data, open_flag, col_offsets_bytes, col_codes_bytes, stride, start_byte, count)
static PyObject *iter_scan(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 7 || !PyList_CheckExact(args[1]) || !PyBytes_CheckExact(args[2]) ||
        !PyBytes_CheckExact(args[3]) || !PyLong_CheckExact(args[4]) ||
        !PyLong_CheckExact(args[5]) || !PyLong_CheckExact(args[6])) {
        PyErr_SetString(PyExc_TypeError, "invalid iter_scan arguments");
        return nullptr;
    }
    const Py_ssize_t ncols = PyBytes_GET_SIZE(args[3]);
    if (ncols <= 0 || ncols > 256 || PyBytes_GET_SIZE(args[2]) != ncols * 2) {
        PyErr_SetString(PyExc_ValueError, "invalid scan columns");
        return nullptr;
    }
    const Py_ssize_t stride = PyLong_AsSsize_t(args[4]);
    const Py_ssize_t start_byte = PyLong_AsSsize_t(args[5]);
    const Py_ssize_t count = PyLong_AsSsize_t(args[6]);
    if (PyErr_Occurred()) return nullptr;
    if (stride <= 0 || stride > static_cast<Py_ssize_t>(kMaxStride) || start_byte < 0 || count < 0) {
        PyErr_SetString(PyExc_ValueError, "invalid scan bounds");
        return nullptr;
    }

    const char *raw_codes = PyBytes_AS_STRING(args[3]);
    std::uint16_t offs[kMaxCols];
    if (!validate_scan_columns(
            PyBytes_AS_STRING(args[2]),
            static_cast<std::size_t>(PyBytes_GET_SIZE(args[2])),
            raw_codes,
            static_cast<std::size_t>(ncols),
            static_cast<std::size_t>(stride),
            offs
        )) {
        PyErr_SetString(PyExc_ValueError, "invalid scan column offset");
        return nullptr;
    }

    std::size_t target_rows = 0;
    std::size_t alloc_bytes = 0;
    if (!scan_target_rows(
            static_cast<std::size_t>(stride),
            static_cast<std::size_t>(count),
            static_cast<std::size_t>(PY_SSIZE_T_MAX),
            target_rows,
            alloc_bytes
        )) {
        PyErr_NoMemory();
        return nullptr;
    }
    char *buf = alloc_bytes > 0 ? static_cast<char *>(PyMem_Malloc(alloc_bytes)) : nullptr;
    if (alloc_bytes > 0 && !buf) {
        PyErr_NoMemory();
        return nullptr;
    }

    auto *self = PyObject_GC_New(ScanIterObject, ScanIterType);
    if (!self) {
        PyMem_Free(buf);
        return nullptr;
    }
    self->data = Py_NewRef(args[0]);
    self->open_flag = Py_NewRef(args[1]);
    self->stride = static_cast<std::size_t>(stride);
    self->next_byte = static_cast<std::size_t>(start_byte);
    self->remaining = static_cast<std::size_t>(count);
    self->chunk_rows = target_rows;
    self->buf_pos = 0;
    self->buf_len = 0;
    self->ncols = ncols;
    self->buf = buf;
    std::memcpy(self->offsets, offs, static_cast<std::size_t>(ncols) * sizeof(std::uint16_t));
    std::memcpy(self->codes, raw_codes, static_cast<std::size_t>(ncols));
    PyObject_GC_Track(self);
    return reinterpret_cast<PyObject *>(self);
}

static PyMethodDef methods[] = {
    {"pack_record", _PyCFunction_CAST(pack_record), METH_FASTCALL, nullptr},
    {"pack_batch", _PyCFunction_CAST(pack_batch), METH_FASTCALL, nullptr},
    {"pack_seq", _PyCFunction_CAST(pack_seq), METH_FASTCALL, nullptr},
    {"all_finite_doubles", _PyCFunction_CAST(all_finite_doubles), METH_FASTCALL, nullptr},
    {"iter_column", _PyCFunction_CAST(iter_column), METH_FASTCALL, nullptr},
    {"iter_scan", _PyCFunction_CAST(iter_scan), METH_FASTCALL, nullptr},
    {nullptr, nullptr, 0, nullptr}
};

static PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_native", nullptr, -1, methods, nullptr, nullptr, nullptr, nullptr
};

PyMODINIT_FUNC PyInit__native() {
    volatile double scale = 1.0;
    double tiny = std::numeric_limits<double>::denorm_min() * scale;
    if (std::bit_cast<std::uint64_t>(tiny) != 1) {
        PyErr_SetString(PyExc_ImportError, "subnormals disabled");
        return nullptr;
    }
    PyObject *col_tp = PyType_FromSpec(&column_iter_spec);
    if (!col_tp) return nullptr;
    PyObject *scan_tp = PyType_FromSpec(&scan_iter_spec);
    if (!scan_tp) {
        Py_DECREF(col_tp);
        return nullptr;
    }
    ColumnIterType = reinterpret_cast<PyTypeObject *>(col_tp);
    ScanIterType = reinterpret_cast<PyTypeObject *>(scan_tp);
    return PyModule_Create(&module);
}
