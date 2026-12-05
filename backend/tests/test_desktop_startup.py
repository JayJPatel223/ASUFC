"""The offline desktop ledger explains startup problems caused by Windows permissions or security software."""
import io
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from app import desktop
from app.desktop import startup_problem

STATE = Path("C:/Users/staff/AppData/Roaming/ASUFC Finance/staff-data")


def busy_file():
    error = OSError(13, "The process cannot access the file because it is being used by another process")
    error.winerror = 32
    error.filename = str(STATE / "ledger" / "pg_wal")
    return error


@pytest.mark.parametrize(("error", "expected"), [
    (PermissionError(13, "Access is denied", str(STATE / "database-password")),
     ["was not allowed to use", "database-password", "Controlled folder access"]),
    (FileNotFoundError(2, "No such file", str(STATE.parent / "postgres" / "bin" / "pg_ctl.exe")),
     ["program file is missing", "pg_ctl.exe", "quarantine"]),
    (busy_file(), ["Another program is using", "pg_wal", "antivirus scan"]),
    (subprocess.CalledProcessError(1, "pg_ctl"), ["desktop.log and postgres.log", str(STATE)]),
    (RuntimeError("The staff application did not start"), ["desktop.log and postgres.log"]),
])
def test_startup_problems_name_the_cause_and_the_folder(error, expected):
    message = startup_problem(error, STATE)
    for part in expected:
        assert part in message


def test_blocked_data_folder_is_reported_to_the_launcher(monkeypatch, tmp_path, capsys):
    @contextmanager
    def blocked(state_dir, bin_dir):
        raise PermissionError(13, "Access is denied", str(state_dir / "ledger"))
        yield
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text("<!doctype html>")
    monkeypatch.setattr(desktop, "local_database", blocked)
    monkeypatch.setattr("sys.argv", ["asufc-backend", "--state-dir", str(tmp_path / "state"),
                                     "--postgres-bin", str(tmp_path / "bin"), "--frontend", str(frontend)])
    monkeypatch.setattr("sys.stdin", io.StringIO("a" * 64 + "\n"))
    assert desktop.main() == 1
    event = json.loads(capsys.readouterr().out)
    assert event["status"] == "error"
    assert "was not allowed to use" in event["message"] and "ledger" in event["message"]
