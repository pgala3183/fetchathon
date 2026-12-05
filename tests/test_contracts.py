"""Every fixture in fixtures/ must load through the contract models, so a silent contract break fails here."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import contracts

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

# fixture file prefix -> contract model it must validate as (owners add their own prefixes)
MODEL_BY_PREFIX = {
    "posting_": contracts.PostingRaw,
    "ledger_": contracts.LedgerResult,
    "review_items_": contracts.ReviewItem,
}


def _fixture_files() -> list[Path]:
    return sorted(p for p in FIXTURES.glob("*.json") if any(p.name.startswith(k) for k in MODEL_BY_PREFIX))


def test_contract_version():
    assert contracts.CONTRACT_VERSION == "1.0"


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_fixture_validates(path: Path):
    model = next(m for prefix, m in MODEL_BY_PREFIX.items() if path.name.startswith(prefix))
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data if isinstance(data, list) else [data]:
        model.model_validate(item)


def test_error_carries_user_message():
    err = contracts.ColdProofError("email", "ADDRESS_RULE_VIOLATION", "dropped", retryable=False)
    assert (err.stage, err.code, err.user_message, err.retryable) == ("email", "ADDRESS_RULE_VIOLATION", "dropped", False)
