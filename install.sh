#!/usr/bin/env bash
# One-step installer for Amin Zare's Telegram bot (Ubuntu/Debian, run as root or with sudo).
set -euo pipefail
cd "$(dirname "$0")"

echo "== AminZare bot installer =="

command -v curl >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq curl)
if ! command -v docker >/dev/null 2>&1; then
  echo "-> Installing Docker..."
  curl -fsSL https://get.docker.com | sh
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose not found. Update Docker and run again." >&2
  exit 1
fi

if [ -f .env ]; then
  echo "-> .env already exists, using it. (To reconfigure: rm .env and run again)"
else
  echo
  while true; do
    read -r -p "PASTE THE BOT TOKEN HERE, then press Enter: " BOT_TOKEN
    BOT_TOKEN="$(echo "$BOT_TOKEN" | tr -d '[:space:]')"
    if curl -fs "https://api.telegram.org/bot${BOT_TOKEN}/getMe" | grep -q '"ok":true'; then
      echo "OK - token is valid."
      break
    fi
    echo "WRONG token, try again."
  done
  ADMIN_ID=5957156857
  CHANNEL_ID=@AminZare_Ai
  GITHUB_REPO=amiiinzare94-star/aminzare-bot
  GITHUB_TOKEN=""
  umask 077
  sed -e "s|^BOT_TOKEN=.*|BOT_TOKEN=${BOT_TOKEN}|" \
      -e "s|^ADMIN_ID=.*|ADMIN_ID=${ADMIN_ID}|" \
      -e "s|^CHANNEL_ID=.*|CHANNEL_ID=${CHANNEL_ID}|" \
      -e "s|^GITHUB_REPO=.*|GITHUB_REPO=${GITHUB_REPO}|" \
      -e "s|^GITHUB_TOKEN=.*|GITHUB_TOKEN=${GITHUB_TOKEN}|" \
      .env.example > .env
  chmod 600 .env
fi

mkdir -p data
echo "-> Building and starting the bot..."
docker compose up -d --build
sleep 8
docker compose logs --tail 20
echo
echo "If you see \"bot ready\" above, the bot is running. ALL DONE."
