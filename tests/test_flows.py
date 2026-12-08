import asyncio, os, sys, tempfile, types
os.environ.update(BOT_TOKEN="1:x", ADMIN_ID="100", DB_PATH=tempfile.mktemp(suffix=".db"), KNOWLEDGE_PATH="knowledge.yaml")
sys.path.insert(0, ".")
from bot import main as M
from bot.llm import extract_json
from bot import prompts

class Msg:
    _n = 0
    def __init__(self, **kw):
        Msg._n += 1; self.message_id = Msg._n
        self.text = kw.get("text"); self.caption = kw.get("caption"); self.photo = kw.get("photo") or []
        self.video = None; self.document = kw.get("document"); self.voice = None
        self.reply_to_message = kw.get("reply_to")
        self.text_html = self.text; self.caption_html = self.caption
    async def reply_text(self, t, **kw): log.append(("reply", t))

log = []
class Bot:
    username = "AminTestBot"
    async def send_message(self, chat_id, text, **kw):
        log.append(("send", chat_id, text, kw.get("reply_markup"))); return Msg()
    async def send_photo(self, chat_id, p, caption="", **kw): log.append(("photo", chat_id, caption)); return Msg()
    async def send_video(self, *a, **kw): return Msg()
    async def send_document(self, chat_id, f): log.append(("doc", chat_id, f))
    async def send_media_group(self, chat_id, media): log.append(("group", chat_id, len(media)))
    async def edit_message_reply_markup(self, *a, **kw): pass
    async def copy_message(self, to, frm, mid, **kw): log.append(("copy", to, frm, mid))
    async def get_chat_member(self, ch, uid): return types.SimpleNamespace(status="member")
    async def get_chat_member_count(self, ch): return 1330

class JQ:
    def __init__(self): self.jobs = {}
    def run_once(self, cb, when, data, name): self.jobs[name] = (when, data)
    def get_jobs_by_name(self, name):
        jq = self
        return [types.SimpleNamespace(schedule_removal=lambda: jq.jobs.pop(name, None))] if name in self.jobs else []

class App: bot_data = {}
ctx = types.SimpleNamespace(bot=Bot(), job_queue=JQ(), application=App(), args=[], user_data={})
def upd(uid, msg=None, data=None):
    u = types.SimpleNamespace(id=uid, username="ali", first_name="علی", full_name="علی رضایی")
    q = None
    if data:
        async def ans(*a, **k): pass
        async def emr(*a, **k): pass
        q = types.SimpleNamespace(data=data, answer=ans, edit_message_reply_markup=emr)
    return types.SimpleNamespace(effective_user=u, effective_message=msg, callback_query=q)

async def run():
    # admin sends two posts separated by ---
    await M.admin_message(upd(100, Msg(text="پست اول <b>تست</b>\n---\nپست دوم")), ctx)
    rows = M.db.queued_posts(); assert len(rows) == 2, rows
    # schedule post 1 at 21:00
    await M.on_post_button(upd(100, data="p:at:1:21:00"), ctx)
    assert M.db.post(1)["status"] == "approved" and "post-1" in ctx.job_queue.jobs
    # edit post 2
    await M.on_post_button(upd(100, data="p:edit:2"), ctx)
    await M.admin_message(upd(100, Msg(text="متن جدید")), ctx)
    assert M.db.post(2)["text"] == "متن جدید"
    # publish now
    await M.on_post_button(upd(100, data="p:now:2"), ctx)
    assert M.db.post(2)["status"] == "published"
    assert any(e[0] == "send" and e[1] == "@AminZare_Ai" for e in log)
    # customer cannot press admin buttons
    await M.on_post_button(upd(555, data="p:del:1"), ctx)
    assert M.db.post(1)["status"] == "approved"
    # customer start with referral, then message
    ctx.args = ["ref_777"]
    await M.cmd_start(upd(555, Msg(text="/start")), ctx)
    assert M.db.user(555)["ref_by"] == 777
    await M.customer_message(upd(555, Msg(text="قیمت VPN چنده؟")), ctx)
    t = M.db.ticket(1); assert t["status"] == "open" and t["admin_msg_id"]
    acks = [e for e in log if e[0] == "send" and e[1] == 555 and "رسید" in e[2]]; assert len(acks) == 1
    sent_before = len([e for e in log if e[0]=="send" and e[1]==555])
    # nothing goes to customer until admin acts; quick reply 0
    await M.on_ticket_button(upd(100, data="q:1:0"), ctx)
    assert M.db.ticket(1)["status"] == "answered"
    assert len([e for e in log if e[0]=="send" and e[1]==555]) == sent_before + 1
    # admin replies to a card directly
    await M.customer_message(upd(555, Msg(text="کارت به کارت میشه؟")), ctx)
    card = M.db.ticket(2)["admin_msg_id"]
    await M.admin_message(upd(100, Msg(text="بله", reply_to=types.SimpleNamespace(message_id=card))), ctx)
    assert M.db.ticket(2)["status"] == "answered" and log[-2][0] == "copy"
    # gift: no file -> admin warned; with file -> doc sent
    await M.give_gift(upd(555), ctx)
    M.db.set("leadmagnet_file_id", "FILE1"); await M.give_gift(upd(555), ctx)
    assert ("doc", 555, "FILE1") in log and M.db.user(555)["got_gift"] == 1
    print(await M.stats_text(ctx, 7))
    # helpers
    assert extract_json('```json\n{"posts":[{"text":"a"}]}\n```')["posts"][0]["text"] == "a"
    assert "دوشنبه" in prompts.content_user([], 0, M.cfg.slots)
    assert M.strip_tags("<b>a &amp; b</b>") == "a & b"
    M.build_app()
    print("ALL OK")
