from pathlib import Path

import pytest

from tree.config.paths import _resolve_working_dir


@pytest.mark.parametrize(
    ("override", "expected"),
    [("", Path("/project/.tree")), ("/tmp/.tree", Path("/tmp/.tree"))],
)
def test_the_working_dir_override_wins_over_the_project_default(
    override: str, expected: Path
) -> None:
    assert _resolve_working_dir(Path("/project"), override) == expected
