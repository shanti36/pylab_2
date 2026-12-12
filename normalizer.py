import json
import logging
import re

import db
from gigachat_client import ask_text

log = logging.getLogger("receipt_bot")

CATEGORIES = [
    "Молочные продукты", "Мясо и рыба", "Хлеб и выпечка", "Овощи и фрукты", "Бакалея",
    "Сладости и снеки", "Напитки", "Готовая еда", "Алкоголь и табак", "Бытовые товары", "Другое",
]
BATCH = 30

PROMPT = """Ты приводишь названия товаров из кассовых чеков к общему виду.
Для каждого названия из списка "новые" укажи короткое понятное название товара и категорию.
Правила:
- Если это тот же товар, что уже есть в списке "известные", верни его название буква в букву.
- Объединяй разные написания и сокращения, разные объёмы и бренды одного вида товара ("МОЛОКО ПРОСТ 3.2% 930МЛ" -> "Молоко").
- Вкусы и сорта объединяй: любой сок -> "Сок", любой хлеб -> "Хлеб".
- Разные виды товара не объединяй (молоко и кефир, сок и газировка).
- Категория только из списка: {categories}.
Верни ТОЛЬКО JSON-массив в том же порядке:
[{{"n": 1, "product": "Молоко", "category": "Молочные продукты"}}]

известные: {known}
новые:
{new}"""


def parse_answer(text: str, names: list) -> dict:
    match = re.search(r"\[.*\]", text, re.S)
    if not match:
        raise ValueError("В ответе модели нет JSON-массива")
    result = {}
    for row in json.loads(match.group(0)):
        try:
            n = int(row["n"])
            product = str(row["product"] or "").strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not product or not 1 <= n <= len(names):
            continue
        category = row.get("category")
        result[names[n - 1]] = (product, category if category in CATEGORIES else "Другое")
    return result


def categorize_pending(telegram_id: int, path=None) -> int:
    db.reuse_known_names(path)
    names = db.get_unmatched_names(telegram_id, path)
    for start in range(0, len(names), BATCH):
        chunk = names[start : start + BATCH]
        prompt = PROMPT.format(
            categories=", ".join(CATEGORIES),
            known=json.dumps(db.get_product_names(path), ensure_ascii=False),
            new="\n".join(f"{n}. {name}" for n, name in enumerate(chunk, 1)),
        )
        answer = ask_text(prompt)
        log.info("Нормализация: %s", answer)
        for raw_name, (product, category) in parse_answer(answer, chunk).items():
            db.assign_product(raw_name, product, category, path)
    return len(db.get_unmatched_names(telegram_id, path))
