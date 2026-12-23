"""Bracketed paths, errors, and advisories must not be parsed as Rich markup."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from pipenv.routines import audit, check, scan


def test_build_safety_options_escapes_requirements_path(capsys):
    name = "[/dir]/reqs.txt"
    # The routine absolutises the path, so the printed line contains the
    # absolute form; on Windows that uses backslash separators.
    check.build_safety_options(temp_requirements_name=name, quiet=False)
    assert str(Path(name).absolute()) in capsys.readouterr().out


def test_build_safety_check_options_escapes_requirements_path(capsys):
    scan.build_safety_check_options(temp_requirements_path="[/dir]/reqs.txt")
    assert "[/dir]/reqs.txt" in capsys.readouterr().out


@pytest.mark.parametrize("routine", [check, scan], ids=["check", "scan"])
def test_run_safety_escapes_exception(routine, monkeypatch, capsys):
    def _raise(*args, **kwargs):
        raise OSError("[Errno 2] [/dir] missing")

    monkeypatch.setattr(subprocess, "run", _raise)
    runner = routine.run_safety_check if routine is check else routine.run_safety_scan
    with pytest.raises(SystemExit) as exc:
        runner(["safety"], quiet=True)
    assert exc.value.code == 1
    assert "[/dir]" in capsys.readouterr().err


def test_audit_escapes_command_and_exception(monkeypatch, capsys):
    project = mock.MagicMock()
    project.s.is_quiet.return_value = False
    monkeypatch.setattr(audit, "is_pip_audit_installed", lambda *a, **kw: True)
    monkeypatch.setattr(audit, "project_python", lambda *a, **kw: "/[/dir]/python")

    def _raise(*args, **kwargs):
        raise OSError("[Errno 2] [/dir] missing")

    monkeypatch.setattr(audit.subprocess, "run", _raise)

    with pytest.raises(SystemExit) as exc:
        audit.do_audit(project, system=True, verbose=True)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "[/dir]" in captured.out
    assert "[/dir]" in captured.err


def _vulnerability_payload():
    return json.dumps(
        {
            "report_meta": {"vulnerabilities_found": 1, "api_key": False},
            "vulnerabilities": [
                {
                    "vulnerability_id": "CVE-[/2024-1234]",
                    "package_name": "pkg[/weird]",
                    "analyzed_version": "1.0[/x]",
                    "vulnerable_spec": ">=1.0, <[/2.0]",
                    "more_info_url": "https://example.com/[/x]",
                    "advisory": "Advisory [/x] with [bold]text",
                }
            ],
        }
    )


@pytest.mark.parametrize("routine", [check, scan], ids=["check", "scan"])
def test_parse_safety_output_escapes_vulnerability_fields(routine, capsys):
    routine.parse_safety_output(_vulnerability_payload(), quiet=False)
    out = capsys.readouterr().out
    for fragment in (
        "CVE-[/2024-1234]",
        "pkg[/weird]",
        "1.0[/x]",
        ">=1.0, <[/2.0]",
        "https://example.com/[/x]",
        "Advisory [/x] with [bold]text",
    ):
        assert fragment in out


def test_scan_create_temp_requirements_file_escapes_exception(monkeypatch, capsys):
    fd, real_path = tempfile.mkstemp()
    monkeypatch.setattr(scan.tempfile, "mkstemp", lambda **kw: (fd, "[/dir]/reqs.txt"))
    monkeypatch.setattr(scan.os, "fdopen", mock.Mock(side_effect=OSError("[/dir] bad")))
    monkeypatch.setattr(scan.os, "unlink", lambda *a, **kw: None)
    try:
        with pytest.raises(SystemExit) as exc:
            scan.create_temp_requirements_file("requests==2.0\n")
        assert exc.value.code == 1
        assert "[/dir] bad" in capsys.readouterr().err
    finally:
        if os.path.exists(real_path):
            os.unlink(real_path)


@pytest.mark.parametrize("routine", [check, scan], ids=["check", "scan"])
def test_parse_safety_output_escapes_vulnerabilities_found(routine, capsys):
    payload = json.dumps(
        {
            "report_meta": {"vulnerabilities_found": "[/x]", "api_key": False},
            "vulnerabilities": [],
        }
    )
    routine.parse_safety_output(payload, quiet=False)
    assert "[/x]" in capsys.readouterr().out
