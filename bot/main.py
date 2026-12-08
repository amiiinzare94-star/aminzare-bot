"""Amin Zare's Telegram assistant bot.

Admin side (Amin, in a private chat with the bot):
  * Send any text / photo / video  -> becomes a draft post with buttons to schedule, edit, attach media, delete.
  * Every customer message arrives as a card with a draft reply and quick-reply buttons. Nothing goes to a
    customer until Amin taps a button or replies to the card.
  * /queue /stats /drafts /reload /cancel /help

Customer side:
  * /start menu: free gift (requires channel membership), products, order, channel link, personal referral link.
  * Messages are stored as tickets and forwarded to Amin.
"""
import html
import json
import logging
import re
import time
from datetime import datetime, time as dtime, timedelta

import yaml
from telegram import (InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, InputMediaPhoto, InputMediaVideo,
                      LinkPreviewOptions, Message, Update)
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
                          filters)

from .config import cfg
from .db import DB
from .llm import LLM, extract_json, fetch_news
from . import inbox, prompts

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("aminbot")

db = DB(cfg.db_path)
llm = LLM(cfg.llm_api_key, cfg.llm_base_url, cfg.llm_model) if cfg.llm_enabled else None
FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
SPLIT_RE = re.compile(r"^\s*(?:-{3,}|—{2,}|➖{3,})\s*$", re.M)
ACK_COOLDOWN = 600  # seconds between automatic "got it" replies to the same customer


def fa(x) -> str:
    return str(x).translate(FA)


