#define PY_SSIZE_T_CLEAN /* Make "s#" use Py_ssize_t rather than int. */
#include <Python.h>

static inline int is_lookup_default_exc(void) {
    return PyErr_ExceptionMatches(PyExc_KeyError) ||
           PyErr_ExceptionMatches(PyExc_IndexError) ||
           PyErr_ExceptionMatches(PyExc_TypeError);
}

/* Design decision: fast-path exact dict only (PyDict_CheckExact) via
 * PyDict_GetItemWithError / PyDict_GetItemRef (never PyDict_GetItem, which
 * swallows __hash__/__eq__ exceptions) to avoid KeyError allocation on misses
 * while keeping dict subclasses (defaultdict, custom __missing__/__getitem__)
 * on PyObject_GetItem and preserving KeyError/IndexError/TypeError -> default
 * vs propagating all other exceptions. Inspect and clear lookup errors before
 * Py_DECREF(item) so a temporary container's tp_dealloc never runs with an
 * unchecked/clearable exception pending. */
static inline int get_item_deep_lookup(PyObject *args[],
                                       Py_ssize_t default_index,
                                       PyObject **out) {
    Py_ssize_t i;
    PyObject *a;
    PyObject *item = args[0];
    Py_INCREF(item);

    for (i = 1; i < default_index; i++) {
        if (PyDict_CheckExact(item)) {
#ifdef Py_GIL_DISABLED
            int rc = PyDict_GetItemRef(item, args[i], &a);
            if (rc == 0) {
                Py_DECREF(item);
                return 0;
            }
            if (rc < 0) {
                if (is_lookup_default_exc()) {
                    PyErr_Clear();
                    Py_DECREF(item);
                    return 0;
                }
                Py_DECREF(item);
                return -1;
            }
            Py_DECREF(item);
#else
            a = PyDict_GetItemWithError(item, args[i]);
            if (a != NULL) {
                Py_INCREF(a);
                Py_DECREF(item);
            } else {
                if (!PyErr_Occurred()) {
                    Py_DECREF(item);
                    return 0;
                }
                if (is_lookup_default_exc()) {
                    PyErr_Clear();
                    Py_DECREF(item);
                    return 0;
                }
                Py_DECREF(item);
                return -1;
            }
#endif
        } else if (item == Py_None) {
            Py_DECREF(item);
            return 0;
        } else {
            a = PyObject_GetItem(item, args[i]);
            if (a == NULL) {
                if (is_lookup_default_exc()) {
                    PyErr_Clear();
                    Py_DECREF(item);
                    return 0;
                }
                Py_DECREF(item);
                return -1;
            }
            Py_DECREF(item);
        }
        item = a;
    }

    *out = item;
    return 1;
}

static PyObject *get_item_deep_default_simple(PyObject *self, PyObject *args[],
                                              Py_ssize_t nargs) {
    if (nargs < 3) {
        PyErr_SetString(PyExc_ValueError, "at least 3 arguments are expected");
        return NULL;
    }

    Py_ssize_t default_index = nargs - 1;
    PyObject *result;
    int rc = get_item_deep_lookup(args, default_index, &result);
    if (rc > 0) {
        return result;
    }
    if (rc < 0) {
        return NULL;
    }
    Py_INCREF(args[default_index]);
    return args[default_index];
}

static PyObject *get_item_deep_default_callable(PyObject *self,
                                                PyObject *args[],
                                                Py_ssize_t nargs) {
    if (nargs < 3) {
        PyErr_SetString(PyExc_ValueError, "at least 3 arguments are expected");
        return NULL;
    }

    Py_ssize_t default_index = nargs - 1;
    PyObject *result;
    int rc = get_item_deep_lookup(args, default_index, &result);
    if (rc > 0) {
        return result;
    }
    if (rc < 0) {
        return NULL;
    }
    return PyObject_CallNoArgs(args[default_index]);
}

/* Inspect and clear AttributeError before Py_DECREF(item) so a temporary
 * object's tp_dealloc never runs with a clearable exception pending. */
