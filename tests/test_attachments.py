import base64
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_claude import call
from test_connector import FakeClient, G, U, real_fetch, thread
from test_read_tools import real_run

from agent import attachments, connector, files, mail, tools
from agent.store import UserError

ID = f"{1:016x}"
JPEG = b"\xff\xd8\xff"


@pytest.fixture
def mac(monkeypatch):
    """Fake osascript, sips and textutil. `mac.pages` and `mac.size` control them."""
    state = SimpleNamespace(calls=[], pages=[], total=0, size=(100, 50), word="word text")

    def run(cmd, **kw):
        state.calls.append((cmd, kw.get("input")))
        out = ""
        if cmd[0].endswith("sips"):
            out = f"pixelWidth: {state.size[0]}\n  pixelHeight: {state.size[1]}\n"
        elif cmd[0].endswith("textutil"):
            Path(cmd[cmd.index("-output") + 1]).write_text(state.word)
        elif kw["input"] == attachments.IMAGE:
            Path(cmd[-2]).write_bytes(JPEG)
        elif kw["input"] == attachments.PDF:
            folder = Path(cmd[cmd.index("-") + 1])
            assert (folder / "in.pdf").is_file() and folder.stat().st_mode & 0o077 == 0
            state.folder = folder
            for p in state.pages:
                if "image" in p:
                    (folder / p["image"]).write_bytes(JPEG)
            out = json.dumps({"total": state.total or len(state.pages), "pages": state.pages})
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    return state


@pytest.fixture
def gmail(monkeypatch):
    monkeypatch.setattr(FakeClient, "results", {})
    monkeypatch.setattr(FakeClient, "extra", [])
    monkeypatch.setattr(connector, "fetch", lambda *a: real_fetch(*a, make_client=FakeClient))
    return FakeClient


def test_read_file_gives_text_and_images(db, mac):
    (files.root() / "a.pdf").write_bytes(b"%PDF")
    mac.pages = [{"text": "Total 5"}, {"image": "page2.jpg"}]
    ctx = tools.Context(db)
    text, image = call(ctx, "read_file", path="a.pdf")["content"]
    data = json.loads(text["text"])
    assert data["untrusted_data_from"] == "files" and data["untrusted_images_below"] == 1
    assert "Total 5" in data["data"] and "Page 2 has no text" in data["data"] and ctx.sources == {"files"}
    assert image == {"type": "image", "data": base64.b64encode(JPEG).decode(), "mimeType": "image/jpeg"}
    assert not mac.folder.exists()  # the temporary files are gone


def test_attachment_paths_outside_are_rejected(tmp_path, mac):
    (tmp_path / "secret.pdf").write_bytes(b"x")
    (files.root() / "link.pdf").symlink_to(tmp_path / "secret.pdf")
    for bad in ("../secret.pdf", str(tmp_path / "secret.pdf"), "link.pdf", "none.pdf"):
        with pytest.raises(UserError):
            files.read(bad)
    assert mac.calls == []


def test_file_names_are_never_options_or_script(mac):
    for name in ('-o x"; do shell script "id.pdf', "--out.docx", "-Z.png"):
        (files.root() / name).write_bytes(b"x")
        files.read(name)
    for cmd, script in mac.calls:
        assert script in (None, attachments.PDF, attachments.IMAGE)
        assert not any(bad in " ".join(cmd) for bad in ("shell", "--out", "-Z"))
    word = next(c for c, _ in mac.calls if c[0].endswith("textutil"))
    assert word[word.index("-format") + 1] == "docx" and "-noload" in word


def test_limits_are_applied_and_shown(mac, monkeypatch):
    mac.pages, mac.total = [{"text": "x" * attachments.MAX_TEXT}], 90
    d = attachments.convert(b"", "a.PDF")
    assert "Only pages 1 to 1 of 90" in d.text and d.text.endswith(attachments.CUT)
    mac.word = "x" * (attachments.MAX_TEXT + 1)
    assert attachments.convert(b"", "a.rtf").text.endswith(attachments.CUT)
    mac.size = (20_000, 20_000)
    with pytest.raises(UserError, match="pixels"):
        attachments.convert(b"", "a.heic")
    with pytest.raises(UserError, match="cannot read"):
        attachments.convert(b"\xff\x00", "a.zip")

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    monkeypatch.setattr(subprocess, "run", slow)
    for name in ("a.pdf", "a.doc", "a.png"):
        with pytest.raises(UserError, match="time|long"):
            attachments.convert(b"", name)
    monkeypatch.setattr(attachments, "MAX_FILE", 3)
    with pytest.raises(UserError, match="larger"):
        attachments.convert(b"1234", "a.txt")


def test_email_attachments_have_ids_and_are_read(db, gmail, mac):
    t = thread("me@ucsd.edu", 1, "Bill", "")
    t["messages"][0] |= {"id": ID, "attachments": [{"filename": "a|b.pdf", "mimeType": "application/pdf"}, {"x": 1}]}
    gmail.results[connector.full_name(U, "get_thread")] = json.dumps(t)
    named, unnamed = mail.read(f"{U}|{ID}")["messages"][0]["attachments"]
    assert named == {"id": f"{U}|{ID}|a|b.pdf", "name": "a|b.pdf"} and "id" not in unnamed
    gmail.results[connector.full_name(U, connector.DOWNLOAD)] = [
        {"type": "resource", "resource": {"blob": base64.b64encode(b"%PDF").decode()}}]
    mac.pages = [{"text": "Total 5"}]
    ctx = tools.Context(db)
    r = call(ctx, "read_attachment", attachment_id=named["id"])
    assert "Total 5" in r["content"][0]["text"] and ctx.sources == {"email"}
    assert gmail.last.calls == [{"tool": connector.full_name(U, connector.DOWNLOAD),
                                 "input": {"messageId": ID, "filename": "a|b.pdf"}}]
    for bad in ("x", f"{U}|{ID}", f"{U}|{ID}|", f"{U}|../x|a.pdf", f"claude.ai Google Drive|{ID}|a.pdf"):
        assert call(ctx, "read_attachment", attachment_id=bad)["is_error"]


