"""Arrays in the results of actions: a camera's image, a spectrum.

On the wire an array is ``{"ndarray": {"dtype": "<u2", "shape": [480, 640], "data": <bytes>}}`` (``dtype`` as numpy writes it: byte order,
kind, size; the data row by row). A Python device may return a numpy array from an action (the worker writes it so), a C# device returns an
``NdArray``; a script gets a numpy array back, anywhere inside the result. Other clients (the dashboard, MCP) see the dictionary.
An array has at most ``MAX_BYTES`` of data (16 MB): a message carries at most 16 MiB, and a larger one would hold up everything else.
"""

from __future__ import annotations

from typing import Any

MAX_BYTES = 16_000_000  # as NdArray.MaxBytes of the C# SDK


def encode(value: Any) -> Any:
    """A result with numpy arrays (and numpy numbers) in a form the wire takes; everything else as it is."""
    if isinstance(value, dict):
        return {k: encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if type(value).__module__ != "numpy":
        return value
    import numpy as np

    if isinstance(value, np.ndarray):
        if value.dtype.kind not in "biuf":
            raise TypeError(f"An array of {value.dtype} cannot be returned: only numbers (bool, int, uint, float)")
        if value.nbytes > MAX_BYTES:
            raise ValueError(f"An array of {value.nbytes / 1e6:.1f} MB is larger than a result can be ({MAX_BYTES / 1e6:.0f} MB): return a part")
        return {"ndarray": {"dtype": value.dtype.str, "shape": list(value.shape), "data": np.ascontiguousarray(value).tobytes()}}
    if isinstance(value, np.generic):  # np.int64(3), np.float32(0.5): a plain number
        return value.item()
    return value


def _is_array(value: dict) -> bool:
    inner = value.get("ndarray") if len(value) == 1 else None
    return isinstance(inner, dict) and {"dtype", "shape", "data"} <= inner.keys()


def decode(value: Any, what: str = "the result") -> Any:
    """A result as the wire has it, with every array made a numpy array (writable, its own memory)."""
    if isinstance(value, list):
        return [decode(v, what) for v in value]
    if not isinstance(value, dict):
        return value
    if not _is_array(value):
        return {k: decode(v, what) for k, v in value.items()}
    try:
        import numpy as np
    except ImportError:
        raise ImportError(
            f"{what} is an array: install numpy to receive it (pip install numpy; a device, service or procedure names it in the header "
            'of its file: # dependencies = ["numpy"])'
        ) from None
    a = value["ndarray"]
    return np.frombuffer(bytes(a["data"]), dtype=np.dtype(a["dtype"])).reshape([int(n) for n in a["shape"]]).copy()
