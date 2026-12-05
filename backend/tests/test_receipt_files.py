"""Receipt attachments must be real, passive files; invalid uploads leave no trace."""
import base64
from io import BytesIO

from fastapi import HTTPException
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject
import pytest

from app.receipt_files import ACTIVE_PDF, INVALID_PDF, LOCKED_PDF, LONG_PDF, ReceiptUpload, decode
from conftest import create, requires_database


def pdf(pages=1, setup=None, encrypt=None):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(612, 792)
    if setup:
        setup(writer)
    if encrypt:
        writer.encrypt(**encrypt)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def scanned_pdf():
    """A PDF wrapping an image, as phone scanners and printers produce."""
    out = BytesIO()
    Image.new("RGB", (400, 600), "white").save(out, "PDF")
    return out.getvalue()


def image(kind):
    out = BytesIO()
    Image.new("RGB", (20, 30), "white").save(out, kind)
    return out.getvalue()


def open_action(kind, **values):
    def setup(writer):
        writer._root_object[NameObject("/OpenAction")] = DictionaryObject({
            NameObject("/S"): NameObject(kind),
            **{NameObject(key): TextStringObject(value) for key, value in values.items()},
        })
    return setup


def upload(data, name="receipt.pdf"):
    return decode(ReceiptUpload(name=name, content=base64.b64encode(data).decode()))


REAL = pdf()


@pytest.mark.parametrize("data", [REAL, pdf(pages=3), scanned_pdf(), REAL + b"\r\n\x00",
                                  pdf(encrypt={"user_password": "", "owner_password": "fictional-owner"})],
                         ids=["blank page", "three pages", "scanned image", "trailing padding", "owner password only"])
def test_real_pdfs_are_accepted(data):
    assert upload(data) == ("receipt.pdf", "application/pdf", data)


@pytest.mark.parametrize(("data", "message"), [
    (b"%PDF-1.4\nthis is not a pdf at all\n%%EOF", INVALID_PDF),
    (b"%PDF-1.7\nMZ\x90\x00\x03" + b"\x00" * 50 + b"\n%%EOF\n", INVALID_PDF),
    (b"%PDF-1.5\n%%EOF", INVALID_PDF),
    (REAL[: len(REAL) // 2] + b"\n%%EOF", INVALID_PDF),
    (REAL[:120] + bytes(range(256)) * 4 + REAL[-120:], INVALID_PDF),
    (REAL.replace(b"%PDF-1.", b"%PDF-9.", 1), INVALID_PDF),
    (REAL.rstrip().removesuffix(b"%%EOF"), INVALID_PDF),
    (pdf(setup=open_action("/JavaScript", **{"/JS": "app.alert(1)"})), ACTIVE_PDF),
    (pdf(setup=open_action("/JavaScript", **{"/JS": "app.alert(1)"})).replace(b"/JavaScript", b"/J#61vaScript")
     .replace(b"/JS", b"/J#53"), ACTIVE_PDF),
    (pdf(setup=open_action("/Launch", **{"/F": "fictional.exe"})), ACTIVE_PDF),
    (pdf(setup=lambda writer: writer.add_attachment("fictional.txt", b"hidden")), ACTIVE_PDF),
    (pdf(encrypt={"user_password": "fictional-user-pass", "owner_password": "owner"}), LOCKED_PDF),
    (pdf(pages=51), LONG_PDF),
], ids=["text with markers", "binary with markers", "header only", "truncated", "corrupted body",
        "unknown version", "missing end marker", "javascript", "escaped javascript", "launch action",
        "embedded file", "password required", "too many pages"])
def test_invalid_or_unsafe_pdfs_are_rejected(data, message):
    with pytest.raises(HTTPException) as rejected:
        upload(data)
    assert rejected.value.status_code == 422
    assert rejected.value.detail == message


def test_images_are_identified_by_content_not_name():
    assert upload(image("PNG"), "photo.pdf")[1] == "image/png"
    assert upload(image("JPEG"), "photo.png")[1] == "image/jpeg"
    with pytest.raises(HTTPException):
        upload(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, "broken.png")


@requires_database
def test_upload_endpoint_stores_only_valid_receipts(client):
    fund = create(client, "/funding", dict(name="Fictional receipt grant", academic_year="2026-2027", kind="cash",
                                          expected_cents=10_000, received_cents=10_000))
    budget = create(client, "/budgets", dict(funding_id=fund["id"], program_code="ASUFCGR", cents=10_000))
    purchase = create(client, "/transactions", dict(purchase_date="2026-11-01", supplier="Fictional Market",
                                                    purchase_type="Groceries", cents=500,
                                                    allocations=[dict(budget_id=budget["id"], cents=500)]))
    url = f"/transactions/{purchase['id']}/files"

    def send(data, name="receipt.pdf"):
        return client.post(url, json={"name": name, "content": base64.b64encode(data).decode()})

    fabricated = send(b"%PDF-1.4\nnot really a receipt\n%%EOF")
    assert fabricated.status_code == 422 and fabricated.json()["detail"] == INVALID_PDF
    assert send(pdf(setup=open_action("/JavaScript", **{"/JS": "app.alert(1)"}))).status_code == 422
    assert client.get(url).json() == []
    assert not [event for event in client.get("/audit").json() if event["action"].startswith("receipt_")]

    saved = send(REAL)
    assert saved.status_code == 201, saved.text
    assert saved.json()["media_type"] == "application/pdf"
    assert send(REAL).status_code == 409
    download = client.get(f"{url}/{saved.json()['id']}")
    assert download.content == REAL
    assert download.headers["content-type"] == "application/octet-stream"
    assert "attachment" in download.headers["content-disposition"]
    assert [event["action"] for event in client.get("/audit").json()].count("receipt_uploaded") == 1
