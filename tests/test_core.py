"""Core assistant configuration checks without Streamlit UI coupling."""
import pytest

from src.knowledge_assistant.core import InputError, openai_assistant


def test_openai_client_configuration_without_network(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    with pytest.raises(InputError):
        openai_assistant()

    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test-not-a-real-key')
    engine = openai_assistant()
    engine.close()
