"""Validate receipt attachments and retain their transaction history."""

import base64
import binascii
from hashlib import sha256
from io import BytesIO
import logging
import re
from urllib.parse import quote
import warnings

from fastapi import Depends, HTTPException, Request, Response
from PIL import Image
import psycopg
from pydantic import BaseModel, Field, ValidationError
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject

MAX_BYTES = 5_000_000
MAX_PIXELS = 24_000_000
MAX_PDF_PAGES = 50
PDF_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)\s")
# Names that make a viewer run code, open other programs or unpack hidden files. Stream bodies
# hold compressed binary data where short names like /JS appear by chance, so skip them.
PDF_STREAM_BODY = re.compile(rb"\bstream\r?\n.*?\bendstream\b", re.S)
PDF_ACTIVE_NAMES = re.compile(rb"/(?:JavaScript|JS|Launch|EmbeddedFiles?|RichMedia|XFA)(?![A-Za-z0-9#])")
PDF_ACTIVE_ACTIONS = {"/JavaScript", "/Launch", "/ImportData", "/RichMediaExecute"}
INVALID_PDF = "Choose a complete, readable PDF receipt. This file is damaged or is not a real PDF."
ACTIVE_PDF = ("This PDF contains scripts, launch actions or embedded files. "
              "Print or save the receipt as a new PDF, then attach that copy.")
LOCKED_PDF = "This PDF is password-protected. Save an unprotected copy of the receipt, then attach it."
LONG_PDF = f"PDF receipts can have at most {MAX_PDF_PAGES} pages. Attach the pages for this purchase only."
# pypdf reports recoverable structure problems as log warnings; the upload result is what matters.
logging.getLogger("pypdf").setLevel(logging.ERROR)


class PdfRejected(Exception):
    """A PDF that opened but must not be stored."""


def unsafe_action(action):
    action = action.get_object() if action is not None else None
    return isinstance(action, DictionaryObject) and action.get("/S") in PDF_ACTIVE_ACTIONS


def check_pdf(data):
    """Open the PDF with a real parser and confirm it is a complete, passive document.

    The app never renders receipts, but staff open downloads in their own viewer, so the
    file must parse into a catalog with at least one page and carry no active content.
    """
    if not PDF_HEADER.match(data) or not data.rstrip(b"\x00\t\n\x0c\r ").endswith(b"%%EOF"):
        raise ValueError
    if PDF_ACTIVE_NAMES.search(PDF_STREAM_BODY.sub(b" ", data)):
        raise PdfRejected(ACTIVE_PDF)
    reader = PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted and not reader.decrypt(""):
        raise PdfRejected(LOCKED_PDF)
    catalog = reader.trailer["/Root"].get_object()
    if catalog.get("/Type") != "/Catalog":
        raise ValueError
    names = catalog.get("/Names")
    names = names.get_object() if names is not None else {}
    form = catalog.get("/AcroForm")
    form = form.get_object() if form is not None else {}
    if ("/JavaScript" in names or "/EmbeddedFiles" in names or "/AA" in catalog
            or "/XFA" in form or unsafe_action(catalog.get("/OpenAction"))):
        raise PdfRejected(ACTIVE_PDF)
    pages = reader.pages
    if not pages:
        raise ValueError
    if len(pages) > MAX_PDF_PAGES:
        raise PdfRejected(LONG_PDF)
    for page in pages:
        # Each page must resolve to a sized page object; fabricated trees fail here.
        if page.mediabox.width <= 0 or page.mediabox.height <= 0:
            raise ValueError
        if "/AA" in page:
            raise PdfRejected(ACTIVE_PDF)
        annotations = page.get("/Annots")
        annotations = annotations.get_object() if annotations is not None else []
        for annotation in annotations if isinstance(annotations, ArrayObject) else []:
            annotation = annotation.get_object()
            if (isinstance(annotation, DictionaryObject) and (
                    annotation.get("/Subtype") == "/FileAttachment" or "/AA" in annotation
                    or unsafe_action(annotation.get("/A")))):
                raise PdfRejected(ACTIVE_PDF)


METADATA = """r.id,r.purchase_id,r.original_name,r.media_type,r.sha256,r.uploaded_at,r.uploaded_by,
 r.replaces_id,r.replacement_reason,octet_length(r.contents) AS bytes"""


