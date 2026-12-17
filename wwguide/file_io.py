"""Publish a completed file in one rename without truncating an existing copy."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import tempfile


@contextmanager
def atomic_output(target: Path, *, mode: str = "w", encoding: str = "utf-8"):
    options = {} if "b" in mode else {"encoding": encoding, "newline": ""}
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode=mode, dir=target.parent, prefix=f".{target.name}.",
        suffix=".tmp", delete=False, **options)
    temporary = Path(handle.name)
    try:
        with handle:
            yield handle
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
