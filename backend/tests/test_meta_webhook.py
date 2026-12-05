"""Tests for Meta webhook verification and Meta channel configuration endpoints."""

import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BACKEND_DIR = os.path.join(REPO_ROOT, "backend")
for path in (REPO_ROOT, BACKEND_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from routes import meta_routes  # noqa: E402


def _build_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(meta_routes.router)
    return app


class TestMetaWebhookAndConfig(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(_build_test_app())

    def test_verify_accepts_ui_default_token_without_env_vars(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("META_VERIFY_TOKEN", None)
            os.environ.pop("WHATSAPP_VERIFY_TOKEN", None)
            with patch.object(meta_routes, "verify_meta_webhook_token", new=AsyncMock(return_value=False)):
                res = self.client.get(
                    "/meta/webhook",
                    params={
                        "hub.mode": "subscribe",
                        "hub.verify_token": "interac_meta_verify_secret",
                        "hub.challenge": "123456",
                    },
                )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.text, "123456")

    def test_verify_accepts_business_db_token(self):
        with patch.object(meta_routes, "verify_meta_webhook_token", new=AsyncMock(return_value=True)) as mock_db:
            res = self.client.get(
                "/meta/webhook",
                params={
                    "hub.mode": "subscribe",
                    "hub.verify_token": "custom_tenant_token_abc",
                    "hub.challenge": "987654",
                },
            )
        mock_db.assert_awaited_once_with("custom_tenant_token_abc")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.text, "987654")

    def test_verify_accepts_alphanumeric_challenge(self):
        with patch.object(meta_routes, "verify_meta_webhook_token", new=AsyncMock(return_value=False)):
            res = self.client.get(
                "/meta/webhook",
                params={
                    "hub.mode": "subscribe",
                    "hub.verify_token": "interac_meta_verify_secret",
                    "hub.challenge": "challenge_abc",
                },
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.text, "challenge_abc")

    def test_verify_rejects_unknown_token(self):
        with patch.object(meta_routes, "verify_meta_webhook_token", new=AsyncMock(return_value=False)):
            res = self.client.get(
                "/meta/webhook",
                params={
                    "hub.mode": "subscribe",
                    "hub.verify_token": "wrong_token",
                    "hub.challenge": "123456",
                },
            )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json(), {"detail": "Verification failed"})

    def test_config_post_preserves_frontend_aliases_and_masks_on_get(self):
        captured = {}

        async def fake_update(bid, data):
            captured["bid"] = bid
            captured["data"] = data
            return True

        fake_stored = {
            "facebook_page_id": "1029384756",
            "facebook_page_name": "Demo Page",
            "facebook_page_access_token": "EAA_SECRET_TOKEN",
            "instagram_account_id": "178414053092",
            "instagram_username": None,
            "app_id": "112233",
            "app_secret": "APP_SECRET_XYZ",
            "verify_token": "custom_biz_token",
            "messenger_active": True,
            "instagram_dm_active": True,
            "facebook_comments_active": False,
            "instagram_comments_active": True,
            "webhook_verified": False,
            "last_webhook_received_at": None,
            "last_message_sent_at": None,
            "connection_error": None,
        }

        with (
            patch.object(meta_routes, "resolve_business_id", new=AsyncMock(return_value="biz-uuid-1")),
            patch.object(meta_routes, "update_meta_config", new=AsyncMock(side_effect=fake_update)),
            patch.object(meta_routes, "get_meta_config", new=AsyncMock(return_value=fake_stored)),
        ):
            post_res = self.client.post(
                "/api/integrations/meta/config",
                json={
                    "business_id": "owner@example.com",
                    "page_id": "1029384756",
                    "page_access_token": "EAA_SECRET_TOKEN",
                    "instagram_business_id": "178414053092",
                    "app_id": "112233",
                    "app_secret": "••••••••••••••••",
                    "verify_token": "custom_biz_token",
                    "messenger_enabled": True,
                    "instagram_enabled": True,
                    "facebook_comments_enabled": False,
                    "instagram_comments_enabled": True,
                },
            )
            self.assertEqual(post_res.status_code, 200)
            self.assertEqual(captured["bid"], "biz-uuid-1")
            self.assertEqual(captured["data"]["page_id"], "1029384756")
            self.assertEqual(captured["data"]["page_access_token"], "EAA_SECRET_TOKEN")
            self.assertEqual(captured["data"]["instagram_business_id"], "178414053092")
            self.assertNotIn("app_secret", captured["data"])

            get_res = self.client.get("/api/integrations/meta/config", params={"business_id": "owner@example.com"})
            self.assertEqual(get_res.status_code, 200)
            cfg = get_res.json()["config"]
            self.assertEqual(cfg["page_id"], "1029384756")
            self.assertEqual(cfg["instagram_business_id"], "178414053092")
            self.assertEqual(cfg["page_access_token"], "••••••••••••••••")
            self.assertEqual(cfg["app_secret"], "••••••••••••••••")
            self.assertEqual(cfg["verify_token"], "custom_biz_token")
            self.assertTrue(cfg["messenger_enabled"])
            self.assertFalse(cfg["facebook_comments_enabled"])

    def test_test_connection_accepts_json_body(self):
        class FakeResp:
            status_code = 200
            text = ""

            def json(self):
                return {
                    "id": "1029384756",
                    "name": "Demo Page",
                    "instagram_business_account": {"id": "178414053092"},
                }

        class FakeAsyncClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, timeout=10.0):
                return FakeResp()

        with (
            patch.object(meta_routes, "resolve_business_id", new=AsyncMock(return_value="biz-uuid-1")),
            patch.object(meta_routes, "get_meta_config", new=AsyncMock(return_value=None)),
            patch.object(meta_routes, "update_meta_config", new=AsyncMock(return_value=True)),
            patch.object(meta_routes.httpx, "AsyncClient", return_value=FakeAsyncClient()),
        ):
            res = self.client.post(
                "/api/integrations/meta/test-connection",
                json={
                    "business_id": "owner@example.com",
                    "page_id": "1029384756",
                    "page_access_token": "EAA_UNSAVED_TOKEN",
                },
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["page_name"], "Demo Page")
        self.assertEqual(body["instagram_account_id"], "178414053092")

    def test_test_connection_falls_back_when_pages_read_engagement_missing(self):
        class FakeResp:
            def __init__(self, status_code, payload, text=""):
                self.status_code = status_code
                self._payload = payload
                self.text = text

            def json(self):
                return self._payload

        class FakeAsyncClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, timeout=10.0):
                if "instagram_business_account" in url:
                    return FakeResp(400, {}, '{"error":{"code":100,"message":"requires pages_read_engagement"}}')
                if "fields=id,name" in url:
                    return FakeResp(400, {}, '{"error":{"code":100,"message":"requires pages_read_engagement"}}')
                return FakeResp(200, {"id": "1029384756"})

        with (
            patch.object(meta_routes, "resolve_business_id", new=AsyncMock(return_value="biz-uuid-1")),
            patch.object(meta_routes, "get_meta_config", new=AsyncMock(return_value=None)),
            patch.object(meta_routes, "update_meta_config", new=AsyncMock(return_value=True)),
            patch.object(meta_routes.httpx, "AsyncClient", return_value=FakeAsyncClient()),
        ):
            res = self.client.post(
                "/api/integrations/meta/test-connection",
                json={
                    "business_id": "owner@example.com",
                    "page_id": "1029384756",
                    "page_access_token": "EAA_MESSENGER_ONLY_TOKEN",
                    "instagram_business_id": "178414053092",
                },
            )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["page_id"], "1029384756")
        self.assertEqual(body["instagram_account_id"], "178414053092")
        self.assertIn("pages_read_engagement", body["message"])

    def test_test_connection_rejects_mismatched_user_token(self):
        class FakeResp:
            status_code = 200
            text = ""

            def json(self):
                return {"id": "9999999999", "name": "Personal User"}

        class FakeAsyncClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, timeout=10.0):
                return FakeResp()

        with (
            patch.object(meta_routes, "resolve_business_id", new=AsyncMock(return_value="biz-uuid-1")),
            patch.object(meta_routes, "get_meta_config", new=AsyncMock(return_value=None)),
            patch.object(meta_routes, "update_meta_config", new=AsyncMock(return_value=True)),
            patch.object(meta_routes.httpx, "AsyncClient", return_value=FakeAsyncClient()),
        ):
            res = self.client.post(
                "/api/integrations/meta/test-connection",
                json={
                    "business_id": "owner@example.com",
                    "page_id": "1029384756",
                    "page_access_token": "EAA_USER_TOKEN",
                },
            )
        self.assertEqual(res.status_code, 400)
        self.assertIn("does not match Facebook Page ID 1029384756", res.json()["detail"])


if __name__ == "__main__":
    unittest.main()
