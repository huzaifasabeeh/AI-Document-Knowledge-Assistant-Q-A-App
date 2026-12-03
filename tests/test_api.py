"""Offline unit and integration checks for api/main.py; zero live network calls."""
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient
from langchain_core.documents import Document
import pytest

import api.main as api_main
from src.knowledge_assistant.core import Answer, Claim

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PDF = ROOT / "data/sample_pdfs/leave.pdf"


@pytest.fixture(autouse=True)
def isolated_api_state(tmp_path, monkeypatch):
    api_main._SESSIONS.clear()
    api_main._SESSIONS.update({})
    monkeypatch.setattr(api_main, "ENV_PATH", tmp_path / "missing.env")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    yield
    api_main._SESSIONS.clear()


@pytest.fixture
def fake_auth(monkeypatch):
    fake = Mock()

    def fake_user(token):
        if token == "token-a":
            return {"id": "00000000-0000-4000-8000-00000000000a", "email": "a@example.com", "email_confirmed_at": "now"}
        if token == "token-b":
            return {"id": "00000000-0000-4000-8000-00000000000b", "email": "b@example.com", "email_confirmed_at": "now"}
        from src.knowledge_assistant.auth import AuthError
        raise AuthError("Confirm your email before signing in.")

    fake.url = "https://example.supabase.co"
    fake.key = "sb_publishable_test"
    fake.user.side_effect = fake_user
    fake.login.return_value = ("token-a", {"id": "00000000-0000-4000-8000-00000000000a", "email": "a@example.com"})
    fake.signup.return_value = {"id": "00000000-0000-4000-8000-00000000000a", "access_token": "signup-temp"}
    monkeypatch.setattr(api_main, "AuthClient", Mock(return_value=fake))
    return fake


def test_health_reports_auth_and_ai_without_secrets(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    client = TestClient(api_main.app)
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["auth_configured"] is False
    assert body["ai"]["provider"] == "openai"
    assert body["ai"]["ready"] is False
    assert body["limits"] == {"max_files": 10, "max_file_mb": 10, "max_total_pages": 200}


def test_unauthenticated_endpoints_fail_closed(fake_auth):
    client = TestClient(api_main.app)
    pdf_bytes = SAMPLE_PDF.read_bytes()
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/documents/preview", files=[("files", ("leave.pdf", pdf_bytes, "application/pdf"))]).status_code == 401
    assert client.post("/api/documents/index", data={"consent": "true"}, files=[("files", ("leave.pdf", pdf_bytes, "application/pdf"))]).status_code == 401
    assert client.post("/api/chat", json={"session_id": "any", "question": "hi", "consent": True}).status_code == 401
    assert client.get("/api/workspaces").status_code == 401


def test_signup_never_returns_token_and_logs_out_temp_session(fake_auth):
    client = TestClient(api_main.app)
    res = client.post(
        "/api/auth/signup",
        json={"email": "a@example.com", "password": "password123", "confirmation": "password123"},
    )
    assert res.status_code == 200
    assert "token" not in res.json()
    fake_auth.logout.assert_called_once_with("signup-temp")


def test_preview_needs_no_ai_key_or_consent(fake_auth, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    factory = Mock(side_effect=AssertionError("AI factory must not run on preview"))
    monkeypatch.setattr(api_main, "configured_assistant", factory)
    client = TestClient(api_main.app)
    res = client.post(
        "/api/documents/preview",
        headers={"Authorization": "Bearer token-a"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert res.status_code == 200
    data = res.json()
    assert data["total_pages"] == 2
    assert len(data["pages"]) == 2
    assert "20 days" in data["pages"][0]["text"]
    factory.assert_not_called()


def test_session_isolation_consent_provider_change_and_reset(fake_auth, monkeypatch):
    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 3
    engine.ask.return_value = (
        Answer(status="answered", claims=[Claim(text="Employees get 20 days.", source_ids=["c1"])]),
        {"c1": Document(page_content="20 days leave.", metadata={"filename": "leave.pdf", "page": 1})},
    )
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)
    client = TestClient(api_main.app)

    # Consent required to index
    no_consent = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "false"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert no_consent.status_code == 400

    # User A indexes document
    indexed = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert indexed.status_code == 200
    session_id = indexed.json()["session_id"]
    assert indexed.json()["total_pages"] == 2
    assert indexed.json()["passage_count"] == 3

    # User B MUST NOT be able to query User A's session or fall back to it
    b_chat = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-b"},
        json={"session_id": session_id, "question": "How much leave?", "consent": True},
    )
    assert b_chat.status_code == 404

    # User A paused when consent is false
    paused = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": session_id, "question": "How much leave?", "consent": False},
    )
    assert paused.status_code == 400

    # User A succeeds with consent
    ok = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": session_id, "question": "How much leave?", "consent": True},
    )
    assert ok.status_code == 200
    payload = ok.json()
    assert payload["status"] == "answered"
    assert payload["sources"] == [{"filename": "leave.pdf", "page": 1, "text": "20 days leave."}]
    assert payload["claims"][0]["refs"] == [{"filename": "leave.pdf", "page": 1}]

    # Provider change blocks chat until reset
    monkeypatch.setenv("OPENAI_CHAT_MODEL", "gpt-other")
    changed = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": session_id, "question": "How much leave?", "consent": True},
    )
    assert changed.status_code == 409

    # Reset closes engine cleanly
    reset_res = client.post(f"/api/sessions/{session_id}/reset", headers={"Authorization": "Bearer token-a"})
    assert reset_res.status_code == 200
    engine.close.assert_called_once()
    assert session_id not in api_main._SESSIONS


