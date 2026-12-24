"""Unit tests for the verifier's pure logic.

The verifier's checks run against a live stack (``make memory-verify``); what is
tested here is the decision logic around them: which modules and phases run, how
a phase's state is read from flow runs, how cost is aggregated and gated, and how
the report reads.
"""

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pymongo.errors import DuplicateKeyError

from memory_verify import bootstrap, drive, leftovers, runlock
from memory_verify.config import LLMPrice, VerifyConfig
from memory_verify.context import VerifyContext, stored_source_type, stored_source_uri
from memory_verify.metrics import _short_error, aggregate_costs, gate_metrics
from memory_verify.modules import data as data_module
from memory_verify.registry import MODULE_NAMES, needed_phases, select_modules
from memory_verify.report import render, render_checks
from memory_verify.runs import FlowRunRecord, phase_runs
from memory_verify.types import (
    REUSED_STATE,
    Checks,
    CostLine,
    Metrics,
    ModuleReport,
    Phase,
    PhaseRun,
    RunReport,
    Status,
)
from tree.config.sources import (
    HuggingFaceDatasetSource,
    LocalFileSource,
    SourceEntry,
    SubstackArticleSource,
    SubstackRssSource,
    WebSource,
    YouTubeRssSource,
)

_T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _record(flow: str, state: str, seconds: int = 10) -> FlowRunRecord:
    return FlowRunRecord(
        id=f"{flow}-{state}",
        flow_name=flow,
        name="run",
        state=state,
        start_time=_T0,
        end_time=_T0 + timedelta(seconds=seconds),
    )


class TestCorpora:
    def test_the_first_golden_query_is_answered_by_every_corpus(self) -> None:
        """The ``mcp`` module and the graph query search it whatever the corpus."""

        from memory_verify.config import verify_config
        from tree.config.sources import load_sources

        first = verify_config.golden_queries[0].expect_uri
        for corpus in verify_config.corpora.values():
            assert first in {entry.uri for entry in load_sources([corpus.path])}


class TestModuleSelection:
    def test_default_set_excludes_opt_in_clustering(self) -> None:
        names = [spec.name for spec in select_modules(None)]

        assert "clustering" not in names
        assert names[-1] == "orchestration"

    def test_named_subset_keeps_run_order(self) -> None:
        names = [spec.name for spec in select_modules(["retrieval", "data"])]

        assert names == ["data", "retrieval"]

    def test_unknown_module_is_rejected_with_the_valid_names(self) -> None:
        with pytest.raises(ValueError, match="Unknown module"):
            select_modules(["chunking"])

    def test_phases_are_the_union_of_the_modules_needs(self) -> None:
        assert needed_phases(select_modules(["data"])) == {Phase.DATA}
        assert needed_phases(select_modules(["memory"])) == {
            Phase.DATA,
            Phase.EXTRACTION,
        }
        assert Phase.CLUSTERING in needed_phases(select_modules(["clustering"]))
        assert needed_phases(select_modules(["orchestration"])) == set()

    def test_every_registered_module_is_selectable(self) -> None:
        assert [s.name for s in select_modules(MODULE_NAMES)] == MODULE_NAMES


class TestPhaseRuns:
    def test_completed_phase_sums_its_child_runs(self) -> None:
        records = [
            _record("data-etl-coordinator", "Completed", 30),
            _record("memory-indexing-etl", "Completed", 5),
            _record("memory-indexing-etl", "Completed", 7),
        ]

        runs = phase_runs(records, {Phase.DATA, Phase.INDEXING})

        assert runs[Phase.DATA].completed
        assert runs[Phase.INDEXING].duration_s == 12

    def test_a_failed_child_marks_the_phase_failed(self) -> None:
        records = [
            _record("memory-extract-etl-coordinator", "Completed"),
            _record("memory-extract-etl-coordinator", "Failed"),
        ]

        run = phase_runs(records, {Phase.EXTRACTION})[Phase.EXTRACTION]

        assert run.state == "Failed"
        assert not run.completed

    def test_a_phase_without_a_flow_run_is_not_completed(self) -> None:
        run = phase_runs([], {Phase.CLUSTERING})[Phase.CLUSTERING]

        assert run.state is None
        assert not run.completed

    def test_reused_counts_as_completed(self) -> None:
        assert PhaseRun(phase=Phase.DATA, state=REUSED_STATE).completed


