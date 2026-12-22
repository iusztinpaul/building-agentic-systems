"""Run one subskill's check: ``run.py <subskill> [options]``."""

import argparse
import sys
from importlib import util
from pathlib import Path

from runner import Check, run
from tree.logging import init_logger

ROOT = Path(__file__).resolve().parent.parent


def load(subskill: str) -> Check:
    """Load the ``CHECK`` that a subskill's ``scripts/check.py`` defines."""
    path = ROOT / subskill / "scripts" / "check.py"
    spec = util.spec_from_file_location("check", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.CHECK


def main() -> int:
    """Pick the subskill and hand it the remaining arguments."""
    names = sorted(path.parent.parent.name for path in ROOT.glob("*/scripts/check.py"))
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("subskill", choices=names)
    args, rest = parser.parse_known_args()
    init_logger()
    return run(load(args.subskill), rest)


if __name__ == "__main__":
    sys.exit(main())
