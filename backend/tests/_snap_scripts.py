"""Load the snap's launcher modules (snap/local/bin) the way the snap runs them: as plain files."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[2]
BIN = REPO / "snap" / "local" / "bin"


def load(name: str) -> ModuleType:
    """A fresh copy of snap/local/bin/<name>.py, with its siblings importable as in the snap."""
    if str(BIN) not in sys.path:
        sys.path.append(str(BIN))
    spec = importlib.util.spec_from_file_location(f"snap_{name}", BIN / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
