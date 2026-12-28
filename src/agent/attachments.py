"""Turn a PDF, Word file or image into text and images for the model. It uses only tools of macOS.

The files come from strangers. Code sets the names of the temporary files, so a name can never be an option.
"""
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from agent.osa import osascript
from agent.store import UserError

MAX_FILE = 25_000_000
MAX_TEXT = 50_000
MAX_PAGES = 50
MAX_IMAGES = 8
MAX_SIDE = 1500  # pixels
MAX_PIXELS = 100_000_000
TIMEOUT = 30
CUT = "\n[The rest is cut.]"

WORD = {".docx": "docx", ".doc": "doc", ".rtf": "rtf"}
IMAGES = (".png", ".jpg", ".jpeg", ".heic", ".heif", ".gif", ".webp")
TYPES = {".pdf", *WORD, *IMAGES}

# Pages without text are scans: they become images.
PDF = """
ObjC.import('PDFKit');
ObjC.import('AppKit');
function run(argv) {
  var dir = argv[0], maxPages = Number(argv[1]), maxText = Number(argv[2]), maxImages = Number(argv[3]);
  var doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(dir + '/in.pdf'));
  if (doc.isNil()) return JSON.stringify({error: 'The PDF is damaged.'});
  if (doc.isLocked) return JSON.stringify({error: 'The PDF needs a password.'});
  var total = Number(doc.pageCount), pages = [], size = 0, images = 0;
  for (var i = 0; i < total && i < maxPages && size <= maxText; i++) {
    var page = doc.pageAtIndex(i), text = ObjC.unwrap(page.string) || '';
    if (text.trim()) {
      size += text.length;
      pages.push({text: text.slice(0, maxText + 1)});
      continue;
    }
    if (images === maxImages) break;
    images++;
    var side = Number(argv[4]);
    var tiff = page.thumbnailOfSizeForBox($.NSMakeSize(side, side), 1).TIFFRepresentation;
    var jpeg = $.NSBitmapImageRep.imageRepWithData(tiff).representationUsingTypeProperties(3, $({}));
    var name = 'page' + (i + 1) + '.jpg';
    if (!jpeg.writeToFileAtomically(dir + '/' + name, true)) throw new Error('page image');
    pages.push({image: name});
  }
  return JSON.stringify({total: total, pages: pages});
}
"""

# sips keeps a phone photo on its side. ImageIO turns it, and it never makes an image larger.
IMAGE = """
ObjC.import('AppKit');
ObjC.import('ImageIO');
function run(argv) {
  var source = $.CGImageSourceCreateWithURL($.NSURL.fileURLWithPath(argv[0]), null);
  var image = $.CGImageSourceCreateThumbnailAtIndex(source, 0, $({
    kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
    kCGImageSourceThumbnailMaxPixelSize: Number(argv[2])}));
  $.NSBitmapImageRep.alloc.initWithCGImage(image).representationUsingTypeProperties(3, $({}))
    .writeToFileAtomically(argv[1], true);
}
"""


@dataclass
class Document:
    text: str
    images: list[bytes] = field(default_factory=list)  # JPEG


def cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + CUT


def _run(*cmd: str) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise UserError("The file took too long to convert.")
    if r.returncode != 0:
        raise UserError("The file is damaged, or its type does not match its name.")
    return r.stdout


def _output(path: Path, limit: int) -> bytes:
    """A tool can fail with exit code 0. Then there is no output file."""
    if not path.is_file():
        raise UserError("The file is damaged, or its type does not match its name.")
    with open(path, "rb") as f:
        return f.read(limit)


def _pdf(folder: Path) -> Document:
    r = json.loads(osascript(PDF, str(folder), str(MAX_PAGES), str(MAX_TEXT), str(MAX_IMAGES),
                             str(MAX_SIDE), js=True))
    if "error" in r:
        raise UserError(r["error"])
    parts, images = [], []
    for n, page in enumerate(r["pages"], 1):
        if "image" in page:
            images.append(_output(folder / page["image"], MAX_FILE))
            parts.append(f"[Page {n} has no text. It is image {len(images)}.]")
        else:
            parts.append(f"[Page {n}]\n{page['text']}")
    if len(r["pages"]) < r["total"]:
        parts.insert(0, f"[Only pages 1 to {len(r['pages'])} of {r['total']} are here.]")
    return Document(cut("\n".join(parts)), images)


def _word(source: Path, kind: str) -> Document:
    out = source.with_name("out.txt")
    # -format: a web page with a Word name must not load as a web page. -noload: get nothing from the network.
    _run("/usr/bin/textutil", "-convert", "txt", "-format", kind, "-noload", "-encoding", "UTF-8",
         "-output", str(out), str(source))
    return Document(cut(_output(out, 4 * MAX_TEXT + 4).decode("utf-8", errors="ignore")))


def _image(source: Path) -> Document:
    info = _run("/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(source))
    size = [int(n) for n in re.findall(r"pixel(?:Width|Height): (\d+)", info)]
    if len(size) != 2:
        raise UserError("The image is damaged.")
    if size[0] * size[1] > MAX_PIXELS:
        raise UserError("The image has too many pixels.")
    out = source.with_name("out.jpg")
    osascript(IMAGE, str(source), str(out), str(MAX_SIDE), js=True)
    return Document(f"[Image, {size[0]} x {size[1]} pixels]", [_output(out, MAX_FILE)])


def convert(data: bytes, name: str) -> Document:
    """The extension of the name selects the converter."""
    if len(data) > MAX_FILE:
        raise UserError(f"The file is larger than {MAX_FILE // 1_000_000} MB.")
    kind = Path(name).suffix.lower()
    if kind not in TYPES:
        try:
            return Document(cut(data.decode("utf-8")))
        except UnicodeDecodeError:
            raise UserError("I cannot read this type of file.")
    with tempfile.TemporaryDirectory(prefix="agent-files-") as folder:  # mode 700
        source = Path(folder) / f"in{kind}"
        source.write_bytes(data)
        if kind == ".pdf":
            return _pdf(source.parent)
        return _word(source, WORD[kind]) if kind in WORD else _image(source)
