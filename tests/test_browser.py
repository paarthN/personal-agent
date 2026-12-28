import asyncio
import json
import os
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from subprocess import PIPE, Popen
from types import SimpleNamespace

import pytest
from test_claude import call, fake_claude

from agent import browser, tools
from agent.store import UserError

needs_chrome = pytest.mark.skipif(not Path("/Applications/Google Chrome.app").exists(), reason="no Google Chrome")


# --- Rules -------------------------------------------------------------------

@pytest.mark.parametrize("address, ok", [
    ("8.8.8.8", True), ("2606:4700::1111", True), ("127.0.0.1", False), ("10.0.0.1", False), ("192.168.1.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("240.0.0.1", False),
    ("::1", False), ("fe80::1", False), ("fd00::1", False), ("fec0::1", False), ("ff02::1", False),
    ("::ffff:127.0.0.1", False), ("64:ff9b::7f00:1", False), ("2002:7f00:1::", False)])
def test_only_public_addresses(address, ok):
    assert browser.is_public(address) is ok


def test_bad_urls_are_refused():
    proxy = browser.Proxy()
    for url in ("file:///etc/passwd", "javascript:alert(1)", "chrome://version", "data:text/html,x", "", "http://",
                "http://a:b@example.com", "http://x:99999/", "https://example.com/" + "a" * browser.MAX_URL,
                "http://127.0.0.1/", "http://127.1/", "http://2130706433/", "http://localhost:8000/", "http://[::1]/"):
        with pytest.raises(UserError):
            asyncio.run(browser.check_url(url, proxy))


def test_a_name_with_one_private_address_is_blocked(monkeypatch):
    async def lookup(self, host, port, **_):
        return [(0, 0, 0, "", (ip, port)) for ip in ("8.8.8.8", "10.0.0.1")]
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", lookup)
    with pytest.raises(UserError, match="not a public"):
        asyncio.run(browser.Proxy().addresses("mixed.example", 443))


def field(type="text", ident="", label="", **kw):
    return {"type": type, "role": "", "autocomplete": "", "ident": ident, "label": label,
            "href": "", "form": None, "inner": False, **kw}


def form(*fields, method="get", submit="Go", role=""):
    return {"method": method, "role": role, "submit": submit, "fields": list(fields)}


Q = field("search", "q")


def test_personal_fields_are_refused():
    for d in (field("password"), field("email"), field("tel"), field("file"), field(ident="userEmail"),
              field(ident="cardNumber"), field(label="Card number"), field(ident="cvv"), field(ident="user_ssn"),
              field(autocomplete="section-a cc-number"), field(autocomplete="given-name"), field(label="First name"),
              field(label="Street address"), field("textarea", "message"), field("div"),
              field(form=form(field(), field("email")))):
        with pytest.raises(UserError):
            browser.check_field(d)
    for d in (Q, field("textarea", "q", role="combobox"), field(label="Search iPhone cases"), field(ident="zip"),
              field("select-one", "size"), field("number", "max price", form=form(field(), Q))):
        browser.check_field(d)


def test_buy_login_and_send_controls_are_refused():
    link = {"type": "a", "href": "https://shop.example/x"}
    for d in (*(field("button", label=x) for x in ("Buy now", "Add to cart", "Log in", "Sign up", "Subscribe", "SEND",
                                                 "Place your order", "Proceed to checkout", "Continue with Google")),
              field(**link, label="Sign in"), field("a", href="mailto:x@y.example"), field("div", inner=True),
              field("submit", label="OK", form=form(Q, method="post")),
              field("submit", label="OK", form=form(field("email"))),
              field("submit", label="OK", form=form(field(), submit="Subscribe"))):
        with pytest.raises(UserError):
            browser.check_click(d)
    # The result tells if the page may use background POST after the click.
    assert browser.check_click(field(**link, label="How to buy a house without a big loan"))
    assert browser.check_click(field("submit", label="Search", form=form(Q)))
    assert not browser.check_click(field("button", label="Sort order"))
    assert not browser.check_click(field("submit", label="Vote", form=form(field(ident="choice"))))


def test_same_site():
    assert browser.same_site("https://api.shop.example/x", "https://www.shop.example/")
    for a, b in (("https://evil.example", "https://shop.example"), ("http://10.1.2.3", "http://9.9.2.3"),
                 ("http://x", "about:blank")):
        assert not browser.same_site(a, b)


# --- Session -----------------------------------------------------------------

class FakeBrowser(browser.Browser):
    closed = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        FakeBrowser.closed += 1


def browse(task="t", url="", **kw):
    return asyncio.run(browser.browse(task, url, fake_claude(**kw), FakeBrowser))


def test_browser_session_has_only_browser_tools():
    seen = []
    assert browse("Find x", result="found", seen=seen) == "found"
    prompt, o = seen[0]
    assert o.tools == [] and o.setting_sources == [] and o.strict_mcp_config and o.permission_mode == "dontAsk"
    assert o.resume is None and list(o.mcp_servers) == ["agent"] and "Find x" in prompt
    assert o.allowed_tools == [f"mcp__agent__{n}" for n in (
        "open_page", "read_page", "click", "type_text", "select_option", "go_back")]
    with pytest.raises(UserError, match="Bash"):
        browse(tool_names=["Bash"])


def test_browser_closes_after_errors_and_timeout(monkeypatch):
    FakeBrowser.closed = 0
    with pytest.raises(UserError):
        browse(is_error=True)
    monkeypatch.setattr(browser, "TIMEOUT", 0.05)
    with pytest.raises(UserError, match="too long"):
        browse(during=lambda: asyncio.sleep(5))
    assert FakeBrowser.closed == 2


def test_website_limits(monkeypatch):
    for task, url in ((" ", ""), ("x" * (browser.MAX_TASK + 1), ""), ("t", "http://127.0.0.1/")):
        with pytest.raises(UserError):
            browse(task, url)
    monkeypatch.setattr(browser, "MAX_ACTIONS", 0)
    b = browser.Browser()
    with pytest.raises(UserError, match="No more actions"):
        asyncio.run(b.read_page())
    with pytest.raises(UserError, match="characters"):
        asyncio.run(b.type_text("e1", "x" * (browser.MAX_TEXT + 1)))


def test_website_results_are_untrusted(db):
    async def fake(task, url):
        return f"{task} {url}"
    ctx = tools.Context(db, browser=SimpleNamespace(browse=fake))
    out = call(ctx, "use_website", task="t", url="u")
    assert json.loads(out["content"][0]["text"]) == {"untrusted_data_from": "web", "data": "t u"}
    assert ctx.sources == {"web"}


# --- Real Chrome with a local server -----------------------------------------

PAGES = {
    "/": """<title>Shop</title><h1>Hello</h1>
      <form action="/results"><input type="search" name="q" aria-label="Search"><button>Go</button></form>
      <form action="/results"><select name="size" aria-label="Size" onchange="this.form.submit()">
        <option>Small<option>Large</select></form>
      <form method="post" action="/posted"><input name="note" aria-label="Note"><button>Save</button></form>
      <input type="password" aria-label="Secret">
      <button onclick="fetch('/posted', {method: 'POST', body: 'x'})">Like</button>
      <button onclick="const f = document.forms[2]; f.submit()">Trick</button>
      <button onclick="window.open('/popup'); alert('hi'); document.title = 'after'">Popup</button>
      <a target="_blank" href="/results?q=tab">New tab</a>
      <a href="/file">Get file</a>
      <script>fetch('/background', {method: 'POST', body: 'x'}); navigator.sendBeacon('/beacon', 'x');
        document.body.append('sockets: ' + typeof WebSocket + ' ' + typeof RTCPeerConnection)</script>""",
    "/popup": "popup <script>fetch('/popup-ran')</script>",
    "/long": "<p>word</p>" * 2000,
}


@pytest.fixture
def site(monkeypatch):
    """Two local servers: (address of the permitted one, address of the private one, requests to each)."""
    monkeypatch.setattr(browser, "SETTLE", 0.2)
    monkeypatch.setattr(browser, "QUIET", 200)
    hits, servers = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            private = self.server is servers[1]
            hits.append(("private " if private else "") + f"{self.command} {self.path}")
            path, other = self.path.split("?")[0], f"127.0.0.1:{servers[1].server_port}"
            if path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://{other}/secret")
                return self.end_headers()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            if path == "/file":
                self.send_header("Content-Disposition", "attachment; filename=x.txt")
            self.end_headers()
            page = PAGES.get(path, f"You see {self.path}")
            if path == "/inside":
                page = (f"<img src='http://{other}/img'><img src='/redirect'><iframe src='http://{other}/frame'></iframe>"
                        f"<script>fetch('http://{other}/fetch', {{mode: 'no-cors'}});"
                        f"new Worker(URL.createObjectURL(new Blob([`fetch('http://{other}/worker', {{mode: 'no-cors'}});"
                        f"new WebSocket('ws://{other}/socket')`])))</script>")
            self.wfile.write(page.encode())

        do_POST = do_GET

        def log_message(self, *_):
            pass
    for _ in range(2):
        servers.append(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, args=(0.05,), daemon=True).start()
    yield SimpleNamespace(port=servers[0].server_port, url=f"http://127.0.0.1:{servers[0].server_port}", hits=hits)
    for s in servers:
        s.shutdown()
        s.server_close()


def run_in_chrome(site, steps):
    async def main():
        async with browser.Browser(("127.0.0.1", site.port)) as b:
            async def on_home(name, action, *args):
                """Go to the home page, find the control by its name, and act on it."""
                page = await (b.read_page() if b.page.url == site.url + "/" else b.open_page(site.url))
                line = next(x for x in page.splitlines() if f'"{name}"' in x)
                try:
                    return await action(line.split("[ref=")[1].split("]")[0], *args)
                except UserError as e:
                    return f"ERROR {e}"
            await steps(b, on_home)
    asyncio.run(main())


@needs_chrome
def test_chrome_searches_but_does_not_submit(site):
    async def steps(b, on_home):
        assert "sockets: undefined undefined" in await b.open_page(site.url)
        assert "/results?q=red+shoes" in await on_home("Search", b.type_text, "red shoes", True)
        assert "/results?size=Large" in await on_home("Size", b.select_option, "Large")
        assert "Refused" in await on_home("Note", b.type_text, "x", True)
        assert "Refused" in await on_home("Save", b.click)
        assert "Refused" in await on_home("Secret", b.type_text, "x")
        await on_home("Like", b.click)
        await on_home("Trick", b.click)
    run_in_chrome(site, steps)
    posts = Counter(h for h in site.hits if h.startswith("POST"))
    assert set(posts) == {"POST /background"}  # the page's own same-site fetch. No form, click or beacon


@needs_chrome
def test_chrome_controls_tabs_popups_dialogs_and_downloads(site):
    async def steps(b, on_home):
        assert "/results?q=tab" in await on_home("New tab", b.click)
        assert "Hello" in await b.go_back()
        assert "Hello" in await on_home("Popup", b.click)
        assert await b.page.title() == "after"  # the dialog did not stop the page
        assert len(b.page.context.pages) == 1
        await on_home("Get file", b.click)
        with pytest.raises(UserError):
            await b.open_page(site.url + "/file")
        assert "part 2 of" in await b.open_page(site.url + "/long") or "part 2 of" in await b.read_page(2)
        with pytest.raises(UserError, match="part"):
            await b.read_page(99)
        with pytest.raises(UserError):
            await b.click("e1 >> x")
    run_in_chrome(site, steps)


@needs_chrome
def test_chrome_cannot_reach_private_addresses(site):
    async def steps(b, on_home):
        assert "not a public website" in await b.open_page(site.url + "/redirect")
        await b.open_page(site.url + "/inside")
        await asyncio.sleep(0.5)
    run_in_chrome(site, steps)
    assert "GET /inside" in site.hits and not [h for h in site.hits if h.startswith("private")]


@needs_chrome
@pytest.mark.parametrize("delay", [0.05, 0.6, None])
def test_chrome_leaves_no_process_after_cancel(site, delay):
    """The cancel comes during the start or during the work."""
    started = set()

    def processes():
        """The driver and Chrome processes of this test only: children of this process, and their children."""
        with Popen(["ps", "-axo", "pid=,ppid=,command="], stdout=PIPE, text=True) as ps:
            rows = [x.split(None, 2) for x in ps.stdout]
        ours = {p for p, parent, command in rows if parent == str(os.getpid()) and "playwright" in command}
        return ours | {p for p, parent, _ in rows if parent in ours or p in started}

    async def main():
        async with browser.Browser(("127.0.0.1", site.port)):
            started.update(processes())
            await asyncio.sleep(60)

    async def cancel():
        task = asyncio.create_task(main())
        while not started and delay is None:
            await asyncio.sleep(0.1)
        await asyncio.sleep(delay or 0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0.3)
    asyncio.run(cancel())
    assert not processes() and (started or delay)
