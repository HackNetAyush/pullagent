"""Deterministic layer: gitleaks secret scanning (BACKLOG.md CR-17).

No gitleaks binary is needed: ``shutil.which`` and ``_run`` are faked, and the
fake writes the JSON report gitleaks would have written.
"""

from __future__ import annotations

import json

import pytest

from cr import lint

SECRET = "AKIAABCDEFGHIJKLMNOP"


def _fake_gitleaks(findings_by_file: dict[str, list[dict]], calls: list[list[str]]):
    def run(args: list[str], cwd: str, timeout: int = 120) -> tuple[int, str]:
        calls.append(args)
        if args[0] != "gitleaks":
            return -1, ""
        source = args[args.index("--source") + 1]
        report = args[args.index("--report-path") + 1]
        with open(report, "w", encoding="utf-8") as fh:
            json.dump(findings_by_file.get(source, []), fh)
        return 0, ""

    return run


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "config.py").write_text(f'KEY = "{SECRET}"\n')
    (tmp_path / "clean.py").write_text("x = 1\n")
    return tmp_path


def _only_gitleaks(monkeypatch):
    monkeypatch.setattr(lint.shutil, "which", lambda name: name == "gitleaks")


def test_reports_finding_without_leaking_the_secret(repo, monkeypatch):
    _only_gitleaks(monkeypatch)
    calls: list[list[str]] = []
    findings = {
        "config.py": [
            {
                "RuleID": "aws-access-token",
                "Description": "AWS Access Key",
                "StartLine": 1,
                "Secret": SECRET,
                "Match": f'KEY = "{SECRET}"',
            }
        ]
    }
    monkeypatch.setattr(lint, "_run", _fake_gitleaks(findings, calls))

    res = lint.analyse(str(repo), ["config.py", "clean.py"])

    assert "config.py:1: gitleaks/aws-access-token" in res.output
    assert SECRET not in res.output
    assert all("--redact" in c for c in calls)


def test_secrets_are_never_suppressed(repo, monkeypatch):
    """`rules` tells the model what NOT to comment on; a leak must not be in it."""
    _only_gitleaks(monkeypatch)
    findings = {"config.py": [{"RuleID": "generic-api-key", "StartLine": 1}]}
    monkeypatch.setattr(lint, "_run", _fake_gitleaks(findings, []))

    res = lint.analyse(str(repo), ["config.py"])

    assert res.output
    assert res.rules == ()


def test_skips_deleted_files(repo, monkeypatch):
    _only_gitleaks(monkeypatch)
    calls: list[list[str]] = []
    monkeypatch.setattr(lint, "_run", _fake_gitleaks({}, calls))

    lint.analyse(str(repo), ["gone.py", "clean.py"])

    scanned = [c[c.index("--source") + 1] for c in calls]
    assert scanned == ["clean.py"]


def test_absent_binary_is_a_silent_noop(repo, monkeypatch):
    monkeypatch.setattr(lint.shutil, "which", lambda name: None)
    monkeypatch.setattr(lint, "_run", lambda *a, **k: pytest.fail("must not run"))

    assert lint.analyse(str(repo), ["config.py"]).empty


def test_tool_failure_or_bad_report_is_ignored(repo, monkeypatch):
    _only_gitleaks(monkeypatch)

    def broken(args, cwd, timeout=120):
        report = args[args.index("--report-path") + 1]
        with open(report, "w", encoding="utf-8") as fh:
            fh.write("not json")
        return 0, ""

    monkeypatch.setattr(lint, "_run", broken)
    assert lint.analyse(str(repo), ["config.py"]).empty

    monkeypatch.setattr(lint, "_run", lambda *a, **k: (-1, ""))
    assert lint.analyse(str(repo), ["config.py"]).empty


def test_secret_findings_survive_output_truncation(repo, monkeypatch):
    """gitleaks runs first, so a flood of ruff output cannot push a leak out."""
    monkeypatch.setattr(lint.shutil, "which", lambda name: name in ("gitleaks", "ruff"))
    noisy = [
        {"code": "E501", "message": "x" * 200, "filename": "clean.py", "location": {"row": i}}
        for i in range(200)
    ]
    leaks = {"config.py": [{"RuleID": "aws-access-token", "StartLine": 1}]}
    gl = _fake_gitleaks(leaks, [])

    def run(args, cwd, timeout=120):
        if args[0] == "ruff":
            return 1, json.dumps(noisy)
        return gl(args, cwd, timeout)

    monkeypatch.setattr(lint, "_run", run)

    res = lint.analyse(str(repo), ["config.py", "clean.py"])
    assert len(res.output) <= lint.MAX_OUTPUT_CHARS
    assert "gitleaks/aws-access-token" in res.output
