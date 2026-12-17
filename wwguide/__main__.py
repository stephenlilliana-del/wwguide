"""python -m wwguide / 打包后 exe 的入口。"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path


def _report_crash() -> None:
    """打包成无控制台程序后崩溃看不到堆栈：写一份日志并尽量弹个框。"""
    text = traceback.format_exc()
    base = (Path(sys.executable).resolve().parent
            if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1])
    log_path = base / "wwguide-error.log"
    try:
        log_path.write_text(text, encoding="utf-8")
    except OSError:
        log_path = None
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "鸣潮手搓练习辅助",
            "程序出错了：\n\n" + text.strip().splitlines()[-1]
            + (f"\n\n详细信息见 {log_path}" if log_path else ""))
        root.destroy()
    except Exception:
        pass


def main() -> int:
    try:
        if sys.argv[1:2] == ["--doctor"]:
            from wwguide.first_run import main as doctor_main

            return doctor_main(sys.argv[2:])
        if sys.argv[1:2] in (["--rehearsal"], ["--axis-tool"], ["--party-check"], ["--sample-check"]):
            from wwguide.offline_cli import dispatch

            return dispatch(sys.argv[1], sys.argv[2:])
        # Frozen builds have no console. Import failures need the same
        # diagnostic log and startup message as errors after app_main starts.
        from wwguide.app import main as app_main

        return app_main()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        return 130
    except BaseException:
        _report_crash()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
