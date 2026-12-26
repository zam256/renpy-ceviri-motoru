from pathlib import Path
from fastapi.testclient import TestClient

from renpy_tr.engines.base import TranslationItem
from renpy_tr.engines.local_nmt import LocalNmtEngine, check_local_nmt_status
from renpy_tr.server import create_app
from renpy_tr.storage import Storage
from renpy_tr.tags import validate_entry


def test_local_nmt_status_and_api(tmp_path: Path):
    status = check_local_nmt_status()
    assert status["available"] is True
    assert isinstance(status["cuda_devices"], int) and status["cuda_devices"] >= 0
    assert any(m["key"] == "opus-en-tr" for m in status["models"])

    db = Storage(tmp_path / "api_nmt.db")
    client = TestClient(create_app(db))
    r = client.get("/api/engines/status")
    assert r.status_code == 200
    assert "local_nmt" in r.json()
    assert r.json()["local_nmt"]["available"] is True


async def _run_sample():
    eng = LocalNmtEngine(model="opus-en-tr")
    items = [
        TranslationItem(id=1, source_text="Hello [alex], how are you today?"),
        TranslationItem(id=2, source_text="{i}I have to pack my bags and leave.{/i}"),
        TranslationItem(id=3, source_text="Good morning!\nLet's go to the station."),
    ]
    return await eng.translate_batch(items, glossary=[{"source_term": "Alex", "target_term": "Alex", "mode": "preserve"}])


def test_local_nmt_opus_preserves_tags_and_translates():
    import asyncio

    status = check_local_nmt_status()
    opus_entry = next(m for m in status["models"] if m["key"] == "opus-en-tr")
    if not opus_entry["downloaded"]:
        return

    res = asyncio.run(_run_sample())
    assert len(res) == 3
    for r, src in zip(
        res,
        [
            "Hello [alex], how are you today?",
            "{i}I have to pack my bags and leave.{/i}",
            "Good morning!\nLet's go to the station.",
        ],
    ):
        assert r.error is None
        assert r.translated_text
        errs = [q for q in validate_entry(src, r.translated_text) if q["severity"] == "error"]
        assert errs == []
