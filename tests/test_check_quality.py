"""Exercise the quality gate on small synthetic pytest suites."""
import json
import os
from textwrap import dedent

import pytest

from tools import check_quality as quality


@pytest.fixture
def suite(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(quality.ROOT))
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    (tmp_path / "tests").mkdir()
    return tmp_path


def write_test(root, filename, content):
    (root / "tests" / filename).write_text(dedent(content), encoding="utf-8")


@pytest.mark.parametrize(("case", "expected", "status"), [
    ("complete", 0, "passed"), ("missing_frame", 2, "unavailable"),
    ("missing_launcher", 2, "unavailable"),
    ("skipped_launcher", 2, "unavailable"), ("non_windows", 2, "unavailable"),
    ("precheck_failure", 1, "failed"),
])
def test_quality_cli_report(suite, monkeypatch, case, expected, status):
    for group, tests in quality.REQUIRED_TESTS.items():
        for test in tests:
            file, name = test.split("::")
            action = "pass"
            if group == "real_frames" and case == "missing_frame":
                action = "pytest.skip('没有真实帧')"
            if group == "windows_launchers" and case == "skipped_launcher":
                action = "pytest.skip('Windows launcher')"
            with (suite / file).open("a", encoding="utf-8") as test_file:
                if group == "windows_launchers" and case == "missing_launcher":
                    name = f"test_renamed_{name}"
                test_file.write(f"import pytest\n\ndef {name}():\n    {action}\n\n")

    source = {"commit": "a" * 40, "dirty": False}
    precheck_code = int(case == "precheck_failure")
    environment = {"os": "Linux" if case == "non_windows" else "Windows",
                   "packages": {"pytest": pytest.__version__}}
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k no_matching_test")
    monkeypatch.setattr(quality, "ROOT", suite)
    monkeypatch.setattr(quality, "_source", lambda _: source)
    monkeypatch.setattr(quality, "_environment", lambda: environment)
    monkeypatch.setattr(quality, "PRECHECK_COMMAND", ("python", "-c", f"raise SystemExit({precheck_code})"))
    explicit = suite / "separate" / "report.json"
    args = [] if case == "complete" else ["--report", str(explicit)]
    assert quality.main(args) == expected

    report_path = next((suite / "tools/.runtime").glob("quality-*.json")) if not args else explicit
    report = json.loads(report_path.read_text(encoding="utf-8"))
    tests = report["checks"]["pytest"]
    assert report["status"] == status and report["exit_code"] == expected
    assert report["source"] == source and report["environment"] == environment
    assert report["checks"]["source_precheck"]["exit_code"] == precheck_code
    assert tests["exit_code"] == 0
    assert tests["counts"]["collected"] == sum(map(len, quality.REQUIRED_TESTS.values()))
    assert bool(report["blockers"]) == bool(expected)
    if case == "missing_launcher":
        assert tests["counts"]["skipped"] == 0
        assert any("windows_launchers" in blocker for blocker in report["blockers"])
    if case in {"missing_frame", "skipped_launcher"}:
        group, reason = (("real_frames", "没有真实帧") if case == "missing_frame"
                         else ("windows_launchers", "Windows launcher"))
        assert tests["counts"]["skipped"] == len(quality.REQUIRED_TESTS[group])
        assert {item["reason"] for item in tests["details"]} == {reason}
        assert any(group in blocker for blocker in report["blockers"])


def test_pytest_reports_test_failures_and_phase_errors(suite):
    write_test(suite, "test_skipped.py", "import pytest\npytest.skip('missing GUI', allow_module_level=True)")
    write_test(suite, "test_tiny.py", """
        import pytest

        @pytest.fixture
        def setup_failure():
            raise RuntimeError('broken setup')

        @pytest.fixture
        def teardown_failure():
            yield
            raise RuntimeError('broken teardown')

        def test_assertion():
            assert False, 'broken assertion'

        def test_setup(setup_failure):
            pass

        def test_teardown(teardown_failure):
            pass

        @pytest.mark.xfail(reason='known issue')
        def test_expected_failure():
            assert False

        @pytest.mark.xfail(reason='previous issue')
        def test_unexpected_pass():
            pass
    """)
    result = quality._pytest(suite, {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONUTF8": "1"})
    counts = result["counts"]
    assert result["exit_code"] == 1
    assert counts["collected"] == 5
    assert (counts["failed"], counts["error"], counts["passed"], counts["collection_error"]) == (1, 2, 0, 0)
    assert (counts["xfailed"], counts["xpassed"], counts["collection_skipped"]) == (1, 1, 1)
    assert {(d["phase"], d["outcome"]) for d in result["details"]} == {
        ("call", "failed"), ("setup", "error"), ("teardown", "error"),
        ("call", "xfailed"), ("call", "xpassed"), ("collection", "skipped"),
    }
    assert any("broken setup" in d["reason"] for d in result["details"])


def test_pytest_reports_collection_failure_and_unrun_tests(suite):
    write_test(suite, "test_broken.py", "raise ValueError('broken collection')")
    write_test(suite, "test_ok.py", "def test_ok(): pass")
    result = quality._pytest(suite, {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
    counts = result["counts"]
    assert result["exit_code"] == 2
    assert (counts["collected"], counts["collection_error"], counts["not_run"]) == (1, 1, 1)
    assert result["details"][0]["phase"] == "collection"
    assert "broken collection" in result["details"][0]["reason"]
    assert quality._verdict({"commit": "a"}, {"os": "Windows"}, result, {"exit_code": 0})[:2] == ("failed", 1)


def test_existing_report_is_preserved(suite):
    target = suite / "report.json"
    target.write_text("existing report", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        quality.main(["--report", str(target)])
    assert exc.value.code == 2
    assert target.read_text(encoding="utf-8") == "existing report"
