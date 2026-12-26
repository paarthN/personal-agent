"""Look up people in the Contacts app. Read only."""
import json

from agent.osa import osascript
from agent.store import UserError

FIND = """
function run(argv) {
  var app = Application('Contacts'), out = [];
  var found = app.people.whose({name: {_contains: argv[0]}});
  var n = Math.min(found.length, 10);
  function values(list) { return list().map(function (x) { return {label: String(x.label() || ''), value: String(x.value())}; }); }
  for (var i = 0; i < n; i++) {
    var p = found[i];
    out.push({name: p.name(), organization: p.organization() || '', emails: values(p.emails), phones: values(p.phones),
      addresses: p.addresses().map(function (a) { return String(a.formattedAddress() || ''); })});
  }
  return JSON.stringify(out);
}
"""


def find(name: str) -> list[dict]:
    if not name.strip():
        raise UserError("Give a name.")
    return json.loads(osascript(FIND, name.strip(), js=True))
