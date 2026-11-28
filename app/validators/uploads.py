# app/validators/uploads.py
from dataclasses import dataclass
from io import BytesIO
from logging import CRITICAL, getLogger
from pathlib import PurePath
from struct import error as StructError

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import ArrayObject, DictionaryObject
from werkzeug.utils import secure_filename

FILE_LIMIT = 5 * 1024 * 1024
PIXEL_LIMIT = 24_000_000
EDGE_LIMIT = 10_000
IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}

# Parser diagnostics may describe uploaded document objects.
getLogger("pypdf").setLevel(CRITICAL + 1)


@dataclass(frozen=True)
class ValidatedUpload:
    filename: str
    content_type: str
    data: bytes


def validate_uploads(files, *, required=False):
    selected = [file for file in files if file.filename]
    if len(selected) > 10 or (required and not selected):
        raise ValueError("Choose between 1 and 10 files per upload.")
    return [validate_upload(file) for file in selected]


def validate_upload(upload):
    data = upload.stream.read(FILE_LIMIT + 1)
    if len(data) > FILE_LIMIT:
        raise ValueError("Each attachment must be 5 MiB or smaller.")
    if data.startswith(b"%PDF-"):
        validate_pdf(data)
        content_type = "application/pdf"
    else:
        content_type = validate_image(data)
    filename = secure_filename(upload.filename or "")[:180] or f"attachment{EXTENSIONS[content_type]}"
    return ValidatedUpload(filename, content_type, data)


def download_name(filename, content_type):
    name = PurePath(filename)
    if name.suffix.lower() in ({".jpg", ".jpeg"} if content_type == "image/jpeg" else {EXTENSIONS[content_type]}):
        return filename
    return f"{name.stem}{EXTENSIONS[content_type]}"


def validate_image(data):
    try:
        with Image.open(BytesIO(data), formats=tuple(IMAGE_TYPES)) as image:
            image_format = image.format
            width, height = image.size
            if width > EDGE_LIMIT or height > EDGE_LIMIT or width * height > PIXEL_LIMIT:
                raise ValueError("Image dimensions exceed the attachment limit.")
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("Upload a still image.")
            image.verify()
        endings = {"JPEG": b"\xff\xd9", "PNG": b"\x00\x00\x00\x00IEND\xaeB`\x82"}
        if image_format in endings and not data.endswith(endings[image_format]):
            raise ValueError("The image is incomplete or has unexpected trailing data.")
        if image_format == "WEBP" and int.from_bytes(data[4:8], "little") + 8 != len(data):
            raise ValueError("The image is incomplete or has unexpected trailing data.")
        with Image.open(BytesIO(data), formats=(image_format,)) as image:
            image.load()
        return IMAGE_TYPES[image_format]
    except Image.DecompressionBombError as error:
        raise ValueError("Image dimensions exceed the attachment limit.") from error
    except (OSError, SyntaxError, EOFError, OverflowError, StructError) as error:
        raise ValueError("Upload a valid JPEG, PNG, WebP or PDF.") from error


def validate_pdf(data):
    if not data.rstrip().endswith(b"%%EOF"):
        raise ValueError("Upload a valid PDF.")
    try:
        reader = PdfReader(
            BytesIO(data), strict=True, xref_stream_maximum_entries=100_000, xref_rebuild_maximum_entries=100_000,
        )
        if reader.is_encrypted:
            raise ValueError
        catalog = reader.trailer["/Root"]
        if catalog.get("/Type") != "/Catalog":
            raise ValueError
        pending = [iter((catalog["/Pages"],))]
        nodes = pages = 0
        while pending:
            child = next(pending[-1], None)
            if child is None:
                pending.pop()
                continue
            node = child.get_object()
            nodes += 1
            if nodes > 2000 or not isinstance(node, DictionaryObject):
                raise ValueError
            if node.get("/Type") == "/Page":
                pages += 1
                if pages > 1000:
                    raise ValueError
            elif node.get("/Type") == "/Pages" and isinstance(node.get("/Kids"), ArrayObject):
                pending.append(iter(node["/Kids"]))
            else:
                raise ValueError
        if not pages:
            raise ValueError
    except (PyPdfError, ValueError, RecursionError, OverflowError, TypeError, OSError, LookupError, AttributeError) as error:
        raise ValueError("Upload a valid, unencrypted PDF with up to 1,000 pages.") from error
