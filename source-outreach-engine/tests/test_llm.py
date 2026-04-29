import unittest
from unittest.mock import patch

from src.llm import LLMConfigurationError, ModelCandidate, generate_text_with_metadata


class LLMRoutingTests(unittest.TestCase):
    def test_bare_model_defaults_to_gemini_provider(self) -> None:
        with patch("src.llm._ensure_provider_configured"), patch("src.llm._wait_for_rate_limit"), patch(
            "src.llm._invoke_candidate",
            return_value=("ok", {"provider": "gemini", "model": "gemini:gemini-2.5-flash-lite"}),
        ) as mocked_invoke:
            text, metadata = generate_text_with_metadata("hello", model="gemini-2.5-flash-lite")
        candidate = mocked_invoke.call_args.args[0]
        self.assertEqual(candidate, ModelCandidate(provider="gemini", model_name="gemini-2.5-flash-lite"))
        self.assertEqual(text, "ok")
        self.assertEqual(metadata["model"], "gemini:gemini-2.5-flash-lite")

    def test_missing_provider_configuration_skips_to_next_candidate(self) -> None:
        with patch(
            "src.llm._ensure_provider_configured",
            side_effect=[LLMConfigurationError("missing groq"), None],
        ), patch("src.llm._wait_for_rate_limit"), patch(
            "src.llm._invoke_candidate",
            return_value=("fallback ok", {"provider": "gemini", "model": "gemini:gemini-2.5-flash-lite"}),
        ) as mocked_invoke:
            text, metadata = generate_text_with_metadata(
                "hello",
                model=["groq:llama-3.1-8b-instant", "gemini:gemini-2.5-flash-lite"],
            )
        candidate = mocked_invoke.call_args.args[0]
        self.assertEqual(candidate, ModelCandidate(provider="gemini", model_name="gemini-2.5-flash-lite"))
        self.assertEqual(text, "fallback ok")
        self.assertEqual(metadata["provider"], "gemini")

    def test_temporary_failure_falls_through_to_next_provider(self) -> None:
        calls: list[ModelCandidate] = []

        def invoke(candidate: ModelCandidate, *_args, **_kwargs):
            calls.append(candidate)
            if candidate.provider == "gemini":
                raise RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 9s.")
            return "groq ok", {"provider": "groq", "model": "groq:llama-3.1-8b-instant"}

        with patch("src.llm._ensure_provider_configured"), patch("src.llm._wait_for_rate_limit"), patch(
            "src.llm._invoke_candidate",
            side_effect=invoke,
        ):
            text, metadata = generate_text_with_metadata(
                "hello",
                model=["gemini:gemini-2.5-flash-lite", "groq:llama-3.1-8b-instant"],
            )
        self.assertEqual(
            calls,
            [
                ModelCandidate(provider="gemini", model_name="gemini-2.5-flash-lite"),
                ModelCandidate(provider="groq", model_name="llama-3.1-8b-instant"),
            ],
        )
        self.assertEqual(text, "groq ok")
        self.assertEqual(metadata["model"], "groq:llama-3.1-8b-instant")