class TestCost:
    def test_aggregates_per_model_most_expensive_first(self) -> None:
        spans = [
            SimpleNamespace(
                model="voyage-4",
                provider="voyage",
                total_estimated_cost=0.001,
                usage={"total_tokens": 100},
            ),
            SimpleNamespace(
                model="gemini-3.5-flash-lite",
                provider="google",
                total_estimated_cost=0.01,
                usage={"total_tokens": 1000},
            ),
            SimpleNamespace(
                model="voyage-4",
                provider="voyage",
                total_estimated_cost=0.002,
                usage={"total_tokens": 200},
            ),
            SimpleNamespace(
                model=None, provider=None, total_estimated_cost=None, usage=None
            ),
        ]

        lines = aggregate_costs(spans)

        assert [line.model for line in lines] == ["gemini-3.5-flash-lite", "voyage-4"]
        assert lines[1].usd == pytest.approx(0.003)
        assert lines[1].tokens == 300
        assert lines[1].spans == 2

    def test_opik_cost_wins_over_the_yaml_price(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from memory_verify.config import LLMPrice, verify_config

        monkeypatch.setattr(
            verify_config,
            "llm_price_per_1m_tokens",
            {"llm-a": LLMPrice(input=100.0, output=100.0)},
        )
        spans = [
            SimpleNamespace(
                model="llm-a",
                provider="google_ai",
                total_estimated_cost=0.01,
                usage={"prompt_tokens": 600, "total_tokens": 1000},
            )
        ]

        (line,) = aggregate_costs(spans)

        assert line.usd == pytest.approx(0.01)
        assert not line.yaml_priced

    def test_span_without_an_opik_cost_falls_back_to_the_yaml_price(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from memory_verify.config import LLMPrice, verify_config

        monkeypatch.setattr(
            verify_config,
            "llm_price_per_1m_tokens",
            {"llm-a": LLMPrice(input=1.0, output=10.0)},
        )
        spans = [
            SimpleNamespace(
                model="llm-a",
                provider="google_ai",
                total_estimated_cost=None,
                usage={
                    "prompt_tokens": 600_000,
                    "completion_tokens": 100_000,
                    "total_tokens": 1_000_000,
                },
            )
        ]

        (line,) = aggregate_costs(spans)

        assert line.usd == pytest.approx(0.6 + 4.0)
        assert line.yaml_priced
        assert not line.unpriced

    def test_span_priced_nowhere_stays_unpriced(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from memory_verify.config import verify_config

        monkeypatch.setattr(verify_config, "llm_price_per_1m_tokens", {})
        spans = [
            SimpleNamespace(
                model="llm-new",
                provider="google_ai",
                total_estimated_cost=None,
                usage={"prompt_tokens": 600, "total_tokens": 1000},
            )
        ]

        (line,) = aggregate_costs(spans)

        assert line.unpriced
        assert not line.yaml_priced

    def test_a_cost_or_a_latency_over_its_limit_only_warns(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from memory_verify.config import verify_config

        monkeypatch.setattr(verify_config, "latency_budgets_s", {"data": 10.0})
        metrics = Metrics(
            cost_usd=0.5,
            cost_lines=[CostLine(model="voyage-4", usd=0.5)],
            phase_latency_s={"data": 99.0},
        )
        checks = Checks()

        gate_metrics(metrics, checks, cost_ceiling_usd=0.01)

        status = {r.name: r.status for r in checks.results}
        assert status["cost under ceiling"] == Status.WARN
        assert status["data latency"] == Status.WARN
        assert status["every model priced"] == Status.PASS

    def test_billed_model_without_a_price_warns_by_name(self) -> None:
        metrics = Metrics(
            cost_usd=0.002,
            cost_lines=[
                CostLine(model="voyage-4", provider="voyage", usd=0.002, tokens=30000),
                CostLine(model="gemini-helium", provider="google_ai", tokens=170190),
            ],
        )
        checks = Checks()

        gate_metrics(metrics, checks, cost_ceiling_usd=1.0)

        priced = next(r for r in checks.results if r.name == "every model priced")
        assert priced.status == Status.WARN
        assert "gemini-helium" in priced.detail
        assert "voyage-4" not in priced.detail

    def test_self_hosted_model_at_zero_cost_is_priced(self) -> None:
        metrics = Metrics(
            cost_usd=0.0,
            cost_lines=[
                CostLine(model="Qwen/Qwen3-Embedding-0.6B", provider="modal", tokens=9)
            ],
        )
        checks = Checks()

        gate_metrics(metrics, checks, cost_ceiling_usd=1.0)

        assert {r.name: r.status for r in checks.results}[
            "every model priced"
        ] == Status.PASS

    def test_report_names_an_unpriced_model_instead_of_zero_dollars(self) -> None:
        report = RunReport(
            mode="graphrag",
            corpus="light",
            database="tree_verify",
            started_at=datetime(2026, 12, 23, tzinfo=UTC),
            metrics=Metrics(
                cost_usd=0.0018,
                cost_lines=[
                    CostLine(model="voyage-4", provider="voyage", usd=0.0018, tokens=3),
                    CostLine(
                        model="gemini-helium", provider="google_ai", tokens=170190
                    ),
                ],
            ),
        )

        lines = render(report)

        assert lines[0].endswith("cost $0.0018 + unpriced")
        assert "gemini-helium unpriced (170190 tok)" in "\n".join(lines)

    def test_report_marks_a_cost_that_came_from_the_yaml_price(self) -> None:
        report = RunReport(
            mode="graphrag",
            corpus="light",
            database="tree_verify",
            started_at=datetime(2026, 12, 23, tzinfo=UTC),
            metrics=Metrics(
                cost_usd=0.2,
                cost_lines=[
                    CostLine(
                        model="gemini-helium",
                        provider="google_ai",
                        usd=0.2,
                        tokens=170190,
                        yaml_priced=True,
                    )
                ],
            ),
        )

        lines = render(report)

        assert lines[0].endswith("cost $0.2000")
        assert "gemini-helium $0.2000 (170190 tok, YAML price)" in "\n".join(lines)

    def test_no_cost_data_is_a_warning_not_a_failure(self) -> None:
        checks = Checks()

        gate_metrics(
            Metrics(cost_note="OPIK_API_KEY not set"), checks, cost_ceiling_usd=1.0
        )

        assert [r.status for r in checks.results] == [Status.WARN]


class TestLLMFallbackCost:
    def test_input_and_output_tokens_bill_at_their_own_price(self) -> None:
        config = VerifyConfig(
            llm_price_per_1m_tokens={"m": LLMPrice(input=0.5, output=4.0)}
        )

        assert config.llm_cost_for("m", 1_000_000, 500_000) == pytest.approx(2.5)

    def test_a_model_without_a_price_has_no_fallback_cost(self) -> None:
        config = VerifyConfig(
            llm_price_per_1m_tokens={"m": LLMPrice(input=0.5, output=4.0)}
        )

        assert config.llm_cost_for("other", 1_000_000, 1_000_000) is None


class TestReport:
    def test_ok_only_without_failures_and_problems_are_listed(self) -> None:
        report = RunReport(
            mode="rag",
            corpus="light",
            database="tree_verify",
            started_at=_T0,
            finished_at=_T0 + timedelta(seconds=61),
            modules=[
                ModuleReport(module="data"),
                ModuleReport(module="retrieval"),
            ],
        )
        report.modules[0].results = Checks().results
        checks = Checks()
        checks.expect("golden: rdf", False, "rank 7")
        report.modules[1].results = checks.results

        lines = render(report)

        assert not report.ok
        assert any("FAIL retrieval: golden: rdf — rank 7" in line for line in lines)
        assert lines[-1] == "RESULT: FAIL"
        assert "61s" in lines[0]


class TestBootstrap:
    def test_isolation_env_names_the_verifier_resources(self) -> None:
        env = bootstrap.isolation_env("graphrag")

        assert env["MONGO_INITDB_DATABASE"] == "tree_verify"
        assert env["OPIK_PROJECT_NAME"] == "tree-memory-verify"
        assert env["TREE_MEMORY__MODE"] == "graphrag"
        assert env["TREE_PREFECT__OFFLINE_CRON_ACTIVE"] == "false"

    def test_refuses_once_settings_is_imported(self) -> None:
        import tree.config.settings  # noqa: F401

        with pytest.raises(RuntimeError, match="imported before"):
            bootstrap.isolate_process_env("rag")


class TestStoredSourceUri:
    def test_local_file_keys_on_the_resolved_absolute_path(self) -> None:
        uri = stored_source_uri(
            LocalFileSource(uri=".agents/skills/verify-memory/corpus_light.yaml")
        )

        assert uri.startswith("file:///")
        assert uri.endswith("/.agents/skills/verify-memory/corpus_light.yaml")

    def test_urls_use_the_pipelines_own_derivation(self) -> None:
        entry = WebSource(uri="https://www.anthropic.com/engineering/x")

        assert stored_source_uri(entry).startswith("https://www.anthropic.com/")
        assert stored_source_type(entry) == "web"
        assert stored_source_type(SubstackArticleSource(uri="https://a/p/b")) == (
            "substack"
        )


class TestDataCheck:
    _ARTICLE = "https://a.example/p/pinned"

    @staticmethod
    def _doc(source_type: str, uri: str, **changes: Any) -> SimpleNamespace:
        fields = {
            "source_type": source_type,
            "source_uri": uri,
            "title": "A title",
            "content": "word " * 60,
            "summary": "",
            "ingest_error": None,
            "date": _T0,
        }
        return SimpleNamespace(**{**fields, **changes})

    async def _results(
        self,
        monkeypatch: pytest.MonkeyPatch,
        corpus: list[SourceEntry],
        docs: list[SimpleNamespace],
    ) -> dict[str, tuple[Status, str]]:
        class _Stored:
            @staticmethod
            def find(_query: dict[str, Any]) -> Any:
                async def to_list() -> list[SimpleNamespace]:
                    return docs

                return SimpleNamespace(to_list=to_list)

        monkeypatch.setattr(data_module, "Document", _Stored)
        ctx = VerifyContext(
            mode="rag",
            client=None,
            database="tree_verify",
            user_id="507f1f77bcf86cd799439011",
            corpus=corpus,
            run_dir=Path("."),
            started_at=_T0,
        )
        checks = Checks()
        await data_module.check(ctx, checks)
        return {r.name: (r.status, r.detail) for r in checks.results}

    async def test_a_feed_and_a_dataset_are_counted_beside_a_pinned_article(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        corpus: list[SourceEntry] = [
            SubstackArticleSource(uri=self._ARTICLE),
            SubstackRssSource(uri="https://a.example/feed", max_items=1),
            HuggingFaceDatasetSource(uri="org/papers", max_samples=2),
        ]
        docs = [
            self._doc("substack", self._ARTICLE),
            self._doc("substack", "https://a.example/p/newest"),
            self._doc("latent", "https://linked.example"),
            *[
                self._doc(
                    "huggingface",
                    f"https://arxiv.org/abs/{i}",
                    content="",
                    summary="word " * 60,
                )
                for i in range(2)
            ],
        ]

        results = await self._results(monkeypatch, corpus, docs)

        assert {status for status, _ in results.values()} == {Status.PASS}
        assert results["every corpus entry ingested"][1] == "4/4 document(s)"
        assert results["ingested: substack_rss https://a.example/feed"][1] == (
            "1 document(s), e.g. https://a.example/p/newest"
        )

    async def test_a_short_feed_a_broken_item_and_a_stray_page_each_fail(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        corpus: list[SourceEntry] = [
            SubstackRssSource(uri="https://a.example/feed", max_items=2),
            HuggingFaceDatasetSource(uri="org/papers", max_samples=1),
        ]
        docs = [
            self._doc("substack", "https://a.example/p/newest"),
            self._doc("huggingface", "https://arxiv.org/abs/1", content=""),
            self._doc("web", "https://stray.example"),
        ]

        results = await self._results(monkeypatch, corpus, docs)

        assert results["ingested: substack_rss https://a.example/feed"] == (
            Status.FAIL,
            "1 document(s), want 2",
        )
        assert results["ingested: huggingface_dataset org/papers"] == (
            Status.FAIL,
            "https://arxiv.org/abs/1: content 0 readable chars",
        )
        assert results["every corpus entry ingested"] == (
            Status.FAIL,
            "2/3 document(s)",
        )
        assert results["no unexpected documents"][0] == Status.FAIL

    async def test_a_login_wall_is_not_content(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        page = "https://x.example/status/1"
        wall = (
            "## Post\n\n[Log in](/login?redirect=%2Fstatus%2F1)[Sign up](/signup)\n\n"
            "Scan to get the app![](data:image/svg+xml,%3Csvg%20d%3D%22M0%200h9%22)"
            + "%20scale(3.75)"
            * 40
        )

        results = await self._results(
            monkeypatch, [WebSource(uri=page)], [self._doc("web", page, content=wall)]
        )

        assert results[f"ingested: web {page}"] == (
            Status.FAIL,
            "content 37 readable chars",
        )

    async def test_a_feed_without_a_cap_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC1"

        results = await self._results(
            monkeypatch,
            [YouTubeRssSource(uri=feed)],
            [self._doc("youtube", "https://www.youtube.com/watch?v=abc")],
        )

        status, detail = results[f"ingested: youtube_rss {feed}"]
        assert status == Status.FAIL
        assert "max_items" in detail


class TestOrchestrationAttribution:
    @pytest.mark.parametrize(
        ("flow", "message", "expected"),
        [
            ("data-etl-worker", "PartialIngestError: items_failed=2; first: x", True),
            (
                "offline-pipeline",
                "PartialIngestError: offline-pipeline finished with failures: "
                "data 3 items failed (shard=0: items_failed=2; first: ProxyError)",
                True,
            ),
            (
                "offline-pipeline",
                "PartialIngestError: offline-pipeline finished with failures: "
                "data 1 items failed (x); extraction user=u failed (boom)",
                False,
            ),
            (
                "offline-pipeline",
                "PartialIngestError: offline-pipeline finished with failures: "
                "indexing user=u failed (boom)",
                False,
            ),
            ("memory-indexing-etl", "data 1 items failed", False),
        ],
    )
    def test_only_pure_data_failures_are_softened(
        self, flow: str, message: str, expected: bool
    ) -> None:
        from memory_verify.modules.orchestration import _attributed_to_data

        record = _record(flow, "Failed").model_copy(update={"message": message})

        assert _attributed_to_data(record) is expected


class TestPreflight:
    async def test_prod_target_aborts_before_touching_mongo(self) -> None:
        from unittest.mock import MagicMock

        from memory_verify.modules.preflight import run_preflight

        client = MagicMock()
        checks = Checks()

        await run_preflight(checks, client, env_target="prod", corpus=[])

        assert checks.failed
        assert client.mock_calls == []


class TestScope:
    def test_memory_only_change_checks_memory_and_its_consumers(self) -> None:
        from memory_verify.scope import resolve_scope

        scope = resolve_scope(["apps/memory/src/tree/memory/rag/chunking.py"])

        assert scope.modules == ["memory", "storage", "retrieval", "orchestration"]

    def test_narrow_rule_wins_over_the_broad_one_below_it(self) -> None:
        from memory_verify.scope import resolve_scope

        scope = resolve_scope(["apps/memory/src/tree/memory/rag/search.py"])

        assert scope.modules == ["retrieval", "mcp", "orchestration"]

    def test_docs_tests_and_other_apps_need_nothing(self) -> None:
        from memory_verify.scope import resolve_scope

        scope = resolve_scope(
            [
                "apps/memory/README.md",
                "apps/memory/tests/unit/verify/test_verify_logic.py",
                "apps/harness/src/index.ts",
            ]
        )

        assert scope.modules == []

    def test_unmapped_memory_app_file_falls_back_to_every_default_module(
        self,
    ) -> None:
        from memory_verify.scope import resolve_scope

        scope = resolve_scope(["apps/memory/pyproject.toml"])

        assert scope.modules == [s.name for s in select_modules(None)]

    def test_scopes_union_across_files(self) -> None:
        from memory_verify.scope import resolve_scope

        scope = resolve_scope(
            [
                "apps/memory/src/tree/data/web/web_pipeline.py",
                "apps/memory/src/tree/memory/clustering/core.py",
            ]
        )

        assert scope.modules == ["data", "memory", "clustering", "orchestration"]

    @pytest.mark.parametrize(
        ("paths", "memory_mode"),
        [
            (["apps/memory/src/tree/memory/graph/extraction.py"], "both"),
            (["apps/memory/src/tree/memory/graph/review/core.py"], "both"),
            (["apps/memory/src/tree/memory/pipeline.py"], "both"),
            (
                [
                    "apps/memory/src/tree/memory/rag/search.py",
                    "apps/memory/src/tree/entities/ontology_tree_extensions.py",
                ],
                "both",
            ),
            (["apps/memory/src/tree/memory/rag/search.py"], "rag"),
            (["apps/memory/src/tree/memory/visualize/graph.py"], "rag"),
            (["apps/memory/tests/unit/memory/graph/test_extraction.py"], "rag"),
            (["apps/memory/pyproject.toml"], "rag"),
        ],
    )
    def test_only_graphrag_code_adds_the_graphrag_mode(
        self, paths: list[str], memory_mode: str
    ) -> None:
        from memory_verify.scope import resolve_scope

        assert resolve_scope(paths).memory_mode == memory_mode

    @pytest.mark.parametrize(
        ("paths", "corpus"),
        [
            (["apps/memory/src/tree/data/youtube/youtube_pipeline.py"], "full"),
            (["apps/memory/src/tree/config/sources.py"], "full"),
            (["apps/memory/src/tree/memory/graph/extraction.py"], "light"),
            (["apps/memory/src/tree/mcp/tools.py"], "light"),
            (["apps/memory/tests/unit/data/test_file.py"], "light"),
        ],
    )
    def test_only_data_pipeline_code_needs_the_full_corpus(
        self, paths: list[str], corpus: str
    ) -> None:
        from memory_verify.scope import resolve_scope

        assert resolve_scope(paths).corpus == corpus

    def test_corpus_and_memory_mode_switch_independently(self) -> None:
        from memory_verify.scope import resolve_scope

        data = resolve_scope(["apps/memory/src/tree/data/web/web.py"])
        graph = resolve_scope(["apps/memory/src/tree/memory/graph/extraction.py"])

        assert (data.corpus, data.memory_mode) == ("full", "rag")
        assert (graph.corpus, graph.memory_mode) == ("light", "both")

    def test_every_switch_path_matches_a_file(self) -> None:
        from memory_verify.config import REPO_ROOT, verify_config

        patterns = verify_config.graphrag_paths + verify_config.full_corpus_paths
        for pattern in patterns:
            assert list(REPO_ROOT.glob(pattern)), pattern

    def test_unknown_module_in_a_rule_is_rejected(self) -> None:
        from memory_verify.config import VerifyScopeRule
        from memory_verify.scope import resolve_scope

        rules = [VerifyScopeRule(paths=["a/*"], modules=["chunking"])]

        with pytest.raises(ValueError, match="unknown module"):
            resolve_scope(["a/b.py"], rules)

    def test_every_configured_rule_names_known_modules(self) -> None:
        from memory_verify.config import verify_config

        names = set(MODULE_NAMES) | {"*"}

        for rule in verify_config.scope:
            assert set(rule.modules) <= names, rule

    def test_changed_paths_count_commits_and_uncommitted_work(
        self, tmp_path: Path
    ) -> None:
        from memory_verify.scope import changed_paths

        def git(*args: str) -> None:
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=verify",
                    "-c",
                    "user.email=verify@tree.local",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=tmp_path,
                check=True,
                capture_output=True,
            )

        git("init", "-q", "-b", "main")
        (tmp_path / ".gitignore").write_text("ignored.log\n")
        (tmp_path / "base.py").write_text("base\n")
        (tmp_path / "edited.py").write_text("before\n")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        git("checkout", "-q", "-b", "feature")
        (tmp_path / "committed.py").write_text("committed\n")
        git("add", "committed.py")
        git("commit", "-q", "-m", "feature")
        (tmp_path / "staged.py").write_text("staged\n")
        git("add", "staged.py")
        (tmp_path / "edited.py").write_text("after\n")
        (tmp_path / "untracked.py").write_text("untracked\n")
        (tmp_path / "ignored.log").write_text("ignored\n")

        assert changed_paths("main", tmp_path) == [
            "committed.py",
            "edited.py",
            "staged.py",
            "untracked.py",
        ]


class _LockCollection:
    """The three calls the run lock makes, over one in-memory row."""

    def __init__(self) -> None:
        self.row: dict[str, Any] | None = None

    def _matches(self, query: dict[str, Any]) -> bool:
        return self.row is not None and all(
            self.row.get(key) == value for key, value in query.items()
        )

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        return dict(self.row) if self.row and self._matches(query) else None

    async def insert_one(self, row: dict[str, Any]) -> None:
        if self.row is not None:
            raise DuplicateKeyError("run lock exists")
        self.row = dict(row)

    async def delete_one(self, query: dict[str, Any]) -> None:
        if self._matches(query):
            self.row = None

    async def replace_one(
        self, query: dict[str, Any], row: dict[str, Any], *, upsert: bool
    ) -> None:
        if self.row is None or self._matches(query):
            self.row = dict(row)


@pytest.fixture
def lock_db() -> dict[str, _LockCollection]:
    return {runlock.LOCK_COLLECTION: _LockCollection()}


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    """A live process that is not this one."""

    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield process
    process.kill()
    process.wait()


def _exited_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _lock(pid: int, host: str | None = None) -> dict[str, Any]:
    return {
        "_id": "run",
        "host": host or socket.gethostname(),
        "pid": pid,
        "started_at": _T0,
        "run_dir": "/runs/earlier",
    }


class TestRunLock:
    async def test_a_free_database_is_taken_and_released(
        self, lock_db: dict[str, _LockCollection], tmp_path: Path
    ) -> None:
        assert await runlock.acquire(lock_db, tmp_path) is None
        assert lock_db[runlock.LOCK_COLLECTION].row["pid"] == os.getpid()
        assert await runlock.live_holder(lock_db) is None

        await runlock.release(lock_db)

        assert lock_db[runlock.LOCK_COLLECTION].row is None

    async def test_a_live_run_keeps_the_database(
        self,
        lock_db: dict[str, _LockCollection],
        sleeper: subprocess.Popen[bytes],
        tmp_path: Path,
    ) -> None:
        lock_db[runlock.LOCK_COLLECTION].row = _lock(sleeper.pid)

        holder = await runlock.acquire(lock_db, tmp_path)
        await runlock.release(lock_db)

        assert holder is not None
        assert holder.pid == sleeper.pid
        assert lock_db[runlock.LOCK_COLLECTION].row["pid"] == sleeper.pid
        assert await runlock.release_stale(lock_db) is None

    async def test_a_dead_runs_lock_is_taken_over(
        self, lock_db: dict[str, _LockCollection], tmp_path: Path
    ) -> None:
        lock_db[runlock.LOCK_COLLECTION].row = _lock(_exited_pid())

        assert await runlock.live_holder(lock_db) is None
        assert await runlock.acquire(lock_db, tmp_path) is None
        assert lock_db[runlock.LOCK_COLLECTION].row["pid"] == os.getpid()

    async def test_cleanup_releases_only_a_dead_runs_lock(
        self, lock_db: dict[str, _LockCollection]
    ) -> None:
        dead = _exited_pid()
        lock_db[runlock.LOCK_COLLECTION].row = _lock(dead)

        released = await runlock.release_stale(lock_db)

        assert released is not None
        assert released.pid == dead
        assert lock_db[runlock.LOCK_COLLECTION].row is None

    async def test_a_lock_from_another_host_counts_as_held(
        self, lock_db: dict[str, _LockCollection], tmp_path: Path
    ) -> None:
        lock_db[runlock.LOCK_COLLECTION].row = _lock(_exited_pid(), host="elsewhere")

        holder = await runlock.acquire(lock_db, tmp_path)

        assert holder is not None
        assert holder.host == "elsewhere"


class TestStoredRows:
    async def test_the_mode_and_the_corpus_of_the_stored_rows_are_remembered(
        self, lock_db: dict[str, _LockCollection]
    ) -> None:
        assert await runlock.stored_mode(lock_db) is None
        assert await runlock.stored_corpus(lock_db) is None

        await runlock.record_stored(lock_db, mode="rag", corpus="full")
        await runlock.record_stored(lock_db, mode="graphrag", corpus="light")

        assert await runlock.stored_mode(lock_db) == "graphrag"
        assert await runlock.stored_corpus(lock_db) == "light"


def _run_dir(root: Path, name: str) -> Path:
    run_dir = root / name
    (run_dir / leftovers.SCRATCH_DIR).mkdir(parents=True)
    (run_dir / "report.json").write_text("{}")
    (run_dir / "serve.log").write_text("log")
    return run_dir


class TestLeftovers:
    def test_a_dead_runs_child_is_stopped_and_its_evidence_kept(
        self, tmp_path: Path, sleeper: subprocess.Popen[bytes]
    ) -> None:
        run_dir = _run_dir(tmp_path, "dead-run")
        leftovers.record_child(run_dir, leftovers.VERIFIER, _exited_pid())
        leftovers.record_child(run_dir, "serve", sleeper.pid)

        found = leftovers.leftover_children(tmp_path)
        stopped = leftovers.stop_leftovers(tmp_path)
        sleeper.wait(timeout=10)
        cleaned = leftovers.remove_dead_scratch(tmp_path)

        assert [(item.child.name, item.child.pid) for item in found] == [
            ("serve", sleeper.pid)
        ]
        assert [item.child.pid for item in stopped] == [sleeper.pid]
        assert cleaned == [run_dir]
        assert sorted(p.name for p in run_dir.iterdir()) == ["report.json", "serve.log"]

    def test_a_live_runs_children_are_left_alone(
        self, tmp_path: Path, sleeper: subprocess.Popen[bytes]
    ) -> None:
        run_dir = _run_dir(tmp_path, "live-run")
        leftovers.record_child(run_dir, leftovers.VERIFIER, os.getpid())
        leftovers.record_child(run_dir, "serve", sleeper.pid)

        assert leftovers.leftover_children(tmp_path) == []
        assert leftovers.stop_leftovers(tmp_path) == []
        assert leftovers.remove_dead_scratch(tmp_path) == []
        assert sleeper.poll() is None
        assert (run_dir / leftovers.SCRATCH_DIR).is_dir()

    def test_a_reused_pid_is_not_a_leftover(
        self, tmp_path: Path, sleeper: subprocess.Popen[bytes]
    ) -> None:
        run_dir = _run_dir(tmp_path, "old-run")
        records = [
            {"name": leftovers.VERIFIER, "pid": _exited_pid(), "started": "long ago"},
            {
                "name": "serve",
                "pid": sleeper.pid,
                "started": "Mon Jan  1 00:00:00 2024",
            },
        ]
        (run_dir / leftovers.CHILDREN_FILE).write_text(json.dumps(records))

        assert leftovers.leftover_children(tmp_path) == []
        assert leftovers.stop_leftovers(tmp_path) == []
        assert sleeper.poll() is None


class TestDriveEnv:
    @pytest.fixture(autouse=True)
    def verify_root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setattr(drive, "VERIFY_ROOT", tmp_path)
        return tmp_path

    def test_a_held_stack_is_addressed_by_make_and_by_the_hook(
        self, verify_root: Path
    ) -> None:
        path = drive.write_drive_env(
            "graphrag",
            prefect_api_url="http://127.0.0.1:4311/api",
            mcp_url="http://127.0.0.1:4312/mcp",
        )

        lines = path.read_text().splitlines()
        hook = json.loads((verify_root / drive.HOOK_MCP_JSON).read_text())

        assert "MONGO_INITDB_DATABASE=tree_verify" in lines
        assert "USER_IDENTIFIER=verify@tree.local" in lines
        assert "TREE_MEMORY__MODE=graphrag" in lines
        assert "PREFECT_API_URL=http://127.0.0.1:4311/api" in lines
        assert not any(" " in line for line in lines)
        assert hook["mcpServers"]["tree-memory"]["url"] == "http://127.0.0.1:4312/mcp"

    def test_without_a_stack_a_dispatch_cannot_reach_a_real_server(
        self, verify_root: Path
    ) -> None:
        drive.write_drive_env(
            "graphrag",
            prefect_api_url="http://127.0.0.1:4311/api",
            mcp_url="http://127.0.0.1:4312/mcp",
        )

        drive.release_drive_env()

        lines = (verify_root / drive.DRIVE_ENV).read_text().splitlines()
        assert f"PREFECT_API_URL={drive.NO_STACK_API_URL}" in lines
        assert "TREE_MEMORY__MODE=graphrag" in lines
        assert not any(line.startswith("MCP_URL=") for line in lines)
        assert not (verify_root / drive.HOOK_MCP_JSON).exists()


class TestDoctorOutput:
    def test_every_check_is_listed_with_the_verdict_last(self) -> None:
        checks = Checks()
        checks.expect("mongodb reachable", True, "mongodb://localhost:27017")
        checks.expect("no other verify run", False, "pid 7 holds tree_verify")
        report = RunReport(
            mode="rag",
            corpus="light",
            database="tree_verify",
            started_at=_T0,
            modules=[ModuleReport(module="preflight", results=checks.results)],
        )

        lines = render_checks(report)

        assert lines[0] == (
            "  PASS preflight: mongodb reachable — mongodb://localhost:27017"
        )
        assert (
            "FAIL preflight: no other verify run — pid 7 holds tree_verify"
            in (lines[1])
        )
        assert lines[-1] == "RESULT: FAIL"

    def test_an_api_error_is_reported_without_its_headers(self) -> None:
        error = SimpleNamespace(
            status_code=401,
            body={"code": 401, "message": "User with provided api key not found!"},
            headers={"set-cookie": "x" * 500},
        )

        assert _short_error(error) == (  # type: ignore[arg-type]
            "HTTP 401 User with provided api key not found!"
        )
