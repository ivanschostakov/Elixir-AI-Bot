from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.types import Message

from src.bot.handlers.user import dose_user_router, expert_user_router, handle_unavailable_broadcast


class BroadcastCommandRoutingTests(IsolatedAsyncioTestCase):
    async def test_broadcast_commands_do_not_reach_the_ai_fallback(self):
        async with Bot("123:test").context() as bot:
            for router in (expert_user_router, dose_user_router):
                handlers = router.message.handlers
                blocked = next(i for i, handler in enumerate(handlers) if handler.callback is handle_unavailable_broadcast)
                chat = next(i for i, handler in enumerate(handlers) if handler.callback.__name__ == "handle_text_message")
                self.assertLess(blocked, chat)
                command_filter = handlers[blocked].filters[0]
                for payload in ("/send all\u00a0\n\nТестовый пост", "/stop_send"):
                    with self.subTest(text=payload):
                        message = Message.model_validate({
                            "message_id": 1, "date": 0, "chat": {"id": 1, "type": "private"},
                            "text": payload,
                        }, context={"bot": bot})
                        self.assertTrue(await command_filter.call(message, bot=bot))
                message = Message.model_validate({
                    "message_id": 2, "date": 0, "chat": {"id": 1, "type": "private"},
                    "text": "Обычный вопрос",
                }, context={"bot": bot})
                self.assertFalse(await command_filter.call(message, bot=bot))

        message = AsyncMock()
        await handle_unavailable_broadcast(message)
        message.answer.assert_awaited_once_with("У вашего аккаунта нет доступа к рассылкам в этом боте.")
