#!/usr/bin/env bash
# Auto-update: pulls new bot code from GitHub and restarts the bot when bot/ changes.
#   bash update.sh install   -> installs itself as a cron job (every 15 minutes) and updates now
set -euo pipefail
REPO=amiiinzare94-star/aminzare-bot
DIR=/opt/aminzare-bot-main

if [ "${1:-}" = "install" ]; then
  cp "$0" /usr/local/bin/aminzare-update
  chmod +x /usr/local/bin/aminzare-update
  echo "*/15 * * * * root /usr/local/bin/aminzare-update >> /var/log/aminzare-update.log 2>&1" > /etc/cron.d/aminzare-update
  echo "OK - auto-update installed (every 15 minutes)."
fi

# latest commit that touched the bot code (daily post files in inbox/ don't trigger a restart)
SHA=$(curl -fs "https://api.github.com/repos/$REPO/commits?path=bot&per_page=1" | grep -m1 '"sha"' | cut -d'"' -f4 || true)
[ -n "$SHA" ] || { echo "$(date) could not reach GitHub"; exit 0; }
if [ "${1:-}" != "install" ] && [ "$(cat "$DIR/.deployed" 2>/dev/null)" = "$SHA" ]; then
  exit 0
fi

TMP=$(mktemp -d)
curl -fsL "https://github.com/$REPO/archive/refs/heads/main.tar.gz" | tar xz -C "$TMP"
cp -r "$TMP"/aminzare-bot-main/. "$DIR"/      # .env and data/ are not in the archive, so they are kept
rm -rf "$TMP"
cd "$DIR"
docker compose up -d --build
echo "$SHA" > .deployed
echo "$(date) updated to $SHA"
