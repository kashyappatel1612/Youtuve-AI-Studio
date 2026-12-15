"""Gemini model fallback when a model's free daily limit is used up, and search words without any AI call.

Every HTTP call is mocked; no request leaves the machine.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from core.exceptions import AIProviderError
from services import ai_providers as ap
from services.auto_visuals_service import offline_stock_keywords

KEY = "AQ.test-secret-key-123"


def _resp(status: int, body: dict) -> mock.Mock:
    return mock.Mock(status_code=status, json=lambda: body, text=str(body))


def _ok(text: str = "hello") -> mock.Mock:
    return _resp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def _daily(seconds: int = 39436) -> mock.Mock:
    return _resp(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "You exceeded your current quota",
                                 "details": [
                                     {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                      "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
                                     {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": f"{seconds}s"}]}})


def _per_minute() -> mock.Mock:
    return _resp(429, {"error": {"code": 429, "message": "You exceeded your current quota",
                                 "details": [
                                     {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                      "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
                                     {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}})


def _retired() -> mock.Mock:
    return _resp(404, {"error": {"code": 404, "status": "NOT_FOUND", "message": "This model is no longer available"}})


class TestGeminiFallback(unittest.TestCase):
    def setUp(self) -> None:
        ap._GEMINI_UNAVAILABLE.clear()
        self.addCleanup(ap._GEMINI_UNAVAILABLE.clear)
        sleep = mock.patch.object(ap.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def provider(self, fallbacks=("gemini-flash-latest", "gemini-3.5-flash-lite")) -> ap.GeminiProvider:
        return ap.GeminiProvider(KEY, "gemini-3-flash-preview", fallback_models=fallbacks)

    @staticmethod
    def models(post: mock.Mock) -> list[str]:
        return [c.args[0].split("/models/")[1].split(":")[0] for c in post.call_args_list]

    def test_daily_limit_moves_to_next_model_and_is_remembered(self) -> None:
        p = self.provider()
        with mock.patch.object(ap.requests, "post", side_effect=[_daily(), _ok("first")]) as post:
            self.assertEqual(p.generate("sys", "user"), "first")
        self.assertEqual(self.models(post), ["gemini-3-flash-preview", "gemini-flash-latest"])
        self.assertEqual((p.model_name, p.used_fallback, p.configured_model), ("gemini-flash-latest", True, "gemini-3-flash-preview"))
        self.sleep.assert_not_called()  # a daily limit is never waited out
        left = ap.gemini_unavailable_models()["gemini-3-flash-preview"]
        self.assertAlmostEqual(left["seconds_left"], 39436, delta=5)
        self.assertIn("about 11 hours", left["reason"])
        # The next call (a new provider object, as each studio step makes) skips the used-up model.
        with mock.patch.object(ap.requests, "post", side_effect=[_ok("second")]) as post:
            self.assertEqual(self.provider().generate("sys", "user"), "second")
        self.assertEqual(self.models(post), ["gemini-flash-latest"])

    def test_retired_model_and_per_minute_limit(self) -> None:
        with mock.patch.object(ap.requests, "post", side_effect=[_retired(), _per_minute(), _ok("ok")]) as post:
            self.assertEqual(self.provider().generate("sys", "user"), "ok")
        # Retired model skipped; the per-minute limit on the next one is waited out, not skipped.
        self.assertEqual(self.models(post), ["gemini-3-flash-preview", "gemini-flash-latest", "gemini-flash-latest"])
        self.sleep.assert_called_once_with(7.0)
        self.assertIn("gemini-3-flash-preview", ap.gemini_unavailable_models())
        self.assertNotIn("gemini-flash-latest", ap.gemini_unavailable_models())

    def test_all_used_up_explains_and_never_shows_the_key(self) -> None:
        with mock.patch.object(ap.requests, "post", side_effect=[_daily(), _daily(3000), _daily(120)]):
            with self.assertRaises(AIProviderError) as ctx:
                self.provider().generate("sys", "user")
        msg = str(ctx.exception)
        for part in ("gemini-3-flash-preview", "gemini-flash-latest", "gemini-3.5-flash-lite", "free daily limit", "billing"):
            self.assertIn(part, msg)
        self.assertNotIn(KEY, msg)
        with mock.patch.object(ap.requests, "post") as post:  # nothing left to try: no request at all
            with self.assertRaises(AIProviderError):
                self.provider().generate("sys", "user")
            post.assert_not_called()

    def test_other_errors_are_not_hidden_and_fallback_can_be_turned_off(self) -> None:
        bad = _resp(400, {"error": {"message": f"API key {KEY} not valid"}})
        with mock.patch.object(ap.requests, "post", side_effect=[bad]) as post:
            with self.assertRaises(AIProviderError) as ctx:
                self.provider().generate("sys", "user")
        self.assertEqual(post.call_count, 1)
        self.assertIn("400", str(ctx.exception))
        self.assertNotIn(KEY, str(ctx.exception))
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": ""}):
            self.assertEqual(ap.gemini_fallback_models(), ())
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": " a-model , b-model "}):
            self.assertEqual(ap.gemini_fallback_models(), ("a-model", "b-model"))
        with mock.patch.object(ap.requests, "post", side_effect=[_daily()]) as post:
            with self.assertRaises(AIProviderError):
                self.provider(fallbacks=()).generate("sys", "user")
        self.assertEqual(post.call_count, 1)


class TestOfflineKeywords(unittest.TestCase):
    def test_filmable_phrases_from_script_hints(self) -> None:
        hint = ("Close-up of a sensor on a railway track, followed by an engineer looking at a tablet showing "
                "green checkmarks. Split screen: Legacy vs AI Tech.")
        self.assertEqual(offline_stock_keywords(hint), ["sensor", "railway track", "engineer"])
        self.assertEqual(
            offline_stock_keywords("Fast-paced cinematic shots of an Indian Express train passing by, transitioning "
                                   "into a digital grid overlaying a map of India."),
            ["express train", "digital grid", "map"],
        )
        self.assertEqual(offline_stock_keywords("B-roll of students using laptops in a library"), ["students", "laptops", "library"])
        self.assertEqual(offline_stock_keywords("", "How AI is Secretly Running Indian Railways"), ["ai", "indian railways"])
        self.assertEqual(offline_stock_keywords("", ""), [])


if __name__ == "__main__":
    unittest.main()
