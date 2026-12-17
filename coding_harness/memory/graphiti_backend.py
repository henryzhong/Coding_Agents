"""Graphiti temporal knowledge graph over embedded FalkorDBLite.

Serverless by design: ``redislite.FalkorDB`` runs the graph database in-process
(persistence = one local db file), and graphiti's ``FalkorDriver`` accepts that
client directly. Swapping to a Neo4j server later only changes ``_driver()``.

LLM / embedder wiring:
* entity extraction  -> OpenAIGenericClient against the Ark-compatible endpoint;
* embeddings         -> OpenAI-compatible embedder (model/base_url configurable);
  offline or keyless runs fall back to a deterministic hashing embedder so the
  full pipeline still runs (semantic quality is then test-grade only);
* reranking          -> pass-through cross-encoder (no external reranker API).

Every public method is failure-isolated: graphiti problems degrade to the
four-layer file memory, they never break a run.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("coding_harness.memory.graphiti")

try:
    from graphiti_core.cross_encoder.client import CrossEncoderClient
    from graphiti_core.embedder.client import EmbedderClient
except ImportError:                     # graphiti is an optional dependency
    EmbedderClient = object             # type: ignore[assignment,misc]
    CrossEncoderClient = object         # type: ignore[assignment,misc]


class DeterministicEmbedder(EmbedderClient):
    """Offline stand-in: hashed bag-of-words vector, L2-normalised.

    Subclasses graphiti's EmbedderClient (GraphitiClients validates with
    isinstance, duck typing is rejected). NOT semantic; it exists so offline
    runs and tests exercise the real graphiti code path without network.
    """

    def __init__(self, dim: int = 1024):
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in re.findall(r"[a-z0-9_]+", str(text).lower()):
            digest = hashlib.sha256(token.encode()).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def create(self, input_data) -> list[float]:
        if isinstance(input_data, str):
            return self._vec(input_data)
        return self._vec(" ".join(str(x) for x in input_data))

    async def create_batch(self, input_data_list: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in input_data_list]


class PassThroughReranker(CrossEncoderClient):
    """Keep retrieval order; no external reranker API."""

    async def rank(self, query: str, passages: list[str]) -> list[tuple[str, float]]:
        n = len(passages) or 1
        return [(p, 1.0 - i / (n + 1)) for i, p in enumerate(passages)]


def _thinking_off_client(config):
    """graphiti LLM client with DeepSeek thinking mode DISABLED.

    DeepSeek defaults to thinking-enabled; for structured JSON extraction that
    burns output budget and can truncate the JSON payload. json_object mode is
    required because DeepSeek does not support json_schema response_format.
    """
    import json as _json

    import openai
    from graphiti_core.llm_client.errors import EmptyResponseError, RateLimitError
    from graphiti_core.llm_client.openai_generic_client import OpenAIGenericClient

    class _ThinkingOff(OpenAIGenericClient):
        async def _generate_response(self, messages, response_model=None,
                                     max_tokens=8192, model_size=None, *, model=None):
            openai_messages = []
            for m in messages:
                m.content = self._clean_input(m.content)
                if m.role in ("user", "system"):
                    openai_messages.append({"role": m.role, "content": m.content})
            try:
                response = await self.client.chat.completions.create(
                    model=model or self.model,
                    messages=openai_messages,
                    temperature=self.temperature,
                    max_tokens=max_tokens,
                    response_format=self._build_response_format(response_model),
                    extra_body={"thinking": {"type": "disabled"}},
                )
                result = response.choices[0].message.content or ""
                if not result:
                    raise EmptyResponseError("LLM returned an empty response")
                return _json.loads(self._strip_code_fences(result))
            except openai.RateLimitError as e:
                raise RateLimitError from e

    return _ThinkingOff(config=config, structured_output_mode="json_object")


class GraphitiMemory:
    def __init__(self, settings):
        self.settings = settings
        # Privacy by default: graphiti ships PostHog telemetry; this platform
        # does not phone home unless the operator explicitly opts in.
        os.environ.setdefault("GRAPHITI_TELEMETRY_ENABLED", "false")
        # redislite writes `dir '<path>'` into its server config; a relative
        # path fails to start the embedded server, so always absolutize.
        self.db_path = Path(settings.graphiti_path).resolve()
        self.db_path.mkdir(parents=True, exist_ok=True)
        self._graphiti = None
        self._failed = False
        self._loop = None
        self._loop_thread = None

    def _run(self, coro):
        """All graphiti IO lives on ONE persistent loop.

        The embedded async client binds its connections to the loop of the
        first call; asyncio.run() per call would close that loop and every
        later call fails with "Event loop is closed".
        """
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            self._loop_thread = threading.Thread(
                target=self._loop.run_forever, daemon=True,
                name="graphiti-loop")
            self._loop_thread.start()
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=300)

    # ------------------------------------------------------------- assembly
    def _driver(self):
        # graphiti's FalkorDriver awaits graph.query(); redislite's sync
        # FalkorDB returns plain QueryResults, so the ASYNC embedded client
        # is required (it subclasses falkordb.asyncio.FalkorDB).
        from redislite import AsyncFalkorDB
        from graphiti_core.driver.falkordb_driver import FalkorDriver
        embedded = AsyncFalkorDB(dbfilename=str(self.db_path / "graph.db"))
        return FalkorDriver(falkor_db=embedded, database="coding_harness")

    def _llm_client(self):
        from graphiti_core.llm_client.config import LLMConfig
        s = self.settings
        return _thinking_off_client(
            LLMConfig(
                api_key=s.llm_api_key or "offline",
                model=s.graphiti_llm_model or s.primary_model,
                base_url=s.llm_base_url,
                small_model=s.graphiti_llm_model or s.primary_model))

    def _embedder(self):
        s = self.settings
        # DeepSeek exposes no embeddings endpoint; only an explicitly
        # configured third-party embedder gets real semantic vectors.
        if s.llm_impl == "fake" or not s.embedder_api_key or not s.embedder_model:
            return DeterministicEmbedder(dim=s.embedder_dim)
        from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig
        return OpenAIEmbedder(config=OpenAIEmbedderConfig(
            embedding_dim=s.embedder_dim,
            embedding_model=s.embedder_model,
            api_key=s.embedder_api_key,
            base_url=s.embedder_base_url or s.llm_base_url))

    def _ensure(self):
        if self._graphiti is not None or self._failed:
            return self._graphiti
        try:
            from graphiti_core import Graphiti
            self._graphiti = Graphiti(
                graph_driver=self._driver(),
                llm_client=self._llm_client(),
                embedder=self._embedder(),
                cross_encoder=PassThroughReranker())
        except Exception as exc:  # noqa: BLE001
            log.warning("[graphiti] init failed (%s); degrading to file memory", exc)
            self._failed = True
        return self._graphiti

    # ------------------------------------------------------------------ API
    def add_episode(self, name: str, body: str, source_description: str,
                    group_id: str = "default") -> bool:
        if self.settings.llm_impl == "fake":
            # Entity extraction needs a real LLM; offline runs keep the graph
            # read-only instead of attempting (and failing) network calls.
            return False
        g = self._ensure()
        if g is None:
            return False
        try:
            from graphiti_core.nodes import EpisodeType

            async def _add():
                await g.add_episode(
                    name=name, episode_body=body,
                    source_description=source_description,
                    reference_time=datetime.now(timezone.utc),
                    source=EpisodeType.text, group_id=group_id or "default")
            self._run(_add())
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("[graphiti] add_episode failed: %s", str(exc)[:200])
            return False

    def search(self, query: str, k: int = 5, group_id: str | None = None) -> list[str]:
        g = self._ensure()
        if g is None:
            return []
        try:
            async def _search():
                return await g.search(query, group_ids=[group_id] if group_id else None,
                                      num_results=k)
            edges = self._run(_search())
            return [str(e.fact) for e in edges if getattr(e, "fact", None)]
        except Exception as exc:  # noqa: BLE001
            log.warning("[graphiti] search failed: %s", str(exc)[:200])
            return []

    def close(self) -> None:
        if self._graphiti is not None:
            try:
                self._run(self._graphiti.close())
            except Exception:  # noqa: BLE001
                pass
            self._graphiti = None
        if self._loop is not None:
            # let background work (e.g. index builds) finish before stopping,
            # otherwise asyncio warns "Task was destroyed but it is pending"
            async def _drain():
                pending = [t for t in asyncio.all_tasks()
                           if t is not asyncio.current_task() and not t.done()]
                if pending:
                    await asyncio.wait(pending, timeout=5)
            try:
                self._run(_drain())
            except Exception:  # noqa: BLE001
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._loop_thread is not None:
                self._loop_thread.join(timeout=5)
            self._loop.close()
            self._loop = None
            self._loop_thread = None