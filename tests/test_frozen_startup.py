"""A frozen startup failure before app_main must still be reported."""
import builtins
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from wwguide import __main__ as entrypoint


def test_dependency_import_failure_uses_frozen_crash_report(monkeypatch):
    report = Mock()
    actual_import = builtins.__import__

    def fail_app_import(name, *args, **kwargs):
        if name == "wwguide.app":
            raise ImportError("missing DLL")
        return actual_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail_app_import)
    monkeypatch.setattr(entrypoint, "_report_crash", report)
    assert entrypoint.main() == 1
    report.assert_called_once_with()


def test_cli_systemexit_is_not_reported_as_a_crash(monkeypatch):
    report = Mock()
    monkeypatch.setattr(entrypoint, "_report_crash", report)
    monkeypatch.setitem(sys.modules, "wwguide.app",
                        SimpleNamespace(main=Mock(side_effect=SystemExit(2))))
    with pytest.raises(SystemExit) as error:
        entrypoint.main()
    assert error.value.code == 2
    report.assert_not_called()