def test_load_workspace_restores_without_ai_and_requires_reindex(fake_auth, monkeypatch):
    store = Mock()
    from src.knowledge_assistant.core import Upload
    store.load.return_value = (
        [Upload("leave.pdf", SAMPLE_PDF.read_bytes())],
        [{"role": "user", "content": "Old q"}, {"role": "assistant", "content": "Old a", "sources": []}],
    )
    monkeypatch.setattr(api_main, "WorkspaceStore", Mock(return_value=store))
    factory = Mock(side_effect=AssertionError("Workspace restore must NOT invoke AI"))
    monkeypatch.setattr(api_main, "configured_assistant", factory)

    client = TestClient(api_main.app)
    loaded = client.post(
        "/api/workspaces/load",
        headers={"Authorization": "Bearer token-a"},
        json={"workspace_id": "11111111-1111-4111-8111-111111111111"},
    )
    assert loaded.status_code == 200
    body = loaded.json()
    assert body["indexed"] is False
    assert body["total_pages"] == 2
    assert len(body["messages"]) == 2
    factory.assert_not_called()

    # Chat is blocked until user re-indexes the restored session
    blocked_chat = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": body["session_id"], "question": "New q?", "consent": True},
    )
    assert blocked_chat.status_code == 400
    assert "Index documents first" in blocked_chat.json()["detail"]

    # Re-indexing via session_id works once consented
    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 2
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)
    reindexed = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true", "session_id": body["session_id"]},
    )
    assert reindexed.status_code == 200
    assert reindexed.json()["saved_workspace_id"] == "11111111-1111-4111-8111-111111111111"
    assert reindexed.json()["passage_count"] == 2


def test_logout_closes_user_sessions_only(fake_auth):
    eng_a, eng_b = Mock(), Mock()
    api_main._SESSIONS["sa"] = api_main.WorkspaceSession(
        session_id="sa",
        user_id="00000000-0000-4000-8000-00000000000a",
        uploads=[],
        signature=(),
        documents=[],
        total_pages=0,
        engine=eng_a,
    )
    api_main._SESSIONS["sb"] = api_main.WorkspaceSession(
        session_id="sb",
        user_id="00000000-0000-4000-8000-00000000000b",
        uploads=[],
        signature=(),
        documents=[],
        total_pages=0,
        engine=eng_b,
    )
    client = TestClient(api_main.app)
    res = client.post("/api/auth/logout", headers={"Authorization": "Bearer token-a"})
    assert res.status_code == 200
    eng_a.close.assert_called_once()
    eng_b.close.assert_not_called()
    assert "sa" not in api_main._SESSIONS
    assert "sb" in api_main._SESSIONS


