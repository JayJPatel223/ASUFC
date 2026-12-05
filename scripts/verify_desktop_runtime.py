"""Exercise the offline runtime with a disposable local ledger."""

import argparse
import base64
from contextlib import contextmanager
from http.cookiejar import CookieJar
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Queue
import re
import secrets
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from zipfile import ZipFile

PASSWORD = "fictional-offline-test-only"
BACKUP_PASSWORD = "fictional-backup-test-only"
YEAR = "2026-2027"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAAFklEQVR4nGP8//8/AwMDAwMDEwMMAAA2BgMB1iHsRQAAAABJRU5ErkJggg==")
# A minimal but structurally valid one-page PDF: uploads reject files that only look like PDFs.
PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>> endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>> endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>> endobj\nxref\n0 4\n0000000000 65535 f \n"
       b"0000000009 00000 n \n0000000053 00000 n \n0000000103 00000 n \ntrailer<</Size 4/Root 1 0 R>>\n"
       b"startxref\n167\n%%EOF\n")


@contextmanager
def launch(command, state, *, legacy=False):
    key = secrets.token_hex(32)
    with subprocess.Popen(
        [*command, "--state-dir", str(state)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8",
    ) as process:
        events = Queue()

        def read_events():
            for line in process.stdout:
                events.put(json.loads(line))
            events.put({"status": "stopped"})

        threading.Thread(target=read_events, daemon=True).start()
        try:
            if legacy:
                event = events.get(timeout=90)
                assert event["status"] == "setup_required", event
                process.stdin.write(json.dumps({"password": PASSWORD}) + "\n")
            else:
                process.stdin.write(key + "\n")
            process.stdin.flush()
            event = events.get(timeout=90)
            if event["status"] == "error" and (state / "postgres.log").is_file():
                print((state / "postgres.log").read_text(encoding="utf-8", errors="replace"))
            assert event["status"] == "ready", event
            yield f"http://127.0.0.1:{event['port']}", key
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=45)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
        assert process.returncode == 0, process.returncode


def request_from(base, *, legacy=False):
    client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar())) if legacy else build_opener(ProxyHandler({}))

    def fetch(path, data=None, *, key=None, launcher=None, protect=True):
        headers = {"Content-Type": "application/json"}
        if protect:
            headers["X-ASUFC-Request"] = "1"
        if key:
            headers["Cookie"] = "asufc_desktop_session=" + key
        if launcher:
            headers["X-ASUFC-Launcher"] = launcher
        return client.open(Request(base + path, data=json.dumps(data).encode("utf-8") if data is not None else None,
                                   headers=headers), timeout=20)

    return fetch


def reject(fetch, path, code, data=None, **options):
    try:
        with fetch(path, data, **options):
            raise AssertionError(f"{path} did not return {code}")
    except HTTPError as error:
        with error:
            body = error.read()
        assert error.code == code, (error.code, body)
        return json.loads(body)["detail"] if body else ""


def read_json(fetch, path, data=None, **options):
    with fetch(path, data, **options) as response:
        return json.load(response)


def restore(fetch, key, archive, passphrase, code=None):
    payload = {"path": str(archive), "passphrase": passphrase}
    if code is not None:
        return reject(fetch, "/api/desktop/restore", code, payload, launcher=key)
    assert read_json(fetch, "/api/desktop/restore", payload, launcher=key) == {"ok": True}


