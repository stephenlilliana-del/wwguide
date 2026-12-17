"""全局切换热键的键名规范化与设置读写（不真正注册热键）。"""

from wwguide.hotkey import (DEFAULT_TOGGLE_KEY, key_from_vk, key_vk,
                            load_toggle_key, normalize_key, save_toggle_key)


def test_normalize_key():
    assert normalize_key("f10") == "F10"
    assert normalize_key(" F1 ") == "F1"
    assert normalize_key("a") == "A"
    assert normalize_key("5") == "5"
    assert normalize_key("`") == "`"
    assert normalize_key("pageup") == "PageUp"
    assert normalize_key("del") == "Delete"
    assert normalize_key("Esc") is None
    assert normalize_key("???") is None
    assert normalize_key("") is None


def test_key_vk_roundtrip():
    assert key_vk("F10") == 0x79
    assert key_from_vk(0x79) == "F10"
    assert key_vk("`") == 0xC0
    assert key_from_vk(0xC0) == "`"
    assert key_from_vk(0x1B) is None


def test_settings_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    assert load_toggle_key(path) == DEFAULT_TOGGLE_KEY
    assert save_toggle_key(path, "F9") is True
    assert load_toggle_key(path) == "F9"
    assert save_toggle_key(path, "not-a-key") is True
    assert load_toggle_key(path) == DEFAULT_TOGGLE_KEY
    path.write_text("not json", encoding="utf-8")
    assert load_toggle_key(path) == DEFAULT_TOGGLE_KEY


def test_failed_settings_replace_preserves_previous_file(tmp_path, monkeypatch):
    from pathlib import Path
    path = tmp_path / "settings.json"
    path.write_text('{"toggle_key":"F7","other":true}', encoding="utf-8")
    original = path.read_bytes()

    def locked(*args):
        raise PermissionError("busy")

    monkeypatch.setattr(Path, "replace", locked)
    assert not save_toggle_key(path, "F10")
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
