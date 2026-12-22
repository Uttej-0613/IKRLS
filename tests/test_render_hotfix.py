"""Targeted middleware regression tests for the 2026-12-21 production hotfix."""
import asyncio
import os
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import render_app as public


class RenderHotfixTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(public.app, base_url="https://test.example")

    def tearDown(self):
        self.client.close()
        for guest in public.guests.values():
            guest.last_seen = time.monotonic() - public.IDLE_SECONDS - 1
        public.prune()

    def test_read_endpoints_not_charged_to_write_budget(self):
        self.assertEqual(self.client.get("/api/documents").status_code, 200)
        token = self.client.cookies.get(public.COOKIE)
        guest = public.guests[token.split(".")[0]]
        guest.requests.extend([time.monotonic()] * public.REQUESTS_PER_MINUTE)
        for _ in range(5):
            self.assertEqual(self.client.get("/api/capabilities").status_code, 200)
            self.assertEqual(self.client.get("/api/conversations").status_code, 200)
        blocked = self.client.post("/api/conversations", json={"title": "test"})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked.headers)

    def test_upload_budget_matches_backend_configuration(self):
        with patch.dict(os.environ, {"IKRLS_GUEST_MAX_FILE_MB": "25",
                                     "IKRLS_GUEST_MAX_UPLOAD_BATCH": "5"}):
            self.assertGreater(public.request_body_limit("/api/upload"), 11 * 1024 * 1024)
            self.assertEqual(public.request_body_limit("/api/answer"), 16 * 1024)

    def test_effective_file_size_consistent_with_transport(self):
        from core.resource_limits import guest_upload_limits
        with patch.dict(os.environ, {"IKRLS_GUEST_MAX_FILE_MB": "1000", "IKRLS_GUEST_MAX_REQUEST_MB": "42"}):
            limits = guest_upload_limits()
            self.assertEqual(limits["max_file_mb"], 40)
            self.assertEqual(public.request_body_limit("/api/upload/jobs"), 42 * 1024 * 1024)
            caps = self.client.get("/api/capabilities").json()
            self.assertEqual(caps["limits"]["max_file_mb"], 40)

    def test_expensive_worker_classification(self):
        self.assertFalse(public.is_expensive("/api/capabilities", "GET"))
        self.assertFalse(public.is_expensive("/api/conversations", "POST"))
        self.assertTrue(public.is_expensive("/api/upload", "POST"))
        self.assertTrue(public.is_expensive("/api/conversations/abc/messages", "POST"))
        self.assertTrue(public.is_expensive("/api/answer", "POST"))

    def test_spooled_replay_preserves_large_request(self):
        async def run():
            data = b"x" * (1024 * 1024 + 123)
            delivered = False

            async def source():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": data, "more_body": False}
                return {"type": "http.disconnect"}

            replay, spool = await public.bounded_body(source, len(data) + 1, 10)
            try:
                received = bytearray()
                while True:
                    part = await replay()
                    received.extend(part["body"])
                    if not part.get("more_body", False):
                        break
                self.assertEqual(bytes(received), data)
            finally:
                spool.close()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
