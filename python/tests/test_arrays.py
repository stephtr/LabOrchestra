"""Arrays in action results: what a Python device returns arrives as a numpy array, and a C# device's NdArray has the same form."""

import msgpack
import numpy as np
import pytest

from laborchestra._arrays import decode, encode


def test_numpy_arrays_and_numbers_in_a_result_cross_the_wire_and_come_back_as_numpy():
    image = np.arange(12, dtype="<u2").reshape(3, 4)
    result = {"image": image, "spectrum": [np.linspace(0, 1, 5, dtype=np.float32)], "count": np.int64(7), "name": "x"}
    back = decode(msgpack.unpackb(msgpack.packb(encode(result), use_bin_type=True), raw=False))
    assert back["image"].dtype == np.uint16 and (back["image"] == image).all() and back["image"].flags.writeable
    assert back["spectrum"][0].dtype == np.float32 and back["count"] == 7 and type(back["count"]) is int and back["name"] == "x"
    assert (decode(encode(image[:, ::2])) == image[:, ::2]).all()  # a view that is not contiguous


def test_an_array_that_is_not_numbers_is_refused():
    with pytest.raises(TypeError, match="only numbers"):
        encode(np.array(["a", "b"], dtype=object))
