"""Canvas (university courses). Read only: it sends only GET requests, with my access token."""
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from agent import store
from agent.calendars import when
from agent.store import UserError


def on() -> bool:
    return (store.home() / "canvas_token").exists()


def _get(path: str, **query) -> list:
    if not on():
        raise UserError("Canvas is not connected. In Canvas, open Account > Settings > New Access Token, and put the token "
                        "in ~/.agent/canvas_token.")
    token = (store.home() / "canvas_token").read_text().strip()
    host = store.home() / "canvas_host"
    if not host.exists():
        raise UserError("Put the address of your Canvas site, such as canvas.example.edu, in ~/.agent/canvas_host.")
    host = host.read_text().strip()
    request = urllib.request.Request(f"https://{host}/api/v1/{path}?{urllib.parse.urlencode(query, doseq=True)}")
    # Not in a redirect: the token must go to this host only.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            return json.loads(r.read(5_000_000))
    except urllib.error.HTTPError as e:
        raise UserError("Canvas does not accept the token. Make a new one." if e.code == 401 else f"Canvas gave error {e.code}.")
    except (OSError, ValueError):
        raise UserError("Canvas did not answer.")


def _courses() -> list[dict]:
    return [c for c in _get("courses", enrollment_state="active", per_page=50, **{"include[]": "total_scores"}) if c.get("name")]


def assignments(now: datetime, days: int = 14) -> list[dict]:
    rows = _get("planner/items", start_date=f"{now - timedelta(days=3):%Y-%m-%d}",
                end_date=f"{now + timedelta(days=min(days, 120)):%Y-%m-%d}", per_page=100)
    out = []
    for r in rows:
        item, done = r.get("plannable") or {}, r.get("submissions") or {}
        due = item.get("due_at") or r.get("plannable_date")
        if r.get("plannable_type") in ("announcement", "calendar_event", "planner_note") or not due:
            continue
        out.append({"course": r.get("context_name", ""), "title": item.get("title", ""), "type": r.get("plannable_type"),
                    "due": f"{when(due.replace('Z', '+00:00')):%Y-%m-%dT%H:%M}", "points": item.get("points_possible"),
                    "submitted": bool(isinstance(done, dict) and (done.get("submitted") or done.get("excused")))})
    return sorted(out, key=lambda a: a["due"])


def announcements(now: datetime) -> list[dict]:
    if not (courses := _courses()):
        return []
    rows = _get("announcements", start_date=f"{now - timedelta(days=14):%Y-%m-%d}", end_date=f"{now + timedelta(days=1):%Y-%m-%d}",
                per_page=20, **{"context_codes[]": [f"course_{c['id']}" for c in courses]})
    names = {f"course_{c['id']}": c["name"] for c in courses}
    return [{"course": names.get(r.get("context_code"), ""), "title": r.get("title", ""), "date": r.get("posted_at", ""),
             "text": " ".join(html.unescape(re.sub(r"<[^>]*>", " ", r.get("message") or "")).split())[:2000]} for r in rows]


def grades() -> list[dict]:
    return [{"course": c["name"], **{k: e.get(f"computed_current_{k}") for e in c.get("enrollments", [])[:1]
                                     for k in ("score", "grade")}} for c in _courses()]