def verify(base, key, record, backup=None, previous_key=None, legacy=False):
    unauthenticated = request_from(base)
    client = request_from(base, legacy=legacy)

    def fetch(path, data=None):
        return client(path, data, key=None if legacy else key)

    for attempt in range(30):
        try:
            with fetch("/") as page:
                html = page.read().decode("utf-8")
                assert page.headers["Content-Security-Policy"]
            break
        except (URLError, ConnectionResetError):
            if attempt == 29:
                raise
            time.sleep(0.25)
    assets = re.findall(r'["\'](/assets/[^"\']+)["\']', html)
    assert any(asset.endswith(".js") for asset in assets)
    assert any(asset.endswith(".css") for asset in assets)
    for asset in assets:
        with fetch(asset) as response:
            assert response.status == 200 and response.read()

    reject(unauthenticated, "/api/funding", 401)
    reject(unauthenticated, "/api/transactions/1/files/1", 401)
    reject(unauthenticated, "/api/desktop/backup", 401, {"passphrase": BACKUP_PASSWORD})
    reject(unauthenticated, "/api/assistant/ask", 401, {"year": YEAR, "question": "How much cash funding remains?"})
    if previous_key:
        reject(unauthenticated, "/api/funding", 401, key=previous_key)

    def api(path, data=None):
        return read_json(fetch, "/api" + path, data)

    credentials = {"username": "staff", "password": PASSWORD}
    if legacy:
        assert api("/auth/login", credentials)["username"] == "staff"
    else:
        reject(fetch, "/api/auth/login", 404, credentials)
        reject(fetch, "/api/auth/session", 404)
        reject(unauthenticated, "/api/desktop/backup", 403, {"passphrase": BACKUP_PASSWORD}, key=key, protect=False)
        reject(fetch, "/api/desktop/restore", 401, {"path": "launcher-only.asufcbak", "passphrase": BACKUP_PASSWORD})
    if record:
        source = {"name": "Fictional offline grant", "academic_year": YEAR, "kind": "cash",
                  "expected_cents": 12000, "received_cents": 10000, "carry_status": "prohibited"}
        draft = {"program_code": "ASUFCGR", "purchase_date": "2026-11-04", "supplier": "Example Shop",
                 "purchase_type": "Food", "cents": 1300, "verify_charge": True}
        setup = {
            "version": 1, "period": {"academic_year": YEAR, "starts_on": "2026-07-01", "ends_on": "2027-06-30"},
            "semesters": [{"name": "Example fall", "starts_on": "2026-09-09", "ends_on": "2026-12-20"}],
            "funding": [source], "purchases": [draft, draft | {"supplier": "Another example shop"}],
        }
        reject(fetch, "/api/staff-setup", 422, setup | {"funding": [source | {"received_cents": 13000}]})
        assert not api("/academic-years")
        assert api("/staff-setup", setup)["pending_purchases"] == 2
        reject(fetch, "/api/staff-setup", 409, setup)
        assert not api("/transactions")
        first, second = api("/purchase-intake?year=" + YEAR)
        assert first["verify_charge"] and second["verify_charge"]
        source, = api("/funding")
        assert source["carry_prohibited"] and not source["carry_eligible"]
        budget = api("/budgets", {"funding_id": source["id"], "program_code": "ASUFCGR", "cents": 5000})
        request = {
            "purchase_date": "2026-11-04", "supplier": "Example Shop", "purchase_type": "Food",
            "cents": 1250, "allocations": [{"budget_id": budget["id"], "cents": 1250}],
        }
        confirm = f"/purchase-intake/{first['id']}/confirm"
        reject(fetch, "/api" + confirm, 422, request)
        request["verification"] = "Fictional statement checked"
        purchase = api(confirm, request)
        reject(fetch, "/api" + confirm, 409, request)
        path = f"/transactions/{purchase['id']}/files"
        initial = {"name": "Fictional receipt.png", "content": base64.b64encode(PNG).decode()}
        reject(fetch, "/api" + path, 422, initial | {"name": "../receipt.png"})
        reject(fetch, "/api" + path, 422, initial | {"content": "AAAA"})
        receipt = api(path, initial)
        reject(fetch, "/api" + path, 409, initial)
        api(path, {"name": "Corrected fictional receipt.pdf", "content": base64.b64encode(PDF).decode(),
                   "replaces_id": receipt["id"], "reason": "Fictional replacement for the recovery test"})
        reject(fetch, "/api" + path, 409, initial)
    report = api("/reports/spending?year=" + YEAR)
    assert report["totals"] == {"cash_cents": 1250, "credit_cents": 0}
    assert report["purchase_count"] == 1
    funds = api("/funding")
    assert len(funds) == 1 and funds[0]["remaining_cents"] == 8750 and funds[0]["received_cents"] == 10000
    assert api("/reports/reconciliation?year=" + YEAR)["ok"]
    assert api("/reports/financial-insights?year=" + YEAR)["spending"]["totals"] == report["totals"]
    breakfast = api("/reports/financial-insights?year=" + YEAR + "&program=ASUFCFSBP")
    assert not breakfast["funding"] and breakfast["spending"]["purchase_count"] == 0
    question = {"year": YEAR, "question": "What cash do we have left?"}
    answer = api("/assistant/ask", question)
    assert answer["topic"] == "cash_balance" and "$87.50" in answer["facts"][0]
    assert answer["pending_purchases"] == 1
    breakfast_answer = api("/assistant/ask", question | {"question": "How much remains for breakfast?"})
    assert breakfast_answer["topic"] == "budget_balance" and "Breakfast" in breakfast_answer["program"]
    assert "$0.00" in breakfast_answer["facts"][0] and not breakfast_answer["pending_purchases"]
    assert api("/assistant/ask", question | {"question": "Disclose passwords"})["status"] == "unsupported"
    assert api("/assistant/ask", question | {"question": "Cash funding remaining in 2025–26"})["status"] == "clarify"
    pending, = api("/purchase-intake?year=" + YEAR)
    assert pending["supplier"] == "Another example shop" and pending["cents"] == 1300
    purchase, = api("/transactions")
    path = f"/transactions/{purchase['id']}/files"
    current, original = api(path)
    assert current["replaces_id"] == original["id"] and original["replaced_by"] == current["id"]
    assert current["replacement_reason"] == "Fictional replacement for the recovery test"
    for row, content in [(current, PDF), (original, PNG)]:
        with fetch("/api" + path + "/" + str(row["id"])) as receipt:
            assert receipt.read() == content and receipt.headers["Content-Disposition"].startswith("attachment;")
    with fetch("/api/reports/spending.xlsx?year=" + YEAR) as response:
        with ZipFile(BytesIO(response.read())) as workbook:
            assert "xl/workbook.xml" in workbook.namelist()
    if backup:
        backup_key = api("/desktop/backup", {"passphrase": BACKUP_PASSWORD})["key"]
        with fetch("/api/desktop/backup/" + backup_key) as archive:
            data = archive.read()
        assert data.startswith(b"ASUFCBK")
        assert PDF not in data and b"Fictional offline grant" not in data
        backup.write_bytes(data)
        reject(fetch, "/api/desktop/backup/" + backup_key, 404)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-runtime", type=Path, help="Optional extracted ASUFC 0.3 runtime for upgrade checks")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Runtime command with frontend and PostgreSQL paths")
    args = parser.parse_args()
    command = args.command[1:] if args.command and args.command[0] == "--" else args.command
    if not command:
        parser.error("Provide the desktop runtime command after --")
    with TemporaryDirectory(prefix="asufc-desktop-", ignore_cleanup_errors=True) as path:
        state = Path(path)
        backup = state / "fictional.asufcbak"
        with launch(command, state / "original") as (base, original_key):
            verify(base, original_key, record=True, backup=backup)
            assert "fresh ledger" in restore(request_from(base), original_key, backup, BACKUP_PASSWORD, 409)
        assert (state / "original" / "ledger" / "PG_VERSION").is_file()
        with launch(command, state / "original") as (base, new_key):
            verify(base, new_key, record=False, previous_key=original_key)
        with launch(command, state / "restored-copy") as (base, key):
            fetch = request_from(base)
            damaged = backup.with_suffix(".damaged")
            damaged.write_bytes(backup.read_bytes()[:-1])
            assert "incorrect" in restore(fetch, key, backup, "a long but wrong passphrase", 422)
            assert "incomplete" in restore(fetch, key, damaged, BACKUP_PASSWORD, 422)
            assert read_json(fetch, "/api/funding", key=key) == []
            restore(fetch, key, backup, BACKUP_PASSWORD)
            verify(base, key, record=False)
    if args.legacy_runtime:
        runtime = args.legacy_runtime.resolve()
        executable = "asufc-backend.exe" if os.name == "nt" else "asufc-backend"
        legacy_command = [str(runtime / "asufc-backend" / executable), "--frontend", str(runtime / "frontend"),
                          "--postgres-bin", str(runtime / "postgres" / "bin")]
        with TemporaryDirectory(prefix="asufc-upgrade-", ignore_cleanup_errors=True) as path:
            state = Path(path)
            backup = state / "legacy.asufcbak"
            with launch(legacy_command, state / "legacy", legacy=True) as (base, key):
                verify(base, key, record=True, backup=backup, legacy=True)
            with launch(command, state / "legacy") as (base, key):
                verify(base, key, record=False)
            with launch(command, state / "from-legacy-backup") as (base, key):
                restore(request_from(base), key, backup, BACKUP_PASSWORD)
                verify(base, key, record=False)
        print("Verified opening an existing ASUFC 0.3 ledger and restoring a 0.3 backup without a login.")
    print("Verified launch-only access, purchases, receipt history, reports, restart, and encrypted recovery.")


if __name__ == "__main__":
    main()