asyncio.run(run())

async def run2():
    n0 = max(r["id"] for r in M.db.queued_posts())
    await M.admin_message(upd(100, Msg(text="⏰ پست ۲ – ساعت ۱۳\n➖➖➖\nمتن پرامپت\n➖➖➖\n📌 برای امین: عکس پرتره")), ctx)
    new = [r for r in M.db.queued_posts() if r['id'] > n0]
    assert len(new) == 1 and new[0]["text"] == "متن پرامپت" and new[0]["note"].startswith("برای امین"), [dict(r) for r in new]
    print("PASTE OK")
asyncio.run(run2())

async def run3():
    M.cfg.github_repo, M.cfg.github_token = "amin/repo", "tok"
    async def lf(*a): return [{"name": "2026-12-08.json", "path": "inbox/2026-12-08.json", "type": "file"}]
    async def rf(*a): return {"posts": [{"slot": "09:00", "text": "خبر <b>امروز</b>"},
                                        {"slot": "13:00", "text": "پرامپت", "note": "عکس پرتره"}],
                              "reel_idea": "ریلز"}
    M.inbox.list_files, M.inbox.read_file = lf, rf
    n0 = max(r["id"] for r in M.db.queued_posts())
    await M.job_inbox(ctx); await M.job_inbox(ctx)  # second run must not duplicate
    new = [r for r in M.db.queued_posts() if r["id"] > n0]
    assert len(new) == 2 and new[1]["slot"] == "13:00", [dict(r) for r in new]
    batch = [e for e in log if e[0] == "send" and e[3] and "b:" in str(e[3])][-1]
    cb = batch[3].inline_keyboard[0][0].callback_data
    await M.on_batch_button(upd(100, data=cb), ctx)
    assert all(M.db.post(r["id"])["status"] == "approved" for r in new)
    assert f"post-{new[0]['id']}" in ctx.job_queue.jobs
    print("INBOX OK")
asyncio.run(run3())

async def run4():
    M.KB = M.load_kb()
    ctx.user_data = {}
    await M.on_user_button(upd(555, data="u:vpn"), ctx)
    await M.on_user_button(upd(555, data="u:gbc"), ctx)
    await M.customer_message(upd(555, Msg(text="۲۵ گیگ")), ctx)
    summ = [e for e in log if e[0]=="send" and e[1]==555][-1]
    assert "۳۷۵٬۰۰۰ تومان" in summ[2], summ[2]
    n0 = M.db.stats(0)["tickets"]
    await M.on_user_button(upd(555, data="u:vpnok:25"), ctx)
    assert M.db.stats(0)["tickets"] == n0 + 1
    card = [e for e in log if e[0]=="send" and e[1]==100][-1]
    assert "سفارش VPN" in card[2] and "۲۵ گیگ" in card[2]
    print("VPN OK")
