"""File uploads: validation, random stored names, and public vs private storage.

* Public files (logo, instructor photo, course thumbnails, avatars, images in lessons
  and blog posts) live in UPLOAD_FOLDER/public and are served at /media/<name>.
* Private files (lesson resources, self-hosted videos, recordings, feedback files,
  lead magnets) live in UPLOAD_FOLDER/<area> and are only served by views that check
  access first.
Images are checked by their file signature, not just their extension. SVG (allowed only
where a caller asks for it, e.g. the site logo) is parsed and refused if it contains
scripts, event handlers, external references or DTDs; /media also serves SVG with a
sandboxing Content-Security-Policy as a second line of defence.
"""
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from flask import abort, current_app, send_from_directory
from werkzeug.utils import secure_filename

IMAGE_EXTS = {"png", "jpg", "jpeg", "webp", "gif"}
LOGO_EXTS = {"png", "jpg", "jpeg", "webp", "svg"}
FAVICON_EXTS = {"png", "svg", "ico"}
VIDEO_EXTS = {"mp4", "webm", "m4v"}
SIGNATURES = {"png": [b"\x89PNG"], "jpg": [b"\xff\xd8\xff"], "jpeg": [b"\xff\xd8\xff"], "gif": [b"GIF8"],
              "webp": [b"RIFF"], "pdf": [b"%PDF"], "zip": [b"PK"], "ico": [b"\x00\x00\x01\x00"]}
_SVG_BANNED_TAGS = {"script", "foreignobject", "iframe", "embed", "object", "handler", "listener"}
_SVG_LINK_ATTRS = {"href", "src"}


def svg_is_safe(data: bytes) -> bool:
    """True if `data` is a self-contained SVG image with nothing that can run or load."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    if re.search(r"<!(doctype|entity)", text, re.I):
        return False
    try:
        # Safe without defusedxml: entity expansion and external entities need a DTD, refused above.
        root = ET.fromstring(text)  # noqa: S314
    except (ET.ParseError, ValueError):
        return False
    if root.tag.rsplit("}", 1)[-1].lower() != "svg":
        return False
    for el in root.iter():
        if not isinstance(el.tag, str) or el.tag.rsplit("}", 1)[-1].lower() in _SVG_BANNED_TAGS:
            return False
        for name, value in el.attrib.items():
            local = name.rsplit("}", 1)[-1].lower()
            v = value.strip().lower()
            if local.startswith("on") or "javascript:" in v.replace(" ", "") or "url(http" in v.replace(" ", ""):
                return False
            if local in _SVG_LINK_ATTRS and not (v.startswith("#") or v.startswith("data:image/")):
                return False
        if el.text and "@import" in el.text.lower():
            return False
    return True


def folder(area: str) -> Path:
    path = Path(current_app.config["UPLOAD_FOLDER"]) / area
    path.mkdir(parents=True, exist_ok=True)
    return path


def save(upload, area: str, allowed: set[str], max_mb: int | None = None) -> tuple[str | None, str, str | None]:
    """Save an uploaded file. Returns (stored_name, original_name, error)."""
    if not upload or not upload.filename:
        return None, "", "Choose a file to upload."
    original = secure_filename(upload.filename) or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in allowed:
        return None, original, f"Please upload one of: {', '.join('.' + e for e in sorted(allowed))}"
    head = upload.stream.read(16)
    upload.stream.seek(0)
    if ext in SIGNATURES and not any(head.startswith(sig) for sig in SIGNATURES[ext]):
        return None, original, "That file doesn't look like a valid ." + ext + " file."
    if ext == "webp" and head[8:12] != b"WEBP":
        return None, original, "That file doesn't look like a valid .webp file."
    if ext == "svg":
        limit = (max_mb or 2) * 1024 * 1024
        data = upload.stream.read(limit + 1)
        upload.stream.seek(0)
        if len(data) <= limit and not svg_is_safe(data):
            return None, original, ("That SVG can't be used: it must be a plain image with no scripts, "
                                    "links to other files or embedded web content. Export it again as a plain SVG, or use PNG.")
    if max_mb:
        upload.stream.seek(0, 2)
        size = upload.stream.tell()
        upload.stream.seek(0)
        if size > max_mb * 1024 * 1024:
            return None, original, f"Files can be up to {max_mb} MB."
    stored = f"{uuid.uuid4().hex}.{ext}"
    upload.save(folder(area) / stored)
    return stored, original, None


def remove(area: str, stored: str | None) -> None:
    if stored:
        (folder(area) / Path(stored).name).unlink(missing_ok=True)


def send_private(area: str, stored: str, download_name: str | None = None, as_attachment: bool = True):
    """Serve a private file (caller has already checked access). Supports range requests,
    so self-hosted videos can be streamed and seeked."""
    if not stored:
        abort(404)
    return send_from_directory(folder(area), Path(stored).name, as_attachment=as_attachment,
                               download_name=download_name, conditional=True, max_age=0)