def test_chat_conflict_not_found_and_export(fake_auth, monkeypatch):
    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 2
    engine.ask.side_effect = [
        (
            Answer(
                status="conflict",
                claims=[
                    Claim(text="Policy A says 15 days.", source_ids=["c1"]),
                    Claim(text="Policy B says 20 days.", source_ids=["c2"]),
                ],
            ),
            {
                "c1": Document(page_content="15 days.", metadata={"filename": "leave.pdf", "page": 1}),
                "c2": Document(page_content="20 days.", metadata={"filename": "leave.pdf", "page": 2}),
            },
        ),
        (Answer(status="not_found", claims=[]), {}),
    ]
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)
    client = TestClient(api_main.app)
    sid = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    ).json()["session_id"]

    conflict_res = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "question": "Days?", "consent": True},
    )
    assert conflict_res.status_code == 200
    assert conflict_res.json()["status"] == "conflict"
    assert "conflicting information" in conflict_res.json()["content"]
    assert len(conflict_res.json()["sources"]) == 2

    nf_res = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "question": "Missing?", "consent": True},
    )
    assert nf_res.status_code == 200
    assert nf_res.json()["status"] == "not_found"
    assert nf_res.json()["sources"] == []

    exp = client.post(
        "/api/chat/export",
        headers={"Authorization": "Bearer token-a"},
        json={"messages": [{"role": "assistant", "content": "20 days.", "sources": [{"filename": "leave.pdf", "page": 1, "text": "20 days."}]}]},
    )
    assert exp.status_code == 200
    assert exp.json()["filename"] == "document-chat.txt"
    assert "leave.pdf | PDF page 1" in exp.json()["content"]


def test_cleanup_blocked_and_saved_workspaces_crud(fake_auth, monkeypatch):
    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 1
    engine.close.side_effect = [RuntimeError("busy"), None]
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)

    store = Mock()
    store.list.return_value = [{"id": "ws-1", "title": "Policy", "created_at": "2026-11-25T00:00:00Z", "status": "ready"}]
    store.save.return_value = "ws-1"
    monkeypatch.setattr(api_main, "WorkspaceStore", Mock(return_value=store))

    client = TestClient(api_main.app)
    save_files = client.post(
        "/api/workspaces/save-files",
        headers={"Authorization": "Bearer token-a"},
        data={"title": "Policy", "messages": "[]"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert save_files.status_code == 200
    sid = save_files.json()["session_id"]
    ws_id = save_files.json()["workspace_id"]
    assert ws_id == "ws-1"

    # Index session bound to saved workspace
    idx = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true", "session_id": sid},
    )
    assert idx.status_code == 200

    # Save chat turn update
    chat_patch = client.patch(
        f"/api/workspaces/{ws_id}/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"messages": [{"role": "user", "content": "q"}]},
    )
    assert chat_patch.status_code == 200
    store.save_chat.assert_called_once()

    # Failed cleanup sets cleanup_blocked and blocks chat until retry reset succeeds
    r1 = client.post(f"/api/sessions/{sid}/reset", headers={"Authorization": "Bearer token-a"})
    assert r1.status_code == 500
    blocked = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "question": "hi", "consent": True},
    )
    assert blocked.status_code == 409
    r2 = client.post(f"/api/sessions/{sid}/reset", headers={"Authorization": "Bearer token-a"})
    assert r2.status_code == 200
    assert sid not in api_main._SESSIONS

    # Delete workspace
    del_res = client.delete(f"/api/workspaces/{ws_id}", headers={"Authorization": "Bearer token-a"})
    assert del_res.status_code == 200
    store.delete.assert_called_once_with(ws_id)


def test_session_state_restore_and_clear_chat(fake_auth, monkeypatch):
    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 2
    engine.ask.return_value = (
        Answer(status="answered", claims=[Claim(text="20 days.", source_ids=["c1"])]),
        {"c1": Document(page_content="20 days.", metadata={"filename": "leave.pdf", "page": 1})},
    )
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)
    client = TestClient(api_main.app)

    sid = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    ).json()["session_id"]

    client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "question": "Days?", "consent": True},
    )

    state = client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"})
    assert state.status_code == 200
    assert state.json()["indexed"] is True
    assert state.json()["passage_count"] == 2
    assert len(state.json()["messages"]) == 2

    # User B cannot read User A's session state
    assert client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-b"}).status_code == 404

    cleared = client.post(f"/api/sessions/{sid}/clear", headers={"Authorization": "Bearer token-a"})
    assert cleared.status_code == 200
    state_after = client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"})
    assert state_after.json()["messages"] == []
    assert state_after.json()["indexed"] is True


