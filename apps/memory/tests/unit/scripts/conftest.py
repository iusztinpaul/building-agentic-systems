"""Re-exports the ``hub`` fixture here because importing it into a test module makes
ruff report F811 on every test that takes it as an argument.
"""

from tests.unit.models.modal_fixtures import hub

__all__ = ["hub"]
