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
function text(x) { var v = ObjC.unwrap(x); return v === undefined || v === null ? '' : String(v); }
"""

LIST = OPEN + """
function run(argv) {
  return JSON.stringify(find(openStore(), argv[0], argv[1]).map(function (e) {
    return {id: text(e.eventIdentifier), start: Number(e.startDate.timeIntervalSince1970),
      end: Number(e.endDate.timeIntervalSince1970), all_day: Boolean(e.isAllDay),
      title: text(e.title), location: text(e.location), calendar: text(e.calendar.title),
      has_guests: Boolean(e.hasAttendees)};
  }));
}
"""


def when(text: str) -> datetime:
    """Read an ISO date and time. No zone means the zone of this Mac."""
    try:
        return datetime.fromisoformat(text).astimezone()
    except (ValueError, OverflowError):
        raise UserError("Write dates as YYYY-MM-DDTHH:MM.")


def events(start: str, end: str) -> list[dict]:
    a, b = when(start), when(end)
    if not a < b <= a + timedelta(days=366):
        raise UserError("The end must be after the start, by one year at most.")
    rows = json.loads(osascript(LIST, str(a.timestamp()), str(b.timestamp()), js=True))
    rows.sort(key=lambda e: e["start"])
    for e in rows:
        # Dates of a repeated event share one id. The start time makes it unique.
        e["id"] = f"{e['id']}@{int(e['start'])}"
        for k in ("start", "end"):
            e[k] = datetime.fromtimestamp(e[k]).astimezone().strftime("%a %Y-%m-%dT%H:%M%z")
    return rows