def test_login_me_recover_and_reset_flows(fake_auth):
    client = TestClient(api_main.app)

    # Validation failures block before hitting AuthClient
    bad_login = client.post("/api/auth/login", json={"email": "bad-email", "password": ""})
    assert bad_login.status_code == 400
    fake_auth.login.assert_not_called()

    # Valid login + /api/auth/me roundtrip
    login_res = client.post("/api/auth/login", json={"email": "a@example.com", "password": "password123"})
    assert login_res.status_code == 200
    assert login_res.json() == {
        "token": "token-a",
        "user": {"id": "00000000-0000-4000-8000-00000000000a", "email": "a@example.com"},
    }
    me_res = client.get("/api/auth/me", headers={"Authorization": "Bearer token-a"})
    assert me_res.status_code == 200
    assert me_res.json()["user"]["email"] == "a@example.com"

    # Password recovery validates email and delegates cleanly
    bad_recover = client.post("/api/auth/recover", json={"email": "not-an-email"})
    assert bad_recover.status_code == 400
    fake_auth.request_recovery.assert_not_called()

    ok_recover = client.post("/api/auth/recover", json={"email": "a@example.com"})
    assert ok_recover.status_code == 200
    assert "reset code" in ok_recover.json()["message"].lower()
    fake_auth.request_recovery.assert_called_once_with("a@example.com")

    # Password reset enforces numeric code and matching password locally
    bad_reset = client.post(
        "/api/auth/reset",
        json={"email": "a@example.com", "code": "abc", "password": "password123", "confirmation": "password123"},
    )
    assert bad_reset.status_code == 400
    fake_auth.reset_password.assert_not_called()

    ok_reset = client.post(
        "/api/auth/reset",
        json={"email": "a@example.com", "code": "123456", "password": "password123", "confirmation": "password123"},
    )
    assert ok_reset.status_code == 200
    fake_auth.reset_password.assert_called_once_with("a@example.com", "123456", "password123")


def test_logout_reports_remote_and_cleanup_failures(fake_auth):
    from src.knowledge_assistant.auth import AuthError

    fake_auth.logout.side_effect = AuthError("Supabase unreachable")
    eng = Mock()
    eng.close.side_effect = RuntimeError("locked handle")
    api_main._SESSIONS["s-lock"] = api_main.WorkspaceSession(
        session_id="s-lock",
        user_id="00000000-0000-4000-8000-00000000000a",
        uploads=[],
        signature=(),
        documents=[],
        total_pages=0,
        engine=eng,
    )
    client = TestClient(api_main.app)
    res = client.post("/api/auth/logout", headers={"Authorization": "Bearer token-a"})
    assert res.status_code == 200
    body = res.json()
    assert body["signed_out"] is True
    assert body["remote_failed"] is True
    assert body["cleanup_failed"] is True
    assert "Remote sign-out could not be confirmed." in body["notice"]
    assert "Index cleanup failed" in body["notice"]
    assert api_main._SESSIONS["s-lock"].cleanup_blocked is True


def test_preview_multi_sample_pdfs_and_rejects_corrupt_upload(fake_auth, monkeypatch):
    factory = Mock(side_effect=AssertionError("AI factory must not run on preview"))
    monkeypatch.setattr(api_main, "configured_assistant", factory)
    client = TestClient(api_main.app)

    bad = client.post(
        "/api/documents/preview",
        headers={"Authorization": "Bearer token-a"},
        files=[("files", ("bad.pdf", b"not-a-valid-pdf", "application/pdf"))],
    )
    assert bad.status_code == 400

    conflict_bytes = (ROOT / "data/sample_pdfs/conflict.pdf").read_bytes()
    hostile_bytes = (ROOT / "data/sample_pdfs/hostile.pdf").read_bytes()
    res = client.post(
        "/api/documents/preview",
        headers={"Authorization": "Bearer token-a"},
        files=[
            ("files", ("conflict.pdf", conflict_bytes, "application/pdf")),
            ("files", ("hostile.pdf", hostile_bytes, "application/pdf")),
        ],
    )
    assert res.status_code == 200
    data = res.json()
    assert data["total_pages"] == 4
    assert len(data["documents"]) == 2
    assert len(data["selection_signature"]) == 2
    factory.assert_not_called()


