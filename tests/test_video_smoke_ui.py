"""Single-click synthetic demo; no user video or formal output."""
from pathlib import Path
import tempfile
import threading
import time
from tkinter import filedialog

from tests.test_video_training_ui import wait_for_job
from tests.test_workbench_ui import window


def test_synthetic_button_runs_real_pipeline_without_selecting_or_saving_user_files(
        window, tmp_path, monkeypatch):
    existing = tmp_path / "existing-user-model.npz"
    protected = b"synthetic sentinel represents existing output"
    existing.write_bytes(protected)
    window._last_visual_model = existing
    window._last_video_index = tmp_path / "earlier-index.json"
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def unexpected_dialog(**_kwargs):
        raise AssertionError("the synthetic workflow must not open file choosers")

    monkeypatch.setattr(filedialog, "askopenfilename", unexpected_dialog)
    monkeypatch.setattr(filedialog, "asksaveasfilename", unexpected_dialog)
    window._show_page("training")
    window.root.update()
    assert window.video_smoke_button.winfo_ismapped()
    before = set(tmp_path.iterdir())
    window.video_smoke_button.invoke()
    assert window._video_job_running
    assert window.video_smoke_button.cget("state") == "disabled"
    wait_for_job(window)
    status = window.video_status_var.get()
    detail = window.video_detail_var.get()
    assert "合成样例完成" in status and "合成来源组留出通过" in status
    assert "已完成：" in detail and "训练" in detail and "留出" in detail
    assert "不是实战验证" in detail and "真实授权素材" in detail
    assert window.video_smoke_button.cget("state") == "normal"
    assert existing.read_bytes() == protected
    assert window._last_visual_model == existing
    assert window._last_video_index.name == "earlier-index.json"
    assert set(tmp_path.iterdir()) == before


def test_synthetic_progress_failure_and_retry_do_not_block_tk(window, monkeypatch):
    from wwguide.rl import video_smoke

    release = threading.Event()
    calls = []
    main_thread = threading.get_ident()
    window.video_review_button.configure(state="disabled")

    def simulate(progress=None):
        calls.append(threading.get_ident())
        progress("生成合成帧")
        if len(calls) == 1:
            assert release.wait(10)
            return {"ok": False, "synthetic": True, "cancelled": False,
                    "independent_holdout": False, "failed_stage": "encode",
                    "error": "模拟图像编码不可用",
                    "stages": [{"stage": "deps", "label": "检查依赖", "ok": True},
                               {"stage": "encode", "label": "生成合成帧", "ok": False}]}
        return {"ok": True, "synthetic": True, "cancelled": False,
                "independent_holdout": True, "failed_stage": None, "error": "",
                "stages": [{"stage": "deps", "label": "检查依赖", "ok": True}]}

    monkeypatch.setattr(video_smoke, "run_video_smoke", simulate)
    try:
        window.video_smoke_button.invoke()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            window.root.update()
            if "生成合成帧" in window.video_status_var.get():
                break
            time.sleep(.01)
        assert "生成合成帧" in window.video_status_var.get()
        assert window._video_job_running
    finally:
        release.set()
    wait_for_job(window)
    assert calls and calls[0] != main_thread
    assert "合成样例未通过" in window.video_status_var.get()
    assert "模拟图像编码不可用" in window.video_detail_var.get()
    assert "可重试" in window.video_detail_var.get()
    assert window.video_smoke_button.cget("state") == "normal"
    assert window.video_review_button.cget("state") == "disabled"
    window.video_smoke_button.invoke()
    wait_for_job(window)
    assert len(calls) == 2 and "合成样例完成" in window.video_status_var.get()
