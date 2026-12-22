"""The CD deploy step, run in bash with ``git`` and ``uv`` stubbed on the PATH."""

import os
import pathlib
import subprocess

import pytest
import yaml

_CD_WORKFLOW = (
    pathlib.Path(__file__).resolve().parents[5] / ".github" / "workflows" / "cd.yml"
)
_TIP = "a" * 40
_OLDER = "b" * 40


@pytest.fixture
def deploy_script() -> str:
    workflow = yaml.safe_load(_CD_WORKFLOW.read_text(encoding="utf-8"))
    (script,) = [
        step["run"]
        for step in workflow["jobs"]["deploy-prefect"]["steps"]
        if "PREFECT_API_KEY" in step.get("env", {})
    ]
    return script


@pytest.mark.parametrize(
    ("url", "key", "git_ref", "deploys"),
    [
        pytest.param("https://x", "key", _TIP, True, id="tip-of-main"),
        pytest.param("https://x", "key", _OLDER, False, id="older-commit-rolls-back"),
        pytest.param("", "", _TIP, False, id="fork-without-secrets"),
        pytest.param("https://x", "", _TIP, True, id="half-configured-must-not-skip"),
    ],
)
def test_cd_deploys_only_the_tip_of_main_when_prefect_is_configured(
    tmp_path: pathlib.Path,
    deploy_script: str,
    url: str,
    key: str,
    git_ref: str,
    deploys: bool,
) -> None:
    for name, output in (("git", f"{_TIP}\trefs/heads/main"), ("uv", "DEPLOYED")):
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\necho '{output}'\n")
        stub.chmod(0o755)

    result = subprocess.run(
        ["bash", "-ec", deploy_script],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "PREFECT_API_URL": url,
            "PREFECT_API_KEY": key,
            "GIT_REF": git_ref,
        },
        capture_output=True,
        text=True,
        check=True,
    )

    assert ("DEPLOYED" in result.stdout) is deploys
