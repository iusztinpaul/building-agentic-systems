"""The state one verify run shares between its runner and its modules."""

from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any

from beanie import PydanticObjectId
from pydantic import BaseModel, ConfigDict, Field

from memory_verify.types import Metrics, Phase, PhaseRun
from tree.config.sources import LocalFileSource, SourceEntry, resolve_local_file
from tree.data.file.file import file_source_uri
from tree.data.online_pipeline import UrlSource, source_uri_for
from tree.entities.documents import SourceType

_STORED_SOURCE_TYPE: dict[str, SourceType] = {
    "substack_article": SourceType.SUBSTACK,
    "substack_rss": SourceType.SUBSTACK,
    "youtube_video": SourceType.YOUTUBE,
    "youtube_rss": SourceType.YOUTUBE,
    "web": SourceType.WEB,
    "local_file": SourceType.FILE,
    "huggingface_dataset": SourceType.HUGGINGFACE,
}
"""The ``Document.source_type`` each corpus source type is stored as."""


def stored_source_uri(entry: SourceEntry) -> str:
    """The ``source_uri`` the data pipeline stores for one corpus entry.

    Reuses the pipeline's own derivations — ``source_uri_for`` for URLs (YouTube
    canonicalised, others cleaned) and ``file_source_uri`` on the RESOLVED path for
    ``local_file`` — so the verifier and the pipeline cannot key on different strings.
    """

    if isinstance(entry, LocalFileSource):
        return file_source_uri(str(resolve_local_file(entry.uri)))
    return source_uri_for(UrlSource(uri=entry.uri))


def stored_source_type(entry: SourceEntry) -> SourceType:
    return _STORED_SOURCE_TYPE[entry.type]


class VerifyContext(BaseModel):
    """Everything a module may read; modules never reach for globals."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    mode: str
    client: Any = Field(description="The verifier's AsyncMongoClient.")
    database: str
    user_id: PydanticObjectId
    corpus: list[SourceEntry]
    run_dir: Path
    started_at: datetime
    reuse: bool = False
    from_documents: bool = False
    phases: dict[Phase, PhaseRun] = Field(default_factory=dict)
    mcp_url: str | None = None
    metrics: Metrics = Field(default_factory=Metrics)

    @property
    def db(self) -> Any:
        return self.client[self.database]

    @cached_property
    def expected_uris(self) -> dict[str, str]:
        """Corpus ``uri`` as written → the ``source_uri`` it is stored under."""

        return {entry.uri: stored_source_uri(entry) for entry in self.corpus}

    @cached_property
    def embedding_model(self) -> Any:
        from tree.models.get_model import get_embedding_model

        return get_embedding_model()

    def phase_completed(self, phase: Phase) -> bool:
        run = self.phases.get(phase)
        return run is not None and run.completed
