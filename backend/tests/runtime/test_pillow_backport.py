"""Verify the installed extension from the host installer and Agent image."""
from base64 import urlsafe_b64encode
import hashlib
from importlib.metadata import distribution
from pathlib import Path

from PIL import Image, ImageMath, _imagingmath


def test_installed_imagemath_backport():
    package = distribution("pillow")
    assert package.version == "13.0.0"
    binary = Path(_imagingmath.__file__)
    digest = hashlib.sha256(binary.read_bytes()).digest()
    assert package.read_text("IMAGEMATH") == f"f1d7ae17507a9131ee5f7599dd045a6ef4d40e08 {digest.hex()}\n"
    [entry] = [item for item in package.files if item.locate() == binary]
    assert entry.hash.mode == "sha256"
    assert entry.hash.value == urlsafe_b64encode(digest).decode().rstrip("=")
    assert entry.size == binary.stat().st_size

    # Pillow PR 10641 specifies signed wraparound and a zero remainder.
    with Image.new("I", (4, 1)) as left, Image.new("I", (4, 1)) as right:
        left.putdata([-(2**31), 7, -7, 9])
        right.putdata([-1, 2, 2, 0])
        with ImageMath.lambda_eval(lambda a: a["x"] / a["y"], x=left, y=right) as quotient:
            assert list(quotient.get_flattened_data()) == [-(2**31), 3, -3, 0]
        with ImageMath.lambda_eval(lambda a: a["x"] % a["y"], x=left, y=right) as remainder:
            assert list(remainder.get_flattened_data()) == [0, 1, -1, 0]
