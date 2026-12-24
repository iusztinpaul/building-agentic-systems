"""The verifier's config, loaded from the skill's ``config.yaml``."""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

SKILL_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = SKILL_DIR.parents[2]
APP_DIR = REPO_ROOT / "apps" / "memory"
"""``apps/memory`` — the cwd every child runs from (``make memory-*`` does the same)."""


class LLMPrice(BaseModel):
    """USD per 1,000,000 tokens of one LLM. Thinking tokens bill as output."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)


class GoldenQuery(BaseModel):
    """One light value check for ``make memory-verify``'s retrieval module.

    ``expect_uri`` is a corpus entry's ``uri`` exactly as written in the corpus
    file (a URL, or a ``local_file`` path), so the check survives the machine-
    specific absolute path a local file is keyed on. Good: ``query: "RDF
    triples versus labeled property graphs"`` → the RDF note's path. Bad: a
    query that only matches by title — local-file titles are the filename.
    """

    query: str = Field(min_length=1)
    expect_uri: str = Field(min_length=1)


class VerifyScopeRule(BaseModel):
    """One path → modules mapping that picks what a labeled-PR E2E run checks.

    ``paths`` are ``fnmatch`` globs on repo-relative paths (``*`` crosses
    ``/``). Rules are tried in order and the FIRST match decides a file's
    modules; ``["*"]`` means every default module, ``[]`` means none. Good:
    ``apps/memory/src/tree/mcp/*`` → ``[mcp]``. Bad: a broad glob listed
    before a narrower one — the narrow rule never matches.
    """

    paths: list[str] = Field(min_length=1)
    modules: list[str]


class VerifyCorpus(BaseModel):
    path: str
    cost_ceiling_usd: float = Field(gt=0)


class VerifyConfig(BaseModel):
    """``make memory-verify`` — the end-to-end property verifier.

    * ``corpora`` — the pinned source files it can ingest, by name. The
      ``cost_ceiling_usd`` of each is a ``warn``, as the money is already spent
      when the cost is read.
    * ``database`` / ``user_identifier`` / ``opik_project`` — its isolation:
      its own MongoDB database, tenant and Opik project, so a run never reads
      or writes the operator's memory or mixes into real cost dashboards.
    * ``latency_budgets_s`` / ``query_p50_budget_ms`` — soft budgets: over
      budget is a ``warn``, never a ``fail``. ``None`` = report only.
    * ``query_repeats`` — runs per golden query; the median is reported.
    * ``top_k_hit`` — a golden query passes when its document is in the top N.
    * ``golden_queries`` — the few value checks; keep them to one per source type.
    * ``nonsense_query`` — must answer ``nothing_found``.
    * ``min_document_chars`` — a document shorter than this did not really ingest.
    * ``mcp_tools`` — the exact tool NAMES each memory mode registers.
    * ``llm_price_per_1m_tokens`` — a fallback for an LLM Opik has no price for.
      Opik's own cost always wins. Good: a model released last week. Bad: a
      model Opik already prices, which leaves two prices to keep in step.
    * ``scope`` — the ordered path rules ``make memory-verify-scope`` and the
      labeled-PR E2E workflow use to pick ``MODULES`` from a diff.
    * ``graphrag_paths`` — the globs of the code that only ``graphrag`` runs. A
      diff that matches one is verified in both modes and any other diff in
      ``rag``, because the LLM extraction is almost the whole cost of a run.
      Good: ``memory/graph/*``. Bad: ``memory/rag/*``, which ``rag`` covers.
    * ``full_corpus_paths`` — the globs of the code that ``light`` barely runs,
      as it holds one Substack article. A diff that matches one is verified on
      ``full``. Good: ``data/*``. Bad: ``mcp/*``, which one article covers.
    """

    corpora: dict[str, VerifyCorpus] = Field(default_factory=dict)
    database: str = "tree_verify"
    user_identifier: str = "verify@tree.local"
    opik_project: str = "tree-memory-verify"
    latency_budgets_s: dict[str, float] = Field(default_factory=dict)
    query_p50_budget_ms: float | None = Field(default=None, gt=0)
    query_repeats: int = Field(default=3, ge=1)
    top_k_hit: int = Field(default=3, ge=1)
    golden_queries: list[GoldenQuery] = Field(default_factory=list)
    nonsense_query: str = "zzzq wamble frobnitz"
    min_document_chars: int = Field(default=200, ge=1)
    mcp_tools: dict[str, list[str]] = Field(default_factory=dict)
    scope: list[VerifyScopeRule] = Field(default_factory=list)
    graphrag_paths: list[str] = Field(default_factory=list)
    full_corpus_paths: list[str] = Field(default_factory=list)
    llm_price_per_1m_tokens: dict[str, LLMPrice] = Field(default_factory=dict)

    def llm_cost_for(
        self, model: str, input_tokens: int, output_tokens: int
    ) -> float | None:
        """Return the fallback cost in USD, or ``None`` for a model without a price."""

        price = self.llm_price_per_1m_tokens.get(model)
        if price is None:
            return None
        return (input_tokens * price.input + output_tokens * price.output) / 1_000_000


verify_config = VerifyConfig.model_validate(
    yaml.safe_load((SKILL_DIR / "config.yaml").read_text(encoding="utf-8"))
)
