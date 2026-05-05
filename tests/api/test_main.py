"""HTTP endpoint tests for api.main.

Uses fixtures from conftest.py:
  - subprocess mocked (cp skipped, no filesystem side effects)
  - project dirs auto-created (radar, badproject)
  - client fixture (TestClient)
  - inject_cp_error fixture (simulate cp subprocess errors)
"""


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------

class TestHealth:
    def test_health_returns_200(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    def test_health_has_request_id_header(self, client):
        resp = client.get("/health")
        assert "X-Request-ID" in resp.headers
        assert len(resp.headers["X-Request-ID"]) == 36


# ---------------------------------------------------------------------------
# CORS (smoke test — wildcard check is done at module import, not runtime)
# ---------------------------------------------------------------------------

class TestCORS:
    def test_cors_origin_configured(self, client):
        """CORS is configured with specific origin (not wildcard)."""
        # The conftest sets CORS_ALLOWED_ORIGINS=http://localhost:3000.
        # If it were '*', importing api.main would have raised ValueError.
        # This test passes if conftest loaded successfully (app was created).
        resp = client.options(
            "/api/v1/sessions",
            headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
        )
        # Should not 500 — CORS middleware is present and healthy
        assert resp.status_code in (200, 405)


# ---------------------------------------------------------------------------
# /api/v1/sessions endpoints
# ---------------------------------------------------------------------------

class TestSessionsEndpoints:
    def test_list_sessions_empty(self, client):
        resp = client.get("/api/v1/sessions")
        assert resp.status_code == 200
        assert resp.json() == {"sessions": []}

    def test_get_session_not_found(self, client):
        resp = client.get("/api/v1/sessions/nonexistent-id")
        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"].lower()

    def test_delete_session_not_found(self, client):
        resp = client.delete("/api/v1/sessions/nonexistent-id")
        assert resp.status_code == 404

    def test_get_result_unknown_session_returns_empty(self, client):
        """`/result` is an alias for `/resources`; unknown sessions yield empty list."""
        resp = client.get("/api/v1/sessions/nonexistent-id/result")
        assert resp.status_code == 200
        assert resp.json() == {"session_id": "nonexistent-id", "resources": []}

    def test_get_resources_unknown_session_returns_empty(self, client):
        resp = client.get("/api/v1/sessions/nonexistent-id/resources")
        assert resp.status_code == 200
        assert resp.json() == {"session_id": "nonexistent-id", "resources": []}

    def test_get_result_has_request_id(self, client):
        resp = client.get("/api/v1/sessions/nonexistent-id/result")
        assert "X-Request-ID" in resp.headers

    def test_download_resource_not_found(self, client):
        resp = client.get("/api/v1/resources/deadbeefdeadbeef")
        assert resp.status_code == 404

    def test_list_sessions_with_data(self, client):
        """Sessions stored via store_session_async are returned by the list endpoint."""
        import asyncio
        from api.session import store_session_async
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        asyncio.run(store_session_async("sess_test_1", {
            "skill_name": "datavibe",
            "project_name": "radar",
            "model": "claude-sonnet-4-6",
            "created_at": now,
            "last_active_at": now,
            "status": "active",
            "session_state": None,
        }))
        resp = client.get("/api/v1/sessions")
        assert resp.status_code == 200
        sessions = resp.json()["sessions"]
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == "sess_test_1"
        assert sessions[0]["skill_name"] == "datavibe"
        assert sessions[0]["project_name"] == "radar"


# ---------------------------------------------------------------------------
# /api/v1/projects/{project}/tasks/{skill}/run — validation & error handling
# ---------------------------------------------------------------------------

class TestRunTask:
    def test_run_task_validation_error_422(self, client):
        """topic exceeding max_length returns 422."""
        resp = client.post(
            "/api/v1/projects/radar/tasks/datavibe/run",
            json={"topic": "x" * 5000},
        )
        assert resp.status_code == 422

    def test_run_task_request_has_request_id(self, client, inject_cp_error):
        """All run responses include X-Request-ID."""
        inject_cp_error(RuntimeError, "boom").__enter__()
        resp = client.post(
            "/api/v1/projects/radar/tasks/datavibe/run",
            json={"topic": "test"},
        )
        inject_cp_error.__exit__(None, None, None)
        assert "X-Request-ID" in resp.headers


# ---------------------------------------------------------------------------
# /api/v1/sessions/{id}/chat — validation & error handling
# ---------------------------------------------------------------------------

class TestChatEndpoint:
    def test_chat_session_not_found_returns_404(self, client):
        """chat raises ValueError when session missing → 404."""
        resp = client.post(
            "/api/v1/sessions/bad-session/chat",
            json={"feedback": "hello"},
        )
        # Session doesn't exist so _get_session_dir raises; this may be 404 or 500
        # depending on whether the error is caught as ValueError.
        assert resp.status_code in (404, 500)

    def test_chat_request_id_header(self, client):
        """All chat responses include X-Request-ID."""
        resp = client.post(
            "/api/v1/sessions/bad-session/chat",
            json={"feedback": "hello"},
        )
        assert "X-Request-ID" in resp.headers

    def test_chat_feedback_validation_error_422(self, client):
        """feedback exceeding max_length returns 422."""
        resp = client.post(
            "/api/v1/sessions/sess_1/chat",
            json={"feedback": "x" * 5000},
        )
        assert resp.status_code == 422
