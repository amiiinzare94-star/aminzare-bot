#!/usr/bin/env bash
# One-step installer for Amin Zare's Telegram bot (Ubuntu/Debian, run as root or with sudo).
set -euo pipefail
cd "$(dirname "$0")"

echo "== نصب ربات امین زارع =="

command -v curl >/dev/null 2>&1 || (apt-get update -qq && apt-get install -y -qq curl)
if ! command -v docker >/dev/null 2>&1; then
  echo "-> نصب Docker..."
  curl -fsSL https://get.docker.com | sh
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose پیدا نشد. Docker را به‌روز کنید و دوباره اجرا کنید." >&2
  exit 1
fi

if [ -f .env ]; then
  echo "-> فایل .env از قبل هست؛ همان استفاده می‌شود. (برای تنظیم دوباره: rm .env و اجرای دوباره)"
else
  echo
  while true; do
    read -r -p "توکن ربات را از BotFather پیست یا تایپ کن و Enter بزن: " BOT_TOKEN
    BOT_TOKEN="$(echo "$BOT_TOKEN" | tr -d '[:space:]')"
    if curl -fs "https://api.telegram.org/bot${BOT_TOKEN}/getMe" | grep -q '"ok":true'; then
      echo "✅ توکن درست است."
      break
    fi
    echo "❌ این توکن درست نیست. دوباره امتحان کن."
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
echo "-> ساخت و اجرای ربات..."
docker compose up -d --build
sleep 8
docker compose logs --tail 20
echo
echo "اگر بالا «bot ready» را می‌بینی، ربات روشن است. حالا به ربات در تلگرام /start بده."
