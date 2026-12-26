"""Travel times from Apple Maps. No key and no account."""
import json

from agent.osa import osascript
from agent.store import UserError

MODES = {"drive": 1, "walk": 2, "transit": 4}

ETA = """
ObjC.import('MapKit');
function wait(test) {
  for (var i = 0; i < 200 && !test(); i++)
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1));
}
function place(name) {
  var r = $.MKLocalSearchRequest.alloc.init, out = null, done = false;
  r.naturalLanguageQuery = name;
  $.MKLocalSearch.alloc.initWithRequest(r).startWithCompletionHandler(function (x, e) {
    if (!x.isNil() && Number(x.mapItems.count) > 0) out = x.mapItems.objectAtIndex(0);
    done = true;
  });
  wait(function () { return done; });
  if (!out) throw new Error('NO_PLACE');
  return out;
}
function text(x) { var v = ObjC.unwrap(x); return v === undefined || v === null ? '' : String(v); }
function run(argv) {
  var a = place(argv[0]), b = place(argv[1]), r = $.MKDirectionsRequest.alloc.init, out = null, done = false;
  r.source = a; r.destination = b; r.transportType = Number(argv[2]);
  $.MKDirections.alloc.initWithRequest(r).calculateETAWithCompletionHandler(function (x, e) {
    if (!x.isNil()) out = {minutes: Math.ceil(Number(x.expectedTravelTime) / 60), km: Math.round(Number(x.distance) / 100) / 10};
    done = true;
  });
  wait(function () { return done; });
  if (!out) throw new Error('NO_ROUTE');
  out.from = text(a.name); out.to = text(b.name); out.address = text(b.placemark.title);
  return JSON.stringify(out);
}
"""


def travel(origin: str, destination: str, mode: str = "drive") -> dict:
    """The time if I leave now."""
    if mode not in MODES:
        raise UserError(f"The mode is one of: {', '.join(MODES)}.")
    if not origin.strip() or not destination.strip() or len(origin) + len(destination) > 500:
        raise UserError("Give a start and a destination.")
    try:
        return json.loads(osascript(ETA, origin, destination, str(MODES[mode]), js=True))
    except UserError as e:
        if "NO_PLACE" in str(e):
            raise UserError("Apple Maps does not find one of these places. Give a full address.")
        if "NO_ROUTE" in str(e):
            raise UserError("Apple Maps does not find a route.")
        raise