def load_kb() -> dict:
    with open(cfg.knowledge_path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


KB = load_kb()


async def refresh_kb() -> bool:
    """Pull knowledge.yaml from the GitHub repo so prices/answers can change without touching the server."""
    global KB
    if not cfg.inbox_enabled:
        return False
    try:
        text = await inbox.read_text(cfg.github_repo, cfg.github_token, "knowledge.yaml")
        data = yaml.safe_load(text) or {}
        if not isinstance(data, dict) or "products" not in data:
            return False
        KB = data
        try:
            with open(cfg.knowledge_path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass
        return True
    except Exception as e:
        log.warning("knowledge refresh failed: %s", e)
        return False


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == cfg.admin_id)


def strip_tags(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


async def send_text(bot, chat_id, text: str, **kw) -> Message:
    """Send as Telegram HTML; fall back to plain text if the markup is invalid."""
    try:
        no_preview = kw.pop("no_preview", False)
        return await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML,
                                      link_preview_options=LinkPreviewOptions(is_disabled=no_preview), **kw)
    except BadRequest as e:
        if "parse" not in str(e).lower() and "entit" not in str(e).lower():
            raise
        return await bot.send_message(chat_id, strip_tags(text), **kw)


async def send_media(bot, chat_id, row, caption: str, **kw) -> Message:
    fn = bot.send_photo if row["photo_id"] else bot.send_video
    media = row["photo_id"] or row["video_id"]
    try:
        return await fn(chat_id, media, caption=caption, parse_mode=ParseMode.HTML, **kw)
    except BadRequest as e:
        if "parse" not in str(e).lower() and "entit" not in str(e).lower():
            raise
        return await fn(chat_id, media, caption=strip_tags(caption), **kw)


def admin_state(ctx) -> dict:
    return ctx.application.bot_data.setdefault("admin_state", {})


def slot_dt(slot: str) -> datetime:
    h, m = map(int, slot.split(":"))
    now = datetime.now(cfg.tz)
    dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return dt if dt > now + timedelta(minutes=1) else dt + timedelta(days=1)


def when_label(ts: int) -> str:
    dt = datetime.fromtimestamp(ts, cfg.tz)
    day = "امروز" if dt.date() == datetime.now(cfg.tz).date() else "فردا" if (
        dt.date() - datetime.now(cfg.tz).date()).days == 1 else dt.strftime("%m/%d")
    return f"{day} ساعت {fa(dt.strftime('%H:%M'))}"


# ======================================================================
# Posts: draft -> approved (scheduled) -> published
# ======================================================================

def post_keyboard(row) -> Kb:
    pid = row["id"]
    if row["status"] == "approved":
        return Kb([[Btn(f"✅ زمان‌بندی: {when_label(row['publish_at'])}", callback_data="noop")],
                   [Btn("🚀 همین الان", callback_data=f"p:now:{pid}"),
                    Btn("↩️ لغو زمان‌بندی", callback_data=f"p:unsched:{pid}")]])
    if row["status"] == "published":
        return Kb([[Btn("📢 منتشر شد", callback_data="noop")]])
    if row["status"] == "rejected":
        return Kb([[Btn("🗑 حذف شد", callback_data="noop")]])
    rows = [[Btn(f"⏰ {fa(s)}", callback_data=f"p:at:{pid}:{s}") for s in cfg.slots],
            [Btn("🚀 همین الان", callback_data=f"p:now:{pid}"),
             Btn("✏️ ویرایش متن", callback_data=f"p:edit:{pid}"),
             Btn("🖼 عکس/ویدیو", callback_data=f"p:media:{pid}")]]
    last = [Btn("🗑 حذف", callback_data=f"p:del:{pid}")]
    if llm:
        last.insert(0, Btn("🤖 بازنویسی با AI", callback_data=f"p:ai:{pid}"))
    rows.append(last)
    return Kb(rows)


async def show_post(ctx, pid: int, header: str = ""):
    """(Re)send the post preview to Amin with its buttons; disable the previous preview's buttons."""
    row = db.post(pid)
    if row["admin_msg_id"]:
        try:
            await ctx.bot.edit_message_reply_markup(cfg.admin_id, row["admin_msg_id"], reply_markup=None)
        except BadRequest:
            pass
    head = f"<b>پیش‌نویس #{fa(pid)}</b>" + (f" · {header}" if header else "")
    if row["note"]:
        head += f"\n📌 {html.escape(row['note'])}"
    await send_text(ctx.bot, cfg.admin_id, head)
    kb = post_keyboard(row)
    if row["photo_id"] or row["video_id"]:
        msg = await send_media(ctx.bot, cfg.admin_id, row, row["text"][:1024], reply_markup=kb)
    else:
        msg = await send_text(ctx.bot, cfg.admin_id, row["text"] or "(بدون متن)", reply_markup=kb)
    db.update_post(pid, admin_msg_id=msg.message_id)


async def refresh_buttons(ctx, pid: int):
    row = db.post(pid)
    if row["admin_msg_id"]:
        try:
            await ctx.bot.edit_message_reply_markup(cfg.admin_id, row["admin_msg_id"], reply_markup=post_keyboard(row))
        except BadRequest:
            pass


def schedule(ctx, pid: int, when: datetime):
    unschedule(ctx, pid)
    ctx.job_queue.run_once(job_publish, when=when, data=pid, name=f"post-{pid}")


def unschedule(ctx, pid: int):
    for j in ctx.job_queue.get_jobs_by_name(f"post-{pid}"):
        j.schedule_removal()


async def publish(ctx, pid: int):
    row = db.post(pid)
    if not row or row["status"] == "published":
        return
    text = row["text"]
    if row["photo_id"] or row["video_id"]:
        if len(strip_tags(text)) <= 1024:
            msg = await send_media(ctx.bot, cfg.channel, row, text)
        else:
            await send_media(ctx.bot, cfg.channel, row, "")
            msg = await send_text(ctx.bot, cfg.channel, text)
    else:
        msg = await send_text(ctx.bot, cfg.channel, text)
    db.update_post(pid, status="published", channel_msg_id=msg.message_id, publish_at=int(time.time()))
    await refresh_buttons(ctx, pid)
    link = f"https://t.me/{cfg.channel.lstrip('@')}/{msg.message_id}" if cfg.channel.startswith("@") else ""
    await send_text(ctx.bot, cfg.admin_id, f"📢 پست #{fa(pid)} منتشر شد. {link}", no_preview=True)


async def job_publish(ctx: ContextTypes.DEFAULT_TYPE):
    pid = ctx.job.data
    try:
        await publish(ctx, pid)
    except Exception as e:  # keep the bot alive and tell Amin
        log.exception("publish failed")
        await send_text(ctx.bot, cfg.admin_id, f"⚠️ انتشار پست #{fa(pid)} ناموفق بود: {html.escape(str(e))}")


async def on_post_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin(update):
        return await q.answer()
    _, action, pid, *rest = q.data.split(":", 3)
    pid = int(pid)
    row = db.post(pid)
    if not row:
        return await q.answer("پیدا نشد")
    st = admin_state(ctx)
    if action == "at":
        when = slot_dt(rest[0])
        db.update_post(pid, status="approved", publish_at=int(when.timestamp()))
        schedule(ctx, pid, when)
        await q.answer("زمان‌بندی شد ✅")
        await refresh_buttons(ctx, pid)
    elif action == "now":
        unschedule(ctx, pid)
        await q.answer("در حال انتشار…")
        await publish(ctx, pid)
    elif action == "unsched":
        unschedule(ctx, pid)
        db.update_post(pid, status="draft", publish_at=None)
        await q.answer("برگشت به پیش‌نویس")
        await refresh_buttons(ctx, pid)
    elif action == "edit":
        st.clear(); st.update(kind="post_edit", id=pid)
        await q.answer()
        await send_text(ctx.bot, cfg.admin_id, f"✏️ متن جدید پست #{fa(pid)} رو بفرست. (/cancel برای لغو)")
    elif action == "media":
        st.clear(); st.update(kind="post_media", id=pid)
        await q.answer()
        await send_text(ctx.bot, cfg.admin_id, f"🖼 عکس یا ویدیوی پست #{fa(pid)} رو بفرست. (/cancel برای لغو)")
    elif action == "ai":
        st.clear(); st.update(kind="post_ai", id=pid)
        await q.answer()
        await send_text(ctx.bot, cfg.admin_id, "🤖 بگو چطور بازنویسی کنم؟ (مثلاً: کوتاه‌تر، با قلاب قوی‌تر)")
    elif action == "del":
        unschedule(ctx, pid)
        db.update_post(pid, status="rejected")
        await q.answer("حذف شد")
        await refresh_buttons(ctx, pid)


def split_posts(text: str) -> list[str]:
    parts = [p.strip() for p in SPLIT_RE.split(text)]
    return [p for p in parts if p]


# ======================================================================
# Admin messages
# ======================================================================

async def admin_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    st = admin_state(ctx)
    text_html = m.text_html if m.text else (m.caption_html or "")
    photo_id = m.photo[-1].file_id if m.photo else None
    video_id = m.video.file_id if m.video else None

    # 1) lead magnet file
    if m.document and "#leadmagnet" in (m.caption or ""):
        db.set("leadmagnet_file_id", m.document.file_id)
        return await m.reply_text("✅ فایل هدیه ذخیره شد. از این به بعد به اعضای جدید داده می‌شه.")

    # 1b) portfolio item
    if (photo_id or video_id) and "#portfolio" in (m.caption or ""):
        items = json.loads(db.get("portfolio", "[]"))
        cap = (m.caption or "").replace("#portfolio", "").strip()
        items.append({"t": "p" if photo_id else "v", "id": photo_id or video_id, "cap": cap})
        db.set("portfolio", json.dumps(items[-10:], ensure_ascii=False))
        return await m.reply_text(f"✅ به نمونه‌کارها اضافه شد ({len(items[-10:])} از حداکثر ۱۰). برای پاک کردن همه: /portfolio_clear")

    # 2) reply to a customer card -> goes straight to that customer
    if m.reply_to_message:
        t = db.ticket_by_admin_msg(m.reply_to_message.message_id)
        if t:
            return await answer_ticket(ctx, t["id"], copy_from=m)

    # 3) waiting for something
    kind = st.get("kind")
    if kind == "post_edit" and text_html:
        db.update_post(st["id"], text=text_html)
        pid = st["id"]; st.clear()
        return await show_post(ctx, pid, "ویرایش شد")
    if kind == "post_media" and (photo_id or video_id):
        db.update_post(st["id"], photo_id=photo_id, video_id=video_id)
        if text_html:
            db.update_post(st["id"], text=text_html)
        pid = st["id"]; st.clear()
        return await show_post(ctx, pid, "رسانه اضافه شد")
    if kind == "post_ai" and m.text and llm:
        pid = st["id"]; st.clear()
        await m.reply_text("🤖 در حال بازنویسی…")
        new = await llm.chat(prompts.CONTENT_SYSTEM, prompts.rewrite_user(db.post(pid)["text"], m.text))
        db.update_post(pid, text=new)
        return await show_post(ctx, pid, "بازنویسی شد")
    if kind == "set_card" and m.text:
        st.clear()
        db.set("payment_text", m.text.strip())
        return await send_text(ctx.bot, cfg.admin_id, "✅ اطلاعات پرداخت ذخیره شد. از این به بعد بعد از هر سفارش خودکار برای مشتری فرستاده می‌شه:\n\n"
                               + html.escape(m.text.strip()))
    if kind == "t_config" and m.text:
        tid = st["id"]; st.clear()
        return await send_config(ctx, tid, m.text.strip())
    if kind == "t_write":
        tid = st["id"]; st.clear()
        return await answer_ticket(ctx, tid, copy_from=m)

    # 4) anything else = new post draft(s)
    if photo_id or video_id:
        pid = db.add_post(text_html, photo_id=photo_id, video_id=video_id)
        return await show_post(ctx, pid)
    if text_html:
        # Claude's daily messages: "⏰ label" ➖➖➖ post ➖➖➖ "📌 note" -> label dropped, note kept with the post
        posts: list[list] = []
        for part in split_posts(text_html):
            plain = strip_tags(part).strip()
            if plain.startswith("⏰"):
                continue
            if plain.startswith("📌") and posts:
                posts[-1][1] = plain.lstrip("📌").strip()
                continue
            posts.append([part, None])
        for body, note in posts:
            pid = db.add_post(body, note=note)
            await show_post(ctx, pid)
        return
    await m.reply_text("این نوع پیام رو نمی‌تونم پست کنم. متن، عکس یا ویدیو بفرست.")


async def cmd_setcard(update: Update, ctx):
    st = admin_state(ctx); st.clear(); st["kind"] = "set_card"
    cur = db.get("payment_text")
    await send_text(ctx.bot, cfg.admin_id,
                    ("اطلاعات فعلی:\n" + html.escape(cur) + "\n\n" if cur else "")
                    + "💳 شماره کارت و نام صاحب کارت رو در یک پیام بفرست. مثلاً:\n<code>6037-xxxx-xxxx-xxxx\nبه نام ...</code>\n(/cancel برای لغو)")


def payment_message(total: str) -> str | None:
    card = db.get("payment_text")
    if not card:
        return None
    return (f"💳 لطفاً مبلغ <b>{html.escape(total)}</b> رو به این کارت واریز کن:\n\n"
            f"<code>{html.escape(card)}</code>\n\n"
            "📸 بعد از واریز، <b>عکس رسید</b> رو همین‌جا بفرست تا سرویست فعال بشه ✅")


async def cmd_portfolio_clear(update: Update, ctx):
    db.set("portfolio", "[]")
    await update.effective_message.reply_text("نمونه‌کارها پاک شد. عکس یا ویدیوی جدید رو با کپشن #portfolio بفرست.")


async def cmd_cancel(update: Update, ctx):
    admin_state(ctx).clear()
    await update.effective_message.reply_text("لغو شد.")


ADMIN_HELP = """<b>راهنمای مدیریت</b>

📝 <b>پست کانال:</b> هر متن، عکس یا ویدیویی که اینجا بفرستی پیش‌نویس می‌شه. با دکمه‌ی ساعت زمان‌بندی کن؛ سر ساعت خودکار در کانال منتشر می‌شه.
چند پست در یک پیام؟ بینشون یک خط <code>---</code> بذار.

💬 <b>مشتری‌ها:</b> هر پیام مشتری اینجا میاد. با دکمه‌های جواب آماده، یا با <b>ریپلای</b> روی کارت مشتری جواب بده. هیچ جوابی بدون تأیید تو ارسال نمی‌شه.

🎁 <b>فایل هدیه:</b> PDF رو با کپشن <code>#leadmagnet</code> بفرست.

🖼 <b>نمونه‌کار:</b> عکس یا ویدیو رو با کپشن <code>#portfolio</code> بفرست (حداکثر ۱۰ تا). /portfolio_clear برای پاک کردن.

💳 <b>کارت بانکی:</b> با /setcard شماره کارت رو ثبت کن؛ بعد از هر سفارش VPN خودکار برای مشتری فرستاده می‌شه.

/queue صف پست‌ها · /stats آمار و فروش · /backup نسخه‌ی پشتیبان · /reload بارگذاری دوباره‌ی knowledge.yaml · /cancel لغو"""


async def cmd_help(update: Update, ctx):
    msg = ADMIN_HELP + ("\n/drafts ساخت پیش‌نویس‌های امروز با AI" if llm else "")
    await send_text(ctx.bot, cfg.admin_id, msg)


async def cmd_queue(update: Update, ctx):
    rows = db.queued_posts()
    if not rows:
        return await update.effective_message.reply_text("صف خالیه.")
    lines = []
    for r in rows:
        when = when_label(r["publish_at"]) if r["status"] == "approved" else "پیش‌نویس"
        lines.append(f"#{fa(r['id'])} · {when} · {html.escape(strip_tags(r['text'])[:40])}")
    await send_text(ctx.bot, cfg.admin_id, "<b>صف پست‌ها</b>\n" + "\n".join(lines))


async def cmd_stats(update: Update, ctx):
    await send_text(ctx.bot, cfg.admin_id, await stats_text(ctx, days=7))


async def stats_text(ctx, days: int) -> str:
    s = db.stats(int(time.time()) - days * 86400)
    try:
        members = fa(await ctx.bot.get_chat_member_count(cfg.channel))
    except Exception:
        members = "؟"
    refs = "\n".join(f"  {fa(i + 1)}. {html.escape(r['fname'] or '')} @{r['uname'] or '-'}: {fa(r['n'])} نفر"
                     for i, r in enumerate(s["top_refs"])) or "  هنوز کسی"
    sl = db.sales(int(time.time()) - days * 86400)
    sales = (f"\n\n<b>💰 فروش {fa(days)} روز اخیر</b>\n"
             f"VPN تحویل‌شده: {fa(sl['vpn_delivered'])} سفارش · {fa(sl['vpn_gb'])} گیگ · {money(sl['vpn_amount'])}\n"
             f"سفارش VPN ثبت‌شده: {fa(sl['vpn_orders'])} · منتظر پرداخت/تحویل (کل): {fa(sl['vpn_pending'])}\n"
             f"سفارش تولید محتوا: {fa(sl['ad_orders'])}\n"
             f"کل مشتری‌های خریدکرده: {fa(sl['customers'])}")
    return (f"<b>📊 آمار {fa(days)} روز اخیر</b>\n"
            f"عضو کانال: {members}\n"
            f"کاربران ربات: {fa(s['users'])} (جدید: {fa(s['new_users'])})\n"
            f"فایل هدیه گرفته‌اند: {fa(s['gifts'])}\n"
            f"پیام مشتری: {fa(s['tickets'])} · بی‌پاسخ: {fa(s['open_tickets'])}\n"
            f"پست منتشرشده: {fa(s['published'])}\n"
            f"بهترین معرف‌ها:\n{refs}" + sales)


async def cmd_reload(update: Update, ctx):
    global KB
    try:
        if not await refresh_kb():
            KB = load_kb()
        await update.effective_message.reply_text("✅ knowledge.yaml دوباره بارگذاری شد.")
    except Exception as e:
        await update.effective_message.reply_text(f"⚠️ خطا در فایل: {e}")


async def cmd_drafts(update: Update, ctx):
    if not llm:
        return await update.effective_message.reply_text("AI فعال نیست (LLM_API_KEY خالیه).")
    await update.effective_message.reply_text("🤖 در حال نوشتن پست‌های امروز…")
    await make_ai_drafts(ctx)


async def make_ai_drafts(ctx):
    news = await fetch_news(cfg.news_feeds)
    weekday = datetime.now(cfg.tz).weekday()
    raw = await llm.chat(prompts.CONTENT_SYSTEM, prompts.content_user(news, weekday, cfg.slots))
    data = extract_json(raw)
    for i, p in enumerate(data.get("posts", [])):
        p.setdefault("slot", cfg.slots[i] if i < len(cfg.slots) else None)
    await import_batch(ctx, data, "🤖 AI")


async def import_batch(ctx, data: dict, source: str):
    """Turn a day's batch {"posts":[{"slot","text","note"}], "reel_idea"} into drafts for Amin."""
    ids = []
    for p in data.get("posts", []):
        if not (p.get("text") or "").strip():
            continue
        slot = p.get("slot") if p.get("slot") in cfg.slots else None
        pid = db.add_post(p["text"].strip(), note=p.get("note") or None, slot=slot)
        ids.append(pid)
        await show_post(ctx, pid, f"پیشنهاد: ساعت {fa(slot)}" if slot else "")
    if data.get("reel_idea"):
        await send_text(ctx.bot, cfg.admin_id, "🎬 <b>ایده ریلز امروز:</b>\n" + html.escape(str(data["reel_idea"])))
    if ids:
        kb = Kb([[Btn("✅ تأیید همه با ساعت‌های پیشنهادی", callback_data="b:" + ",".join(map(str, ids)))]])
        await send_text(ctx.bot, cfg.admin_id,
                        f"📥 {fa(len(ids))} پست جدید رسید ({html.escape(source)}).\n"
                        "هر کدوم رو جدا تنظیم کن، یا همه رو یک‌جا تأیید کن:", reply_markup=kb)


async def on_batch_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(update):
        return
    n = 0
    for pid in map(int, q.data[2:].split(",")):
        row = db.post(pid)
        if row and row["status"] == "draft" and row["slot"]:
            when = slot_dt(row["slot"])
            db.update_post(pid, status="approved", publish_at=int(when.timestamp()))
            schedule(ctx, pid, when)
            await refresh_buttons(ctx, pid)
            n += 1
    await q.edit_message_reply_markup(Kb([[Btn(f"✅ {fa(n)} پست زمان‌بندی شد", callback_data="noop")]]))


async def job_inbox(ctx: ContextTypes.DEFAULT_TYPE):
    await refresh_kb()
    try:
        files = await inbox.list_files(cfg.github_repo, cfg.github_token, cfg.github_path)
    except Exception as e:
        log.warning("inbox check failed: %s", e)
        return
    done = set(json.loads(db.get("inbox_done", "[]")))
    for f in sorted(files, key=lambda x: x["name"]):
        if f["name"] in done:
            continue
        try:
            data = await inbox.read_file(cfg.github_repo, cfg.github_token, f["path"])
        except Exception:
            log.exception("could not read %s", f["name"])
            continue
        done.add(f["name"])
        db.set("inbox_done", json.dumps(sorted(done)))
        await import_batch(ctx, data, f"Claude · {f['name'].removesuffix('.json')}")


async def job_morning(ctx: ContextTypes.DEFAULT_TYPE):
    if llm:
        try:
            return await make_ai_drafts(ctx)
        except Exception as e:
            log.exception("AI drafts failed")
            await send_text(ctx.bot, cfg.admin_id, f"⚠️ ساخت پیش‌نویس با AI نشد: {html.escape(str(e))}")
    if cfg.inbox_enabled:
        return await job_inbox(ctx)
    today = datetime.now(cfg.tz).date()
    n = sum(1 for r in db.approved_posts()
            if datetime.fromtimestamp(r["publish_at"], cfg.tz).date() == today)
    await send_text(ctx.bot, cfg.admin_id,
                    f"☀️ صبح بخیر! برای امروز {fa(n)} پست زمان‌بندی شده.\n"
                    "پست‌های امروز رو اینجا بفرست تا زمان‌بندی‌شون کنم.")


async def job_reminders(ctx: ContextTypes.DEFAULT_TYPE):
    v = vpn_cfg()
    for o in db.due_reminders(int(time.time())):
        db.mark_reminded(o["id"])
        try:
            await send_text(ctx.bot, o["user_id"], html.escape(v.get("reminder_text", "")),
                            reply_markup=Kb([[Btn("🔐 خرید / شارژ مجدد", callback_data="u:vpn")]]))
        except (Forbidden, BadRequest):
            pass


async def job_backup(ctx: ContextTypes.DEFAULT_TYPE):
    import os
    folder = os.path.join(os.path.dirname(cfg.db_path) or ".", "backups")
    os.makedirs(folder, exist_ok=True)
    db.backup(os.path.join(folder, f"bot-{datetime.now(cfg.tz):%Y-%m-%d}.db"))
    for f in sorted(os.listdir(folder))[:-14]:  # keep two weeks
        os.remove(os.path.join(folder, f))


async def cmd_backup(update: Update, ctx):
    import os
    path = os.path.join(os.path.dirname(cfg.db_path) or ".", "backup-now.db")
    db.backup(path)
    with open(path, "rb") as f:
        await ctx.bot.send_document(cfg.admin_id, f, filename=f"aminzare-bot-{datetime.now(cfg.tz):%Y-%m-%d}.db",
                                    caption="💾 نسخه‌ی پشتیبان اطلاعات ربات (مشتری‌ها، سفارش‌ها، تیکت‌ها). جای امن نگهش دار.")
    os.remove(path)


async def job_weekly(ctx: ContextTypes.DEFAULT_TYPE):
    await send_text(ctx.bot, cfg.admin_id, await stats_text(ctx, days=7))


# ======================================================================
# Customers
# ======================================================================

def main_menu() -> Kb:
    return Kb([[Btn("🎁 فایل رایگان ۳۰ پرامپت", callback_data="u:gift")],
               [Btn("🛍 محصولات و خدمات", callback_data="u:products")],
               [Btn("💬 پاسخ به سؤالات", callback_data="u:ask"),
                Btn("📢 کانال آموزشی", url=KB.get("channel_link", "https://t.me/AminZare_Ai"))]])


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if is_admin(update):
        return await cmd_help(update, ctx)
    ref = None
    if ctx.args and ctx.args[0].startswith("ref_"):
        try:
            ref = int(ctx.args[0][4:])
        except ValueError:
            pass
    db.upsert_user(u.id, u.username, u.first_name, ref)
    text = KB.get("welcome", "سلام {name}").format(name=html.escape(u.first_name or ""))
    await send_text(ctx.bot, u.id, text, reply_markup=main_menu())
    if ctx.args and ctx.args[0] == "gift":
        await give_gift(update, ctx)


async def is_member(ctx, user_id: int) -> bool:
    try:
        m = await ctx.bot.get_chat_member(cfg.channel, user_id)
        return m.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except BadRequest:
        return False


async def give_gift(update: Update, ctx):
    u = update.effective_user
    gift = KB.get("gift", {})
    if gift.get("require_channel_join", True) and not await is_member(ctx, u.id):
        kb = Kb([[Btn("📢 عضویت در کانال", url=KB.get("channel_link", "https://t.me/AminZare_Ai"))],
                 [Btn("✅ عضو شدم", callback_data="u:gift")]])
        return await send_text(ctx.bot, u.id, gift.get("join_text", "اول عضو کانال شو."), reply_markup=kb)
    file_id = db.get("leadmagnet_file_id")
    if not file_id:
        await send_text(ctx.bot, u.id, "فایل به‌زودی آماده می‌شه 🙏")
        return await send_text(ctx.bot, cfg.admin_id, "⚠️ یه نفر فایل هدیه خواست ولی هنوز فایلی تنظیم نکردی. "
                                                      "PDF رو با کپشن #leadmagnet بفرست.")
    await ctx.bot.send_document(u.id, file_id)
    ref_link = f"https://t.me/{ctx.bot.username}?start=ref_{u.id}"
    await send_text(ctx.bot, u.id, gift.get("sent_text", "{ref_link}").format(ref_link=ref_link), no_preview=True)
    db.mark_gift(u.id)


async def on_user_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    u = update.effective_user
    db.upsert_user(u.id, u.username, u.first_name)
    parts = q.data.split(":")
    await q.answer()
    if parts[1] == "gift":
        await give_gift(update, ctx)
    elif parts[1] == "products":
        prods = KB.get("products", [])
        rows = [[Btn(p["name"], callback_data=f"u:prod:{i}")] for i, p in enumerate(prods)]
        rows.append([Btn("🔙 منوی اصلی", callback_data="u:menu")])
        await send_text(ctx.bot, u.id, "🛍 محصولات و خدمات\nکدوم رو می‌خوای ببینی؟ 👇", reply_markup=Kb(rows))
    elif parts[1] == "prod":
        p = KB.get("products", [])[int(parts[2])]
        buy = p.get("buy")
        rows = []
        if buy == "vpn":
            rows.append([Btn("🛒 خرید VPN", callback_data="u:vpn")])
        elif buy == "ad":
            rows.append([Btn("🎬 ثبت سفارش", callback_data="u:ad")])
        rows.append([Btn("🔙 بازگشت", callback_data="u:products")])
        kb = Kb(rows)
        await send_text(ctx.bot, u.id, html.escape(p["text"]), reply_markup=kb)
    elif parts[1] == "order":
        await send_text(ctx.bot, u.id, html.escape(KB.get("order_text", "سفارشت رو بنویس.")))
    elif parts[1] == "menu":
        await send_text(ctx.bot, u.id, "منو 👇", reply_markup=main_menu())
    elif parts[1] == "vpn":
        ctx.user_data.pop("await_gb", None); ctx.user_data.pop("ad", None)
        v = vpn_cfg()
        pk = v["packages"]
        rows = [[Btn(f"{fa(g)} گیگ", callback_data=f"u:gb:{g}") for g in pk[j:j + 3]] for j in range(0, len(pk), 3)]
        rows.append([Btn("✍️ حجم دلخواه", callback_data="u:gbc")])
        await send_text(ctx.bot, u.id, html.escape(v["choose_text"].format(price=money(v["price_per_gb"]))),
                        reply_markup=Kb(rows))
    elif parts[1] == "port":
        items = json.loads(db.get("portfolio", "[]"))
        kb = Kb([[Btn("🎬 سفارش تبلیغ با AI", callback_data="u:ad")]])
        if not items:
            return await send_text(ctx.bot, u.id, "نمونه‌کارها رو توی کانال ببین 👇\n" + KB.get("channel_link", ""), reply_markup=kb)
        media = [(InputMediaPhoto if it["t"] == "p" else InputMediaVideo)(it["id"], caption=it.get("cap") or None)
                 for it in items]
        await ctx.bot.send_media_group(u.id, media)
        await send_text(ctx.bot, u.id, html.escape(ad_cfg()["portfolio_text"]), reply_markup=kb)
    elif parts[1] == "ad":
        ctx.user_data.pop("await_gb", None); ctx.user_data.pop("support", None)
        ctx.user_data["ad"] = {"step": 0, "answers": []}
        await send_text(ctx.bot, u.id, html.escape(ad_cfg()["intro"]))
        await ask_ad_step(ctx, u.id)
    elif parts[1] == "adopt":
        st = ctx.user_data.get("ad")
        if not st:
            return
        q_ = ad_cfg()["questions"][st["step"]]
        idx = int(parts[2])
        val = "—" if idx < 0 else q_["options"][idx]
        await record_ad_answer(ctx, u, val)
    elif parts[1] == "adok":
        st = ctx.user_data.pop("ad", None)
        if not st:
            return
        qs = ad_cfg()["questions"]
        lines = "\n".join(f"• {q_['label']}: {a}" for q_, a in zip(qs, st["answers"]))
        label = "🎬 سفارش تولید محتوا با AI\n" + lines
        tid = await create_ticket(ctx, u, label, label)
        db.add_order(tid, u.id, "ad")
        await send_text(ctx.bot, u.id, html.escape(ad_cfg()["done_text"]))
    elif parts[1] == "ask":
        ctx.user_data.pop("await_gb", None); ctx.user_data.pop("ad", None)
        ctx.user_data["support"] = "ask"
        await send_text(ctx.bot, u.id, html.escape(KB.get("ask_text", "💬 سؤالت رو بنویس تا جواب بدم.")))
    elif parts[1] == "support":
        ctx.user_data.pop("await_gb", None); ctx.user_data.pop("ad", None)
        ctx.user_data["support"] = True
        await send_text(ctx.bot, u.id, html.escape(KB.get("support_text",
                        "🆘 مشکلت رو با جزئیات بنویس (اگه می‌شه اسکرین‌شات هم بفرست) تا تیکتت ثبت بشه.")))
    elif parts[1] == "gbc":
        ctx.user_data["await_gb"] = True
        v = vpn_cfg()
        await send_text(ctx.bot, u.id, f"چند گیگ می‌خوای؟ فقط عدد رو بفرست (بین {fa(v['min_gb'])} تا {fa(v['max_gb'])}).")
    elif parts[1] == "gb":
        await vpn_summary(ctx, u.id, int(parts[2]))
    elif parts[1] == "vpnok":
        gb = int(parts[2])
        v = vpn_cfg()
        total = money(gb * v['price_per_gb'])
        label = f"🛒 سفارش VPN: {fa(gb)} گیگ · مبلغ {total}"
        pay = payment_message(total)
        if pay:
            label += "\n💳 اطلاعات کارت خودکار برای مشتری فرستاده شد؛ منتظر رسید باش."
        tid = await create_ticket(ctx, u, label, label)
        db.add_order(tid, u.id, "vpn", gb, gb * v["price_per_gb"])
        await send_text(ctx.bot, u.id, "✅ سفارشت ثبت شد!")
        await send_text(ctx.bot, u.id, pay or html.escape(v["ordered_text"]))


def ad_cfg() -> dict:
    a = {"intro": "🎬 چند تا سؤال کوتاه می‌پرسم تا سفارشت دقیق ثبت بشه.",
         "questions": [{"label": "کسب‌وکار", "ask": "کسب‌وکارت چیه؟"}],
         "summary_title": "🧾 خلاصه‌ی سفارشت:", "done_text": "✅ سفارشت ثبت شد! به‌زودی برای هماهنگی و قیمت پیام می‌دم 🙏",
         "portfolio_text": "اینا چند تا از کارهای منه 👆 برای کسب‌وکار تو هم می‌سازم."}
    a.update(KB.get("ad_order") or {})
    return a


async def ask_ad_step(ctx, user_id: int):
    st = ctx.user_data["ad"]
    q_ = ad_cfg()["questions"][st["step"]]
    rows = []
    if q_.get("options"):
        rows = [[Btn(o, callback_data=f"u:adopt:{i}")] for i, o in enumerate(q_["options"])]
    if q_.get("optional"):
        rows.append([Btn("⏭ رد کردن", callback_data="u:adopt:-1")])
    n, total = st["step"] + 1, len(ad_cfg()["questions"])
    await send_text(ctx.bot, user_id, f"({fa(n)}/{fa(total)}) " + html.escape(q_["ask"]),
                    reply_markup=Kb(rows) if rows else None)


async def record_ad_answer(ctx, u, value: str):
    st = ctx.user_data["ad"]
    st["answers"].append(value.strip()[:500])
    st["step"] += 1
    qs = ad_cfg()["questions"]
    if st["step"] < len(qs):
        return await ask_ad_step(ctx, u.id)
    lines = "\n".join(f"• {q_['label']}: {a}" for q_, a in zip(qs, st["answers"]))
    kb = Kb([[Btn("✅ تأیید و ارسال سفارش", callback_data="u:adok")],
             [Btn("✏️ از اول", callback_data="u:ad")]])
    await send_text(ctx.bot, u.id, html.escape(ad_cfg()["summary_title"] + "\n" + lines), reply_markup=kb)


def vpn_cfg() -> dict:
    v = {"price_per_gb": 15000, "packages": [10, 20, 30, 50, 100], "min_gb": 1, "max_gb": 1000,
         "choose_text": "چند گیگ VPN می‌خوای؟ قیمت هر گیگ {price}",
         "summary_text": "🧾 سفارش تو:\n🔐 VPN اختصاصی · {gb} گیگ\n💰 مبلغ: {total}\n\nتأیید می‌کنی؟",
         "ordered_text": "✅ سفارشت ثبت شد!\nبه‌زودی شماره کارت برات فرستاده می‌شه. بعد از پرداخت، عکس رسید رو همین‌جا بفرست تا سرویست فعال بشه."}
    v.update(KB.get("vpn") or {})
    return v


def money(toman: int) -> str:
    return fa(f"{toman:,}").replace(",", "٬") + " تومان"


def parse_number(text: str):
    digits = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    found = re.findall(r"\d+", digits)
    return int(found[0]) if found else None


async def vpn_summary(ctx, user_id: int, gb: int):
    v = vpn_cfg()
    text = v["summary_text"].format(gb=fa(gb), total=money(gb * v["price_per_gb"]))
    kb = Kb([[Btn("✅ تأیید و ثبت سفارش", callback_data=f"u:vpnok:{gb}")],
             [Btn("✏️ تغییر حجم", callback_data="u:vpn")]])
    await send_text(ctx.bot, user_id, html.escape(text), reply_markup=kb)


def ticket_keyboard(tid: int, has_draft: bool) -> Kb:
    qr = list(KB.get("quick_replies", {}).keys())
    rows = [[Btn(f"⚡️ {k}", callback_data=f"q:{tid}:{i}") for i, k in enumerate(qr[j:j + 2], start=j)]
            for j in range(0, len(qr), 2)]
    act = [Btn("✏️ نوشتن جواب", callback_data=f"t:write:{tid}"),
           Btn("🔗 ارسال کانفیگ", callback_data=f"t:cfg:{tid}")]
    if has_draft:
        act.insert(0, Btn("✅ ارسال پیش‌نویس", callback_data=f"t:send:{tid}"))
    rows.append(act)
    rows.append([Btn("✔️ بستن بدون جواب", callback_data=f"t:close:{tid}")])
    return Kb(rows)


async def customer_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    u = update.effective_user
    db.upsert_user(u.id, u.username, u.first_name)
    body = m.text or m.caption or ""

    # ad order: free-text answers
    if ctx.user_data.get("ad") and m.text:
        q_ = ad_cfg()["questions"][ctx.user_data["ad"]["step"]]
        if q_.get("options") and not q_.get("free_text"):
            return await send_text(ctx.bot, u.id, "یکی از گزینه‌های بالا رو انتخاب کن 👆")
        return await record_ad_answer(ctx, u, m.text)

    # VPN custom volume
    if ctx.user_data.get("await_gb") and m.text:
        v = vpn_cfg()
        n = parse_number(m.text)
        if n is not None and v["min_gb"] <= n <= v["max_gb"]:
            ctx.user_data.pop("await_gb", None)
            return await vpn_summary(ctx, u.id, n)
        return await send_text(ctx.bot, u.id, f"فقط یه عدد بین {fa(v['min_gb'])} تا {fa(v['max_gb'])} بفرست 🙏")

    label = body or ("[عکس]" if m.photo else "[ویدیو]" if m.video else "[فایل]" if m.document
                     else "[ویس]" if m.voice else "[پیام]")
    mode = ctx.user_data.pop("support", None)
    if mode:
        if mode == "ask":
            label = "💬 سؤال: " + label
            done = KB.get("ask_done_text", "✅ سؤالت رسید؛ به‌زودی جواب می‌دم 🙏")
        else:
            label = "🆘 تیکت پشتیبانی: " + label
            done = KB.get("support_done_text", "✅ تیکتت ثبت شد. در اسرع وقت پیگیری می‌کنیم 🙏")
        await send_text(ctx.bot, u.id, html.escape(done))
        return await create_ticket(ctx, u, label, body, media_msg=None if m.text else m)
    # automatic acknowledgement (fixed text from knowledge.yaml, at most every 10 minutes)
    acks = ctx.application.bot_data.setdefault("acks", {})
    if KB.get("auto_ack", True) and time.time() - acks.get(u.id, 0) > ACK_COOLDOWN:
        acks[u.id] = time.time()
        await send_text(ctx.bot, u.id, html.escape(KB.get("ack_text", "پیامت رسید ✅")))
    await create_ticket(ctx, u, label, body, media_msg=None if m.text else m)


async def create_ticket(ctx, u, label: str, body: str, media_msg=None):
    history = db.history(u.id)
    tid = db.add_ticket(u.id, label)
    db.log(u.id, "customer", label)
    draft = None
    if llm and body:
        try:
            draft = await llm.chat(prompts.support_system(KB), prompts.support_user(history, body), 0.5, 800)
            db.update_ticket(tid, draft=draft)
        except Exception:
            log.exception("support draft failed")

    who = f"{html.escape(u.full_name)}" + (f" @{u.username}" if u.username else "") + f" · <code>{u.id}</code>"
    card = f"📩 <b>پیام #{fa(tid)}</b> از {who}\n\n{html.escape(label)}"
    if draft:
        card += f"\n\n🤖 <b>پیش‌نویس جواب:</b>\n{html.escape(draft)}"
    card += "\n\n<i>برای جواب دلخواه روی همین پیام ریپلای کن.</i>"
    msg = await send_text(ctx.bot, cfg.admin_id, card, reply_markup=ticket_keyboard(tid, bool(draft)))
    db.update_ticket(tid, admin_msg_id=msg.message_id)
    if media_msg is not None:  # forward the media itself (receipt photo, voice, file)
        await ctx.bot.copy_message(cfg.admin_id, u.id, media_msg.message_id, reply_to_message_id=msg.message_id)
    return tid


def support_kb() -> Kb:
    return Kb([[Btn("🆘 پشتیبانی", callback_data="u:support")]])


async def send_config(ctx, tid: int, link: str):
    t = db.ticket(tid)
    gb = re.search(r"([\d۰-۹]+) گیگ", t["text"] or "")
    v = vpn_cfg()
    msg = "✅ <b>سرویست فعال شد!</b>"
    if gb:
        msg += f"\n🔐 VPN اختصاصی · {gb.group(1)} گیگ"
    msg += ("\n\n🔗 <b>لینک اتصال</b> (روش بزن تا کپی بشه):\n"
            f"<code>{html.escape(link)}</code>\n\n"
            f"📱 <b>آموزش اتصال:</b>\n{html.escape(v.get('connect_guide', '').strip())}")
    try:
        await send_text(ctx.bot, t["user_id"], msg, reply_markup=support_kb())
    except Forbidden:
        return await send_text(ctx.bot, cfg.admin_id, "⚠️ این کاربر ربات رو بلاک کرده؛ کانفیگ نرسید.")
    db.log(t["user_id"], "amin", "[کانفیگ ارسال شد]")
    o = db.order_by_ticket(tid)
    if o:
        days = int(vpn_cfg().get("reminder_days", 0) or 0)
        db.deliver_order(o["id"], int(time.time()) + days * 86400 if days else None)
    db.update_ticket(tid, status="answered")
    try:
        await ctx.bot.edit_message_reply_markup(cfg.admin_id, t["admin_msg_id"],
                                                reply_markup=Kb([[Btn("✅ کانفیگ ارسال شد", callback_data="noop")]]))
    except BadRequest:
        pass
    await send_text(ctx.bot, cfg.admin_id, f"✅ کانفیگ و آموزش اتصال برای مشتری #{fa(tid)} ارسال شد.")


async def answer_ticket(ctx, tid: int, text: str | None = None, copy_from: Message | None = None):
    t = db.ticket(tid)
    try:
        if copy_from is not None:
            await ctx.bot.copy_message(t["user_id"], cfg.admin_id, copy_from.message_id)
            sent = copy_from.text or copy_from.caption or "[رسانه]"
        else:
            await send_text(ctx.bot, t["user_id"], html.escape(text))
            sent = text
    except Forbidden:
        return await send_text(ctx.bot, cfg.admin_id, "⚠️ این کاربر ربات رو بلاک کرده؛ پیام نرسید.")
    db.log(t["user_id"], "amin", sent)
    db.update_ticket(tid, status="answered")
    try:
        await ctx.bot.edit_message_reply_markup(cfg.admin_id, t["admin_msg_id"],
                                                reply_markup=Kb([[Btn("✅ جواب داده شد", callback_data="noop")]]))
    except BadRequest:
        pass
    await send_text(ctx.bot, cfg.admin_id, f"✅ جواب پیام #{fa(tid)} ارسال شد.")


async def on_ticket_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(update):
        return
    parts = q.data.split(":")
    if parts[0] == "q":
        tid, idx = int(parts[1]), int(parts[2])
        keys = list(KB.get("quick_replies", {}).keys())
        qr = list(KB.get("quick_replies", {}).values())
        if idx < len(qr):
            if keys[idx] == "نحوه پرداخت" and db.get("payment_text"):
                t = db.ticket(tid)
                await answer_ticket(ctx, tid, text=strip_tags(payment_message("سفارشت").replace("مبلغ سفارشت", "مبلغ سفارشت")))
                return
            await answer_ticket(ctx, tid, text=qr[idx].strip())
        return
    action, tid = parts[1], int(parts[2])
    t = db.ticket(tid)
    if action == "send" and t["draft"]:
        await answer_ticket(ctx, tid, text=t["draft"])
    elif action == "write":
        st = admin_state(ctx); st.clear(); st.update(kind="t_write", id=tid)
        await send_text(ctx.bot, cfg.admin_id, f"✏️ جوابت به پیام #{fa(tid)} رو بفرست (متن، عکس یا ویس). /cancel برای لغو")
    elif action == "cfg":
        st = admin_state(ctx); st.clear(); st.update(kind="t_config", id=tid)
        await send_text(ctx.bot, cfg.admin_id, f"🔗 لینک کانفیگ مشتری #{fa(tid)} رو پیست کن و بفرست. (/cancel برای لغو)")
    elif action == "close":
        db.update_ticket(tid, status="closed")
        await q.edit_message_reply_markup(Kb([[Btn("✔️ بسته شد", callback_data="noop")]]))


async def on_noop(update: Update, ctx):
    await update.callback_query.answer()


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.exception("unhandled error", exc_info=ctx.error)
    try:
        await send_text(ctx.bot, cfg.admin_id, f"⚠️ خطا: {html.escape(str(ctx.error))[:500]}")
    except Exception:
        pass


# ======================================================================
# Startup
# ======================================================================

async def post_init(app: Application):
    now = datetime.now(cfg.tz)
    for r in db.approved_posts():  # restore schedule after a restart
        when = max(datetime.fromtimestamp(r["publish_at"], cfg.tz), now + timedelta(seconds=10))
        app.job_queue.run_once(job_publish, when=when, data=r["id"], name=f"post-{r['id']}")
    h, m = map(int, cfg.draft_time.split(":"))
    app.job_queue.run_daily(job_morning, time=dtime(h, m, tzinfo=cfg.tz), name="morning")
    app.job_queue.run_daily(job_reminders, time=dtime(12, 0, tzinfo=cfg.tz), name="reminders")
    app.job_queue.run_daily(job_backup, time=dtime(4, 0, tzinfo=cfg.tz), name="backup")
    # PTB days: 0=Sunday … 5=Friday, 6=Saturday
    if cfg.inbox_enabled:
        app.job_queue.run_repeating(job_inbox, interval=cfg.github_poll_min * 60, first=15, name="inbox")
    app.job_queue.run_daily(job_weekly, time=dtime(21, 30, tzinfo=cfg.tz), days=(5,), name="weekly")
    await app.bot.set_my_commands([("start", "منوی اصلی")])
    log.info("bot ready: admin=%s channel=%s ai=%s inbox=%s", cfg.admin_id, cfg.channel, bool(llm),
             cfg.github_repo if cfg.inbox_enabled else "off")


def build_app() -> Application:
    if not cfg.bot_token or not cfg.admin_id:
        raise SystemExit("BOT_TOKEN and ADMIN_ID must be set in .env")
    app = Application.builder().token(cfg.bot_token).post_init(post_init).build()
    admin = filters.User(user_id=cfg.admin_id) & filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help, filters=admin))
    app.add_handler(CommandHandler("cancel", cmd_cancel, filters=admin))
    app.add_handler(CommandHandler("setcard", cmd_setcard, filters=admin))
    app.add_handler(CommandHandler("portfolio_clear", cmd_portfolio_clear, filters=admin))
    app.add_handler(CommandHandler("backup", cmd_backup, filters=admin))
    app.add_handler(CommandHandler("queue", cmd_queue, filters=admin))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=admin))
    app.add_handler(CommandHandler("reload", cmd_reload, filters=admin))
    app.add_handler(CommandHandler("drafts", cmd_drafts, filters=admin))
    app.add_handler(CallbackQueryHandler(on_noop, pattern=r"^noop$"))
    app.add_handler(CallbackQueryHandler(on_user_button, pattern=r"^u:"))
    app.add_handler(CallbackQueryHandler(on_post_button, pattern=r"^p:", block=True))
    app.add_handler(CallbackQueryHandler(on_batch_button, pattern=r"^b:"))
    app.add_handler(CallbackQueryHandler(on_ticket_button, pattern=r"^(t|q):"))
    app.add_handler(MessageHandler(admin & ~filters.COMMAND, admin_message))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND & ~filters.User(user_id=cfg.admin_id),
                                   customer_message))
    app.add_error_handler(on_error)
    return app


def main():
    build_app().run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
