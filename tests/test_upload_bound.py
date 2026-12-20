from types import SimpleNamespace
from fastapi.testclient import TestClient
from backend import api

def test_oversized_upload_does_not_ingest(monkeypatch):
    monkeypatch.setattr(api, "MAX_FILE_SIZE_BYTES", 16)
    monkeypatch.setattr(api, "engine", SimpleNamespace(documents={}, ingest_files=lambda files: (_ for _ in ()).throw(AssertionError("oversize ingested"))))
    result = TestClient(api.app).post("/api/upload", files={"files": ("large.txt", b"x"*17,"text/plain")})
    assert result.status_code == 200
    assert result.json()["results"][0]["status"] == "error"

def test_upload_reads_only_limit_plus_one(monkeypatch):
    import asyncio
    class File:
        filename = "large.txt"
        async def read(self, size=-1):
            assert size == 17
            return b"x"*17
    monkeypatch.setattr(api, "MAX_FILE_SIZE_BYTES", 16)
    monkeypatch.setattr(api, "engine", SimpleNamespace(documents={}))
    assert asyncio.run(api.upload([File()]))["results"][0]["status"] == "error"