def test_index_and_chat_error_sanitization_and_cleanup_block(fake_auth, monkeypatch):
    client = TestClient(api_main.app)

    # Missing API key blocks indexing without invoking assistant factory
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    no_key = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert no_key.status_code == 400
    assert "Configure the" in no_key.json()["detail"]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")

    # Happy index -> duplicate index on same session blocked -> sanitized runtime failure
    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 2
    engine.ask.side_effect = RuntimeError("Upstream 401 for key sk-test-secret-do-not-leak")
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)

    indexed = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert indexed.status_code == 200
    sid = indexed.json()["session_id"]

    dup = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true", "session_id": sid},
    )
    assert dup.status_code == 400
    assert "Reset before indexing" in dup.json()["detail"]

    err_chat = client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "question": "How much?", "consent": True},
    )
    assert err_chat.status_code == 500
    assert "sk-test-secret-do-not-leak" not in err_chat.json()["detail"]

    # State reflects provider_changed once server config mutates
    assert client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"}).json()["provider_changed"] is False
    monkeypatch.setenv("OPENAI_CHAT_MODEL", "gpt-other")
    assert client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"}).json()["provider_changed"] is True

    # Failed clear on blocked session returns 409
    api_main._SESSIONS[sid].cleanup_blocked = True
    assert client.post(f"/api/sessions/{sid}/clear", headers={"Authorization": "Bearer token-a"}).status_code == 409


def test_list_and_save_workspace_from_session_and_delete_unbinds(fake_auth, monkeypatch):
    from src.knowledge_assistant.persistence import PersistenceError

    engine = Mock()
    engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    engine.ingest.return_value = 2
    monkeypatch.setattr(api_main, "configured_assistant", lambda cfg: engine)

    store = Mock()
    store.list.return_value = [{"id": "ws-2", "title": "Leave", "created_at": "2026-12-01T00:00:00Z", "status": "ready"}]
    store.save.return_value = "ws-2"
    monkeypatch.setattr(api_main, "WorkspaceStore", Mock(return_value=store))

    client = TestClient(api_main.app)
    listed = client.get("/api/workspaces", headers={"Authorization": "Bearer token-a"})
    assert listed.status_code == 200
    assert listed.json()["workspaces"][0]["id"] == "ws-2"

    sid = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    ).json()["session_id"]

    # User B cannot save User A's session
    assert client.post(
        "/api/workspaces/save",
        headers={"Authorization": "Bearer token-b"},
        json={"session_id": sid, "title": "Hijack", "messages": []},
    ).status_code == 404

    saved = client.post(
        "/api/workspaces/save",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "title": "  Leave Policy  ", "messages": [{"role": "user", "content": "Days?"}]},
    )
    assert saved.status_code == 200
    assert saved.json() == {"workspace_id": "ws-2", "title": "Leave Policy"}
    assert client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"}).json()["saved_workspace_id"] == "ws-2"

    # Deleting workspace unbinds active session reference
    deleted = client.delete("/api/workspaces/ws-2", headers={"Authorization": "Bearer token-a"})
    assert deleted.status_code == 200
    assert client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"}).json()["saved_workspace_id"] is None

    store.list.side_effect = PersistenceError("Database unavailable")
    assert client.get("/api/workspaces", headers={"Authorization": "Bearer token-a"}).status_code == 500


