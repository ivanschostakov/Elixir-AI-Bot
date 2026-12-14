from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from src.ai import telegram_mentor as shop
from src.ai.client import ProfessorClient
from src.bot.main import use_elixirpeptide_chat_models


class TelegramStorefrontTests(IsolatedAsyncioTestCase):
    async def test_link_uses_the_configured_site_only_after_a_catalog_hit(self):
        body = "Описание.\n\n" + shop.SHOP_SITE_MARKER
        self.assertEqual(shop.render_shop_site(body, {"catalog_hit": True}), "Описание.")

        async def in_elixirpeptide(*_):
            with patch.object(shop, "configured", return_value=True):
                with shop.telegram_readonly_catalog():
                    context = shop.catalog_context.get()
                    self.assertTrue(context["shop_only"])
                    self.assertEqual(shop.render_shop_site(body, context), "Описание.")
                    with patch.object(shop, "api", new=AsyncMock(return_value={"ok": True, "items": []})):
                        await shop.execute_tool(context, "search_catalog_products", {"query": "test"})
                    self.assertEqual(shop.render_shop_site(body, context), "Описание.")
                    with patch.object(shop, "api", new=AsyncMock(return_value={"ok": True, "items": [{"product_id": 7}]})) as api:
                        await shop.execute_tool(context, "search_catalog_products", {"query": "test"})
                        api.assert_awaited_once_with("/catalog", {"name": "search_catalog_products", "arguments": {"query": "test"}})
                    self.assertEqual(shop.render_shop_site(body, context), f"Описание.\n\nПосмотреть на сайте: {shop.SHOP_SITE_URL}")
                    self.assertEqual(shop.render_shop_site("Без предложения", context), "Без предложения")
                self.assertIsNone(shop.catalog_context.get())

        await use_elixirpeptide_chat_models(in_elixirpeptide, None, {})
        self.assertFalse(shop.telegram_storefront.get())

    async def test_plain_chat_uses_catalog_without_mentor_profile_tools(self):
        async def in_elixirpeptide(*_):
            async with ProfessorClient("test-key", keyword="professor") as client:
                with patch.object(shop, "configured", return_value=True), shop.telegram_readonly_catalog():
                    with patch.object(client.responses, "create", new=AsyncMock(return_value=SimpleNamespace(output=[]))) as create:
                        await client._create_v2_response("conv_test", "test", None, trace_id="test")
                    payload = create.await_args.kwargs
                    self.assertIn(shop.TELEGRAM_STOREFRONT_INSTRUCTIONS, payload["instructions"])
                    names = {tool.get("name") for tool in payload["tools"] if isinstance(tool, dict)}
                    self.assertEqual(names - {None}, shop.CATALOG_NAMES)
                    with patch.object(client.conversations, "create", new=AsyncMock(return_value=SimpleNamespace(id="conv_test"))):
                        with patch("src.ai.client.save_mentor_conversation") as save:
                            await client.create_conversation(user_id=123)
                            save.assert_called_once_with(123, "assistant:professor", "conv_test")

        await use_elixirpeptide_chat_models(in_elixirpeptide, None, {})
