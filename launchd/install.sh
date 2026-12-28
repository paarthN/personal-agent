#!/bin/sh
# Start one part at login: launchd/install.sh core   (or: bridge)
# Give the agent its own iMessage account: launchd/install.sh sender   (see docs/SETUP.md)
# To remove it: launchctl bootout gui/$(id -u)/local.personal-agent.core, then delete the plist.
set -eu
part="${1:-}"
case "$part" in core|bridge|sender) ;; *) echo "Use: $0 core|bridge|sender" >&2; exit 1 ;; esac
root="$(cd "$(dirname "$0")/.." && pwd)"
if [ "$part" = sender ]; then
  mkdir -p -m 755 /Users/Shared/personal-agent
  install -m 644 "$root/launchd/sender.py" /Users/Shared/personal-agent/sender.py
  echo "Now sign in as the agent's Mac user and run this there, with your own number or Apple ID:"
  echo "  python3 /Users/Shared/personal-agent/sender.py install +15550100"
  exit
fi
plist="$HOME/Library/LaunchAgents/local.personal-agent.$part.plist"
mkdir -p "$HOME/Library/LaunchAgents"
mkdir -p -m 700 "$HOME/.agent" "$HOME/.agent/logs"
sed -e "s|__PART__|$part|g" -e "s|__ROOT__|$root|g" -e "s|__HOME__|$HOME|g" "$root/launchd/agent.plist" > "$plist"
plutil -lint "$plist"
launchctl bootout "gui/$(id -u)/local.personal-agent.$part" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "$part runs now and at each login. Log: $HOME/.agent/logs/$part.log"
