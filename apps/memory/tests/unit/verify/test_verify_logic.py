"""Unit tests for the verifier's pure logic (task 202).

The verifier's checks run against a live stack (``make memory-verify``); what is
tested here is the decision logic around them: which modules and phases run, how
a phase's state is read from flow runs, how cost is aggregated and gated, and how
the report reads.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tree.config.sources import LocalFileSource, SubstackArticleSource, WebSource
from tree.verify import bootstrap
from tree.verify.context import stored_source_type, stored_source_uri
from tree.verify.metrics import aggregate_costs, gate_metrics
from tree.verify.registry import MODULE_NAMES, needed_phases, select_modules
from tree.verify.report import render
from tree.verify.runs import FlowRunRecord, phase_runs
from tree.verify.types import (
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

    def test_ceiling_fails_and_budgets_only_warn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tree.config.app_config import app_config

        monkeypatch.setattr(app_config.verify, "cost_ceiling_usd", 0.01)
        monkeypatch.setattr(app_config.verify, "latency_budgets_s", {"data": 10.0})
        metrics = Metrics(
            cost_usd=0.5,
            cost_lines=[CostLine(model="voyage-4", usd=0.5)],
            phase_latency_s={"data": 99.0},
        )
        checks = Checks()

        gate_metrics(metrics, checks)

        status = {r.name: r.status for r in checks.results}
        assert status["cost under ceiling"] == Status.FAIL
        assert status["data latency"] == Status.WARN
        assert status["voyage cost recorded"] == Status.PASS

    def test_unpriced_voyage_model_warns(self) -> None:
        metrics = Metrics(cost_usd=0.0, cost_lines=[CostLine(model="voyage-9")])
        checks = Checks()

        gate_metrics(metrics, checks)

        assert {r.name: r.status for r in checks.results}[
            "voyage cost recorded"
        ] == Status.WARN

    def test_no_cost_data_is_a_warning_not_a_failure(self) -> None:
        checks = Checks()

        gate_metrics(Metrics(cost_note="OPIK_API_KEY not set"), checks)

        assert [r.status for r in checks.results] == [Status.WARN]


class TestReport:
    def test_ok_only_without_failures_and_problems_are_listed(self) -> None:
        report = RunReport(
            mode="rag",
            corpus="sources/end_to_end.yaml",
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
        uri = stored_source_uri(LocalFileSource(uri="sources/end_to_end.yaml"))

        assert uri.startswith("file:///")
        assert uri.endswith("/sources/end_to_end.yaml")

    def test_urls_use_the_pipelines_own_derivation(self) -> None:
        entry = WebSource(uri="https://www.anthropic.com/engineering/x")

        assert stored_source_uri(entry).startswith("https://www.anthropic.com/")
        assert stored_source_type(entry) == "web"
        assert stored_source_type(SubstackArticleSource(uri="https://a/p/b")) == (
            "substack"
        )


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
        from tree.verify.modules.orchestration import _attributed_to_data

        record = _record(flow, "Failed").model_copy(update={"message": message})

        assert _attributed_to_data(record) is expected


class TestPreflight:
    async def test_prod_target_aborts_before_touching_mongo(self) -> None:
        from unittest.mock import MagicMock

        from tree.verify.modules.preflight import run_preflight

        client = MagicMock()
        checks = Checks()

        await run_preflight(checks, client, env_target="prod", corpus=[])

        assert checks.failed
        assert client.mock_calls == []


class TestScope:
    def test_memory_only_change_checks_memory_and_its_consumers(self) -> None:
        from tree.verify.scope import resolve_scope

        scope = resolve_scope(["apps/memory/src/tree/memory/rag/chunking.py"])

        assert scope.modules == ["memory", "storage", "retrieval", "orchestration"]

    def test_narrow_rule_wins_over_the_broad_one_below_it(self) -> None:
        from tree.verify.scope import resolve_scope

        scope = resolve_scope(["apps/memory/src/tree/memory/rag/search.py"])

        assert scope.modules == ["retrieval", "mcp", "orchestration"]

    def test_docs_tests_and_other_apps_need_nothing(self) -> None:
        from tree.verify.scope import resolve_scope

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
        from tree.verify.scope import resolve_scope

        scope = resolve_scope(["apps/memory/pyproject.toml"])

        assert scope.modules == [s.name for s in select_modules(None)]

    def test_scopes_union_across_files(self) -> None:
        from tree.verify.scope import resolve_scope

        scope = resolve_scope(
            [
                "apps/memory/src/tree/data/web/web_pipeline.py",
                "apps/memory/src/tree/memory/clustering/core.py",
            ]
        )

        assert scope.modules == ["data", "memory", "clustering", "orchestration"]

    def test_unknown_module_in_a_rule_is_rejected(self) -> None:
        from tree.config.app_config import VerifyScopeRule
        from tree.verify.scope import resolve_scope

        rules = [VerifyScopeRule(paths=["a/*"], modules=["chunking"])]

        with pytest.raises(ValueError, match="unknown module"):
            resolve_scope(["a/b.py"], rules)

    def test_every_configured_rule_names_known_modules(self) -> None:
        from tree.config.app_config import app_config

        names = set(MODULE_NAMES) | {"*"}

        for rule in app_config.verify.scope:
            assert set(rule.modules) <= names, rule
