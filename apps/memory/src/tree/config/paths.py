"""Paths of the memory app.

``.tree/`` holds session data that is not committed, such as rendered graphs.
"""

from pathlib import Path

from tree.config.settings import settings

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _resolve_working_dir(project_root: Path, override: str) -> Path:
    return Path(override) if override else project_root / ".tree"


TREE_WORKING_DIR: Path = _resolve_working_dir(_PROJECT_ROOT, settings.tree_working_dir)

MEMORY_DIR: Path = TREE_WORKING_DIR / "memory"

GRAPHS_DIR: Path = TREE_WORKING_DIR / "graphs"
