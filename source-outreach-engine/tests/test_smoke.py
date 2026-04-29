import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from src.export import build_email_message
from src import llm as llm_module
from src.llm import LLMCooldownError, LLMConfigurationError, generate_text


class SmokeTests(unittest.TestCase):
    def test_export_multipart_alternative(self) -> None:
        draft = {
            "subject": "Test Pitch",
            "email": "editor@magazine.com",
            "body": "Hi Editor,\n\nHere is a list:\n• Item 1\n• Item 2\n\nSite: https://fuelingcuriosity.com/game",
        }

        msg = build_email_message(draft, "Taylor Bloomquist", "taylor@fuelingcuriosity.com")
        self.assertEqual(msg.get_content_type(), "multipart/alternative")
        self.assertEqual(msg["Subject"], "Test Pitch")
        self.assertEqual(msg["To"], "editor@magazine.com")

        payloads = msg.get_payload()
        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0].get_content_type(), "text/plain")
        self.assertEqual(payloads[1].get_content_type(), "text/html")

        html_content = payloads[1].get_payload(decode=True).decode("utf-8")
        self.assertIn("<ul>", html_content)
        self.assertIn("<li>Item 1</li>", html_content)
        self.assertIn('href="https://fuelingcuriosity.com/game"', html_content)

    def test_export_followup_keeps_reply_headers_without_inlining_fake_quote(self) -> None:
        draft = {
            "subject": "Follow up",
            "email": "editor@magazine.com",
            "body": "Hi Editor,\n\nJust following up once.",
            "reply_target_message_id": "<msg-1@example.com>",
        }

        msg = build_email_message(draft, "Taylor Bloomquist", "taylor@fuelingcuriosity.com")
        payloads = msg.get_payload()
        text_content = payloads[0].get_payload(decode=True).decode("utf-8")
        html_content = payloads[1].get_payload(decode=True).decode("utf-8")

        self.assertEqual(msg["In-Reply-To"], "<msg-1@example.com>")
        self.assertEqual(msg["References"], "<msg-1@example.com>")
        self.assertNotIn("Taylor Bloomquist wrote:", text_content)
        self.assertNotIn("<blockquote>", html_content)

    def test_llm_requires_key(self) -> None:
        original_key = os.environ.pop("GEMINI_API_KEY", None)
        original_google_key = os.environ.pop("GOOGLE_API_KEY", None)
        try:
            with self.assertRaises(LLMConfigurationError):
                generate_text("hello")
        finally:
            if original_key is not None:
                os.environ["GEMINI_API_KEY"] = original_key
            if original_google_key is not None:
                os.environ["GOOGLE_API_KEY"] = original_google_key

    def test_llm_reports_cooldown_window(self) -> None:
        original_cooldown = llm_module.COOLDOWN_UNTIL
        original_key = os.environ.get("GEMINI_API_KEY")
        original_model_cooldowns = dict(llm_module.MODEL_COOLDOWNS)
        original_client = llm_module.CONFIGURED_CLIENT
        retry_at = datetime.now(UTC) + timedelta(seconds=30)
        llm_module.MODEL_COOLDOWNS = {
            "gemini-2.5-flash-lite": retry_at,
            "gemini-2.5-flash": retry_at,
            "gemini-flash-latest": retry_at,
        }
        llm_module.COOLDOWN_UNTIL = retry_at
        os.environ["GEMINI_API_KEY"] = "test-key"
        try:
            with self.assertRaises(LLMCooldownError) as exc:
                generate_text("hello")
            self.assertIn("cooldown", str(exc.exception).lower())
            self.assertIn("resume after", str(exc.exception).lower())
        finally:
            llm_module.COOLDOWN_UNTIL = original_cooldown
            llm_module.MODEL_COOLDOWNS = original_model_cooldowns
            llm_module.CONFIGURED_CLIENT = original_client
            if original_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = original_key

    def test_llm_rotates_to_next_model_on_usage_limit(self) -> None:
        original_key = os.environ.get("GEMINI_API_KEY")
        original_configured = llm_module.CONFIGURED_API_KEY
        original_model_cooldowns = dict(llm_module.MODEL_COOLDOWNS)
        original_cooldown = llm_module.COOLDOWN_UNTIL
        original_client = llm_module.CONFIGURED_CLIENT
        os.environ["GEMINI_API_KEY"] = "test-key"
        llm_module.CONFIGURED_API_KEY = ""
        llm_module.CONFIGURED_CLIENT = None
        llm_module.MODEL_COOLDOWNS = {}
        llm_module.COOLDOWN_UNTIL = None

        created_models: list[str] = []

        class FakeModels:
            def generate_content(self, *, model: str, contents: str, config=None):
                created_models.append(model)
                if model == "gemini-2.5-flash-lite":
                    raise RuntimeError("429 rate limit exceeded. Please retry in 7s")

                class Response:
                    text = "rotated-success"

                return Response()

        class FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                self.models = FakeModels()

        try:
            with patch("src.llm.genai.Client", FakeClient), patch("src.llm._wait_for_rate_limit"):
                result = generate_text(
                    "hello",
                    model=["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-flash-latest"],
                )
            self.assertEqual(result, "rotated-success")
            self.assertEqual(created_models, ["gemini-2.5-flash-lite", "gemini-2.5-flash"])
            self.assertIn("gemini-2.5-flash-lite", llm_module.MODEL_COOLDOWNS)
            self.assertNotIn("gemini-2.5-flash", llm_module.MODEL_COOLDOWNS)
        finally:
            llm_module.CONFIGURED_API_KEY = original_configured
            llm_module.CONFIGURED_CLIENT = original_client
            llm_module.MODEL_COOLDOWNS = original_model_cooldowns
            llm_module.COOLDOWN_UNTIL = original_cooldown
            if original_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = original_key

    def test_llm_enters_cooldown_only_when_all_models_exhausted(self) -> None:
        original_key = os.environ.get("GEMINI_API_KEY")
        original_configured = llm_module.CONFIGURED_API_KEY
        original_model_cooldowns = dict(llm_module.MODEL_COOLDOWNS)
        original_cooldown = llm_module.COOLDOWN_UNTIL
        original_client = llm_module.CONFIGURED_CLIENT
        os.environ["GEMINI_API_KEY"] = "test-key"
        llm_module.CONFIGURED_API_KEY = ""
        llm_module.CONFIGURED_CLIENT = None
        llm_module.MODEL_COOLDOWNS = {}
        llm_module.COOLDOWN_UNTIL = None

        class AlwaysLimitedModels:
            def generate_content(self, *, model: str, contents: str, config=None):
                raise RuntimeError("Resource exhausted. Rate limit hit. Please retry in 11s")

        class AlwaysLimitedClient:
            def __init__(self, *args, **kwargs) -> None:
                self.models = AlwaysLimitedModels()

        try:
            with patch("src.llm.genai.Client", AlwaysLimitedClient), patch("src.llm._wait_for_rate_limit"):
                with self.assertRaises(LLMCooldownError) as exc:
                    generate_text(
                        "hello",
                        model=["gemini-2.5-flash-lite", "gemini-2.5-flash"],
                    )
            self.assertIn("resume after", str(exc.exception).lower())
            self.assertIn("gemini-2.5-flash-lite", llm_module.MODEL_COOLDOWNS)
            self.assertIn("gemini-2.5-flash", llm_module.MODEL_COOLDOWNS)
        finally:
            llm_module.CONFIGURED_API_KEY = original_configured
            llm_module.CONFIGURED_CLIENT = original_client
            llm_module.MODEL_COOLDOWNS = original_model_cooldowns
            llm_module.COOLDOWN_UNTIL = original_cooldown
            if original_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = original_key


if __name__ == "__main__":
    unittest.main()
