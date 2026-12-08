#!/usr/bin/env bash
# Replace the bot token in .env (after /revoke in BotFather) and restart the bot.
set -euo pipefail
cd /opt/aminzare-bot-main
while true; do
  read -r -p "PASTE THE NEW BOT TOKEN HERE, then press Enter: " T
  T="$(echo "$T" | tr -d '[:space:]')"
  if curl -fs "https://api.telegram.org/bot${T}/getMe" | grep -q '"ok":true'; then
    echo "OK - token is valid."
    break
  fi
  echo "WRONG token, try again."
done
umask 077
sed -i "s|^BOT_TOKEN=.*|BOT_TOKEN=${T}|" .env
unset T
docker compose up -d --force-recreate
clear
echo "DONE - bot restarted with the new token."
