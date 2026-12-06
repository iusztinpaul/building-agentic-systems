"""Tree memory app.

Silences the Python 3.14 warning that Opik's bundled REST client emits on import
because it still loads ``pydantic.v1``; Opik works regardless and the warning
otherwise opens the output of every command.
"""

import warnings

warnings.filterwarnings(
    "ignore",
    message="Core Pydantic V1 functionality isn't compatible with Python 3.14",
    category=UserWarning,
)
