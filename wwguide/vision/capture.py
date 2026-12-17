"""截屏。

优先用 mss（快、无副作用）；没装时退回 ImageGrab。
只读取屏幕像素，不与游戏进程交互。
"""

from __future__ import annotations

import numpy as np

try:  # pragma: no cover - 取决于环境
    import mss

    _HAS_MSS = True
except ImportError:  # pragma: no cover
    _HAS_MSS = False


class CaptureError(Exception):
    """截屏失败。"""


def _open_mss():
    """mss 10 起 mss.mss() 弃用、改名 mss.MSS；两个名字都试一下。"""
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def _pil_bbox(region: tuple[int, int, int, int] | None):
    """把 (left, top, width, height) 转成 PIL 的 bbox (left, top, right, bottom)。"""
    if region is None:
        return None
    left, top, width, height = region
    return left, top, left + width, top + height


class ScreenCapture:
    """整屏截取，返回 BGR ndarray（与 OpenCV 一致）。"""

    def __init__(self, monitor: int = 1):
        self._monitor = monitor
        self._sct = None
        if _HAS_MSS:
            self._sct = _open_mss()
            # mss.monitors[0] 是"所有屏幕拼起来"，1 开始才是单块屏幕
            count = len(self._sct.monitors) - 1
            if not 1 <= monitor <= count:
                self.close()
                raise CaptureError(
                    f"没有第 {monitor} 个显示器（当前共 {count} 个，"
                    f"--monitor 从 1 开始数）")
        elif monitor != 1:
            # ImageGrab 只能截主屏幕，选不了别的屏
            raise CaptureError("没装 mss 时只能截主屏幕（--monitor 1）："
                               "pip install -r requirements.txt")

    @property
    def backend(self) -> str:
        return "mss" if self._sct is not None else "PIL.ImageGrab"

    def grab(self, region: tuple[int, int, int, int] | None = None) -> np.ndarray:
        """抓一帧。region 为 (left, top, width, height)；None 表示整屏。"""
        if self._sct is not None:
            if region is None:
                mon = self._sct.monitors[self._monitor]
            else:
                left, top, width, height = region
                mon = {"left": int(left), "top": int(top),
                       "width": int(width), "height": int(height)}
            try:
                shot = self._sct.grab(mon)
            except Exception as exc:  # pragma: no cover - 取决于环境
                raise CaptureError(f"mss 截屏失败: {exc}") from exc
            # 直接返回 BGRA 里的 BGR 视图，不再每帧拷 6MB：read_frame、
            # 模板匹配、imencode 都能吃非连续数组（实测省约 10ms/帧）
            bgra = np.asarray(shot, dtype=np.uint8)
            return bgra[..., :3]

        try:
            from PIL import ImageGrab  # 延迟导入
        except ImportError as exc:
            raise CaptureError(
                "没装 mss，PIL 回退也用不了：pip install -r requirements.txt"
            ) from exc

        try:
            image = ImageGrab.grab(bbox=_pil_bbox(region))
        except Exception as exc:  # pragma: no cover
            raise CaptureError(f"ImageGrab 截屏失败: {exc}") from exc
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        return np.ascontiguousarray(rgb[..., ::-1])

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:  # pragma: no cover
                pass
            self._sct = None
