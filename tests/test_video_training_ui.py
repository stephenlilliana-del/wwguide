"""Real Tk training workflow, exclusively with synthetic local footage."""
import json
from pathlib import Path
import threading
import time
from tkinter import filedialog

from tests.test_video_dataset import _write_frames
from tests.test_workbench_ui import window
from wwguide.rl.video_dataset import INDEX_FORMAT


def wait_for_job(window):
    deadline = time.monotonic() + 25
    while window._video_job_running and time.monotonic() < deadline:
        window.root.update()
        time.sleep(0.015)
    assert not window._video_job_running, window.video_status_var.get()
    window.root.update_idletasks()


def synthetic_manifest(root, count, *, broken=False):
    clips = []
    for i in range(count):
        clip = f"synthetic-{i + 1}"
        palette = [(20 + (i * 30), 32 + n * 25, 90 + i * 20) for n in range(5)]
        clips.append({"id": clip, "source_id": f"generated-recording-{i + 1}",
                      "authorized": True, "frames": _write_frames(root / clip, clip, palette)})
    if broken:
        fake_frame = root / "undecodable.png"
        fake_frame.write_bytes(b"not an image; synthetic fixture")
        clips.append({"id": "cannot-decode", "source_id": "broken-recording",
                      "authorized": True, "frames": [fake_frame.name]})
    manifest = root / "sample.json"
    manifest.write_text(json.dumps({"clips": clips}), encoding="utf-8")
    return manifest


def run_index(window, monkeypatch, manifest):
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kw: str(manifest))
    window.video_index_button.invoke()
    wait_for_job(window)
    return manifest.with_name("wwguide-video-index") / "index.json"


def train_and_evaluate(window, tmp_path, monkeypatch, index):
    target = tmp_path / "trained.npz"
    defaults = []

    def choose(**kwargs):
        defaults.append(kwargs)
        return str(target if "编码器" in kwargs["title"] else index)

    monkeypatch.setattr(filedialog, "askopenfilename", choose)
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **_kw: str(target))
    window.video_train_button.invoke()
    wait_for_job(window)
    assert target.is_file(), window.video_status_var.get()
    training = window.video_status_var.get()
    detail = window.video_detail_var.get()
    window.video_eval_button.invoke()
    wait_for_job(window)
    assert defaults[0]["initialfile"] == "index.json"
    assert defaults[1]["initialfile"] == "trained.npz"
    assert Path(defaults[2]["initialdir"]) == index.parent
    return training, detail, window.video_status_var.get(), window.video_detail_var.get()


def test_partial_decode_reports_failed_clip_and_next_action(window, tmp_path, monkeypatch):
    manifest = synthetic_manifest(tmp_path, 2, broken=True)
    index = run_index(window, monkeypatch, manifest)
    status, detail = window.video_status_var.get(), window.video_detail_var.get()
    assert index.is_file() and "2/3 段可读" in status and "1 段失败" in status
    assert "cannot-decode" in detail and str(index) in detail
    assert "来源组：2" in detail and "重建索引" in detail
    assert "独立录像验证" in detail


def test_single_source_trains_and_rechecks_only_as_self_test(window, tmp_path, monkeypatch):
    index = run_index(window, monkeypatch, synthetic_manifest(tmp_path, 1))
    assert "可试训" in window.video_detail_var.get()
    training, detail, evaluation, eval_detail = train_and_evaluate(window, tmp_path, monkeypatch, index)
    assert "仅训练片段指标（没有留出验证）" in training
    assert "仅训练内自测（无独立验证）" in evaluation
    assert "不是实战操作" in detail and "不是实战操作" in eval_detail


def test_three_sources_report_source_holdout_but_not_gameplay(window, tmp_path, monkeypatch):
    index = run_index(window, monkeypatch, synthetic_manifest(tmp_path, 3))
    training, detail, evaluation, eval_detail = train_and_evaluate(window, tmp_path, monkeypatch, index)
    assert "录像来源组留出（按索引记录）" in training
    assert "训练 2 个来源组，留出 1 个来源组" in detail
    assert "录像来源组留出（原索引匹配）" in evaluation
    assert "不是实战操作" in eval_detail


def test_invalid_manifest_and_missing_index_artifacts_explain_next_step(window, tmp_path, monkeypatch):
    incomplete = tmp_path / "incomplete.json"
    incomplete.write_text('{"clips":[]}', encoding="utf-8")
    run_index(window, monkeypatch, incomplete)
    assert "非空 clips" in window.video_status_var.get()
    assert "authorized: true" in window.video_detail_var.get()
    assert "本地" in window.video_detail_var.get()
    index = tmp_path / "index.json"
    index.write_text(json.dumps({
        "format": INDEX_FORMAT, "totals": {"frames": 10}, "contrastive_pairs": 3,
    }), encoding="utf-8")
    existing = tmp_path / "existing.npz"
    previous = b"preserve existing output on failure"
    existing.write_bytes(previous)
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kw: str(index))
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **_kw: str(existing))
    window.video_train_button.invoke()
    wait_for_job(window)
    assert "features.npz" in window.video_status_var.get() and "contrastive_pairs.npz" in window.video_status_var.get()
    assert "重建索引" in window.video_detail_var.get()
    assert existing.read_bytes() == previous


def test_hud_audit_runs_in_worker_and_reports_produced_files(window, tmp_path, monkeypatch):
    from wwguide.rl import video_dataset

    source = tmp_path / "hud-observations.jsonl"
    source.write_text("", encoding="utf-8")
    calls = []
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kw: str(source))

    def audit(_path):
        calls.append(threading.get_ident())
        return {"valid_records": 2, "records": 3, "hud_visible_ratio": .5,
                "team_reliable_ratio": .5, "advice": "补齐清晰 HUD"}

    monkeypatch.setattr(video_dataset, "audit_hud_observations", audit)
    monkeypatch.setattr(video_dataset, "build_hud_sequences", lambda _path: {"frames": 2})
    main = threading.get_ident()
    window.video_audit_button.invoke()
    wait_for_job(window)
    assert calls and calls[0] != main
    assert window.video_audit_button.cget("state") == "normal"
    assert "2 条有效 / 3 条记录" in window.video_status_var.get()
    assert "补齐清晰 HUD" in window.video_detail_var.get()
    assert "hud-sequences.npz" in window.video_detail_var.get()
