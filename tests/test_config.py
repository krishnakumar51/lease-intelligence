import argparse

import pytest
from pydantic import ValidationError

from leaseintel import cli
from leaseintel.config import Settings


def test_env_values_are_cleaned_of_bom_quotes_and_hidden_characters(tmp_path, monkeypatch):
    for name in ("LLM_API_KEY", "LLM_MODEL", "NEO4J_USER", "NEO4J_DATABASE"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    lines = [
        "LLM_API_KEY=​' dummy-key '‍",
        'LLM_MODEL=" some‌-model﻿ "',
        "NEO4J_USER=  abc123​",
        'NEO4J_DATABASE=""',
    ]
    # utf-8-sig puts a BOM in front of the first variable, as some Windows editors do
    env.write_text("\n".join(lines), encoding="utf-8-sig")

    s = Settings(_env_file=env)  # pyright: ignore[reportCallIssue] - pydantic-settings argument

    assert s.llm_api_key == "dummy-key"
    assert s.llm_model == "some-model"
    assert s.neo4j_user == "abc123"
    assert s.neo4j_database is None


BUDGET_NAMES = ("LLM_MAX_BUDGET_USD", "LLM_PRICE_IN_PER_MTOK", "LLM_PRICE_OUT_PER_MTOK")


def _settings(monkeypatch, **values):
    """Settings from `values` alone: no .env file and none of these variables from the shell."""
    for name in BUDGET_NAMES:
        monkeypatch.delenv(name, raising=False)
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_the_budget_is_unset_by_default_and_when_left_blank(monkeypatch):
    plain = _settings(monkeypatch)
    blank = _settings(monkeypatch, llm_max_budget_usd="  ", llm_price_in_per_mtok="")
    for s in (plain, blank):
        assert (s.llm_max_budget_usd, s.llm_price_in_per_mtok, s.llm_price_out_per_mtok) == (
            None,
            None,
            None,
        )


@pytest.mark.parametrize("name", [n.lower() for n in BUDGET_NAMES])
@pytest.mark.parametrize("bad", ["-1", "nan", "inf", "five"])
def test_an_unusable_budget_or_price_is_rejected(monkeypatch, name, bad):
    with pytest.raises(ValidationError):
        _settings(monkeypatch, **{name: bad})


async def test_check_config_masks_the_budget_settings(monkeypatch, capsys):
    settings = _settings(monkeypatch, llm_max_budget_usd="12.3456789", llm_price_in_per_mtok="0")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    await cli._check_config(argparse.Namespace())
    lines = dict(line.split(": ", 1) for line in capsys.readouterr().out.splitlines())
    assert lines["LLM_MAX_BUDGET_USD"] == "length=10 12...89"
    assert lines["LLM_PRICE_IN_PER_MTOK"] == "length=3"  # 0.0 is set, and too short for a hint
    assert lines["LLM_PRICE_OUT_PER_MTOK"] == "(not set)"