def test_env_file_fallback_and_unconfigured_auth_closes_routes(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SUPABASE_URL=https://from-env.supabase.co\n"
        "SUPABASE_PUBLISHABLE_KEY=sb_publishable_from_env\n"
        "AI_PROVIDER=gemini\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(api_main, "ENV_PATH", env_file)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
    assert api_main.env_setting("SUPABASE_URL") == "https://from-env.supabase.co"
    monkeypatch.setenv("SUPABASE_URL", "https://override.supabase.co")
    assert api_main.env_setting("SUPABASE_URL") == "https://override.supabase.co"

    monkeypatch.setattr(api_main, "ENV_PATH", tmp_path / "missing.env")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
    client = TestClient(api_main.app)
    assert client.get("/api/health").json()["auth_configured"] is False
    assert client.post("/api/auth/login", json={"email": "a@example.com", "password": "password123"}).status_code == 503
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer any"}).status_code == 503


def test_invalid_login_recovery_whitespace_and_reset_errors_stay_unauthenticated(fake_auth):
    from src.knowledge_assistant.auth import AuthError

    client = TestClient(api_main.app)
    fake_auth.login.side_effect = AuthError("Authentication failed.")
    bad_login = client.post("/api/auth/login", json={"email": "a@example.com", "password": "wrong"})
    assert bad_login.status_code == 400
    assert "token" not in bad_login.json()

    # Whitespace around email is trimmed cleanly before request_recovery
    ok_recover = client.post("/api/auth/recover", json={"email": " a@example.com "})
    assert ok_recover.status_code == 200
    fake_auth.request_recovery.assert_called_with("a@example.com")

    fake_auth.request_recovery.side_effect = AuthError("Authentication service unavailable.")
    err_recover = client.post("/api/auth/recover", json={"email": "a@example.com"})
    assert err_recover.status_code == 400
    assert "unavailable" in err_recover.json()["detail"]

    # Spaced OTP code normalizes to digits; expired/wrong OTP returns 400 with no token
    spaced_reset = client.post(
        "/api/auth/reset",
        json={"email": "a@example.com", "code": "12 34 56", "password": "newpassword1", "confirmation": "newpassword1"},
    )
    assert spaced_reset.status_code == 200
    fake_auth.reset_password.assert_called_with("a@example.com", "123456", "newpassword1")

    fake_auth.reset_password.side_effect = AuthError("That code is invalid or has expired. Request a new code and try again.")
    expired_reset = client.post(
        "/api/auth/reset",
        json={"email": "a@example.com", "code": "000000", "password": "newpassword1", "confirmation": "newpassword1"},
    )
    assert expired_reset.status_code == 400
    assert "invalid or has expired" in expired_reset.json()["detail"]
    assert "token" not in expired_reset.json()


def test_failed_index_cleans_up_allows_retry_and_preview_signature_tracks_content(fake_auth, monkeypatch):
    err = RuntimeError("secret raw response must not appear")
    err.code = "credit_balance_exhausted"
    failed_engine = Mock()
    failed_engine.ingest.side_effect = err
    ok_engine = Mock()
    ok_engine.provider_identity = ("openai", "gpt-4.1-mini", "text-embedding-3-small")
    ok_engine.ingest.return_value = 2
    ok_engine.ask.return_value = (
        Answer(status="answered", claims=[Claim(text="20 days.", source_ids=["c1"])]),
        {"c1": Document(page_content="20 days.", metadata={"filename": "leave.pdf", "page": 1})},
    )
    factory = Mock(side_effect=[failed_engine, ok_engine])
    monkeypatch.setattr(api_main, "configured_assistant", factory)

    client = TestClient(api_main.app)
    first_try = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert first_try.status_code == 500
    assert "credits are unavailable" in first_try.json()["detail"]
    assert "secret raw" not in first_try.json()["detail"]
    failed_engine.close.assert_called_once()

    retry = client.post(
        "/api/documents/index",
        headers={"Authorization": "Bearer token-a"},
        data={"consent": "true"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    )
    assert retry.status_code == 200
    sid = retry.json()["session_id"]

    # Ask passes clean history without sources; clear keeps index active for follow-up
    client.post(
        "/api/chat",
        headers={"Authorization": "Bearer token-a"},
        json={"session_id": sid, "question": "Follow up?", "history": [{"role": "user", "content": "Q1"}], "consent": True},
    )
    passed_history = ok_engine.ask.call_args.args[1]
    assert passed_history == [{"role": "user", "content": "Q1"}]

    client.post(f"/api/sessions/{sid}/clear", headers={"Authorization": "Bearer token-a"})
    ok_engine.close.assert_not_called()
    assert client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer token-a"}).json()["indexed"] is True

    # Preview selection_signature changes even when filename stays identical
    sig_leave = client.post(
        "/api/documents/preview",
        headers={"Authorization": "Bearer token-a"},
        files=[("files", ("leave.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"))],
    ).json()["selection_signature"]
    sig_other = client.post(
        "/api/documents/preview",
        headers={"Authorization": "Bearer token-a"},
        files=[("files", ("leave.pdf", (ROOT / "data/sample_pdfs/conflict.pdf").read_bytes(), "application/pdf"))],
    ).json()["selection_signature"]
    assert sig_leave != sig_other


def test_cors_env_helpers(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://docmind-preview.vercel.app, http://127.0.0.1:3000")
    assert api_main.allowed_origins() == ["https://docmind-preview.vercel.app", "http://127.0.0.1:3000"]


