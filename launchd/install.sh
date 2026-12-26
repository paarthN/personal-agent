#!/bin/sh
# Start one part at login: launchd/install.sh core   (or: bridge)
# To remove it: launchctl bootout gui/$(id -u)/local.personal-agent.core, then delete the plist.
set -eu
part="${1:-}"
case "$part" in core|bridge) ;; *) echo "Use: $0 core|bridge" >&2; exit 1 ;; esac
root="$(cd "$(dirname "$0")/.." && pwd)"
plist="$HOME/Library/LaunchAgents/local.personal-agent.$part.plist"
mkdir -p "$HOME/Library/LaunchAgents"
mkdir -p -m 700 "$HOME/.agent" "$HOME/.agent/logs"
sed -e "s|__PART__|$part|g" -e "s|__ROOT__|$root|g" -e "s|__HOME__|$HOME|g" "$root/launchd/agent.plist" > "$plist"
plutil -lint "$plist"
launchctl bootout "gui/$(id -u)/local.personal-agent.$part" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "$part runs now and at each login. Log: $HOME/.agent/logs/$part.log"
