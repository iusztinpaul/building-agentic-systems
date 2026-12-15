"""Check the relative links and heading anchors in the tracked Markdown files.

Third-party skills (``.agents/``) and sample notes (``data/``) are skipped, as we don't
maintain their links.
"""

import logging
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

logger = logging.getLogger("check_links")

ROOT = Path(__file__).resolve().parent.parent
SKIPPED = (".agents/", "data/")
LINK = re.compile(r"\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)")
HTML_LINK = re.compile(r"<(?:a|img)\b[^>]*?\b(?:href|src)=\"([^\"]+)\"")
EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|/)", re.IGNORECASE)
FENCE = re.compile(r"^\s*(```|~~~)")


def tracked_markdown() -> list[Path]:
    """Return the tracked Markdown files we maintain that exist on disk."""

    output = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z", "*.md"], text=True
    )
    paths = [
        ROOT / name
        for name in output.split("\0")
        if name and not name.startswith(SKIPPED)
    ]

    return [path for path in paths if path.is_file() and not path.is_symlink()]


def prose_lines(path: Path) -> list[tuple[int, str]]:
    """Return the numbered lines of a file that sit outside fenced code blocks."""

    lines: list[tuple[int, str]] = []
    in_fence = False
    for number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if FENCE.match(line):
            in_fence = not in_fence
        elif not in_fence:
            lines.append((number, line))

    return lines


def anchors(path: Path) -> set[str]:
    """Return the anchors GitHub generates for the headings of a file."""

    found: set[str] = set()
    for _, line in prose_lines(path):
        if not re.match(r"#{1,6}\s", line):
            continue
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line.lstrip("#")).strip().lower()
        base = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
        anchor, repeat = base, 0
        while anchor in found:
            repeat += 1
            anchor = f"{base}-{repeat}"
        found.add(anchor)

    return found


def broken_links(path: Path) -> tuple[int, list[str]]:
    """Return how many relative links a file has and a message for each broken one."""

    checked = 0
    errors: list[str] = []
    for number, line in prose_lines(path):
        text = re.sub(r"`[^`]*`", "", line)
        for target in LINK.findall(text) + HTML_LINK.findall(text):
            if EXTERNAL.match(target):
                continue
            checked += 1
            name, _, fragment = unquote(target).partition("#")
            destination = (path.parent / name).resolve() if name else path
            where = f"{path.relative_to(ROOT)}:{number}"
            if not destination.exists():
                errors.append(f"{where}: file not found: {target}")
            elif (
                fragment
                and destination.suffix == ".md"
                and fragment not in anchors(destination)
            ):
                errors.append(f"{where}: heading not found: {target}")

    return checked, errors


def main() -> int:
    """Log every broken link and return the exit code."""

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    checked = 0
    errors: list[str] = []
    for path in tracked_markdown():
        count, found = broken_links(path)
        checked += count
        errors += found

    for error in errors:
        logger.error(error)
    logger.info("Checked %d relative links, %d broken.", checked, len(errors))

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
