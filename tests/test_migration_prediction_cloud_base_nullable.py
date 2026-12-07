"""Tests de la migration predictions.cloud_base nullable (story 11.1)."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

from sqlalchemy import Float

from app.models.prediction import Prediction

FILENAME = "f3a4b5c6d7e8_make_prediction_cloud_base_nullable.py"


def _load_migration():
    migration_path = Path(__file__).parents[1] / "alembic/versions" / FILENAME
    specification = importlib.util.spec_from_file_location(
        "make_prediction_cloud_base_nullable_migration", migration_path
    )
    assert specification is not None
    assert specification.loader is not None
    migration = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(migration)
    return migration


def _run(direction: str) -> MagicMock:
    migration = _load_migration()
    original_op = migration.op
    migration_op = MagicMock()
    migration.op = migration_op
    try:
        getattr(migration, direction)()
    finally:
        migration.op = original_op
    return migration_op


def test_upgrade_makes_cloud_base_nullable() -> None:
    migration_op = _run("upgrade")

    migration_op.alter_column.assert_called_once()
    args, kwargs = migration_op.alter_column.call_args
    assert args == ("predictions", "cloud_base")
    assert kwargs["nullable"] is True
    assert isinstance(kwargs["existing_type"], Float)


def test_downgrade_fills_nulls_then_restores_not_null() -> None:
    migration_op = _run("downgrade")

    migration_op.execute.assert_called_once()
    statement = str(migration_op.execute.call_args.args[0])
    assert "UPDATE predictions" in statement
    assert "cloud_base IS NULL" in statement
    parameters = migration_op.execute.call_args.args[0].compile().params
    assert parameters == {"cloud_base": 5000.0}
    migration_op.alter_column.assert_called_once()
    assert migration_op.alter_column.call_args.kwargs["nullable"] is False
    names = [call[0] for call in migration_op.mock_calls]
    assert names.index("execute") < names.index("alter_column")


def test_migration_follows_previous_head() -> None:
    assert _load_migration().down_revision == "e7f8a9b0c1d2"


def test_model_column_matches_migration() -> None:
    column = Prediction.__table__.c.cloud_base
    assert isinstance(column.type, Float)
    assert column.nullable is True
