"""Release archives are built from a commit, not a working directory."""
from zipfile import ZipFile

import pytest

from tools.archive_release import _portable_zip, _verify_zip, public_source


@pytest.mark.parametrize("name", [
    "data/frames/debug.png", "data/templates/char_sanhua.png", "data/research/index.json",
    "data/roster/research/hero.json", "data/user/teams.json", "data/rl/private.jsonl",
    "models/test.pt", ".git/config", "docs/images/private.png", "../tests/abc.py",
    "wwguide/../notes.py", "tools/.runtime/local.json", "cache/log.txt",
])
def test_private_or_unneeded_files_stay_out_of_source_zip(name):
    assert not public_source(name)


@pytest.mark.parametrize("name", ["data/roster/jinhsi.json", "wwguide/ui/overview.py", "wwguide/practice_card.html",
                                  "assets/wwguide.ico", "docs/images/practice.png", "tests/test_practice.py"])
def test_source_zip_keeps_runtime_and_docs(name):
    assert public_source(name)


def test_zip_keeps_empty_user_directory_and_detects_missing_file(tmp_path):
    package = tmp_path / "package"
    (package / "data/user").mkdir(parents=True)
    (package / "说明.md").write_text("完整解压", encoding="utf-8")
    archive = tmp_path / "candidate.zip"
    _portable_zip(package, archive)
    with ZipFile(archive) as file:
        assert any(name.endswith("data/user/") for name in file.namelist())
        assert any(name.endswith("/说明.md") for name in file.namelist())
    with pytest.raises(ValueError):
        _verify_zip(archive, {"missing"})
