"""Exercise the image installer without modifying the host package database."""
import json
from pathlib import Path

import pytest

from scripts.install_runtime_security_patches import validate_base, validate_simulation


@pytest.fixture
def lock():
    return json.loads((Path(__file__).parents[2] / "runtime-security-packages.json").read_bytes())


@pytest.mark.parametrize("version", [None, "unexpected-revision"])
def test_wrong_or_missing_base_blocks_installation(lock, version):
    installed = lock["requires_base_versions"].copy()
    validate_base(lock, installed)
    name = next(iter(lock["packages"]))
    if version is None:
        del installed[name]
    else:
        installed[name] = version
    with pytest.raises(RuntimeError, match="Base package changed"):
        validate_base(lock, installed)


def test_simulation_rejects_unreviewed_changes(lock):
    names = set(lock["packages"])
    proposed = "".join(f"Inst {name}:amd64 (candidate)\n" for name in names)
    counts = f"{len(names)} upgraded, 0 newly installed, 0 to remove"
    validate_simulation(proposed + counts, names)
    with pytest.raises(RuntimeError, match="outside"):
        validate_simulation(proposed + "Remv unrelated\n" + counts, names)
    with pytest.raises(RuntimeError, match="count"):
        validate_simulation(proposed + counts.replace("0 newly", "1 newly"), names)
