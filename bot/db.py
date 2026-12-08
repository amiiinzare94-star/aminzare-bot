"""SQLite storage: posts, customer tickets, users, settings."""
import os
import sqlite3
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    photo_id TEXT,
    video_id TEXT,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'draft',      -- draft | approved | published | rejected
    publish_at INTEGER,                         -- unix time
    admin_msg_id INTEGER,
    channel_msg_id INTEGER
);
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    ref_by INTEGER,
    joined_at INTEGER NOT NULL,
    got_gift INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    draft TEXT,
    status TEXT NOT NULL DEFAULT 'open',       -- open | answered | closed
    admin_msg_id INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,                         -- customer | amin
    text TEXT NOT NULL,
    at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,                         -- vpn | ad
    gb INTEGER,
    amount INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',     -- pending | delivered
    created_at INTEGER NOT NULL,
    delivered_at INTEGER,
    remind_at INTEGER,
    reminded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class DB:
    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.path = path
        with self.conn() as c:
            c.executescript(SCHEMA)
            cols = [r[1] for r in c.execute("PRAGMA table_info(posts)")]
            if "slot" not in cols:
                c.execute("ALTER TABLE posts ADD COLUMN slot TEXT")

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # ---- settings
    def get(self, key: str, default=None):
        with self.conn() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set(self, key: str, value: str):
        with self.conn() as c:
            c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ---- posts
    def add_post(self, text: str, photo_id=None, video_id=None, note=None, slot=None) -> int:
        with self.conn() as c:
            cur = c.execute("INSERT INTO posts(created_at,text,photo_id,video_id,note,slot) VALUES(?,?,?,?,?,?)",
                            (int(time.time()), text, photo_id, video_id, note, slot))
            return cur.lastrowid

    def post(self, pid: int):
        with self.conn() as c:
            return c.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()

    def update_post(self, pid: int, **fields):
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE posts SET {cols} WHERE id=?", (*fields.values(), pid))

    def approved_posts(self):
        with self.conn() as c:
            return c.execute("SELECT * FROM posts WHERE status='approved' ORDER BY publish_at").fetchall()

    def queued_posts(self):
        with self.conn() as c:
            return c.execute("SELECT * FROM posts WHERE status IN ('draft','approved') "
                             "ORDER BY COALESCE(publish_at, created_at)").fetchall()

    # ---- users
    def upsert_user(self, user_id: int, username, first_name, ref_by=None) -> bool:
        """Returns True if the user is new."""
        with self.conn() as c:
            row = c.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row:
                c.execute("UPDATE users SET username=?, first_name=? WHERE user_id=?",
                          (username, first_name, user_id))
                return False
            if ref_by == user_id:
                ref_by = None
            c.execute("INSERT INTO users(user_id,username,first_name,ref_by,joined_at) VALUES(?,?,?,?,?)",
                      (user_id, username, first_name, ref_by, int(time.time())))
            return True

    def user(self, user_id: int):
        with self.conn() as c:
            return c.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()

    def mark_gift(self, user_id: int):
        with self.conn() as c:
            c.execute("UPDATE users SET got_gift=1 WHERE user_id=?", (user_id,))

    def stats(self, since: int):
        with self.conn() as c:
            q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
            return {
                "users": q("SELECT COUNT(*) FROM users"),
                "new_users": q("SELECT COUNT(*) FROM users WHERE joined_at>=?", since),
                "gifts": q("SELECT COUNT(*) FROM users WHERE got_gift=1"),
                "open_tickets": q("SELECT COUNT(*) FROM tickets WHERE status='open'"),
                "tickets": q("SELECT COUNT(*) FROM tickets WHERE created_at>=?", since),
                "published": q("SELECT COUNT(*) FROM posts WHERE status='published' AND publish_at>=?", since),
                "top_refs": c.execute(
                    "SELECT u.ref_by AS uid, COUNT(*) AS n, r.username AS uname, r.first_name AS fname "
                    "FROM users u LEFT JOIN users r ON r.user_id=u.ref_by "
                    "WHERE u.ref_by IS NOT NULL GROUP BY u.ref_by ORDER BY n DESC LIMIT 5").fetchall(),
            }

    def ref_count(self, user_id: int) -> int:
        with self.conn() as c:
            return c.execute("SELECT COUNT(*) FROM users WHERE ref_by=?", (user_id,)).fetchone()[0]

    # ---- orders
    def add_order(self, ticket_id, user_id, kind, gb=None, amount=None) -> int:
        with self.conn() as c:
            return c.execute("INSERT INTO orders(ticket_id,user_id,kind,gb,amount,created_at) VALUES(?,?,?,?,?,?)",
                             (ticket_id, user_id, kind, gb, amount, int(time.time()))).lastrowid

    def order_by_ticket(self, ticket_id):
        with self.conn() as c:
            return c.execute("SELECT * FROM orders WHERE ticket_id=?", (ticket_id,)).fetchone()

    def deliver_order(self, oid: int, remind_at=None):
        with self.conn() as c:
            c.execute("UPDATE orders SET status='delivered', delivered_at=?, remind_at=? WHERE id=?",
                      (int(time.time()), remind_at, oid))

    def due_reminders(self, now: int):
        with self.conn() as c:
            return c.execute("SELECT * FROM orders WHERE kind='vpn' AND status='delivered' AND reminded=0 "
                             "AND remind_at IS NOT NULL AND remind_at<=?", (now,)).fetchall()

    def mark_reminded(self, oid: int):
        with self.conn() as c:
            c.execute("UPDATE orders SET reminded=1 WHERE id=?", (oid,))

    def sales(self, since: int):
        with self.conn() as c:
            q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
            return {
                "vpn_orders": q("SELECT COUNT(*) FROM orders WHERE kind='vpn' AND created_at>=?", since),
                "vpn_delivered": q("SELECT COUNT(*) FROM orders WHERE kind='vpn' AND status='delivered' AND delivered_at>=?", since),
                "vpn_gb": q("SELECT COALESCE(SUM(gb),0) FROM orders WHERE kind='vpn' AND status='delivered' AND delivered_at>=?", since),
                "vpn_amount": q("SELECT COALESCE(SUM(amount),0) FROM orders WHERE kind='vpn' AND status='delivered' AND delivered_at>=?", since),
                "vpn_pending": q("SELECT COUNT(*) FROM orders WHERE kind='vpn' AND status='pending'"),
                "ad_orders": q("SELECT COUNT(*) FROM orders WHERE kind='ad' AND created_at>=?", since),
                "customers": q("SELECT COUNT(DISTINCT user_id) FROM orders WHERE status='delivered'"),
            }

    def backup(self, dest: str):
        src = sqlite3.connect(self.path)
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        src.close(); dst.close()

    # ---- tickets & history
    def add_ticket(self, user_id: int, text: str) -> int:
        with self.conn() as c:
            cur = c.execute("INSERT INTO tickets(user_id,text,created_at) VALUES(?,?,?)",
                            (user_id, text, int(time.time())))
            return cur.lastrowid

    def ticket(self, tid: int):
        with self.conn() as c:
            return c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()

    def ticket_by_admin_msg(self, msg_id: int):
        with self.conn() as c:
            return c.execute("SELECT * FROM tickets WHERE admin_msg_id=?", (msg_id,)).fetchone()

    def update_ticket(self, tid: int, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE tickets SET {cols} WHERE id=?", (*fields.values(), tid))

    def log(self, user_id: int, role: str, text: str):
        with self.conn() as c:
            c.execute("INSERT INTO history(user_id,role,text,at) VALUES(?,?,?,?)",
                      (user_id, role, text, int(time.time())))

    def history(self, user_id: int, limit: int = 10):
        with self.conn() as c:
            rows = c.execute("SELECT role,text FROM history WHERE user_id=? ORDER BY id DESC LIMIT ?",
                             (user_id, limit)).fetchall()
        return list(reversed(rows))
