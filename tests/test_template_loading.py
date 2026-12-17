"""头像模板解码失败不能阻断其余模板加载或手选。"""

import numpy as np
import pytest

from wwguide.vision import identify
from wwguide.vision.image_io import write_image


def test_template_loader_skips_empty_and_corrupt_images(tmp_path, capsys):
    folder = tmp_path / "本地头像"
    folder.mkdir()
    (folder / "char_aalto.png").touch()
    (folder / "char_baizhi_off.png").write_bytes(b"broken PNG")
    portrait = np.arange(12 * 12 * 3, dtype=np.uint8).reshape(12, 12, 3)
    assert write_image(folder / "char_jinhsi_off.png", portrait)

    [(char_id, loaded)] = identify.load_templates(folder)

    assert char_id == "jinhsi"
    np.testing.assert_array_equal(loaded, portrait)
    errors = capsys.readouterr().err
    assert "char_aalto.png" in errors
    assert "char_baizhi_off.png" in errors


def test_template_loader_propagates_unexpected_errors(tmp_path, monkeypatch):
    (tmp_path / "char_jinhsi.png").touch()

    def fail(_path):
        raise RuntimeError("decoder setup failure")

    monkeypatch.setattr(identify, "read_image", fail)
    with pytest.raises(RuntimeError, match="decoder setup failure"):
        identify.load_templates(tmp_path)
