"""Images of the real app: their headers, their place on disk and the matrix they cover."""
import hashlib
import os
import stat
import struct

from communication.contracts import digest

from .contract import Refusal, cells

AGAIN = "correct the capture list, then run capture again"


def dimensions(data):
    """(width, height) from the header of a PNG or JPEG, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if data[12:16] == b"IHDR" and len(data) >= 24:
            width, height = struct.unpack(">II", data[16:24])
            return (width, height) if width and height else None
        return None
    if data[:2] != b"\xff\xd8":
        return None
    at = 2
    while at + 9 <= len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:
            at += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD7:
            at += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return (width, height) if width and height else None
        elif marker in (0xD9, 0xDA):
            return None
        else:
            at += 2 + struct.unpack(">H", data[at + 2:at + 4])[0]
    return None


def scale(size, cell):
    """The whole display scale from 1 to 3 at which `size` shows the viewport of `cell`, or None."""
    width, height = map(int, cell.split("/", 1)[0].split("x"))
    return next((n for n in (1, 2, 3) if size == (width * n, height * n)), None)


def checkout_of(path):
    """The checkout or Git directory that contains `path`, or None."""
    folder = os.path.dirname(path)
    while True:
        if os.path.lexists(os.path.join(folder, ".git")) or (
                os.path.isfile(os.path.join(folder, "HEAD")) and any(
                    os.path.lexists(os.path.join(folder, name)) for name in ("objects", "commondir"))):
            return folder
        if folder == os.path.dirname(folder):
            return None
        folder = os.path.dirname(folder)


def read_image(path, next_step=AGAIN):
    """Canonical path, digest and size of one image outside every checkout."""
    real, size = None, None
    if isinstance(path, str) and os.path.isabs(path) and "\0" not in path and not os.path.islink(path):
        real = os.path.realpath(path)
        try:
            with os.fdopen(os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
                if stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    data = handle.read()
                    size = dimensions(data)
        except OSError:
            pass
    if not size:
        raise Refusal("image_invalid", f"{path} is no regular PNG or JPEG with an absolute path", next_step)
    inside = checkout_of(real)
    if inside:
        raise Refusal("image_in_checkout", f"{path} is inside {inside}",
                      "store images outside every checkout, for example in ~/.t3/scratch/visual-gate/")
    return {"path": real, "sha256": hashlib.sha256(data).hexdigest(), "width": size[0], "height": size[1]}


def collect(contract, entries):
    """The checked items in the order of the matrix."""
    wanted, items = cells(contract), {}
    for entry in entries:
        cell = entry.get("cell")
        if cell not in wanted or cell in items:
            raise Refusal("cell_unknown", f"{cell} is not in the matrix, or is listed twice", AGAIN)
        items[cell] = entry
    missing = [cell for cell in wanted if cell not in items]
    if missing:
        raise Refusal("cell_missing", "no capture for " + ", ".join(missing), AGAIN)
    for cell in wanted:
        entry = items[cell]
        settled = entry.get("settledBy")
        if not isinstance(settled, str) or not settled.strip() or entry.get("chromeComplete") is not True:
            raise Refusal("not_settled", f"{cell} needs a settledBy text and chromeComplete true", AGAIN)
        image = read_image(entry.get("path"))
        items[cell] = dict(cell=cell, **image, scale=scale((image["width"], image["height"]), cell),
                           settledBy=settled, chromeComplete=True)
    result = [items[cell] for cell in wanted]
    if len({i["path"] for i in result}) < len(result) or len({i["sha256"] for i in result}) < len(result):
        raise Refusal("image_duplicate", "two cells use the same image", AGAIN)
    scales = {item["scale"] for item in result}
    if None in scales or len(scales) != 1:
        wrong = [f"{i['cell']} is {i['width']}x{i['height']}" for i in result if i["scale"] is None]
        raise Refusal("image_size", "; ".join(wrong) or "the images have different scales",
                      "capture every cell at its viewport size and one whole scale from 1 to 3")
    return result


def digest_of(items):
    """Only what the Judge sees. A new path or another settledBy text is no new evidence."""
    return digest(sorted([i["cell"], i["sha256"], i["width"], i["height"]] for i in items))
