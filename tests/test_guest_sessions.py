"""Regression checks for the public Render entrypoint using real SQLite engines."""
import asyncio
import time
import unittest
import os
from unittest.mock import patch
from fastapi.testclient import TestClient
import render_app as public


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.a = TestClient(public.app, base_url="https://test.example")
        self.b = TestClient(public.app, base_url="https://test.example")

    def tearDown(self):
        self.a.close()
        self.b.close()
        for guest in public.guests.values():
            guest.last_seen = time.monotonic() - public.IDLE_SECONDS - 1
        public.prune()

    def test_isolation_upload_chat_delete(self):
        self.assertEqual(self.a.get("/api/health").json(), {"status": "ok", "guest": True})
        response = self.a.get("/api/documents")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertIn("no-store", response.headers["cache-control"])
        txt = b"Photosynthesis converts sunlight into chemical energy. Chlorophyll absorbs visible light."
        uploaded = self.a.post("/api/upload", files={"files": ("private.txt", txt, "text/plain")})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        self.assertEqual(uploaded.json()["results"][0]["status"], "ok")
        self.assertEqual(self.a.get("/api/documents/private.txt/content").status_code, 200)
        conv = self.a.post("/api/conversations", json={"title": "Private study"}).json()
        cid = conv["id"]
        self.assertEqual(self.a.post(f"/api/conversations/{cid}/messages", json={"question": "What does photosynthesis convert?"}).status_code, 200)
        self.assertEqual(self.b.get("/api/documents").json(), [])
        self.assertEqual(self.b.get("/api/conversations").json(), [])
        self.assertEqual(self.b.get("/api/documents/private.txt/content").status_code, 404)
        self.assertEqual(self.b.delete("/api/documents/private.txt").status_code, 404)
        self.assertEqual(self.b.get(f"/api/conversations/{cid}").status_code, 404)
        self.assertEqual(self.b.delete(f"/api/conversations/{cid}").status_code, 404)
        self.b.delete("/api/documents")
        self.assertEqual(len(self.a.get("/api/documents").json()), 1)
        self.assertEqual(len(self.a.get("/api/conversations").json()), 1)
        # Untrusted old basic-auth header must no longer be needed.
        self.assertEqual(self.a.get("/api/documents", headers={"Authorization": "Basic invalid"}).status_code, 200)

    def test_cookie_tampering_and_cross_origin(self):
        self.a.get("/api/documents")
        cookie = self.a.cookies.get(public.COOKIE)
        self.b.cookies.set(public.COOKIE, cookie[:-1] + ("0" if cookie[-1] != "0" else "1"))
        r = self.b.get("/api/documents")
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(self.b.cookies.get(public.COOKIE, domain="test.example", path="/"), cookie)
        self.assertEqual(self.a.delete("/api/documents", headers={"Origin": "https://evil.example"}).status_code, 403)

    @patch.dict(os.environ, {"IKRLS_GUEST_MAX_FILE_MB": "5", "IKRLS_GUEST_MAX_DOCS": "5"})
    def test_expiry_and_limits(self):
        self.a.get("/api/documents")
        key = self.a.cookies.get(public.COOKIE).split(".")[0]
        g = public.guests[key]
        self.assertTrue(g.path.exists())
        g.last_seen -= public.IDLE_SECONDS + 1
        public.prune()
        self.assertFalse(g.path.exists())
        self.assertEqual(self.a.get("/api/documents").json(), [])
        oversized = self.a.post("/api/upload", files={"files": ("big.txt", b"x" * (5 * 1024 * 1024 + 1), "text/plain")})
        self.assertEqual(oversized.json()["results"][0]["status"], "error")
        self.assertEqual(self.a.post("/api/answer", json={"question": "x" * 17000}).status_code, 413)
        for n in range(5):
            r = self.a.post("/api/upload", files={"files": (f"{n}.txt", f"Biology experiment number {n} demonstrates a unique result.".encode(), "text/plain")})
            self.assertEqual(r.json()["results"][0]["status"], "ok")
        r = self.a.post("/api/upload", files={"files": ("sixth.txt", b"Unique additional research material.", "text/plain")})
        self.assertEqual(r.json()["results"][0]["status"], "error")
        self.assertEqual(len(self.a.get("/api/documents").json()), 5)

    def test_cookie_issued_before_react(self):
        # No built frontend in this unit environment, so root may be 404;
        # middleware still issues the cookie before subsequent API calls.
        r = self.a.get("/")
        self.assertIn(public.COOKIE, r.headers["set-cookie"])
        self.assertEqual(self.a.get("/api/documents").status_code, 200)
        self.assertEqual(len(public.guests), 1)


if __name__ == "__main__":
    unittest.main()
