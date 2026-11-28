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

    s = Settings(_env_file=env)

    assert s.llm_api_key == "dummy-key"
    assert s.llm_model == "some-model"
    assert s.neo4j_user == "abc123"
    assert s.neo4j_database is None
