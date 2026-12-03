import sys
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from helpers import TEST_RULES, write_schema  # noqa: E402
from metica_validator.schema import build_schema, read_sheet  # noqa: E402


@pytest.fixture
def schema_xlsx(tmp_path):
    return write_schema(tmp_path / "schema.xlsx")


@pytest.fixture
def rules_toml(tmp_path):
    p = tmp_path / "rules.toml"
    p.write_text(TEST_RULES, encoding="utf-8")
    return p


@pytest.fixture
def schema(schema_xlsx):
    return build_schema(read_sheet(schema_xlsx, "Metica SDK"), tomllib.loads(TEST_RULES), "test", "test")
