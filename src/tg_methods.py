import asyncio
import logging
import phonenumbers
import re

from telethon import TelegramClient
from typing import Iterable, Optional

from telethon.errors import UsernameInvalidError, UsernameNotOccupiedError
from telethon.tl.functions.contacts import ImportContactsRequest
from telethon.tl.types import InputPhoneContact

from config import TELETHON_API_ID, TELETHON_API_HASH

logger = logging.getLogger("telethon")
client = TelegramClient(TELETHON_API_ID, TELETHON_API_ID, TELETHON_API_HASH)


async def connect_lookup_client() -> None:
    # Bot API polling does not need a Telegram user session.
    try:
        async with asyncio.timeout(8):
            await client.connect()
            if await client.is_user_authorized():
                return
        logger.warning("Telethon session is not authorized; contact lookups are unavailable")
    except Exception as error:
        logger.warning("Telethon contact lookups are unavailable (%s)", type(error).__name__)
    try:
        await client.disconnect()
    except Exception as error:
        logger.warning("Telethon disconnect failed (%s)", type(error).__name__)


def normalize_phone(raw: str, default_regions: Iterable[str] = ("AM", "RU", "UA", "BY", "AZ", "KZ", "KG", "MD", "TJ", "TM", "UZ", "GE")) -> Optional[str]:
    def _clean(x: str) -> str:
        x = x.strip()
        if x.startswith("+"): return "+" + re.sub(r"\D", "", x[1:])
        return re.sub(r"\D", "", x)

    s = _clean(raw)
    if not s: return None

    if s.startswith("+"):
        try:
            n = phonenumbers.parse(s, None)
            return phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164) if phonenumbers.is_valid_number(n) else None
        except phonenumbers.NumberParseException: return None

    for region in default_regions:
        try:
            n = phonenumbers.parse(s, region)
            if phonenumbers.is_valid_number(n): return phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164)
        except phonenumbers.NumberParseException: continue

    return raw

async def get_user_id_by_phone(phone: str):
    if not client.is_connected():
        return None
    normalized = normalize_phone(phone)
    result = await client(ImportContactsRequest([InputPhoneContact(client_id=0, phone=normalized, first_name="x", last_name="")]))
    if result.users: return result.users[0].id
    return None

async def get_user_id_by_username(username: str):
    if not client.is_connected():
        return None
    try:
        entity = await client.get_entity(username)
        return entity.id
    except (UsernameNotOccupiedError, UsernameInvalidError, ValueError): return None
