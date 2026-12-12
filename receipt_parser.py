import json
import re
from datetime import datetime


def to_float(value, default=0.0):
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = re.sub(r"[^\d,.\-]", "", str(value)).replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return default


_DATE_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y",
    "%d.%m.%y %H:%M",
    "%d.%m.%y",
]


def parse_date(text):
    if not text:
        return None
    text = str(text).strip()
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed.strftime("%Y-%m-%d %H:%M" if "%H" in fmt else "%Y-%m-%d")
    return None


def parse_item_line(text: str) -> dict:
    parts = [p.strip() for p in text.split(";")]
    if len(parts) == 2:
        name, price_raw = parts
        qty_raw = "1"
    elif len(parts) == 3:
        name, qty_raw, price_raw = parts
    else:
        raise ValueError("Нужен формат: название; количество; цена (или: название; цена).")
    if not name:
        raise ValueError("Название не может быть пустым.")
    qty = to_float(qty_raw, None)
    price = to_float(price_raw, None)
    if qty is None or qty <= 0:
        raise ValueError("Не понял количество. Пришли число больше нуля.")
    if price is None or price < 0:
        raise ValueError("Не понял цену. Пришли число, например 129,90.")
    return {"name": name, "quantity": qty, "price": price}


def parse_receipt_json(text: str) -> dict:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("В ответе модели нет JSON")
    raw = json.loads(text[start : end + 1])
    return normalize(raw)


def normalize(raw: dict) -> dict:
    items = []
    for it in raw.get("items") or []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        items.append(
            {
                "name": name,
                "quantity": to_float(it.get("quantity"), 1.0) or 1.0,
                "price": to_float(it.get("price")),
            }
        )
    return {
        "store": (str(raw.get("store")).strip() if raw.get("store") else None),
        "date": parse_date(raw.get("date")),
        "items": items,
        "total": to_float(raw.get("total"), None) if raw.get("total") is not None else None,
    }


def check_total(data: dict, tolerance: float = 0.01):
    items_sum = round(sum(i["price"] for i in data["items"]), 2)
    if data["total"] is None:
        return None, items_sum
    return abs(items_sum - data["total"]) <= tolerance, items_sum


def format_receipt(data: dict) -> str:
    lines = [
        f"🏪 Магазин: {data['store'] or 'не распознан'}",
        f"📅 Дата: {data['date'] or 'не распознана'}",
        "",
    ]
    if not data["items"]:
        lines.append("Позиции не найдены.")
    for n, it in enumerate(data["items"], 1):
        qty = it["quantity"]
        qty_str = f"{qty:g} × {it['price'] / qty:.2f} = " if qty != 1 else ""
        lines.append(f"{n}. {it['name']} — {qty_str}{it['price']:.2f} ₽")
    lines.append("")
    if data["total"] is not None:
        lines.append(f"💰 Итого в чеке: {data['total']:.2f} ₽")
    ok, items_sum = check_total(data)
    if ok is True:
        lines.append("✅ Сумма позиций совпадает с итогом.")
    elif ok is False:
        lines.append(
            f"⚠️ Сумма позиций {items_sum:.2f} ₽ не совпадает с итогом. "
            "Возможна ошибка распознавания (или в чеке есть скидки)."
        )
    else:
        lines.append(f"ℹ️ Итог в чеке не распознан, сумма позиций {items_sum:.2f} ₽.")
    return "\n".join(lines)
