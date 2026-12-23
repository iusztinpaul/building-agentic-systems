import logging


def init_logger(level: int = logging.INFO) -> None:
    """Configure the root logger for script entry points.

    Importing ``prefect`` installs a root handler at WARNING. Without
    ``force=True`` the call would do nothing and the scripts would lose their INFO
    logs. ``httpx`` is raised to WARNING because it logs a line per request.
    """

    logging.basicConfig(level=level, format="%(message)s", force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
