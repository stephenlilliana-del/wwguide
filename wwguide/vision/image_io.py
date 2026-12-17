"""图片读写。

OpenCV 自带的 imread/imwrite 在 Windows 上走 ANSI 路径，遇到含中文的目录
就读写失败；这里绕开它，保证任何路径都能用。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def read_image(path: str | Path) -> np.ndarray | None:
    """读一张图（BGR）；读不到返回 None。"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)


def write_image(path: str | Path, image: np.ndarray) -> bool:
    """写一张图；成功返回 True。"""
    target = Path(path)
    ok, buffer = cv2.imencode(target.suffix or ".png", image)
    if not ok:
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(buffer.tobytes())
    except OSError:
        return False
    return True
