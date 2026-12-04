"""Optional trusted local Rust kernel; no externally supplied library paths."""
from __future__ import annotations

import ctypes
import logging
import os
from functools import lru_cache
from pathlib import Path

_LOG = logging.getLogger(__name__)
_MAX_PIXELS = 1_048_576
_MAX_SHAPES = 3000
_RECORD = 5


def mode() -> str:
    value = os.environ.get("CAM_NATIVE_COLOR_MODE", "off").strip().lower()
    return value if value in {"shadow", "on"} else "off"


@lru_cache(maxsize=1)
def _library():
    path = Path(__file__).with_name("_cam_native.so")
    try:
        lib = ctypes.CDLL(str(path))
        lib.cam_native_abi_version.argtypes = []
        lib.cam_native_abi_version.restype = ctypes.c_uint32
        if lib.cam_native_abi_version() != 1:
            raise ValueError("ABI mismatch")
        lib.cam_native_shapes.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t,
        ]
        lib.cam_native_shapes.restype = ctypes.c_int32
        return lib
    except (OSError, AttributeError, ValueError):
        _LOG.warning("cam_native_color_unavailable; using Python")
        return None


def native_shapes(mask: bytearray, width: int, height: int):
    if (
        not isinstance(mask, (bytes, bytearray))
        or type(width) is not int or type(height) is not int
        or not (0 < width <= _MAX_PIXELS and 0 < height <= _MAX_PIXELS)
        or width * height != len(mask) or len(mask) > _MAX_PIXELS
    ):
        return None
    lib = _library()
    if lib is None:
        return None
    out = (ctypes.c_uint32 * (_MAX_SHAPES * _RECORD))()
    count = lib.cam_native_shapes(bytes(mask), len(mask), width, height, out, len(out))
    if not 0 <= count <= _MAX_SHAPES:
        _LOG.warning("cam_native_color_failed; using Python")
        return None
    return [tuple(out[i:i + _RECORD]) for i in range(0, count * _RECORD, _RECORD)]


def dispatch_shapes(mask, width, height, reference):
    current = mode()
    if current == "off":
        return reference(mask, width, height)
    native = native_shapes(mask, width, height)
    if current == "on" and native is not None:
        return native
    expected = reference(mask, width, height)
    if native is not None and native != expected:
        _LOG.error("cam_native_color_shadow_mismatch; using Python")
    return expected
