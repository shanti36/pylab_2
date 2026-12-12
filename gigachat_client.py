import asyncio
import logging
import os

from gigachat import GigaChat

log = logging.getLogger("receipt_bot")

PROMPT = """Это фотография кассового чека из магазина. Распознай её и верни ТОЛЬКО JSON без пояснений и без markdown, в таком формате:
{
  "store": "название магазина или null",
  "date": "дата и время в формате ГГГГ-ММ-ДД ЧЧ:ММ или null",
  "items": [
    {"name": "название товара как в чеке", "quantity": 1, "price": 99.90}
  ],
  "total": 99.90
}
Правила:
- price это стоимость позиции целиком (за всё количество), в рублях, числом.
- quantity это количество (штуки или вес), числом.
- total это итоговая сумма чека.
- Не выдумывай данные. Если что-то нельзя прочитать, ставь null, а нечитаемую позицию пропусти."""


def _client() -> GigaChat:
    kwargs = dict(
        credentials=os.environ["GIGACHAT_CREDENTIALS"],
        scope=os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
        model=os.getenv("GIGACHAT_MODEL", "GigaChat-2-Pro"),
        verify_ssl_certs=os.getenv("GIGACHAT_VERIFY_SSL", "true").lower() == "true",
    )
    base_url = os.getenv("GIGACHAT_BASE_URL")
    if base_url:
        kwargs["base_url"] = base_url
    return GigaChat(**kwargs)


def _extract_sync(image_path: str) -> str:
    with _client() as client:
        with open(image_path, "rb") as f:
            uploaded = client.upload_file(f, purpose="general")
        file_id = getattr(uploaded, "id_", None) or getattr(uploaded, "id")
        try:
            result = client.chat(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": PROMPT,
                            "attachments": [file_id],
                        }
                    ],
                    "temperature": 0.1,
                }
            )
            usage = getattr(result, "usage", None)
            if usage:
                log.info(
                    "Токены: запрос=%s, ответ=%s, всего=%s",
                    getattr(usage, "prompt_tokens", None),
                    getattr(usage, "completion_tokens", None),
                    getattr(usage, "total_tokens", None),
                )
        finally:
            try:
                client.delete_file(file_id)
            except Exception:
                pass
    return result.choices[0].message.content


async def extract_receipt_text(image_path: str) -> str:
    return await asyncio.to_thread(_extract_sync, str(image_path))


def ask_text(prompt: str) -> str:
    with _client() as client:
        result = client.chat({"messages": [{"role": "user", "content": prompt}], "temperature": 0.1})
    usage = getattr(result, "usage", None)
    if usage:
        log.info("Токены: всего=%s", getattr(usage, "total_tokens", None))
    return result.choices[0].message.content
