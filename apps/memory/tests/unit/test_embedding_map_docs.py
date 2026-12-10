"""The **Embedding map**'s two surfaces are documented where operators look.

A surface nobody is told about is a surface nobody uses: the map is reachable
only if the `tree-memory`
skill knows the tool exists in BOTH **Memory modes**, and the e2e skill tells a
verifier to cluster before rendering. These are grep-level assertions on purpose
— they catch the drift that matters (a renamed tool, the
warning contract silently dropped) without pinning prose.

Also guards the ADR-007 §7 rename: the pre-ADR-007, graph-only MCP App module
name appears nowhere except the ADRs, which record the history.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

# The pre-ADR-007 name of the MCP App module, spelled as a concatenation so this
# file is not itself a hit for the grep in the rename guard below (it would match
# forever once committed, and the guard would be unfixable without deleting it).
_PRE_ADR_007_APP_MODULE = "graph" + "_app"

_REPO_ROOT = Path(__file__).resolve().parents[4]
_MEMORY_SKILL = _REPO_ROOT / ".agents" / "skills" / "tree-memory" / "SKILL.md"
_E2E_SKILL = _REPO_ROOT / ".agents" / "skills" / "run-pipelines-e2e" / "SKILL.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class TestTreeMemorySkill:
    def test_the_tool_is_listed_as_available_in_both_modes(self) -> None:
        row = next(
            line
            for line in _read(_MEMORY_SKILL).splitlines()
            if line.startswith("| `visualize_memory_embeddings` |")
        )

        # Two ✅ columns = rag AND graphrag; a "—" would tell the agent to skip
        # the tool on a rag server that in fact registers it.
        assert row.count("✅") == 2

    @pytest.mark.parametrize(
        "needle",
        [
            "don’t have a 2D embedding",
        ],
    )
    def test_it_tells_the_agent_to_relay_the_map_contract_verbatim(
        self, needle: str
    ) -> None:
        assert needle in _read(_MEMORY_SKILL)


class TestE2eSkill:
    @pytest.mark.parametrize(
        "needle",
        [
            "make memory-run-clustering-pipeline",
            "make memory-visualize-embeddings",
            "TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5",
            "numba",  # the ~40 s cold-import gotcha
        ],
    )
    def test_the_verification_ritual_covers_cluster_then_render(
        self, needle: str
    ) -> None:
        assert needle in _read(_E2E_SKILL)


def test_the_pre_adr_007_module_name_is_gone_from_the_code_and_its_docs() -> None:
    # ADR-007 §7 renamed the graph-only MCP App module (it is mode-neutral, and
    # it serves maps as well as graphs; it is now ``tree.mcp.graph_download``). The ADRs and the
    # task files keep the old name because they record the decision; the code, the
    # skills, the glossary and the READMEs a reader follows may not.
    #
    # ``--untracked`` is load-bearing: plain ``git grep`` skips files that are not
    # yet added, so a brand-new file carrying the old name would pass this guard
    # right up until it is committed.
    hits = subprocess.run(
        [
            "git",
            "grep",
            "--untracked",
            "-n",
            _PRE_ADR_007_APP_MODULE,
            "--",
            "apps/memory",
            ".agents",
            "docs/glossary.md",
            "README.md",
            "chapters",
            "setup",
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
    ).stdout

    assert hits == ""
