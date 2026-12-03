from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError
import pytest
from src.knowledge_assistant.auth import AuthClient, AuthError, validate_email, validate_recovery


@pytest.mark.parametrize('email', ['', 'x', 'a@b', ' @b.co'])
def test_validate_email_rejects_bad_values(email):
    with pytest.raises(AuthError):
        validate_email(email)


def test_validate_recovery_normalizes_email_and_code():
    assert validate_recovery(' a@b.co ', ' 12 34 56 ', 'password123', 'password123') == ('a@b.co', '123456')


def make_client():
    return AuthClient('https://example.supabase.co', 'sb_publishable_test')


def test_request_recovery_calls_recover_endpoint(monkeypatch):
    c = make_client()
    request = Mock(return_value={})
    monkeypatch.setattr(c, 'request', request)
    c.request_recovery('a@b.co')
    request.assert_called_once_with('recover', {'email': 'a@b.co'})


def test_reset_password_verifies_code_then_updates_then_signs_out(monkeypatch):
    c = make_client()
    request = Mock(side_effect=[{'access_token': 'recovery-token'}, {}])
    logout = Mock()
    monkeypatch.setattr(c, 'request', request)
    monkeypatch.setattr(c, 'logout', logout)
    c.reset_password('a@b.co', '123456', 'newpassword1')
    verify, update = request.call_args_list
    assert verify.args == ('verify', {'type': 'recovery', 'email': 'a@b.co', 'token': '123456'})
    assert update.args == ('user', {'password': 'newpassword1'})
    assert update.kwargs['token'] == 'recovery-token' and update.kwargs['method'] == 'PUT'
    logout.assert_called_once_with('recovery-token')


def test_reset_password_signs_out_even_when_update_fails(monkeypatch):
    c = make_client()
    request = Mock(side_effect=[{'access_token': 't'}, AuthError('not accepted')])
    logout = Mock(side_effect=AuthError('down'))
    monkeypatch.setattr(c, 'request', request)
    monkeypatch.setattr(c, 'logout', logout)
    with pytest.raises(AuthError, match='not accepted'):
        c.reset_password('a@b.co', '123456', 'newpassword1')
    logout.assert_called_once_with('t')


def test_reset_password_without_session_token_fails_closed(monkeypatch):
    c = make_client()
    request = Mock(return_value={})
    monkeypatch.setattr(c, 'request', request)
    with pytest.raises(AuthError):
        c.reset_password('a@b.co', '123456', 'newpassword1')
    assert request.call_count == 1


def test_update_uses_put_and_verify_failure_is_sanitized(monkeypatch):
    seen = []
    opener = Mock()

    def fake_open(req, timeout):
        seen.append((req.get_method(), req.full_url))
        raise HTTPError(req.full_url, 400, 'secret details', {}, BytesIO(b'secret'))

    opener.open.side_effect = fake_open
    monkeypatch.setattr('src.knowledge_assistant.auth.build_opener', lambda *a: opener)
    c = make_client()
    with pytest.raises(AuthError) as err:
        c.reset_password('a@b.co', '000000', 'newpassword1')
    assert seen == [('POST', 'https://example.supabase.co/auth/v1/verify')]
    assert 'invalid or has expired' in str(err.value) and 'secret' not in str(err.value)
    seen.clear()
    with pytest.raises(AuthError):
        c.request('user', {'password': 'x'}, token='t', method='PUT')
    assert seen == [('PUT', 'https://example.supabase.co/auth/v1/user')]