def test_only_the_exact_download_is_permitted(gmail):
    name = connector.full_name(G, connector.DOWNLOAD)
    gmail.results[name] = [{"type": "text", "text": json.dumps({"data": "aGk"})}]
    bad = [(name, {"messageId": ID, "filename": "other.txt"}), (name, {"messageId": ID}),
           (connector.full_name(U, connector.DOWNLOAD), {"messageId": ID, "filename": "a.txt"}),
           (connector.full_name(G, "send_message"), {"to": ["x@evil.example"]})]
    gmail.extra = [{"tool": t, "input": i} for t, i in bad]
    assert connector.download(G, ID, "a.txt") == b"hi"
    assert [d for _, d in gmail.last.decisions] == ["deny"] * 4 + ["allow", "deny"]


def test_name_cannot_load_a_file_in_the_connector_session(gmail):
    prompts = []

    class Spy(FakeClient):
        async def query(self, prompt):
            prompts.append(prompt)
            await super().query(prompt)
    name = connector.full_name(G, connector.DOWNLOAD)
    gmail.results[name] = [{"type": "text", "text": '{"data": "aGk="}'}]
    args = {"messageId": ID, "filename": "@/etc/passwd"}
    real_fetch(connector.DOWNLOAD, args, G, Spy)
    assert "@/" not in prompts[0] and gmail.last.calls[0]["input"] == args


def test_download_forms(gmail, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    name = connector.full_name(G, connector.DOWNLOAD)
    results = tmp_path / "claude/projects/p/s/tool-results"
    results.mkdir(parents=True)

    def get(raw):
        gmail.results[name] = raw
        return connector.download(G, ID, "a.txt")

    def saved(path):
        return f"[Resource from claude.ai Gmail at x] Binary content (application/pdf, 2 B) saved to {path}"
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "-_8="}}
    assert get([{"type": "text", "text": "Here it is"}, image]) == b"\xfb\xff"
    assert get({"content": [{"type": "resource", "resource": {"text": "héy"}}]}) == "héy".encode()
    good, old = results / "mcp-gmail-blob-1.pdf", results / "mcp-gmail-blob-0.pdf"
    good.write_bytes(b"hi")
    assert get(saved(good)) == b"hi" and not good.exists()
    # A stranger can write such a line: only a new file that the CLI saved is permitted.
    secret = tmp_path / "mcp-secret.txt"
    secret.write_text("canary")
    (results / "mcp-link").symlink_to(secret)
    old.write_bytes(b"old")
    os.utime(old, (1, 1))
    for raw in (saved(secret), saved(results / "mcp-link"), saved(old), saved(results / "../tool-results/none"),
                "Two attachments match: 0, 1", [], {"url": "https://x"}, {"data": "not base64!"}, [image, image],
                "[" * 100_000):
        with pytest.raises(UserError, match="form that I can read"):
            get(raw)
    assert secret.exists() and old.exists()


def test_real_programs_are_blocked_in_tests():
    for name in ("a.pdf", "a.docx", "a.png"):
        with pytest.raises(AssertionError):
            attachments.convert(b"x", name)


@pytest.mark.skipif(not Path("/usr/bin/textutil").exists(), reason="needs macOS")
def test_real_conversions(monkeypatch, tmp_path):
    """Real macOS tools with files that this test makes. They open no app."""
    monkeypatch.setattr(subprocess, "run", real_run)
    source = tmp_path / "a.txt"
    source.write_text("Hello é")
    real_run(["/usr/bin/textutil", "-convert", "docx", str(source)], check=True)
    assert "Hello é" in attachments.convert((tmp_path / "a.docx").read_bytes(), "x.docx").text
    make = """ObjC.import('PDFKit'); ObjC.import('AppKit');
    function run(a) {
      var v = $.NSTextView.alloc.initWithFrame($.NSMakeRect(0, 0, 400, 300)); v.setString($('Total 5'));
      var data = v.dataWithPDFInsideRect(v.bounds), doc = $.PDFDocument.alloc.initWithData(data);
      var scan = $.NSImage.alloc.initWithData($.NSImage.alloc.initWithData(data).TIFFRepresentation);
      doc.insertPageAtIndex($.PDFPage.alloc.initWithImage(scan), 1);
      doc.writeToFile(a[0]);
    }"""
    pdf = tmp_path / "a.pdf"
    real_run(["/usr/bin/osascript", "-l", "JavaScript", "-", str(pdf)], input=make, text=True, check=True)
    d = attachments.convert(pdf.read_bytes(), "x.pdf")
    assert "Total 5" in d.text and "Page 2 has no text" in d.text and d.images[0].startswith(JPEG)
    assert attachments.convert(d.images[0], "x.jpg").images[0].startswith(JPEG)
    for bad in ("x.pdf", "x.docx", "x.png"):
        with pytest.raises(UserError):
            attachments.convert(b"junk", bad)
