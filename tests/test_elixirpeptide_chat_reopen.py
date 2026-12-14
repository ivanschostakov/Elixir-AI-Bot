import os
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from src.ai.client import ProfessorClient, turn_model_overrides
from src.bot.ai_maintenance import show_ai_maintenance
from src.bot.main import use_elixirpeptide_chat_models


class ElixirPeptideChatTests(IsolatedAsyncioTestCase):
    async def test_pause_is_bypassed_only_for_configured_bot(self):
        active = SimpleNamespace(bot=SimpleNamespace(id=123), answer=AsyncMock())
        other = SimpleNamespace(bot=SimpleNamespace(id=456), answer=AsyncMock())
        no_bot = SimpleNamespace(bot=None, answer=AsyncMock())
        with patch.dict(os.environ, {"AI_EXPERT_MAINTENANCE": "true", "AI_EXPERT_MAINTENANCE_EXEMPT_BOT_ID": "123"}):
            self.assertFalse(await show_ai_maintenance(active))
            self.assertTrue(await show_ai_maintenance(other))
            self.assertTrue(await show_ai_maintenance(no_bot))
        active.answer.assert_not_awaited()
        other.answer.assert_awaited_once()

    async def test_chat_model_follows_tier_only_inside_elixirpeptide_dispatcher(self):
        async with ProfessorClient("test-key", keyword="professor") as free, ProfessorClient("test-key", keyword="new") as premium:
            async def models(*_args):
                selected = []
                for client in (free, premium):
                    with patch.object(client.responses, "create", new=AsyncMock(return_value=SimpleNamespace(output=[]))) as send:
                        await client._create_v2_response("conv_test", "test", None, trace_id="test", stage_name="test")
                        selected.append(send.await_args.kwargs["model"])
                return selected

            defaults = await models()
            self.assertEqual(await use_elixirpeptide_chat_models(models, None, {}), ["gpt-5.4-mini", "gpt-5.4"])
            self.assertEqual(await models(), defaults)
            self.assertIsNone(turn_model_overrides.get())

    async def test_model_override_is_restored_after_error(self):
        async def fail(*_args):
            raise RuntimeError("test")

        with self.assertRaises(RuntimeError):
            await use_elixirpeptide_chat_models(fail, None, {})
        self.assertIsNone(turn_model_overrides.get())
