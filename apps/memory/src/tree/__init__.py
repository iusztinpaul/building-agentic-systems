"""Tree memory app.

Silences the warning that Opik's bundled REST client emits on Python 3.14
because it loads ``pydantic.v1``. Opik works regardless, and the warning would
open the output of every command.
"""

import warnings

warnings.filterwarnings(
    "ignore",
    message="Core Pydantic V1 functionality isn't compatible with Python 3.14",
    category=UserWarning,
)
