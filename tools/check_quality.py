"""Run the Windows source quality checks and save a local JSON report."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PYTEST_COMMAND = ("python", "-m", "pytest", "tests", "-q", "-rs", "-p", "tools.check_quality")
PRECHECK_COMMAND = ("python", "-m", "tools.check_release")
EVENT_FILE = "WWGUIDE_QUALITY_PYTEST_REPORT"
REQUIRED_TESTS = {
    "windows_launchers": (
        "tests/test_first_run.py::test_source_batch_doctor_writes_report_from_unrelated_directory",
        "tests/test_first_run.py::test_packaged_launcher_preflight_complete_and_partial",
        "tests/test_packaging_entrypoints.py::test_batch_entrypoint_preserves_status_from_another_directory",
    ),
    "real_frames": (
        "tests/test_vision.py::test_real_frames_current_index",
        "tests/test_identify.py::test_identify_team_real_frames",
    ),
    "tk_gui": ("tests/test_overlay.py::test_overlay_real_tk_refresh_and_destroy",),
}
# A setup or teardown error takes precedence over a call outcome for the same test.
OUTCOMES = ("passed", "skipped", "xfailed", "xpassed", "failed", "error")


def _reason(report):
    detail = report.longrepr
    if isinstance(detail, tuple):
        return detail[2].removeprefix("Skipped: ")
    crash = getattr(detail, "reprcrash", None)
    return crash.message if crash else report.longreprtext


class PytestResults:
    """Pytest hooks for collection, setup, call, and teardown reports."""

    def __init__(self, target):
        self.target = target
        self.items = []
        self.deselected = 0
        self.outcomes = {}
        self.details = []

    def pytest_collection_finish(self, session):
        self.items = [item.nodeid for item in session.items]

    def pytest_deselected(self, items):
        self.deselected += len(items)

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self._record(report, "collection", "error" if report.failed else "skipped")

    def pytest_runtest_logreport(self, report):
        if hasattr(report, "wasxfail"):
            outcome = "xfailed" if report.skipped else "xpassed"
        elif report.failed:
            outcome = "failed" if report.when == "call" else "error"
        elif report.skipped:
            outcome = "skipped"
        elif report.when == "call":
            outcome = "passed"
        else:
            return
        previous = self.outcomes.get(report.nodeid, "passed")
        self.outcomes[report.nodeid] = max(previous, outcome, key=OUTCOMES.index)
        if outcome != "passed":
            self._record(report, report.when, outcome)

    def _record(self, report, phase, outcome):
        self.details.append({"test": report.nodeid, "phase": phase, "outcome": outcome,
                             "reason": _reason(report) or getattr(report, "wasxfail", "")})

    def pytest_sessionfinish(self, session, exitstatus):
        outcome_counts = Counter(self.outcomes.values())
        counts = {key: outcome_counts[key] for key in OUTCOMES}
        counts.update(collected=len(self.items), deselected=self.deselected,
                      not_run=len(set(self.items) - self.outcomes.keys()))
        for outcome in ("error", "skipped"):
            counts[f"collection_{outcome}"] = sum(
                item["phase"] == "collection" and item["outcome"] == outcome for item in self.details)
        by_test = {}
        for node in self.items:
            name = node.partition("[")[0]
            by_test.setdefault(name, Counter())[self.outcomes.get(node, "not_run")] += 1
        required = {group: {name: dict(by_test.get(name, {})) for name in names}
                    for group, names in REQUIRED_TESTS.items()}
        Path(self.target).write_text(json.dumps({"counts": counts, "required": required,
                                                  "details": self.details}), encoding="utf-8")


def pytest_configure(config):
    target = os.environ.get(EVENT_FILE)
    if target:
        config.pluginmanager.register(PytestResults(target))


def _environment():
    packages = {}
    for name in ("pytest", "numpy", "opencv-python", "mss", "Pillow", "torch", "PyInstaller"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    return {"os": platform.system(), "os_release": platform.release(),
            "architecture": platform.machine(), "python": platform.python_version(),
            "implementation": platform.python_implementation(), "packages": packages}


def _source(root):
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, text=True, encoding="utf-8",
                              capture_output=True, check=True).stdout.strip()

    try:
        return {"commit": git("rev-parse", "--verify", "HEAD"),
                "dirty": bool(git("status", "--porcelain=v1"))}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def _local_text(message, root):
    # Short diagnostics are kept locally. Omit common absolute path prefixes.
    for path, label in ((root, "<repo>"), (Path(tempfile.gettempdir()), "<temp>"),
                        (Path.home(), "<home>")):
        for spelling in {str(path), path.as_posix()}:
            message = re.sub(re.escape(spelling), lambda _match: label, message, flags=re.IGNORECASE)
    return message[:2000].strip()


def _run(command, root, env, *, capture=False):
    check = {"command": list(command), "exit_code": None}
    try:
        result = subprocess.run([sys.executable, *command[1:]], cwd=root, env=env,
                                stdout=subprocess.PIPE if capture else None,
                                stderr=subprocess.STDOUT if capture else None,
                                encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        check["exit_code"] = result.returncode
        if capture:
            check["output"] = _local_text(result.stdout, root)
    except OSError as exc:
        check["launch_error"] = _local_text(str(exc), root)
    return check


def _pytest(root, env):
    with tempfile.TemporaryDirectory(prefix="wwguide-quality-") as scratch:
        target = Path(scratch) / "pytest.json"
        check = _run(PYTEST_COMMAND, root, {**env, EVENT_FILE: str(target)})
        try:
            results = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            check.update(counts=None, required=None, details=None)
        else:
            for item in results["details"]:
                item["test"] = _local_text(item["test"], root)
                item["reason"] = _local_text(item["reason"], root)
            check.update(results)
    return check


def _verdict(source, environment, tests, precheck):
    blockers = []
    if environment["os"] != "Windows":
        blockers.append("Windows is required for the full source quality check.")
    if source["commit"] is None:
        blockers.append("Could not verify the source commit and worktree status.")
    if precheck["exit_code"] != 0:
        blockers.append("Source precheck did not pass.")
    if tests["exit_code"] != 0:
        blockers.append("Pytest did not exit successfully.")
    failed = precheck["exit_code"] not in (None, 0)
    counts = tests["counts"]
    if counts is None:
        blockers.append("No structured pytest report was produced.")
        failed |= (tests["exit_code"] is not None
                   and environment["packages"]["pytest"] is not None)
    else:
        reported_failure = any(counts[key] for key in ("failed", "error", "collection_error", "xpassed"))
        failed |= tests["exit_code"] != 0 or reported_failure
        if reported_failure:
            blockers.append("Pytest reported failures, errors, or unexpected passes. See pytest details.")
        if not counts["collected"] or counts["deselected"] or counts["not_run"]:
            blockers.append("The full test suite did not run.")
        if any(counts[key] for key in ("skipped", "collection_skipped", "xfailed")):
            blockers.append("Test coverage was skipped or expected to fail. See pytest details.")
        for group, cases in tests["required"].items():
            if any(set(outcomes) != {"passed"} for outcomes in cases.values()):
                blockers.append(f"Required coverage did not pass: {group}.")
    if failed:
        return "failed", 1, blockers
    if blockers:
        return "unavailable", 2, blockers
    return "passed", 0, blockers


def _report(root, started):
    source, environment = _source(root), _environment()
    env = dict(os.environ)
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", EVENT_FILE):
        env.pop(name, None)
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env.get("PATH", "")))
    precheck = _run(PRECHECK_COMMAND, root, env, capture=True)
    tests = _pytest(root, env)
    status, exit_code, blockers = _verdict(source, environment, tests, precheck)
    return {"schema": 1, "started_at_utc": started.isoformat(), "source": source,
            "environment": environment, "status": status, "exit_code": exit_code,
            "blockers": blockers, "checks": {"pytest": tests, "source_precheck": precheck}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Path to a new UTF-8 JSON report")
    args = parser.parse_args(argv)
    started = datetime.now(timezone.utc)
    target = args.report or ROOT / "tools" / ".runtime" / f"quality-{started:%Y%m%dT%H%M%S%fZ}.json"
    if target.exists():
        parser.error("the report path already exists")
    result = _report(ROOT, started)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except OSError as exc:
        print(f"Could not save quality report: {exc}", file=sys.stderr)
        return 1
    print(f"Quality check {result['status']}. Report saved to {target}")
    for blocker in result["blockers"]:
        print(f"- {blocker}")
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
