"""Puts the skill's ``scripts`` folder on the import path, as running a script from it does."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
