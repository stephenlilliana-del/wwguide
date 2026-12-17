"""Read-only evaluation, recording continuity and portable output integrity."""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from wwguide.rl.features import TransitionRecorder, read_transitions
from wwguide.rl.numpy_policy import export_numpy_policy, load_numpy_policy


def policy(path, **overrides):
    fields = {
        "_format": ["wwguide-live-bc-v1"], "_observation_dim": [21], "_action_count": [11],
        "backbone.0.weight": np.zeros((2, 21)), "backbone.0.bias": np.zeros(2),
        "backbone.2.weight": np.zeros((2, 2)), "backbone.2.bias": np.zeros(2),
        "actor.weight": np.zeros((11, 2)), "actor.bias": np.arange(11),
    }
    np.savez(path, **{**fields, **overrides})
    return path


def test_recording_resumes_after_bom_and_missing_final_newline(tmp_path):
    path = tmp_path / "demo.jsonl"
    TransitionRecorder(path).record([0] * 21, "skill", 0, metadata={"note": "a\u2028b"})
    path.write_text(path.read_text(encoding="utf-8").rstrip(), encoding="utf-8-sig")
    writer = TransitionRecorder(path)
    with pytest.raises(ValueError):
        writer.record([1e80] * 21, "attack", 1)
    with pytest.raises(TypeError):
        writer.record([0] * 21, "attack", 1, metadata={"bad": object()})
    assert writer.record([1] * 21, "attack", 1).step == 2
    assert [r.action for r in writer.load()] == ["skill", "attack"]


def test_incomplete_recording_tail_does_not_consume_first_new_sample(tmp_path):
    path = tmp_path / "demo.jsonl"
    path.write_text('\n{"step":', encoding="utf-8")
    TransitionRecorder(path).record([0] * 21, "skill", 0)
    rows, invalid = read_transitions(path, strict=False)
    assert len(rows) == invalid == 1
    with pytest.raises(ValueError, match="第 2 行"):
        read_transitions(path)


@pytest.mark.parametrize("fields", [
    {"_format": []}, {"_observation_dim": [21.5]}, {"_action_count": [11, 8]},
    {"_observation_dim": [20], "backbone.0.weight": np.zeros((2, 20))},
])
def test_bad_model_metadata_fails_at_load(tmp_path, fields):
    with pytest.raises(ValueError):
        load_numpy_policy(policy(tmp_path / "bad.npz", **fields))


def test_interrupted_export_never_publishes_partial_file(tmp_path, monkeypatch):
    source = policy(tmp_path / "source.npz")
    output = tmp_path / "result.npz"
    output.write_bytes(b"previous")

    def interrupted(handle, **arrays):
        handle.write(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(np, "savez_compressed", interrupted)
    with pytest.raises(OSError, match="disk full"):
        export_numpy_policy(source, output)
    assert output.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {source, output}


def test_inspection_export_and_scoring_run_without_torch(tmp_path):
    model = policy(tmp_path / "model.npz")
    recording = tmp_path / "rows.jsonl"
    TransitionRecorder(recording).record([0] * 21, "switch_3", 0)
    with recording.open("a", encoding="utf-8") as handle:
        handle.write("corrupt\n")
    script = """
import sys
from wwguide.rl.__main__ import main
path, source, output = sys.argv[1:]
sys.modules['torch'] = None
assert main(['inspect-record', path]) == 0
assert main(['live-export', source, output]) == 0
assert main(['live-evaluate', output, path]) == 0
assert 'wwguide.rl.live' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(recording), str(model), str(tmp_path / "out.npz")],
        cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        capture_output=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    text = result.stdout.strip()
    decoder = json.JSONDecoder()
    summary, offset = decoder.raw_decode(text)
    assert summary[0]["invalid_lines"] == 1
    text = text[offset:].strip()
    _, offset = decoder.raw_decode(text)
    metrics = json.loads(text[offset:])
    assert metrics["invalid_lines"] == 1
    assert metrics["accuracy"] == metrics["balanced_accuracy"] == 1.0
