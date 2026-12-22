"""Validated, inert SVG icons supplied by installed add-on repositories.

Icons are *display metadata*, never executable UI. Only a tiny static SVG
vocabulary is accepted; no scripts, stylesheets, links, animation, embedded
images, entities or external resources. Manager displays the result in an
<img> element, not as inline HTML.
"""
from __future__ import annotations

import base64
import binascii
from pathlib import Path
import re
import xml.etree.ElementTree as ET

MAX_ICON_BYTES = 24_000
DATA_PREFIX = "data:image/svg+xml;base64,"
SVG_NS = "{http://www.w3.org/2000/svg}"
_ALLOWED_TAGS = frozenset({
    "svg", "g", "path", "rect", "circle", "ellipse", "line",
    "polyline", "polygon",
})
_ALLOWED_ATTRS = frozenset({
    "viewBox", "width", "height", "x", "y", "cx", "cy", "r",
    "rx", "ry", "x1", "x2", "y1", "y2", "d", "points",
    "fill", "fill-rule", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset",
    "opacity", "fill-opacity", "stroke-opacity", "transform",
})
_ICON_PATH = re.compile(r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.svg\Z")


def validate_svg(raw: bytes) -> None:
    if not 0 < len(raw) <= MAX_ICON_BYTES:
        raise ValueError("Add-on icon is empty or too large")
    if b"<!" in raw or b"<?" in raw:
        raise ValueError("Add-on SVG cannot include directives or entities")
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, UnicodeError) as exc:
        raise ValueError("Add-on SVG is malformed") from exc
    if root.tag != SVG_NS + "svg" or "viewBox" not in root.attrib:
        raise ValueError("Add-on icon must be an SVG with a viewBox")
    nodes = list(root.iter())
    if len(nodes) > 100:
        raise ValueError("Add-on SVG has too many elements")
    for node in nodes:
        if node.tag not in {SVG_NS + tag for tag in _ALLOWED_TAGS}:
            raise ValueError("Unsupported SVG element in add-on icon")
        if (node.text and node.text.strip()) or (node.tail and node.tail.strip()):
            raise ValueError("Add-on SVG must contain only vector elements")
        for name, value in node.attrib.items():
            if (name not in _ALLOWED_ATTRS or len(value) > 4096
                    or "url(" in value.casefold()
                    or "javascript" in value.casefold()
                    or "://" in value
                    or "<" in value or ">" in value):
                raise ValueError("Unsupported SVG attribute in add-on icon")


def icon_data_uri(repo: Path, declared: str | None) -> str | None:
    """Read an explicitly declared icon from a regular file inside a checkout."""
    if declared is None:
        return None
    if (not isinstance(declared, str) or len(declared) > 120
            or not _ICON_PATH.fullmatch(declared)):
        raise ValueError("Invalid add-on icon path")
    repo = Path(repo)
    path = repo / declared
    if (path.is_symlink() or not path.is_file()
            or any(part.is_symlink() for part in path.parents if part != repo.parent)
            or repo.resolve() not in path.resolve().parents):
        raise ValueError("Add-on icon must be a regular file inside its repository")
    if path.stat().st_size > MAX_ICON_BYTES:
        raise ValueError("Add-on icon is too large")
    raw = path.read_bytes()
    validate_svg(raw)
    return DATA_PREFIX + base64.b64encode(raw).decode("ascii")


def validate_icon_data_uri(value: str | None) -> str | None:
    """Fail closed on untrusted Registry inputs even if the host validated them."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith(DATA_PREFIX):
        raise ValueError("Invalid managed add-on icon MIME type")
    if len(value) > 4 * MAX_ICON_BYTES // 3 + len(DATA_PREFIX) + 8:
        raise ValueError("Managed add-on icon data is too large")
    try:
        raw = base64.b64decode(value[len(DATA_PREFIX):], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid managed add-on icon encoding") from exc
    validate_svg(raw)
    return value
