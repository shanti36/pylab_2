import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).with_name("receipts.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER UNIQUE NOT NULL,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS receipts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    store        TEXT,
    purchased_at TEXT NOT NULL,
    total        REAL,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS products (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL UNIQUE,
    category TEXT
);
CREATE TABLE IF NOT EXISTS items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    raw_name   TEXT NOT NULL,
    quantity   REAL NOT NULL DEFAULT 1,
    price      REAL NOT NULL,
    product_id INTEGER REFERENCES products(id)
);
CREATE INDEX IF NOT EXISTS idx_receipts_user ON receipts(user_id, purchased_at);
CREATE INDEX IF NOT EXISTS idx_items_receipt ON items(receipt_id);
"""


def _connect(path=None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path=None) -> None:
    with closing(_connect(path)) as conn:
        with conn:
            conn.executescript(SCHEMA)


def save_receipt(telegram_id: int, data: dict, path=None) -> int:
    purchased_at = data["date"] or datetime.now().strftime("%Y-%m-%d %H:%M")
    total = data["total"] if data["total"] is not None else round(sum(i["price"] for i in data["items"]), 2)
    with closing(_connect(path)) as conn:
        with conn:
            conn.execute("INSERT OR IGNORE INTO users (telegram_id) VALUES (?)", (telegram_id,))
            user_id = conn.execute("SELECT id FROM users WHERE telegram_id = ?", (telegram_id,)).fetchone()["id"]
            cur = conn.execute(
                "INSERT INTO receipts (user_id, store, purchased_at, total) VALUES (?, ?, ?, ?)",
                (user_id, data["store"], purchased_at, total),
            )
            receipt_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO items (receipt_id, raw_name, quantity, price) VALUES (?, ?, ?, ?)",
                [(receipt_id, i["name"], i["quantity"], i["price"]) for i in data["items"]],
            )
    return receipt_id


def get_history(telegram_id: int, limit: int = 5, path=None) -> list:
    with closing(_connect(path)) as conn:
        return conn.execute(
            """
            SELECT r.id, r.store, r.purchased_at, r.total, COUNT(i.id) AS items_count
            FROM receipts r
            JOIN users u ON u.id = r.user_id
            LEFT JOIN items i ON i.receipt_id = r.id
            WHERE u.telegram_id = ?
            GROUP BY r.id
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (telegram_id, limit),
        ).fetchall()


def reuse_known_names(path=None) -> None:
    with closing(_connect(path)) as conn:
        with conn:
            conn.execute(
                """
                UPDATE items SET product_id = (
                    SELECT o.product_id FROM items o
                    WHERE o.raw_name = items.raw_name AND o.product_id IS NOT NULL LIMIT 1
                ) WHERE product_id IS NULL
                """
            )


def get_unmatched_names(telegram_id: int, path=None) -> list:
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT i.raw_name FROM items i
            JOIN receipts r ON r.id = i.receipt_id
            JOIN users u ON u.id = r.user_id
            WHERE u.telegram_id = ? AND i.product_id IS NULL
            """,
            (telegram_id,),
        ).fetchall()
    return [r["raw_name"] for r in rows]


def get_product_names(path=None) -> list:
    with closing(_connect(path)) as conn:
        return [r["name"] for r in conn.execute("SELECT name FROM products ORDER BY name")]


def assign_product(raw_name: str, product: str, category: str, path=None) -> None:
    with closing(_connect(path)) as conn:
        with conn:
            product_id = next(
                (r["id"] for r in conn.execute("SELECT id, name FROM products")
                 if r["name"].casefold() == product.casefold()),
                None,
            )
            if product_id is None:
                product_id = conn.execute(
                    "INSERT INTO products (name, category) VALUES (?, ?)", (product, category)
                ).lastrowid
            conn.execute(
                "UPDATE items SET product_id = ? WHERE raw_name = ? AND product_id IS NULL",
                (product_id, raw_name),
            )


def get_top(telegram_id: int, limit: int = 10, path=None) -> list:
    with closing(_connect(path)) as conn:
        return conn.execute(
            """
            SELECT p.name, p.category, COUNT(DISTINCT r.id) AS times, SUM(i.price) AS spent
            FROM items i
            JOIN products p ON p.id = i.product_id
            JOIN receipts r ON r.id = i.receipt_id
            JOIN users u ON u.id = r.user_id
            WHERE u.telegram_id = ?
            GROUP BY p.id
            ORDER BY times DESC, spent DESC
            LIMIT ?
            """,
            (telegram_id, limit),
        ).fetchall()


def get_month_by_category(telegram_id: int, month: str, path=None) -> list:
    """Траты по категориям за месяц вида 'ГГГГ-ММ'."""
    with closing(_connect(path)) as conn:
        return conn.execute(
            """
            SELECT COALESCE(p.category, 'Не разобрано') AS category, SUM(i.price) AS spent
            FROM items i
            JOIN receipts r ON r.id = i.receipt_id
            JOIN users u ON u.id = r.user_id
            LEFT JOIN products p ON p.id = i.product_id
            WHERE u.telegram_id = ? AND substr(r.purchased_at, 1, 7) = ?
            GROUP BY 1
            ORDER BY spent DESC
            """,
            (telegram_id, month),
        ).fetchall()


def delete_receipt(telegram_id: int, receipt_id: int, path=None) -> bool:
    with closing(_connect(path)) as conn:
        with conn:
            deleted = conn.execute(
                "DELETE FROM receipts WHERE id = ? AND user_id = (SELECT id FROM users WHERE telegram_id = ?)",
                (receipt_id, telegram_id),
            ).rowcount
            conn.execute(
                "DELETE FROM products WHERE id NOT IN "
                "(SELECT product_id FROM items WHERE product_id IS NOT NULL)"
            )
    return deleted > 0
