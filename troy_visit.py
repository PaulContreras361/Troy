"""Keeps each visitor's files separate (Dec 22, 2026).

Streamlit runs ONE copy of Troy for everybody who opens his link. A plain Python list or
dict in a module is shared by all of them, so one visitor's files could show up for another.
visit_dict() and visit_list() look and act the same but keep their contents in that
visitor's own session. Outside Streamlit (self-tests) they are ordinary private storage.
"""

from collections.abc import MutableMapping


def _in_streamlit():
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        return get_script_run_ctx(suppress_warning=True) is not None
    except Exception:
        return False


def _bucket(key, make, local):
    if _in_streamlit():
        import streamlit as st
        if key not in st.session_state:
            st.session_state[key] = make()
        return st.session_state[key]
    return local


class visit_dict(MutableMapping):
    def __init__(self, key):
        self._key, self._local = key, {}

    def _d(self):
        return _bucket(self._key, dict, self._local)

    def __getitem__(self, k):
        return self._d()[k]

    def __setitem__(self, k, v):
        self._d()[k] = v

    def __delitem__(self, k):
        del self._d()[k]

    def __iter__(self):
        return iter(self._d())

    def __len__(self):
        return len(self._d())


class visit_list:
    def __init__(self, key):
        self._key, self._local = key, []

    def _l(self):
        return _bucket(self._key, list, self._local)

    def append(self, x):
        self._l().append(x)

    def clear(self):
        self._l().clear()

    def __iter__(self):
        return iter(self._l())

    def __len__(self):
        return len(self._l())
