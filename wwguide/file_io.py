"""Publish a completed file in one rename without truncating an existing copy."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def atomic_output(target: Path, *, mode: str = "w", encoding: str = "utf-8", overwrite=True):
    options = {} if "b" in mode else {"encoding": encoding, "newline": ""}
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode=mode, dir=target.parent, prefix=f".{target.name}.",
        suffix=".tmp", delete=False, **options)
    temporary = Path(handle.name)
    try:
        with handle:
            yield handle
        if overwrite:
            temporary.replace(target)
        elif os.name == "nt":
            os.rename(temporary, target)
        else:
            os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def publish_bytes(path: Path, data: bytes, *, overwrite: bool = False) -> Path:
    """Do not check-then-write. Enforce the collision policy at publication."""
    with atomic_output(path, mode="wb", overwrite=overwrite) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return path
