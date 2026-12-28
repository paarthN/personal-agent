"""Calendar through EventKit. EventKit also gives each date of a repeated event."""
import json
from datetime import datetime, timedelta

from agent.osa import osascript
from agent.store import UserError

OPEN = """
ObjC.import('EventKit');
function openStore() {
  var store = $.EKEventStore.alloc.init;
  if (Number($.EKEventStore.authorizationStatusForEntityType(0)) === 0) {
    var done = false;
    store.requestFullAccessToEventsWithCompletion(function (ok, err) { done = true; });
    for (var i = 0; i < 450 && !done; i++)
      $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1));
    store = $.EKEventStore.alloc.init;
  }
  if (Number($.EKEventStore.authorizationStatusForEntityType(0)) !== 3)
    throw new Error('NO_CALENDAR_ACCESS');
  return store;
}
function day(s) { return $.NSDate.dateWithTimeIntervalSince1970(Number(s)); }
function find(store, a, b) {
  var p = store.predicateForEventsWithStartDateEndDateCalendars(day(a), day(b), $());
  var found = store.eventsMatchingPredicate(p), out = [];
  for (var i = 0; i < Number(found.count); i++) out.push(found.objectAtIndex(i));
  return out;
}
function guests(e) {
  var out = [], all = e.hasAttendees ? e.attendees : null;
  for (var i = 0; all && i < Math.min(10, Number(all.count)); i++) {
    var p = all.objectAtIndex(i);
    if (!p.isCurrentUser) out.push(text(p.name) + '|' + text(p.URL.absoluteString).replace(/^mailto:/i, ''));
  }
  return out;
}
function text(x) { var v = ObjC.unwrap(x); return v === undefined || v === null ? '' : String(v); }
"""

LIST = OPEN + """
function run(argv) {
  return JSON.stringify(find(openStore(), argv[0], argv[1]).map(function (e) {
    return {id: text(e.eventIdentifier), start: Number(e.startDate.timeIntervalSince1970),
      end: Number(e.endDate.timeIntervalSince1970), all_day: Boolean(e.isAllDay),
      title: text(e.title), location: text(e.location), calendar: text(e.calendar.title),
      has_guests: Boolean(e.hasAttendees), guests: guests(e)};
  }));
}
"""

SAVE = """
function save(store, e, v) {
  e.title = v[0]; e.startDate = day(v[1]); e.endDate = day(v[2]); e.location = v[3];
  if (!store.saveEventSpanCommitError(e, 0, true, $())) throw new Error('Calendar did not save the event.');
}
"""

CREATE = OPEN + SAVE + """
function run(argv) {
  var store = openStore(), e = $.EKEvent.eventWithEventStore(store);
  e.calendar = store.defaultCalendarForNewEvents;
  if (argv[4] !== '') {
    var cals = store.calendarsForEntityType(0), found = null;
    for (var i = 0; i < Number(cals.count); i++)
      if (text(cals.objectAtIndex(i).title) === argv[4]) found = cals.objectAtIndex(i);
    if (!found) throw new Error('There is no calendar with this name.');
    e.calendar = found;
  }
  save(store, e, argv);
}
"""

# Change one date only (span 0). Fail if the event is not the same as in the request.
EDIT = OPEN + SAVE + """
function run(argv) {
  var store = openStore(), id = argv[4], old = argv.slice(5);
  var e = find(store, Number(old[1]) - 1, Number(old[2]) + 1).filter(function (x) {
    return text(x.eventIdentifier) === id && Number(x.startDate.timeIntervalSince1970) === Number(old[1]);
  })[0];
  if (!e || text(e.title) !== old[0] || text(e.location) !== old[3]
      || Number(e.endDate.timeIntervalSince1970) !== Number(old[2]))
    throw new Error('The event changed after the request.');
  if (Boolean(e.hasAttendees)) throw new Error('The event has guests.');
  save(store, e, argv);
}
"""


def when(text: str) -> datetime:
    """Read an ISO date and time. No zone means the zone of this Mac."""
    try:
        return datetime.fromisoformat(text).astimezone()
    except (ValueError, OverflowError):
        raise UserError("Write dates as YYYY-MM-DDTHH:MM.")


def clock(t: datetime) -> str:
    return f"{t:%-I:%M %p}".replace(":00 ", " ")


def day(t: datetime, now: datetime) -> str:
    """The day as a person says it. Empty: today."""
    days = (t.date() - now.astimezone().date()).days
    return "" if days == 0 else "tomorrow" if days == 1 else f"{t:%A}" if 1 < days < 7 else f"{t:%b %-d}"


def say(t: datetime, now: datetime) -> str:
    return f"{day(t, now)} at {clock(t)}".strip()


def events(start: str, end: str) -> list[dict]:
    a, b = when(start), when(end)
    if not a < b <= a + timedelta(days=366):
        raise UserError("The end must be after the start, by one year at most.")
    rows = json.loads(osascript(LIST, str(a.timestamp()), str(b.timestamp()), js=True))
    rows.sort(key=lambda e: e["start"])
    for e in rows:
        # Dates of a repeated event share one id. The start time makes it unique.
        e["id"] = f"{e['id']}@{int(e['start'])}"
        e["weekday"] = f"{datetime.fromtimestamp(e['start']):%A}"
        for k in ("start", "end"):
            e[k] = datetime.fromtimestamp(e[k]).astimezone().isoformat()
    return rows


def get(event_id: str) -> dict:
    """Find one event by the id from events()."""
    _, _, start = event_id.rpartition("@")
    if not start.isdecimal() or len(start) > 11:
        raise UserError("The event id is not valid.")
    day = datetime.fromtimestamp(int(start)).astimezone()
    for e in events((day - timedelta(minutes=1)).isoformat(), (day + timedelta(minutes=1)).isoformat()):
        if e["id"] == event_id:
            return e
    raise UserError("There is no such event.")


def _values(event: dict) -> list[str]:
    return [event["title"], str(int(when(event["start"]).timestamp())),
            str(int(when(event["end"]).timestamp())), event["location"]]


def create(event: dict) -> None:
    osascript(CREATE, *_values(event), event["calendar"], js=True)


def edit(event_id: str, old: dict, new: dict) -> None:
    osascript(EDIT, *_values(new), event_id.rpartition("@")[0], *_values(old), js=True)
