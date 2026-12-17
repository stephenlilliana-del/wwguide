"""Write NumPy archives to the requested path, including temporary paths."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from wwguide.file_io import atomic_output


def write_npz(target: Path, **arrays: Any) -> None:
    # A file handle prevents NumPy from silently adding another .npz suffix.
    with atomic_output(target, mode="wb") as handle:
        np.savez_compressed(handle, **arrays)
