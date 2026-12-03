"""Answer formatting, citation deduplication, error redaction, and export fidelity."""
from copy import deepcopy

from langchain_core.documents import Document
import pytest

from src.knowledge_assistant.core import Answer, Claim
from src.knowledge_assistant.presentation import export_chat, format_answer, provider_error


def test_source_cards_keep_citation_mapping_and_deduplicate():
    sources = {'c1': Document(page_content='20 days', metadata={'filename': 'leave.pdf', 'page': 1})}
    answer = Answer(status='answered', claims=[Claim(text='20 days', source_ids=['c1', 'c1'])])
    text, evidence = format_answer(answer, sources)
    assert text == '20 days\nSources: leave.pdf, PDF page 1'
    assert evidence == [{'filename': 'leave.pdf', 'page': 1, 'text': '20 days'}]
    assert format_answer(Answer(status='not_found', claims=[]), sources)[1] == []


@pytest.mark.parametrize(
    'status,code,expected',
    [
        (429, 'credit_balance_exhausted', 'credits'),
        (429, None, 'request limit'),
        (401, None, 'authentication'),
        (500, None, 'network'),
    ],
)
def test_provider_errors_never_echo_raw_details(status, code, expected):
    error = RuntimeError('private secret')
    error.status_code = status
    error.body = {'error': {'code': code}}
    result = provider_error(error)
    assert expected in result
    assert 'private secret' not in result


def test_export_includes_exact_evidence_without_mutating_history():
    messages = [
        {
            'role': 'assistant',
            'content': '20 days.',
            'sources': [{'filename': 'leave.pdf', 'page': 1, 'text': 'Employees receive 20 days.'}],
        }
    ]
    before = deepcopy(messages)
    text = export_chat(messages)
    assert 'leave.pdf | PDF page 1' in text
    assert 'Employees receive 20 days.' in text
    assert messages == before
