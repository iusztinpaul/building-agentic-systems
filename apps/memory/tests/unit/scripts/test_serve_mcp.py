"""``scripts/serve_mcp.py``: stdio by default, no banner on any transport."""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from tree.mcp.server import mcp


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], {"show_banner": False}),
        (
            ["--transport", "streamable-http"],
            {"transport": "streamable-http", "show_banner": False},
        ),
    ],
    ids=["default-stdio", "streamable-http"],
)
def test_it_serves_on_the_requested_transport(
    mocker, args: list[str], expected: dict[str, str | bool]
) -> None:
    import scripts.serve_mcp as cli_module

    run = mocker.patch.object(mcp, "run")

    result = CliRunner().invoke(cli_module.main, args)

    assert result.exit_code == 0, result.output
    run.assert_called_once_with(**expected)