class ReceiptUpload(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=4 * ((MAX_BYTES + 2) // 3))
    replaces_id: int | None = Field(default=None, gt=0)
    reason: str = Field(default="", max_length=1000)


async def bounded_upload(request: Request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 6_700_000:
            raise HTTPException(413, "Receipt upload exceeds the 5 MB file limit")
        body.extend(chunk)
    try:
        return ReceiptUpload.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid receipt file or details") from None


def decode(upload):
    name = upload.name.strip()
    if not name or name in (".", "..") or any(char in "/\\" or not char.isprintable() for char in name):
        raise HTTPException(422, "Invalid receipt file name")
    try:
        data = base64.b64decode(upload.content, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(422, "Invalid receipt file encoding") from None
    if not 1 <= len(data) <= MAX_BYTES:
        raise HTTPException(422, "Receipt files must be between 1 byte and 5 MB")
    # PDFs are parsed to prove they are complete documents, then stored and always
    # downloaded as attachments; the app never renders them.
    if data.startswith(b"%PDF-"):
        try:
            check_pdf(data)
        except PdfRejected as rejected:
            raise HTTPException(422, str(rejected)) from None
        except Exception:  # pypdf raises many error types for damaged or fabricated files.
            raise HTTPException(422, INVALID_PDF) from None
        return name, "application/pdf", data
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
                if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
                    raise ValueError
                media_type = Image.MIME[image.format]
                image.verify()
            with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
                image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(422, "Choose a valid PDF, single-image JPEG or PNG receipt") from None
    return name, media_type, data


def register_receipts(router, db, audit, staff):
    @router.get("/transactions/{purchase_id}/files")
    def list_files(purchase_id: int):
        with db() as connection:
            if not connection.execute("SELECT 1 FROM purchase WHERE id=%s", (purchase_id,)).fetchone():
                raise HTTPException(404, "Purchase not found")
            return connection.execute(f"""SELECT {METADATA}, successor.id AS replaced_by
                FROM purchase_receipt_file r LEFT JOIN purchase_receipt_file successor ON successor.replaces_id=r.id
                WHERE r.purchase_id=%s ORDER BY r.id DESC""", (purchase_id,)).fetchall()

    @router.post("/transactions/{purchase_id}/files", status_code=201)
    def add_file(purchase_id: int, upload: ReceiptUpload = Depends(bounded_upload), username: str = Depends(staff)):
        reason = upload.reason.strip()
        if upload.replaces_id is not None and not reason:
            raise HTTPException(422, "Give a reason for replacing the receipt")
        if upload.replaces_id is None and reason:
            raise HTTPException(422, "Select the receipt you are replacing")
        name, media_type, data = decode(upload)
        digest = sha256(data).hexdigest()
        try:
            with db() as connection:
                if not connection.execute("SELECT 1 FROM purchase WHERE id=%s FOR UPDATE", (purchase_id,)).fetchone():
                    raise HTTPException(404, "Purchase not found")
                duplicate = connection.execute("SELECT purchase_id FROM purchase_receipt_file WHERE sha256=%s", (digest,)).fetchone()
                if duplicate:
                    raise HTTPException(409, f"An identical receipt is already attached to purchase #{duplicate['purchase_id']}")
                if upload.replaces_id is not None and not connection.execute("""SELECT 1 FROM purchase_receipt_file r
                    WHERE r.id=%s AND r.purchase_id=%s
                    AND NOT EXISTS (SELECT 1 FROM purchase_receipt_file successor WHERE successor.replaces_id=r.id)""",
                    (upload.replaces_id, purchase_id),
                ).fetchone():
                    raise HTTPException(409, "Choose a current receipt linked to this purchase")
                saved = connection.execute(f"""INSERT INTO purchase_receipt_file AS r
                    (purchase_id,original_name,media_type,sha256,contents,uploaded_by,replaces_id,replacement_reason)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {METADATA}""",
                    (purchase_id, name, media_type, digest, data, username, upload.replaces_id, reason or None),
                ).fetchone()
                audit(connection, "receipt_replaced" if upload.replaces_id else "receipt_uploaded", "purchase",
                      purchase_id, {"receipt_id": saved["id"], "replaces_id": upload.replaces_id, "reason": reason or None})
                return saved | {"replaced_by": None}
        except psycopg.errors.UniqueViolation as error:
            if error.diag.constraint_name == "purchase_receipt_file_sha256_key":
                raise HTTPException(409, "An identical receipt was just uploaded") from None
            raise

    @router.get("/transactions/{purchase_id}/files/{file_id}")
    def download_file(purchase_id: int, file_id: int):
        with db() as connection:
            receipt = connection.execute("""SELECT original_name,media_type,contents FROM purchase_receipt_file
                WHERE purchase_id=%s AND id=%s""", (purchase_id, file_id)).fetchone()
        if not receipt:
            raise HTTPException(404, "Receipt file not found")
        extension = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[receipt["media_type"]]
        return Response(receipt["contents"], media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename=receipt-{file_id}.{extension}; filename*=UTF-8''" +
                quote(receipt["original_name"].rsplit(".", 1)[0] + "." + extension, safe=""),
        })
