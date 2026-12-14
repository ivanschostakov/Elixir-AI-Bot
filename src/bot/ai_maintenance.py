import os

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
    Message,
)


LINKS = (
    ("Калькулятор на сайте", "https://elixirpeptide.ru/calc/"),
    ("Дозировки пептидов", "https://elixirpeptide.ru/personal/dozirovki/?login=yes"),
    ("Android — Google Play", "https://play.google.com/store/apps/details?id=com.elixirpeptide.elixirpeptide"),
    ("iPhone — App Store", "https://apps.apple.com/ru/app/elixir-peptide/id6817568156"),
    ("Чат в Telegram", "https://t.me/peptide_rus"),
)
CALCULATOR, DOSAGES, ANDROID, IOS, CHAT = (url for _, url in LINKS)
NOTICE = (
    "Наш ИИ-эксперт временно недоступен — проводим технические доработки. "
    "Приносим извинения за неудобства! "
    "<i>По окончании техработ сообщим вам первыми.</i>\n\n"
    "Для расчётов по дозировке вы можете воспользоваться "
    f'<a href="{CALCULATOR}"><b>калькулятором на нашем сайте</b></a>.\n\n'
    f'Если необходимы дозировки пептидов — <a href="{DOSAGES}">ссылка здесь</a>.\n\n'
    "За консультацией врача можно обратиться в приложении ElixirPeptide: "
    "откройте чат и выберите ветку «Врачебная консультация».\n\n"
    "📲 Скачать приложение:\n\n"
    f'<a href="{ANDROID}">Android — Google Play</a>\n\n'
    f'<a href="{IOS}">iPhone — App Store</a> или <a href="{CHAT}">наш чат в Telegram</a>.\n\n'
    "Спасибо за понимание! 💙"
)


def maintenance_enabled() -> bool:
    return os.getenv("AI_EXPERT_MAINTENANCE", "").strip().lower() in {"1", "true", "yes", "on"}


async def show_ai_maintenance(message: Message, *, guest: bool = False) -> bool:
    if not maintenance_enabled():
        return False
    exempt_bot_id = os.getenv("AI_EXPERT_MAINTENANCE_EXEMPT_BOT_ID", "").strip()
    if exempt_bot_id.isdecimal() and str(getattr(getattr(message, "bot", None), "id", None)) == exempt_bot_id:
        return False
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, url=url)] for label, url in LINKS
    ])
    preview = LinkPreviewOptions(is_disabled=True)
    if guest:
        await message.answer_guest_query(result=InlineQueryResultArticle(
            id=f"maintenance:{message.message_id}",
            title="ИИ-эксперт временно недоступен",
            input_message_content=InputTextMessageContent(
                message_text=NOTICE, parse_mode="HTML", link_preview_options=preview,
            ),
            reply_markup=markup,
        ))
    else:
        await message.answer(NOTICE, parse_mode="HTML", reply_markup=markup, link_preview_options=preview)
    return True
