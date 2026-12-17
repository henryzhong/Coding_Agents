from __future__ import annotations

import asyncio
from pathlib import Path

from coding_harness.memory.base import GuardedBackend, MemoryBackend
from coding_harness.memory.store import FourLayerMemory


def test_l1_immutable_and_content_addressed(tmp_path):
    mem = FourLayerMemory(tmp_path / "store", run_name="r")
    mem.record_episode("t1", "first episode", "done")
    files = list((tmp_path / "store" / "transcripts").glob("*.jsonl"))
    assert files
    before = files[0].read_bytes()
    mem.record_episode("t1", "second episode", "done")
    # same session appends; earlier bytes never change
    assert files[0].read_bytes().startswith(before)


def test_failure_derives_note_success_derives_sketch(tmp_path):
    mem = FourLayerMemory(tmp_path / "store", run_name="r")
    mem.record_episode("deploy-x", "variable undefined in template", "failed")
    mem.record_episode("deploy-y", "vault flow worked", "done")
    ids = [p.stem for p in (tmp_path / "store" / "notes").glob("*.md")]
    assert any(i.startswith("live_") for i in ids)
    assert "sketch_deploy-y" in ids


def test_infra_noise_not_promoted(tmp_path):
    mem = FourLayerMemory(tmp_path / "store", run_name="r")
    mem.record_episode("t", "HTTP 429 rate limit", "failed")
    assert not list((tmp_path / "store" / "notes").glob("live_*.md"))


def test_dream_rebuilds_l4(tmp_path):
    mem = FourLayerMemory(tmp_path / "store", run_name="r")
    mem.record_episode("t", "learned something", "done")
    mem.write_learning("always syntax-check before publish", "t")
    report = mem.dream()
    assert isinstance(report, dict)
    l4 = (tmp_path / "store" / "MEMORY.md").read_text()
    assert len(l4.encode()) <= 25 * 1024


def test_guarded_backend_isolates_failures():
    class Broken(MemoryBackend):
        def record_episode(self, *a, **k):
            raise RuntimeError("boom")

        def write_learning(self, *a, **k):
            raise RuntimeError("boom")

        def search(self, *a, **k):
            raise RuntimeError("boom")

        def recent_episodes(self, *a, **k):
            raise RuntimeError("boom")

    guarded = GuardedBackend(Broken())
    guarded.record_episode("t", "s", "done")     # must not raise
    assert guarded.search("q") == []
    assert guarded.recent_episodes() == []
    assert len(guarded.errors) == 3


def test_deterministic_embedder():
    from coding_harness.memory.graphiti_backend import DeterministicEmbedder
    emb = DeterministicEmbedder(dim=128)
    v1 = asyncio.run(emb.create("ansible vault"))
    v2 = asyncio.run(emb.create("ansible vault"))
    v3 = asyncio.run(emb.create("totally different text"))
    assert v1 == v2 and v1 != v3
    batch = asyncio.run(emb.create_batch(["a", "b"]))
    assert len(batch) == 2 and len(batch[0]) == 128