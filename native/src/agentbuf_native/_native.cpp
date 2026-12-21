// Lean C++23 packing kernel for AgentBuf. Never alters wire layout or float semantics.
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

template <class T>
static inline bool put_int(char *&out, long long n) {
    if (!std::in_range<T>(n)) return false;
    T value = static_cast<T>(n);
    std::memcpy(out, &value, sizeof value);
    out += sizeof value;
    return true;
}

static inline Py_ssize_t compute_stride(const char *codes, Py_ssize_t width) {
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

static inline bool encode_row(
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

    Py_ssize_t cap_rows = max_rows < 256 ? max_rows : 256;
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
            Py_ssize_t next_rows = cap_rows <= max_rows / 2 ? cap_rows * 2 : max_rows;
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

static PyMethodDef methods[] = {
    {"pack_record", _PyCFunction_CAST(pack_record), METH_FASTCALL, nullptr},
    {"pack_batch", _PyCFunction_CAST(pack_batch), METH_FASTCALL, nullptr},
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
    return PyModule_Create(&module);
}
