from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


class ApiSecurityAndTelegramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["MONITOR_TEST_MODE"] = "1"
        os.environ["MONITOR_DATA_DIR"] = cls._tmp.name
        os.environ["MONITOR_SHUTDOWN_TOKEN"] = "test-shutdown-secret"

        import app.main as main_mod
        from app.telegram_bot import TelegramCommandBot

        cls.main_mod = main_mod
        cls.TelegramCommandBot = TelegramCommandBot
        cls.client = TestClient(main_mod.app)

    @classmethod
    def tearDownClass(cls) -> None:
        import logging

        try:
            cls.client.close()
        except Exception:
            pass
        try:
            cls.main_mod.db.close()
        except Exception:
            pass
        tmp_norm = os.path.normcase(os.path.abspath(cls._tmp.name))
        for logger_name in ("", "uvicorn", "monitor", "app"):
            lgr = logging.getLogger(logger_name)
            for h in list(lgr.handlers):
                bf = getattr(h, "baseFilename", "")
                if bf and os.path.normcase(os.path.abspath(bf)).startswith(tmp_norm):
                    try:
                        h.close()
                    except Exception:
                        pass
                    lgr.removeHandler(h)
        try:
            cls._tmp.cleanup()
        except PermissionError:
            pass

    def test_health_endpoint(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body.get("app"), "monitor-precios")
        self.assertTrue(body.get("ok"))

    def test_settings_mask_secrets(self) -> None:
        self.main_mod.db.update_settings({"telegram_bot_token": "123456:SECRETTOKENVALUE"})
        r = self.client.get("/api/settings")
        self.assertEqual(r.status_code, 200)
        s = r.json()["settings"]
        self.assertEqual(s.get("telegram_bot_token"), "")
        self.assertTrue(s.get("has_telegram_bot_token"))
        self.assertNotIn("SECRETTOKENVALUE", str(s))

    def test_csrf_and_origin_protection(self) -> None:
        # Missing token -> 403
        r_no_tok = self.client.post("/api/monitor/pause")
        self.assertEqual(r_no_tok.status_code, 403)

        # Evil Origin -> 403
        r_evil = self.client.post(
            "/api/monitor/pause",
            headers={
                "X-Monitor-Token": self.main_mod.CSRF_TOKEN,
                "Origin": "https://evil.example.com",
            },
        )
        self.assertEqual(r_evil.status_code, 403)

        # Valid token -> 200
        r_ok = self.client.post(
            "/api/monitor/pause",
            headers={"X-Monitor-Token": self.main_mod.CSRF_TOKEN},
        )
        self.assertEqual(r_ok.status_code, 200)

        # Resume back
        r_res = self.client.post(
            "/api/monitor/resume",
            headers={"X-Monitor-Token": self.main_mod.CSRF_TOKEN},
        )
        self.assertEqual(r_res.status_code, 200)

    def test_internal_shutdown_token_required(self) -> None:
        r_bad = self.client.post("/api/internal/shutdown", headers={"X-Shutdown-Token": "wrong"})
        self.assertEqual(r_bad.status_code, 403)
        r_missing = self.client.post("/api/internal/shutdown")
        self.assertEqual(r_missing.status_code, 403)

    def test_csv_formula_escaping(self) -> None:
        esc = self.main_mod._sanitize_csv_cell
        self.assertTrue(str(esc("=CMD|' /C calc'!A0")).startswith("'="))
        self.assertTrue(str(esc("+1+1")).startswith("'+"))
        self.assertTrue(str(esc("-10")).startswith("'-"))
        self.assertTrue(str(esc("@SUM(A1)")).startswith("'@"))
        self.assertEqual(esc("Normal Product"), "Normal Product")

    def test_telegram_group_auth_guard(self) -> None:
        auth = self.TelegramCommandBot._is_authorized
        owner_chat = "-100123456789"
        # Private chat with owner allowed
        self.assertTrue(
            auth({"chat": {"id": owner_chat, "type": "private"}, "from": {"id": 999}}, owner_chat, set())
        )
        # Group chat with random sender BLOCKED when allowed_user_ids is empty
        self.assertFalse(
            auth({"chat": {"id": owner_chat, "type": "supergroup"}, "from": {"id": 555}}, owner_chat, set())
        )
        # Group chat with explicitly allowed sender ALLOWED
        self.assertTrue(
            auth({"chat": {"id": owner_chat, "type": "supergroup"}, "from": {"id": 555}}, owner_chat, {"555"})
        )
        # Wrong chat always BLOCKED even if sender is allowed
        self.assertFalse(
            auth({"chat": {"id": "-100999", "type": "supergroup"}, "from": {"id": 555}}, owner_chat, {"555"})
        )


if __name__ == "__main__":
    unittest.main()