static inline int get_attr_deep_lookup(PyObject *args[],
                                       Py_ssize_t default_index,
                                       PyObject **out) {
    Py_ssize_t i;
    PyObject *a;
    PyObject *item = args[0];
    Py_INCREF(item);

    for (i = 1; i < default_index; i++) {
        a = PyObject_GetAttr(item, args[i]);
        if (a == NULL) {
            if (PyErr_ExceptionMatches(PyExc_AttributeError)) {
                PyErr_Clear();
                Py_DECREF(item);
                return 0;
            }
            Py_DECREF(item);
            return -1;
        }
        Py_DECREF(item);
        item = a;
    }

    *out = item;
    return 1;
}

static PyObject *get_attr_deep_default_simple(PyObject *self, PyObject *args[],
                                              Py_ssize_t nargs) {
    if (nargs < 3) {
        PyErr_SetString(PyExc_ValueError, "at least 3 arguments are expected");
        return NULL;
    }

    Py_ssize_t default_index = nargs - 1;
    PyObject *result;
    int rc = get_attr_deep_lookup(args, default_index, &result);
    if (rc > 0) {
        return result;
    }
    if (rc < 0) {
        return NULL;
    }
    Py_INCREF(args[default_index]);
    return args[default_index];
}

static PyObject *get_attr_deep_default_callable(PyObject *self,
                                                PyObject *args[],
                                                Py_ssize_t nargs) {
    if (nargs < 3) {
        PyErr_SetString(PyExc_ValueError, "at least 3 arguments are expected");
        return NULL;
    }

    Py_ssize_t default_index = nargs - 1;
    PyObject *result;
    int rc = get_attr_deep_lookup(args, default_index, &result);
    if (rc > 0) {
        return result;
    }
    if (rc < 0) {
        return NULL;
    }
    return PyObject_CallNoArgs(args[default_index]);
}

static PyMethodDef cext_methods[] = {
    {"get_item_deep_default_simple", (PyCFunction)get_item_deep_default_simple,
     METH_FASTCALL, "c-level fail-safe __getitem__ with default"},
    {"get_item_deep_default_callable",
     (PyCFunction)get_item_deep_default_callable, METH_FASTCALL,
     "c-level fail-safe __getattr__ with default callable"},
    {"get_attr_deep_default_simple", (PyCFunction)get_attr_deep_default_simple,
     METH_FASTCALL, "tst method doc."},
    {"get_attr_deep_default_callable",
     (PyCFunction)get_attr_deep_default_callable, METH_FASTCALL,
     "c-level fail-safe __getattr__ with default callable"},

    {NULL, NULL, 0, NULL} /* Sentinel */
};
#ifdef Py_TARGET_ABI3T
PyABIInfo_VAR(abi_info);
static PySlot cext_slots[] = {
    PySlot_STATIC_DATA(Py_mod_abi, &abi_info),
    PySlot_STATIC_DATA(Py_mod_name, "_cext"),
    PySlot_STATIC_DATA(Py_mod_methods, cext_methods),
    PySlot_DATA(Py_mod_gil, Py_MOD_GIL_NOT_USED),
    PySlot_END,
};

PyMODEXPORT_FUNC PyModExport__cext(void) { return cext_slots; }

// setuptools always exports PyInit__cext (MSVC /EXPORT fails without it);
// CPython 3.15+ prefers PyModExport__cext, so this is never called.
PyMODINIT_FUNC PyInit__cext(void) {
    PyErr_SetString(PyExc_ImportError,
                    "convtools._cext targets abi3t and requires the "
                    "PyModExport hook of CPython 3.15+");
    return NULL;
}
#else
static struct PyModuleDef cext_module = {
    PyModuleDef_HEAD_INIT,
    "_cext", /* name of module */
    NULL,    /* module documentation, may be NULL */
    -1,      /* size of per-interpreter state of the module,
                or -1 if the module keeps state in global variables. */
    cext_methods,
};

PyMODINIT_FUNC PyInit__cext(void) {
    PyObject *module = PyModule_Create(&cext_module);
    if (module == NULL) {
        return NULL;
    }
#ifdef Py_GIL_DISABLED
    PyUnstable_Module_SetGIL(module, Py_MOD_GIL_NOT_USED);
#endif
    return module;
};
#endif
// PySys_WriteStdout(PyUnicode_AsUTF8AndSize(PyObject_Repr(config), NULL));
