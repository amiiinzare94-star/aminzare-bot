"""Settings read from environment variables (.env)."""
import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo


def _slots(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


@dataclass
class Config:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    admin_id: int = int(os.getenv("ADMIN_ID", "0") or 0)
    channel: str = os.getenv("CHANNEL_ID", "@AminZare_Ai")
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo(os.getenv("TZ_NAME", "Asia/Tehran")))
    slots: list[str] = field(default_factory=lambda: _slots(os.getenv("POST_SLOTS", "09:00,13:00,18:00,21:00")))
    draft_time: str = os.getenv("DRAFT_TIME", "08:30")
    db_path: str = os.getenv("DB_PATH", "/data/bot.db")
    knowledge_path: str = os.getenv("KNOWLEDGE_PATH", "knowledge.yaml")
    # Optional AI. Leave LLM_API_KEY empty to run without any AI API.
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    llm_model: str = os.getenv("LLM_MODEL", "anthropic/claude-sonnet-4.5")
    news_feeds: list[str] = field(default_factory=lambda: _slots(os.getenv(
        "NEWS_FEEDS",
        "https://techcrunch.com/category/artificial-intelligence/feed/,"
        "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml,"
        "https://the-decoder.com/feed/,"
        "https://venturebeat.com/category/ai/feed/",
    )))

    # GitHub inbox: Claude writes the day's posts as JSON files into this private repo folder
    github_repo: str = os.getenv("GITHUB_REPO", "")          # e.g. aminzare/aminzare-bot
    github_token: str = os.getenv("GITHUB_TOKEN", "")        # fine-grained, read-only "Contents"
    github_path: str = os.getenv("GITHUB_INBOX_PATH", "inbox")
    github_poll_min: int = int(os.getenv("GITHUB_POLL_MINUTES", "10") or 10)

    @property
    def inbox_enabled(self) -> bool:
        return bool(self.github_repo)  # public repo needs no token

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key)


cfg = Config()
