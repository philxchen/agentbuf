// Lean C++23 acceleration kernels for AgentBuf. Never alters wire layout or float semantics.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <utility>

#ifdef Py_GIL_DISABLED
#error "Only evaluate with the GIL enabled"
#endif
#if defined(__FAST_MATH__) || (__FINITE_MATH_ONLY__ > 0)
#error "AgentBuf requires strict floating point"
#endif
static_assert(std::endian::native == std::endian::little);
static_assert(sizeof(double) == 8 && std::numeric_limits<double>::is_iec559);

namespace {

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

template <class T>
inline bool put_int(char *&out, long long n) {
    if (!std::in_range<T>(n)) return false;
    T value = static_cast<T>(n);
    std::memcpy(out, &value, sizeof value);
    out += sizeof value;
    return true;
}

inline Py_ssize_t compute_stride(const char *codes, Py_ssize_t width) {
    if (width <= 0 || width > 256) return -1;
    Py_ssize_t stride = 0;
    for (Py_ssize_t i = 0; i < width; ++i) {
        switch (codes[i]) {
            case 'b': stride += 1; break;
            case 'h': stride += 2; break;
            case 'i': stride += 4; break;
            case 'q':
            case 'd': stride += 8; break;
            default: return -1;
        }
    }
    return stride;
}

inline std::size_t code_width(char code) {
    switch (code) {
        case 'b': return 1;
        case 'h': return 2;
        case 'i': return 4;
        case 'q':
        case 'd': return 8;
        default: return 0;
    }
}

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
            auto bits = std::bit_cast<std::uint64_t>(d);
            if (((bits >> 52) & 0x7ff) == 0x7ff) return false;
            std::memcpy(out, &bits, 8);
            out += 8;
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

// --- ColumnIter ---

constexpr std::size_t kColumnChunkRows = 4096;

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

int column_iter_traverse(ColumnIterObject *self, visitproc visit, void *arg) {
    Py_VISIT(Py_TYPE(self));
    Py_VISIT(self->data);
    Py_VISIT(self->open_flag);
    return 0;
}

int column_iter_clear(ColumnIterObject *self) {
    Py_CLEAR(self->data);
    Py_CLEAR(self->open_flag);
    return 0;
}

void column_iter_dealloc(ColumnIterObject *self) {
    PyTypeObject *tp = Py_TYPE(self);
    PyObject_GC_UnTrack(self);
    column_iter_clear(self);
    PyMem_Free(self->buf);
    self->buf = nullptr;
    tp->tp_free(reinterpret_cast<PyObject *>(self));
    Py_DECREF(tp);
}

PyObject *column_iter_iternext(ColumnIterObject *self) {
    if (!self->data) return nullptr;
    if (!batch_is_open(self->open_flag)) {
        Py_CLEAR(self->data);
        PyErr_SetString(PyExc_ValueError, "batch is closed");
        return nullptr;
    }
    if (self->buf_pos == self->buf_len) {
        if (self->remaining == 0) {
            Py_CLEAR(self->data);
            return nullptr;
        }
        std::size_t take = self->remaining < kColumnChunkRows ? self->remaining : kColumnChunkRows;
        BufferGuard guard;
        if (!guard.acquire(self->data)) return nullptr;

        if (guard.view.len < 0) {
            PyErr_SetString(PyExc_ValueError, "invalid buffer length");
            return nullptr;
        }
        const std::size_t view_len = static_cast<std::size_t>(guard.view.len);
        const std::size_t stride = self->stride;
        const std::size_t elem_size = self->elem_size;
        if (self->next_byte > view_len || take > (view_len - self->next_byte) / stride ||
            self->col_offset + elem_size > stride) {
            PyErr_SetString(PyExc_ValueError, "batch buffer truncated");
            return nullptr;
        }

        const char *src = static_cast<const char *>(guard.view.buf) + self->next_byte + self->col_offset;
        char *dst = self->buf;
        if (stride == elem_size) {
            std::memcpy(dst, src, take * elem_size);
        } else {
            for (std::size_t i = 0; i < take; ++i, src += stride, dst += elem_size) {
                std::memcpy(dst, src, elem_size);
            }
        }
        self->next_byte += take * stride;
        self->remaining -= take;
        self->buf_pos = 0;
        self->buf_len = take;
    }
    const char *p = self->buf + (self->buf_pos++) * self->elem_size;
    return decode_scalar(p, self->type_code);
}

PyType_Slot column_iter_slots[] = {
    {Py_tp_dealloc, reinterpret_cast<void *>(column_iter_dealloc)},
    {Py_tp_traverse, reinterpret_cast<void *>(column_iter_traverse)},
    {Py_tp_clear, reinterpret_cast<void *>(column_iter_clear)},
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

int scan_iter_traverse(ScanIterObject *self, visitproc visit, void *arg) {
    Py_VISIT(Py_TYPE(self));
    Py_VISIT(self->data);
    Py_VISIT(self->open_flag);
    return 0;
}

int scan_iter_clear(ScanIterObject *self) {
    Py_CLEAR(self->data);
    Py_CLEAR(self->open_flag);
    return 0;
}

void scan_iter_dealloc(ScanIterObject *self) {
    PyTypeObject *tp = Py_TYPE(self);
    PyObject_GC_UnTrack(self);
    scan_iter_clear(self);
    PyMem_Free(self->buf);
    self->buf = nullptr;
    tp->tp_free(reinterpret_cast<PyObject *>(self));
    Py_DECREF(tp);
}

PyObject *scan_iter_iternext(ScanIterObject *self) {
    if (!self->data) return nullptr;
    if (!batch_is_open(self->open_flag)) {
        Py_CLEAR(self->data);
        PyErr_SetString(PyExc_ValueError, "batch is closed");
        return nullptr;
    }
    if (self->buf_pos == self->buf_len) {
        if (self->remaining == 0) {
            Py_CLEAR(self->data);
            return nullptr;
        }
        std::size_t take = self->remaining < self->chunk_rows ? self->remaining : self->chunk_rows;
        BufferGuard guard;
        if (!guard.acquire(self->data)) return nullptr;

        if (guard.view.len < 0) {
            PyErr_SetString(PyExc_ValueError, "invalid buffer length");
            return nullptr;
        }
        const std::size_t view_len = static_cast<std::size_t>(guard.view.len);
        const std::size_t stride = self->stride;
        if (self->next_byte > view_len || take > (view_len - self->next_byte) / stride) {
            PyErr_SetString(PyExc_ValueError, "batch buffer truncated");
            return nullptr;
        }
        const std::size_t copy_bytes = take * stride;
        std::memcpy(self->buf, static_cast<const char *>(guard.view.buf) + self->next_byte, copy_bytes);
        self->next_byte += copy_bytes;
        self->remaining -= take;
        self->buf_pos = 0;
        self->buf_len = take;
    }
    const char *row_ptr = self->buf + (self->buf_pos++) * self->stride;
    const Py_ssize_t ncols = self->ncols;
    PyObject *tup = PyTuple_New(ncols);
    if (!tup) return nullptr;
    for (Py_ssize_t i = 0; i < ncols; ++i) {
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
    {Py_tp_dealloc, reinterpret_cast<void *>(scan_iter_dealloc)},
    {Py_tp_traverse, reinterpret_cast<void *>(scan_iter_traverse)},
    {Py_tp_clear, reinterpret_cast<void *>(scan_iter_clear)},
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
    const Py_ssize_t stride = compute_stride(codes, width);
    if (stride <= 0) Py_RETURN_NONE;
    char row_buf[256 * 8];
    int py_err = 0;
    if (!encode_row(codes, width, args[1], row_buf, py_err)) {
        if (py_err) return nullptr;
        Py_RETURN_NONE;
    }
    return PyBytes_FromStringAndSize(row_buf, stride);
}

// pack_batch(codes: bytes, stride: int, it: iterator, max_rows: int, prefix: bytes)
// Returns (data, count) when all consumed rows fit, or (data, count, fallback_row) on fallback.
static PyObject *pack_batch(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 5 || !PyBytes_CheckExact(args[0]) || !PyLong_CheckExact(args[1]) ||
        !PyLong_CheckExact(args[3]) || !PyBytes_CheckExact(args[4])) {
        PyErr_SetString(PyExc_TypeError, "invalid pack_batch arguments");
        return nullptr;
    }
    const Py_ssize_t width = PyBytes_GET_SIZE(args[0]);
    const char *codes = PyBytes_AS_STRING(args[0]);
    const Py_ssize_t stride = PyLong_AsSsize_t(args[1]);
    if (stride == -1 && PyErr_Occurred()) return nullptr;
    const Py_ssize_t expected_stride = compute_stride(codes, width);
    if (expected_stride <= 0 || stride != expected_stride) {
        PyErr_SetString(PyExc_ValueError, "invalid schema stride");
        return nullptr;
    }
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
    const Py_ssize_t prefix_len = PyBytes_GET_SIZE(args[4]);
    const char *prefix = PyBytes_AS_STRING(args[4]);

    if (max_rows == 0) {
        PyObject *data = PyBytes_FromStringAndSize(prefix, prefix_len);
        if (!data) return nullptr;
        PyObject *zero = PyLong_FromSsize_t(0);
        if (!zero) {
            Py_DECREF(data);
            return nullptr;
        }
        PyObject *res = PyTuple_Pack(2, data, zero);
        Py_DECREF(data);
        Py_DECREF(zero);
        return res;
    }

    Py_ssize_t cap_rows = max_rows < 1024 ? max_rows : 1024;
    if (cap_rows > (PY_SSIZE_T_MAX - prefix_len) / stride) {
        PyErr_NoMemory();
        return nullptr;
    }
    Py_ssize_t cap_bytes = prefix_len + cap_rows * stride;
    char *buf = static_cast<char *>(PyMem_Malloc(static_cast<std::size_t>(cap_bytes)));
    if (!buf) {
        PyErr_NoMemory();
        return nullptr;
    }
    if (prefix_len) std::memcpy(buf, prefix, static_cast<std::size_t>(prefix_len));
    Py_ssize_t offset = prefix_len;
    Py_ssize_t count = 0;
    PyObject *fallback = nullptr;

    while (count < max_rows) {
        if ((count & 4095) == 4095 && PyErr_CheckSignals() < 0) {
            PyMem_Free(buf);
            return nullptr;
        }
        PyObject *row = PyIter_Next(it);
        if (!row) {
            if (PyErr_Occurred()) {
                PyMem_Free(buf);
                return nullptr;
            }
            break;
        }
        if (offset + stride > cap_bytes) {
            Py_ssize_t next_rows = cap_rows <= max_rows / 4 ? cap_rows * 4 : max_rows;
            if (next_rows > (PY_SSIZE_T_MAX - prefix_len) / stride) {
                Py_DECREF(row);
                PyMem_Free(buf);
                PyErr_NoMemory();
                return nullptr;
            }
            Py_ssize_t next_bytes = prefix_len + next_rows * stride;
            char *next_buf =
                static_cast<char *>(PyMem_Realloc(buf, static_cast<std::size_t>(next_bytes)));
            if (!next_buf) {
                Py_DECREF(row);
                PyMem_Free(buf);
                PyErr_NoMemory();
                return nullptr;
            }
            buf = next_buf;
            cap_rows = next_rows;
            cap_bytes = next_bytes;
        }
        int py_err = 0;
        if (!encode_row(codes, width, row, buf + offset, py_err)) {
            if (py_err) {
                Py_DECREF(row);
                PyMem_Free(buf);
                return nullptr;
            }
            fallback = row;
            break;
        }
        Py_DECREF(row);
        offset += stride;
        ++count;
    }

    PyObject *data = PyBytes_FromStringAndSize(buf, offset);
    PyMem_Free(buf);
    if (!data) {
        Py_XDECREF(fallback);
        return nullptr;
    }
    PyObject *count_obj = PyLong_FromSsize_t(count);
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

// pack_seq(codes: bytes, stride: int, seq: list|tuple, start_idx: int, max_rows: int, prefix: bytes)
// Direct index encoding for exact list/tuple inputs without iterator dispatch.
static PyObject *pack_seq(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 6 || !PyBytes_CheckExact(args[0]) || !PyLong_CheckExact(args[1]) ||
        !PyLong_CheckExact(args[3]) || !PyLong_CheckExact(args[4]) || !PyBytes_CheckExact(args[5])) {
        PyErr_SetString(PyExc_TypeError, "invalid pack_seq arguments");
        return nullptr;
    }
    const Py_ssize_t width = PyBytes_GET_SIZE(args[0]);
    const char *codes = PyBytes_AS_STRING(args[0]);
    const Py_ssize_t stride = PyLong_AsSsize_t(args[1]);
    if (stride == -1 && PyErr_Occurred()) return nullptr;
    const Py_ssize_t expected_stride = compute_stride(codes, width);
    if (expected_stride <= 0 || stride != expected_stride) {
        PyErr_SetString(PyExc_ValueError, "invalid schema stride");
        return nullptr;
    }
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
    const Py_ssize_t prefix_len = PyBytes_GET_SIZE(args[5]);
    const char *prefix = PyBytes_AS_STRING(args[5]);

    if (take == 0) {
        PyObject *data = PyBytes_FromStringAndSize(prefix, prefix_len);
        if (!data) return nullptr;
        PyObject *zero = PyLong_FromSsize_t(0);
        if (!zero) {
            Py_DECREF(data);
            return nullptr;
        }
        PyObject *res = PyTuple_Pack(2, data, zero);
        Py_DECREF(data);
        Py_DECREF(zero);
        return res;
    }

    Py_ssize_t cap_rows = take < 1024 ? take : 1024;
    if (cap_rows > (PY_SSIZE_T_MAX - prefix_len) / stride) {
        PyErr_NoMemory();
        return nullptr;
    }
    Py_ssize_t cap_bytes = prefix_len + cap_rows * stride;
    char *buf = static_cast<char *>(PyMem_Malloc(static_cast<std::size_t>(cap_bytes)));
    if (!buf) {
        PyErr_NoMemory();
        return nullptr;
    }
    if (prefix_len) std::memcpy(buf, prefix, static_cast<std::size_t>(prefix_len));
    Py_ssize_t offset = prefix_len;
    Py_ssize_t count = 0;
    PyObject *fallback = nullptr;

    while (count < take) {
        if ((count & 4095) == 4095 && PyErr_CheckSignals() < 0) {
            PyMem_Free(buf);
            return nullptr;
        }
        // Re-check list size in case a custom row or signal mutated it (defensive).
        if (is_list && start_idx + count >= PyList_GET_SIZE(seq)) break;
        PyObject *row =
            is_list ? PyList_GET_ITEM(seq, start_idx + count) : PyTuple_GET_ITEM(seq, start_idx + count);
        if (offset + stride > cap_bytes) {
            Py_ssize_t next_rows = cap_rows <= take / 4 ? cap_rows * 4 : take;
            if (next_rows > (PY_SSIZE_T_MAX - prefix_len) / stride) {
                PyMem_Free(buf);
                PyErr_NoMemory();
                return nullptr;
            }
            Py_ssize_t next_bytes = prefix_len + next_rows * stride;
            char *next_buf =
                static_cast<char *>(PyMem_Realloc(buf, static_cast<std::size_t>(next_bytes)));
            if (!next_buf) {
                PyMem_Free(buf);
                PyErr_NoMemory();
                return nullptr;
            }
            buf = next_buf;
            cap_rows = next_rows;
            cap_bytes = next_bytes;
        }
        int py_err = 0;
        if (!encode_row(codes, width, row, buf + offset, py_err)) {
            if (py_err) {
                PyMem_Free(buf);
                return nullptr;
            }
            fallback = Py_NewRef(row);
            break;
        }
        offset += stride;
        ++count;
    }

    PyObject *data = PyBytes_FromStringAndSize(buf, offset);
    PyMem_Free(buf);
    if (!data) {
        Py_XDECREF(fallback);
        return nullptr;
    }
    PyObject *count_obj = PyLong_FromSsize_t(count);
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

// all_finite_doubles(chunk: bytes|memoryview, stride: int, double_offsets: bytes) -> bool
static PyObject *all_finite_doubles(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 3 || !PyLong_CheckExact(args[1]) || !PyBytes_CheckExact(args[2])) {
        PyErr_SetString(PyExc_TypeError, "invalid all_finite_doubles arguments");
        return nullptr;
    }
    const Py_ssize_t stride = PyLong_AsSsize_t(args[1]);
    if (stride <= 0) {
        if (PyErr_Occurred()) return nullptr;
        PyErr_SetString(PyExc_ValueError, "invalid stride");
        return nullptr;
    }
    const Py_ssize_t off_bytes = PyBytes_GET_SIZE(args[2]);
    if (off_bytes == 0 || (off_bytes & 1) != 0 || off_bytes > 512) {
        PyErr_SetString(PyExc_ValueError, "invalid double_offsets");
        return nullptr;
    }
    const Py_ssize_t ndoubles = off_bytes / 2;
    const char *raw_offs = PyBytes_AS_STRING(args[2]);
    std::uint16_t offs[256];
    for (Py_ssize_t i = 0; i < ndoubles; ++i) {
        std::uint16_t v;
        std::memcpy(&v, raw_offs + 2 * i, 2);
        if (static_cast<Py_ssize_t>(v) + 8 > stride) {
            PyErr_SetString(PyExc_ValueError, "double offset out of stride");
            return nullptr;
        }
        offs[i] = v;
    }

    BufferGuard guard;
    if (!guard.acquire(args[0])) return nullptr;
    if (guard.view.len < 0 || (guard.view.len % stride) != 0) {
        PyErr_SetString(PyExc_ValueError, "unaligned chunk");
        return nullptr;
    }
    const char *ptr = static_cast<const char *>(guard.view.buf);
    const char *end = ptr + guard.view.len;
    const std::size_t ustride = static_cast<std::size_t>(stride);
    if (ndoubles == 1) {
        const std::size_t off = offs[0];
        for (; ptr < end; ptr += ustride) {
            std::uint64_t bits;
            std::memcpy(&bits, ptr + off, 8);
            if ((bits & 0x7FF0000000000000ULL) == 0x7FF0000000000000ULL) {
                Py_RETURN_FALSE;
            }
        }
        Py_RETURN_TRUE;
    }
    for (; ptr < end; ptr += ustride) {
        for (Py_ssize_t i = 0; i < ndoubles; ++i) {
            std::uint64_t bits;
            std::memcpy(&bits, ptr + offs[i], 8);
            if ((bits & 0x7FF0000000000000ULL) == 0x7FF0000000000000ULL) {
                Py_RETURN_FALSE;
            }
        }
    }
    Py_RETURN_TRUE;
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
    const std::size_t elem_size = code_width(code);
    if (elem_size == 0 || stride <= 0 || col_offset < 0 || start_byte < 0 || count < 0 ||
        static_cast<std::size_t>(col_offset) + elem_size > static_cast<std::size_t>(stride)) {
        PyErr_SetString(PyExc_ValueError, "invalid column bounds");
        return nullptr;
    }

    const std::size_t alloc_rows =
        static_cast<std::size_t>(count) < kColumnChunkRows ? static_cast<std::size_t>(count) : kColumnChunkRows;
    char *buf = nullptr;
    if (alloc_rows > 0) {
        buf = static_cast<char *>(PyMem_Malloc(alloc_rows * elem_size));
        if (!buf) {
            PyErr_NoMemory();
            return nullptr;
        }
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
    if (stride <= 0 || start_byte < 0 || count < 0) {
        PyErr_SetString(PyExc_ValueError, "invalid scan bounds");
        return nullptr;
    }

    const char *raw_offs = PyBytes_AS_STRING(args[2]);
    const char *raw_codes = PyBytes_AS_STRING(args[3]);
    std::uint16_t offs[256];
    for (Py_ssize_t i = 0; i < ncols; ++i) {
        std::uint16_t v;
        std::memcpy(&v, raw_offs + 2 * i, 2);
        std::size_t w = code_width(raw_codes[i]);
        if (w == 0 || static_cast<Py_ssize_t>(v) + static_cast<Py_ssize_t>(w) > stride) {
            PyErr_SetString(PyExc_ValueError, "invalid scan column offset");
            return nullptr;
        }
        offs[i] = v;
    }

    std::size_t target_rows = 65536 / static_cast<std::size_t>(stride);
    if (target_rows < 64) target_rows = 64;
    if (target_rows > 2048) target_rows = 2048;
    std::size_t alloc_rows =
        static_cast<std::size_t>(count) < target_rows ? static_cast<std::size_t>(count) : target_rows;
    char *buf = nullptr;
    if (alloc_rows > 0) {
        if (alloc_rows > static_cast<std::size_t>(PY_SSIZE_T_MAX) / static_cast<std::size_t>(stride)) {
            PyErr_NoMemory();
            return nullptr;
        }
        buf = static_cast<char *>(PyMem_Malloc(alloc_rows * static_cast<std::size_t>(stride)));
        if (!buf) {
            PyErr_NoMemory();
            return nullptr;
        }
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
