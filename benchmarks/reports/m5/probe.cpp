// Benchmark-only CPython fast path. None asks the Python encoder to handle the row.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <bit>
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
static bool put(char *&out, long long n) {
    if (!std::in_range<T>(n)) return false;
    T value = static_cast<T>(n);
    std::memcpy(out, &value, sizeof value);
    out += sizeof value;
    return true;
}

static PyObject *pack_record(PyObject *, PyObject *const *args, Py_ssize_t nargs) {
    if (nargs != 2 || !PyBytes_CheckExact(args[0]) ||
        (!PyTuple_CheckExact(args[1]) && !PyList_CheckExact(args[1])))
        Py_RETURN_NONE;
    const auto width = PyBytes_GET_SIZE(args[0]);
    if (!width || width > 256 || width != PySequence_Fast_GET_SIZE(args[1])) Py_RETURN_NONE;
    const char *codes = PyBytes_AS_STRING(args[0]);
    char row[256 * 8];
    char *out = row;
    for (Py_ssize_t i = 0; i < width; ++i) {
        PyObject *cell = PySequence_Fast_GET_ITEM(args[1], i);
        if (codes[i] == 'd') {
            double d;
            if (PyFloat_CheckExact(cell)) {
                d = PyFloat_AS_DOUBLE(cell);
            } else if (PyLong_CheckExact(cell)) {
                PyObject *converted = PyNumber_Float(cell);
                if (!converted) {
                    if (!PyErr_ExceptionMatches(PyExc_OverflowError)) return nullptr;
                    PyErr_Clear();
                    Py_RETURN_NONE;
                }
                d = PyFloat_AS_DOUBLE(converted);
                int exact = PyObject_RichCompareBool(cell, converted, Py_EQ);
                Py_DECREF(converted);
                if (exact < 0) return nullptr;
                if (!exact) Py_RETURN_NONE;
            } else {
                Py_RETURN_NONE;
            }
            auto bits = std::bit_cast<std::uint64_t>(d);
            if (((bits >> 52) & 0x7ff) == 0x7ff) Py_RETURN_NONE;
            std::memcpy(out, &bits, 8);
            out += 8;
            continue;
        }
        if (!PyLong_CheckExact(cell)) Py_RETURN_NONE;
        int overflow = 0;
        long long n = PyLong_AsLongLongAndOverflow(cell, &overflow);
        if (n == -1 && PyErr_Occurred()) return nullptr;
        if (overflow) Py_RETURN_NONE;
        bool fits;
        switch (codes[i]) {
            case 'b': fits = put<std::int8_t>(out, n); break;
            case 'h': fits = put<std::int16_t>(out, n); break;
            case 'i': fits = put<std::int32_t>(out, n); break;
            case 'q': fits = put<std::int64_t>(out, n); break;
            default: Py_RETURN_NONE;
        }
        if (!fits) Py_RETURN_NONE;
    }
    return PyBytes_FromStringAndSize(row, out - row);
}

static PyMethodDef methods[] = {
    {"pack_record", _PyCFunction_CAST(pack_record), METH_FASTCALL, nullptr},
    {nullptr, nullptr, 0, nullptr}
};
static PyModuleDef module = {PyModuleDef_HEAD_INIT, "_probe", nullptr, -1, methods,
                             nullptr, nullptr, nullptr, nullptr};
PyMODINIT_FUNC PyInit__probe() {
    volatile double scale = 1.0;
    double tiny = std::numeric_limits<double>::denorm_min() * scale;
    if (std::bit_cast<std::uint64_t>(tiny) != 1) {
        PyErr_SetString(PyExc_ImportError, "subnormals disabled");
        return nullptr;
    }
    return PyModule_Create(&module);
}