asyncio.run(run4())

async def run5():
    await M.cmd_setcard(upd(100, Msg(text="/setcard")), ctx)
    await M.admin_message(upd(100, Msg(text="1111-2222-3333-4444\nبه نام تست")), ctx)
    assert M.db.get("payment_text").startswith("1111")
    await M.on_user_button(upd(555, data="u:vpnok:10"), ctx)
    last = [e for e in log if e[0]=="send" and e[1]==555][-1][2]
    assert "1111-2222" in last and "۱۵۰٬۰۰۰ تومان" in last and "رسید" in last, last
    print("CARD OK")
asyncio.run(run5())

async def run6():
    M.KB = M.load_kb()
    tid = M.db.add_ticket(555, "🛒 سفارش VPN: ۲۵ گیگ · مبلغ ۳۷۵٬۰۰۰ تومان")
    M.db.update_ticket(tid, admin_msg_id=999)
    await M.on_ticket_button(upd(100, data=f"t:cfg:{tid}"), ctx)
    await M.admin_message(upd(100, Msg(text="vless://abc@1.2.3.4:443?type=tcp#amin")), ctx)
    last = [e for e in log if e[0]=="send" and e[1]==555][-1]
    assert "vless://abc" in last[2] and "۲۵ گیگ" in last[2] and "V2BOX" in last[2], last[2]
    assert last[3].inline_keyboard[0][0].callback_data == "u:support"
    ctx.user_data = {}
    await M.on_user_button(upd(555, data="u:support"), ctx)
    await M.customer_message(upd(555, Msg(text="وصل نمیشه")), ctx)
    card = [e for e in log if e[0]=="send" and e[1]==100][-1]
    assert "تیکت پشتیبانی" in card[2], card[2]
    print("CONFIG OK")
asyncio.run(run6())

async def run7():
    M.KB = M.load_kb(); ctx.user_data = {}
    await M.on_user_button(upd(555, data="u:ad"), ctx)
    await M.customer_message(upd(555, Msg(text="کافه رز")), ctx)
    await M.on_user_button(upd(555, data="u:adopt:0"), ctx)
    await M.customer_message(upd(555, Msg(text="معرفی منوی زمستونه، حس گرم")), ctx)
    await M.on_user_button(upd(555, data="u:adopt:1"), ctx)
    await M.on_user_button(upd(555, data="u:adopt:-1"), ctx)
    summ = [e for e in log if e[0]=="send" and e[1]==555][-1][2]
    assert "کافه رز" in summ and "عکس تبلیغاتی" in summ and "همین هفته" in summ, summ
    await M.on_user_button(upd(555, data="u:adok"), ctx)
    card = [e for e in log if e[0]=="send" and e[1]==100][-1][2]
    assert "سفارش تولید محتوا" in card and "کافه رز" in card, card
    # portfolio
    m = Msg(caption="کمپین کافه #portfolio", photo=[types.SimpleNamespace(file_id="PH1")])
    await M.admin_message(upd(100, m), ctx)
    assert "PH1" in M.db.get("portfolio")
    print("AD OK")
asyncio.run(run7())

async def run8():
    import time as _t
    M.KB = M.load_kb(); ctx.user_data = {}
    await M.on_user_button(upd(555, data="u:vpnok:10"), ctx)
    o = M.db.order_by_ticket(max(r["id"] for r in [M.db.ticket(i) for i in range(1, 50) if M.db.ticket(i)]))
    assert o and o["amount"] == 150000
    await M.send_config(ctx, o["ticket_id"], "vless://x")
    st = await M.stats_text(ctx, 7)
    assert "۱۵۰٬۰۰۰ تومان" in st, st
    M.db.conn  # force reminder due
    with M.db.conn() as c: c.execute("UPDATE orders SET remind_at=0 WHERE id=?", (o["id"],))
    await M.job_reminders(ctx)
    last = [e for e in log if e[0]=="send" and e[1]==555][-1][2]
    assert "حجم باقی" in last
    import os; os.environ  # backup
    await M.job_backup(ctx)
    print("SALES OK")
asyncio.run(run8())
