import ctypes
import os

os.environ["SPHINX"] = "1"

from neonize._binder import Bytes


def test_bytes_get_bytes_preserves_nul_bytes():
    payload = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00binary\x00tail"
    buffer = ctypes.create_string_buffer(payload)
    data = Bytes(ctypes.cast(buffer, ctypes.c_void_p), len(payload))

    assert data.get_bytes() == payload


def test_persistent_callback_survives_owner_gc():
    """#202: Go may call a thunk after the client is gone; it must be a safe no-op."""
    import gc
    import weakref

    from neonize._binder import func_callback_bytes2, persistent_callback

    calls = []

    class Owner:
        def cb(self, ptr, size):
            calls.append(size)

    owner = Owner()
    thunk = persistent_callback(func_callback_bytes2, owner.cb)
    thunk(None, 1)
    alive = weakref.ref(owner)
    del owner
    gc.collect()
    assert alive() is None  # thunk must not keep the client alive
    thunk(None, 2)  # must not crash
    assert calls == [1]
