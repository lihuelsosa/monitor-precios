from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.db import Database
from app.fx import FxService
from app.models import AlertCandidate
from app.notifier import format_currency, redact_secrets
from app.subscriptions import MP_VIP_REF_RE, SubscriptionService
from app.telegram_bot import TelegramCommandBot, is_public_command
from app.telegram_broadcast import (
    TelegramBroadcaster,
    format_channel_post,
    is_valid_telegram_channel_id,
    should_enqueue_for_channel,
)


class _DummyMonitor:
    def get_runtime_status(self) -> dict:
        return {"paused": False, "scanning": False, "hunting_profile": "sniper", "opportunities_count": 0, "csi_deals_count": 0}


class _FakeResp:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)
        self.headers: dict[str, str] = {}

    def json(self) -> dict:
        return self._payload


class TelegramMonetizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")
        self.fx = FxService()
        self.broadcaster = TelegramBroadcaster(self.db, self.fx)
        self.subs = SubscriptionService(self.db)
        self.bot = TelegramCommandBot(
            self.db, _DummyMonitor(), self.fx, broadcaster=self.broadcaster, subscriptions=self.subs
        )
        self.base_settings = self.db.update_settings(
            {
                "telegram_bot_token": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ123",
                "telegram_chat_id": "999000111",
                "tg_vip_enabled": True,
                "tg_vip_channel_id": "-1001111111111",
                "tg_vip_min_score": 75,
                "tg_free_enabled": True,
                "tg_free_channel_id": "@cazador_test_free",
                "tg_free_delay_minutes": 20,
                "tg_free_min_score": 78,
                "tg_free_max_per_hour": 2,
                "tg_public_bot_enabled": True,
                "tg_bot_username": "cazador_vip_bot",
                "tg_vip_price_ars": 10000.0,
                "tg_vip_price_stars": 450,
                "tg_vip_duration_days": 30,
                "mp_access_token": "APP_USR-1234567890-SECRETTOKEN",
                "broadcast_currency": "ARS",
            }
        )

    def tearDown(self) -> None:
        self.db.close()
        try:
            self._tmp.cleanup()
        except PermissionError:
            pass

    def _insert_alert(self, *, alert_type: str = "price_error", score: int = 90) -> dict:
        cand = AlertCandidate(
            product_key=f"fravega:sku-{score}-{alert_type}",
            store_id="fravega",
            store_name="Frávega",
            title='Smart TV 55" 4K QLED',
            url="https://www.fravega.com/p/tv-55/",
            cart_url="https://www.fravega.com/checkout/cart/add?sku=123",
            image_url="https://cdn.example.com/tv.jpg",
            seller_name="Frávega",
            is_official_seller=True,
            alert_type=alert_type,
            severity="critical",
            price=250000.0,
            reference_price=900000.0,
            drop_pct=72.2,
            reason="Cayó 72% frente a su historial",
            score=score,
            max_csi=12,
            csi_value=20833.0,
            fulfillment_tier="alta",
            liquidity="alta",
            margin_ars=650000.0,
        )
        created = self.db.create_alert_if_not_suppressed(cand, cooldown_hours=0)
        assert created is not None
        return created

    def test_currency_format_and_secret_redaction(self) -> None:
        self.assertEqual(format_currency(199999, "ARS"), "$199.999")
        self.assertEqual(format_currency(120, "USD"), "US$ 120")
        self.assertEqual(format_currency(2500, "MXN"), "MX$ 2,500")
        self.assertEqual(format_currency(150000, "CLP"), "CLP$ 150.000")
        self.assertEqual(format_currency(1200, "BRL"), "R$ 1.200")
        red = redact_secrets("Bearer APP_USR-998877-ABCDEF_12345 /bot123:XYZ")
        self.assertNotIn("998877", red)
        self.assertNotIn("XYZ", red)

    def test_channel_id_validation(self) -> None:
        self.assertTrue(is_valid_telegram_channel_id("-1001234567890"))
        self.assertTrue(is_valid_telegram_channel_id("@mi_canal_gratis"))
        self.assertFalse(is_valid_telegram_channel_id("abc"))
        self.assertFalse(is_valid_telegram_channel_id("https://t.me/mi_canal"))

    def test_format_vip_vs_free_clean_and_no_slop(self) -> None:
        alert = self._insert_alert()
        vip_text, vip_markup = format_channel_post(alert, 1600.0, self.base_settings, channel_kind="vip")
        free_text, free_markup = format_channel_post(
            alert, 1600.0, self.base_settings, channel_kind="free", delay_minutes=20
        )
        for txt in (vip_text, free_text):
            self.assertNotIn("·", txt)
            self.assertNotIn("|", txt)
            self.assertNotIn("———", txt)

        self.assertIn("Directo al carrito", json.dumps(vip_markup))
        self.assertNotIn("Directo al carrito", json.dumps(free_markup))
        self.assertIn("Publicado en VIP hace 20 min", free_text)
        self.assertIn("https://t.me/cazador_vip_bot?start=vip", json.dumps(free_markup))

    def test_unicode_fravega_url_encoded_for_telegram_buttons(self) -> None:
        alert = self._insert_alert()
        alert["url"] = "https://www.fravega.com/p/smart-tv-samsung-qled-4k-uhd-55”-qn55q6faag-502993/"
        _, markup = format_channel_post(alert, 1600.0, self.base_settings, channel_kind="vip")
        raw = json.dumps(markup)
        self.assertIn("%E2%80%9D", raw)
        self.assertNotIn("”", raw)

    def test_watchlist_hit_and_test_alert_never_auto_broadcast(self) -> None:
        wl_alert = self._insert_alert(alert_type="watchlist_hit", score=99)
        self.assertFalse(should_enqueue_for_channel(wl_alert, self.base_settings, "vip"))
        self.assertFalse(should_enqueue_for_channel(wl_alert, self.base_settings, "free"))
        self.assertTrue(should_enqueue_for_channel(wl_alert, self.base_settings, "vip", force=True))
        fake_test = {"id": 0, "alert_type": "price_error", "score": 99}
        self.assertFalse(should_enqueue_for_channel(fake_test, self.base_settings, "vip"))

    def test_queue_dedup_delay_and_photo_fallback(self) -> None:
        alert = self._insert_alert(score=92)
        first = self.broadcaster.enqueue_alert(alert, self.base_settings, usd_rate=1600.0)
        second = self.broadcaster.enqueue_alert(alert, self.base_settings, usd_rate=1600.0)
        self.assertEqual(first, {"vip": True, "free": True})
        self.assertEqual(second, {"vip": False, "free": False})

        calls: list[str] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            calls.append(url)
            if url.endswith("/sendPhoto"):
                return _FakeResp(400, {"ok": False, "description": "failed to get HTTP URL content"})
            return _FakeResp(200, {"ok": True, "result": {"message_id": 777}})

        fake_client = AsyncMock()
        fake_client.post.side_effect = _fake_post

        sent = asyncio.run(self.broadcaster.process_due_once(fake_client))
        # Only VIP is due immediately; Free is scheduled +20 min
        self.assertEqual(sent, 1)
        self.assertTrue(any(c.endswith("/sendPhoto") for c in calls))
        self.assertTrue(any(c.endswith("/sendMessage") for c in calls))

        q_rows = self.db.list_broadcast_queue(limit=10)
        statuses = {r["channel_kind"]: r["status"] for r in q_rows}
        self.assertEqual(statuses["vip"], "sent")
        self.assertEqual(statuses["free"], "pending")

    def test_free_queue_hourly_cap_and_staleness_skip(self) -> None:
        a1 = self._insert_alert(score=85)
        a2 = self._insert_alert(alert_type="historical_drop", score=86)
        a3 = self._insert_alert(alert_type="market_outlier", score=87)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat(timespec="seconds")

        q1 = self.db.enqueue_broadcast(a1["id"], "free", a1["product_key"], {"alert": a1}, now_iso)
        q2 = self.db.enqueue_broadcast(a2["id"], "free", a2["product_key"], {"alert": a2}, now_iso)
        q3 = self.db.enqueue_broadcast(a3["id"], "free", a3["product_key"], {"alert": a3}, now_iso)
        assert q1 and q2 and q3

        # Mark q1 and q2 as already sent in the last hour -> cap of 2 reached
        self.db.mark_broadcast_status(q1["id"], "sent", message_id=1)
        self.db.mark_broadcast_status(q2["id"], "sent", message_id=2)

        fake_client = AsyncMock()
        sent = asyncio.run(self.broadcaster.process_due_once(fake_client))
        self.assertEqual(sent, 0)
        rows = {r["id"]: r for r in self.db.list_broadcast_queue(limit=10)}
        self.assertEqual(rows[q3["id"]]["status"], "skipped")

        # Test staleness > 3h
        a4 = self._insert_alert(alert_type="csi_deal", score=95)
        q4 = self.db.enqueue_broadcast(a4["id"], "free", a4["product_key"], {"alert": a4}, now_iso)
        assert q4
        old_iso = (now_dt - timedelta(hours=4)).isoformat(timespec="seconds")
        with self.db._conn:
            self.db._conn.execute("UPDATE broadcast_queue SET created_at = ? WHERE id = ?", (old_iso, q4["id"]))
        self.db.update_settings({"tg_free_max_per_hour": 10})
        sent2 = asyncio.run(self.broadcaster.process_due_once(fake_client))
        self.assertEqual(sent2, 0)
        rows2 = {r["id"]: r for r in self.db.list_broadcast_queue(limit=10)}
        self.assertEqual(rows2[q4["id"]]["status"], "skipped")

    def test_subscriber_idempotency_stacking_and_expiry_sweep(self) -> None:
        sub1, credited1 = self.db.upsert_subscriber_grant(
            "555666777",
            days=30,
            payment_provider="mercadopago",
            payment_ref="mp-pay-001",
            amount_paid=10000.0,
            currency="ARS",
            username="comprador",
        )
        sub2, credited2 = self.db.upsert_subscriber_grant(
            "555666777",
            days=30,
            payment_provider="mercadopago",
            payment_ref="mp-pay-001",
            amount_paid=10000.0,
            currency="ARS",
        )
        self.assertTrue(credited1)
        self.assertFalse(credited2)
        self.assertEqual(sub1["expires_at"], sub2["expires_at"])

        # Renew with a new payment ref -> stacks +30 days
        sub3, credited3 = self.db.upsert_subscriber_grant(
            "555666777",
            days=30,
            payment_provider="telegram_stars",
            payment_ref="stars-002",
            amount_paid=450.0,
            currency="XTR",
        )
        self.assertTrue(credited3)
        dt1 = datetime.fromisoformat(sub1["expires_at"])
        dt3 = datetime.fromisoformat(sub3["expires_at"])
        self.assertGreaterEqual((dt3 - dt1).days, 29)

        # Expiry sweep warns within 48h and kicks already expired
        soon_iso = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(timespec="seconds")
        past_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
        self.db.upsert_subscriber_grant("111222333", days=1, payment_provider="manual")
        with self.db._conn:
            self.db._conn.execute("UPDATE subscribers SET expires_at = ? WHERE telegram_user_id = ?", (soon_iso, "555666777"))
            self.db._conn.execute("UPDATE subscribers SET expires_at = ? WHERE telegram_user_id = ?", (past_iso, "111222333"))

        called_urls: list[str] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            called_urls.append(url)
            return _FakeResp(200, {"ok": True, "result": True})

        fake_client = AsyncMock()
        fake_client.post.side_effect = _fake_post
        res = asyncio.run(self.subs.run_expiry_sweep(fake_client, self.base_settings))
        self.assertEqual(res["warned"], 1)
        self.assertEqual(res["expired"], 1)
        self.assertTrue(any(u.endswith("/banChatMember") for u in called_urls))
        self.assertTrue(any(u.endswith("/unbanChatMember") for u in called_urls))
        self.assertEqual(self.db.get_subscriber("111222333")["status"], "expired")

    def test_referral_anti_abuse_verification_and_reward_grant(self) -> None:
        self.db.update_settings(
            {
                "tg_referral_enabled": True,
                "tg_referral_needed": 3,
                "tg_referral_reward_days": 7,
                "tg_referral_max_rewards": 1,
            }
        )
        settings = self.db.get_settings()

        # Self-referral and duplicate friend rejected
        self.assertEqual(self.db.record_referral_pending("100001", "100001"), "self_referral")
        self.assertEqual(self.db.record_referral_pending("100001", "200001"), "created")
        self.assertEqual(self.db.record_referral_pending("100002", "200001"), "already_referred")
        self.assertEqual(self.db.record_referral_pending("100001", "200002"), "created")
        self.assertEqual(self.db.record_referral_pending("100001", "200003"), "created")

        # Fake non-member must NOT verify
        async def _get_left(url: str, params: dict | None = None, **_kwargs):
            return _FakeResp(200, {"ok": True, "result": {"status": "left"}})

        fake_client = AsyncMock()
        fake_client.get.side_effect = _get_left
        ok, st = asyncio.run(self.bot._try_verify_referral(fake_client, settings["telegram_bot_token"], "200001", settings))
        self.assertFalse(ok)
        self.assertEqual(st, "not_member")

        # Real members verify and 3rd unlocks +7 days VIP
        async def _get_member(url: str, params: dict | None = None, **_kwargs):
            return _FakeResp(200, {"ok": True, "result": {"status": "member"}})

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/createChatInviteLink"):
                return _FakeResp(200, {"ok": True, "result": {"invite_link": "https://t.me/+refvip"}})
            return _FakeResp(200, {"ok": True, "result": {"message_id": 1}})

        fake_client.get.side_effect = _get_member
        fake_client.post.side_effect = _fake_post

        ok1, st1 = asyncio.run(self.bot._try_verify_referral(fake_client, settings["telegram_bot_token"], "200001", settings))
        ok2, st2 = asyncio.run(self.bot._try_verify_referral(fake_client, settings["telegram_bot_token"], "200002", settings))
        ok3, st3 = asyncio.run(self.bot._try_verify_referral(fake_client, settings["telegram_bot_token"], "200003", settings))
        self.assertEqual((ok1, st1), (True, "verified"))
        self.assertEqual((ok2, st2), (True, "verified"))
        self.assertEqual((ok3, st3), (True, "rewarded"))

        sub = self.db.get_subscriber("100001")
        self.assertIsNotNone(sub)
        self.assertEqual(sub["payment_provider"], "referral")
        self.assertEqual(self.db.get_monetization_stats()["verified_referrals"], 3)

        # Max rewards cap (1) stops granting a 2nd free week even after 3 more friends
        for uid in ("200004", "200005", "200006"):
            self.db.record_referral_pending("100001", uid)
            asyncio.run(self.bot._try_verify_referral(fake_client, settings["telegram_bot_token"], uid, settings))
        self.assertEqual(self.db.get_referral_stats("100001")["rewarded_total"], 3)

    def test_start_invitar_shows_share_link_and_progress(self) -> None:
        self.assertTrue(is_public_command("/invitar"))
        txt, markup = self.bot.build_referral_message("123456", self.db.get_settings())
        self.assertIn("https://t.me/cazador_vip_bot?start=ref_123456", txt)
        self.assertIn("0 de 3", txt)
        self.assertIn("t.me/share/url", json.dumps(markup))

    def test_channel_milestone_100_notifies_owner_once(self) -> None:
        member_counts = iter([42, 100, 105])
        sent_texts: list[str] = []

        async def _fake_get(url: str, **_kwargs):
            return _FakeResp(200, {"ok": True, "result": next(member_counts)})

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/sendMessage") and json:
                sent_texts.append(str(json.get("text") or ""))
            return _FakeResp(200, {"ok": True, "result": {"message_id": 10}})

        fake_client = AsyncMock()
        fake_client.get.side_effect = _fake_get
        fake_client.post.side_effect = _fake_post

        r1 = asyncio.run(self.subs.check_channel_milestones(fake_client, self.base_settings))
        self.assertEqual(r1["count"], 42)
        self.assertFalse(r1["notified_100"])
        self.assertEqual(len(sent_texts), 0)

        r2 = asyncio.run(self.subs.check_channel_milestones(fake_client, self.base_settings))
        self.assertEqual(r2["count"], 100)
        self.assertTrue(r2["notified_100"])
        self.assertEqual(len(sent_texts), 1)
        self.assertNotIn("Whop", sent_texts[0])
        self.assertIn("telegramchannels.me", sent_texts[0])
        self.assertIn("tlgrm.eu", sent_texts[0])

        r3 = asyncio.run(self.subs.check_channel_milestones(fake_client, self.base_settings))
        self.assertEqual(r3["count"], 105)
        self.assertFalse(r3["notified_100"])
        self.assertEqual(len(sent_texts), 1)

    def test_mp_polling_filters_unrelated_payments_and_dedups(self) -> None:
        self.assertIsNotNone(MP_VIP_REF_RE.match("mpvip:555666777:1767000000"))
        self.assertIsNone(MP_VIP_REF_RE.match("lihuelcases:order-123"))

        payload = {
            "results": [
                {
                    "id": 1001,
                    "status": "approved",
                    "currency_id": "ARS",
                    "transaction_amount": 50000.0,
                    "external_reference": "lihuelcases:order-99",
                },
                {
                    "id": 1002,
                    "status": "approved",
                    "currency_id": "ARS",
                    "transaction_amount": 5000.0,  # below 90% of 10000
                    "external_reference": "mpvip:444555666:1767000000",
                },
                {
                    "id": 1003,
                    "status": "approved",
                    "currency_id": "ARS",
                    "transaction_amount": 10000.0,
                    "external_reference": "mpvip:777888999:1767000000",
                    "metadata": {"username": "vipbuyer"},
                },
            ]
        }

        async def _fake_get(url: str, **_kwargs):
            return _FakeResp(200, payload)

        async def _fake_post(url: str, **_kwargs):
            if url.endswith("/createChatInviteLink"):
                return _FakeResp(200, {"ok": True, "result": {"invite_link": "https://t.me/+abc123"}})
            return _FakeResp(200, {"ok": True, "result": {"message_id": 1}})

        fake_client = AsyncMock()
        fake_client.get.side_effect = _fake_get
        fake_client.post.side_effect = _fake_post

        granted1 = asyncio.run(self.subs.poll_mp_approved_payments(fake_client, self.base_settings))
        granted2 = asyncio.run(self.subs.poll_mp_approved_payments(fake_client, self.base_settings))
        self.assertEqual(granted1, 1)
        self.assertEqual(granted2, 0)
        self.assertIsNone(self.db.get_subscriber("444555666"))
        sub = self.db.get_subscriber("777888999")
        self.assertIsNotNone(sub)
        self.assertEqual(sub["invite_link"], "https://t.me/+abc123")

    def test_public_vs_admin_authorization_boundaries(self) -> None:
        self.assertTrue(is_public_command("/start"))
        self.assertTrue(is_public_command("/start vip"))
        self.assertTrue(is_public_command("/vip"))
        self.assertTrue(is_public_command("/planes"))
        self.assertTrue(is_public_command("/mi_estado"))
        self.assertFalse(is_public_command("/estado"))
        self.assertFalse(is_public_command("/seguir ps5"))
        self.assertFalse(is_public_command("/pausar"))
        self.assertFalse(is_public_command("/vip_alta 123456 30"))

        # Random user trying owner:approve callback must be rejected
        answers: list[dict] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/answerCallbackQuery"):
                answers.append(json or {})
            return _FakeResp(200, {"ok": True})

        fake_client = AsyncMock()
        fake_client.post.side_effect = _fake_post
        asyncio.run(
            self.bot._handle_callback_query(
                fake_client,
                self.base_settings["telegram_bot_token"],
                self.base_settings["telegram_chat_id"],
                set(),
                {
                    "id": "cb1",
                    "data": "owner:approve:123456:30",
                    "from": {"id": 123456},
                    "message": {"chat": {"id": 123456, "type": "private"}},
                },
                self.base_settings,
            )
        )
        self.assertTrue(answers and answers[0].get("show_alert") is True)
        self.assertIsNone(self.db.get_subscriber("123456"))

    def test_user_id_capture_from_start_channel_join_and_vip_by_username(self) -> None:
        sent: list[dict] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/sendMessage"):
                sent.append(json or {})
            if url.endswith("/createChatInviteLink"):
                return _FakeResp(200, {"ok": True, "result": {"invite_link": "https://t.me/+abc"}})
            return _FakeResp(200, {"ok": True, "result": True})

        fake_client = AsyncMock()
        fake_client.post.side_effect = _fake_post
        token = self.base_settings["telegram_bot_token"]
        owner = self.base_settings["telegram_chat_id"]
        saad = {"id": 555666777, "first_name": "Saad", "username": "SaadAR", "is_bot": False}

        # 1) /start in private: stored + owner pinged with a one-tap gift button
        asyncio.run(self.bot._track_update(
            fake_client, token, owner,
            {"update_id": 1, "message": {"chat": {"id": 555666777, "type": "private"}, "from": saad, "text": "/start"}},
            self.base_settings,
        ))
        row = self.db.find_bot_users("saad")[0]
        self.assertEqual(row["telegram_user_id"], "555666777")
        self.assertEqual(row["first_source"], "start")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["chat_id"], owner)
        self.assertIn("555666777", sent[0]["text"])
        self.assertEqual(sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "owner:gift:555666777:30")

        # 2) Second message: no new ping, interactions grow
        asyncio.run(self.bot._track_update(
            fake_client, token, owner,
            {"update_id": 2, "message": {"chat": {"id": 555666777, "type": "private"}, "from": saad, "text": "hola"}},
            self.base_settings,
        ))
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.db.find_bot_users("555666777")[0]["interactions"], 2)

        # 3) Someone joins the free channel (by @username config): stored silently
        other = {"id": 111222333, "first_name": "Juan", "is_bot": False}
        asyncio.run(self.bot._track_update(
            fake_client, token, owner,
            {"update_id": 3, "chat_member": {
                "chat": {"id": -1009, "type": "channel", "username": "cazador_test_free"},
                "from": other,
                "old_chat_member": {"status": "left", "user": other},
                "new_chat_member": {"status": "member", "user": other},
            }},
            self.base_settings,
        ))
        juan = self.db.find_bot_users("111222333")[0]
        self.assertEqual(juan["first_source"], "join_free")
        self.assertEqual(juan["free_channel_status"], "member")
        self.assertEqual(len(sent), 1)

        # 4) Owner grants VIP by @username
        handled = asyncio.run(self.bot._handle_owner_vip_async_command(
            fake_client, token, owner, "/vip_alta @saadar 15", self.base_settings
        ))
        self.assertTrue(handled)
        sub = self.db.get_subscriber("555666777")
        self.assertIsNotNone(sub)
        self.assertEqual(sub["status"], "active")

        # 5) Unknown username is reported, nothing granted
        sent.clear()
        asyncio.run(self.bot._handle_owner_vip_async_command(
            fake_client, token, owner, "/vip_alta @nadie", self.base_settings
        ))
        self.assertIn("No tengo registrado", sent[-1]["text"])

        # 6) /usuarios lists IDs; /mi_id is public
        self.assertIn("555666777", self.bot.handle_command_text("/usuarios saad"))
        self.assertTrue(is_public_command("/mi_id"))

    def test_whop_checkout_metadata_and_auto_grant_poll(self) -> None:
        from app.country import COUNTRY

        settings = self.db.update_settings(
            {"whop_api_key": "apik_test_SECRET", "whop_plan_id": "plan_TEST123", "whop_company_id": "biz_TEST123"}
        )
        posted: list[dict] = []

        async def _fake_post(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/checkout_configurations"):
                posted.append(json or {})
                return _FakeResp(201, {"id": "ch_1", "purchase_url": "https://whop.com/checkout/ch_1/"})
            if url.endswith("/createChatInviteLink"):
                return _FakeResp(200, {"ok": True, "result": {"invite_link": "https://t.me/+vip"}})
            return _FakeResp(200, {"ok": True, "result": True})

        fake_client = AsyncMock()
        fake_client.post.side_effect = _fake_post
        co = asyncio.run(self.subs.create_whop_checkout(fake_client, settings, "444555666", "comprador"))
        self.assertTrue(co["ok"])
        meta = posted[0]["metadata"]
        self.assertEqual(posted[0]["plan_id"], "plan_TEST123")
        self.assertEqual(meta["telegram_user_id"], "444555666")
        self.assertTrue(meta["vip_ref"].startswith(f"whopvip:{COUNTRY.code}:444555666:"))

        paid = {"id": "pay_1", "status": "paid", "plan": {"id": "plan_TEST123"}, "usd_total": 5.99, "currency": "usd", "metadata": meta}
        other_instance = {**paid, "id": "pay_2", "metadata": {**meta, "vip_ref": "whopvip:ZZ:444555666:1"}}
        unpaid = {**paid, "id": "pay_3", "status": "open"}
        other_plan = {**paid, "id": "pay_4", "plan": {"id": "plan_OTHER"}}

        async def _fake_get(url: str, **_kwargs):
            return _FakeResp(200, {"data": [paid, other_instance, unpaid, other_plan]})

        fake_client.get.side_effect = _fake_get
        self.assertEqual(asyncio.run(self.subs.poll_whop_paid_payments(fake_client, settings)), 1)
        sub = self.db.get_subscriber("444555666")
        self.assertEqual(sub["status"], "active")
        self.assertEqual(sub["payment_provider"], "whop")
        # Same payment again must not stack days
        self.assertEqual(asyncio.run(self.subs.poll_whop_paid_payments(fake_client, settings)), 0)

        text, markup = self.bot.build_plans_message(settings)
        cbs = [b.get("callback_data") for row in markup["inline_keyboard"] for b in row]
        self.assertIn("sub:buy_whop", cbs)

    def test_api_masks_mp_token_and_enforces_csrf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_api:
            os.environ["MONITOR_TEST_MODE"] = "1"
            os.environ["MONITOR_DATA_DIR"] = tmp_api
            import app.main as main_mod

            orig_db = main_mod.db
            orig_subs_db = main_mod.subscriptions.db
            orig_bc_db = main_mod.broadcaster.db
            main_mod.db = self.db
            main_mod.subscriptions.db = self.db
            main_mod.broadcaster.db = self.db
            try:
                client = TestClient(main_mod.app)
                r_set = client.get("/api/settings")
                self.assertEqual(r_set.status_code, 200)
                s = r_set.json()["settings"]
                self.assertEqual(s["mp_access_token"], "")
                self.assertTrue(s["has_mp_access_token"])
                self.assertNotIn("SECRETTOKEN", str(s))

                r_no_csrf = client.post(
                    "/api/telegram/subscribers",
                    json={"telegram_user_id": "123456789", "days": 30},
                )
                self.assertEqual(r_no_csrf.status_code, 403)

                r_ov = client.get("/api/telegram/overview")
                self.assertEqual(r_ov.status_code, 200)
                self.assertIn("stats", r_ov.json())
            finally:
                main_mod.db = orig_db
                main_mod.subscriptions.db = orig_subs_db
                main_mod.broadcaster.db = orig_bc_db

    def test_channel_safety_guards_no_bot_self_or_duplicate_channel(self) -> None:
        alert = {"id": 42, "alert_type": "historical_drop", "score": 90}
        base = {
            "telegram_bot_token": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456",
            "tg_bot_username": "cazadorpreciosar_bot",
            "tg_vip_enabled": True,
            "tg_vip_channel_id": "@azadorpreciosmx",
            "tg_vip_min_score": 75,
            "tg_free_enabled": True,
            "tg_free_channel_id": "@AZADORPRECIOSMX",
            "tg_free_min_score": 78,
        }
        # Free must NOT enqueue when pointing to the same channel as enabled VIP (case-insensitive)
        self.assertTrue(should_enqueue_for_channel(alert, base, "vip"))
        self.assertFalse(should_enqueue_for_channel(alert, base, "free"))

        # Neither VIP nor Free may enqueue to the bot's own @username
        self_target = {
            **base,
            "tg_vip_channel_id": "-1005887857681",
            "tg_free_channel_id": "@CazadorPreciosAR_Bot",
        }
        self.assertTrue(should_enqueue_for_channel(alert, self_target, "vip"))
        self.assertFalse(should_enqueue_for_channel(alert, self_target, "free"))

        self_vip = {**self_target, "tg_vip_channel_id": "@cazadorpreciosar_bot"}
        self.assertFalse(should_enqueue_for_channel(alert, self_vip, "vip"))

        # Separate real public channel works normally
        clean = {**self_target, "tg_free_channel_id": "@cazadorpreciosar"}
        self.assertTrue(should_enqueue_for_channel(alert, clean, "free"))

    def test_polished_format_daily_recap_and_status_deeplink(self) -> None:
        from app.telegram_broadcast import format_daily_recap_post

        a1 = self._insert_alert(alert_type="price_error", score=92)
        a2 = self._insert_alert(alert_type="historical_drop", score=86)
        vip_text, vip_markup = format_channel_post(a1, 1600.0, self.base_settings, channel_kind="vip")
        free_text, free_markup = format_channel_post(
            a1, 1600.0, self.base_settings, channel_kind="free", delay_minutes=20
        )
        for txt in (vip_text, free_text):
            self.assertLessEqual(len(txt), 1000)
            for forbidden in ("·", "•", "▪", "|", "———"):
                self.assertNotIn(forbidden, txt)
        self.assertIn("<s>", vip_text)
        self.assertIn("█", vip_text)
        self.assertIn("<blockquote>", vip_text)
        self.assertIn("<blockquote>", free_text)
        self.assertIn("7 días gratis", json.dumps(free_markup, ensure_ascii=False))
        self.assertIn("?start=invitar", json.dumps(free_markup))
        self.assertIn("Directo al carrito", json.dumps(vip_markup))
        self.assertIn("Abrir producto", json.dumps(vip_markup))

        # Daily recap dedupes by product_key and distinguishes Free vs VIP CTAs
        recap_free, r_free_kb = format_daily_recap_post(
            [a1, a1, a2], 1600.0, self.base_settings, channel_kind="free", date_label="01/01"
        )
        recap_vip, r_vip_kb = format_daily_recap_post(
            [a1, a2], 1600.0, self.base_settings, channel_kind="vip", date_label="01/01"
        )
        for txt in (recap_free, recap_vip):
            self.assertLessEqual(len(txt), 1000)
            self.assertIn("<b>2</b> oportunidades", txt)
            for forbidden in ("·", "•", "▪", "|", "———"):
                self.assertNotIn(forbidden, txt)
        self.assertIn("?start=vip", json.dumps(r_free_kb))
        self.assertIn("?start=mi_estado", json.dumps(r_vip_kb))

        # send_daily_recap skips if < 2 unique alerts, sends once per local date
        sent_calls: list[str] = []

        async def _fake_post(url: str, **_kwargs):
            sent_calls.append(url)
            return _FakeResp(200, {"ok": True, "result": {"message_id": 88}})

        fake_client = AsyncMock()
        fake_client.post.side_effect = _fake_post

        # Before 21:00 local skips unless forced
        morning_utc = datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc)
        self.assertEqual(
            asyncio.run(self.broadcaster.send_daily_recap(fake_client, now_utc=morning_utc))["skipped"],
            "before_hour",
        )
        night_utc = datetime(2027, 1, 2, 1, 0, tzinfo=timezone.utc)  # 22:00 UTC-3 on 2027-01-01
        res1 = asyncio.run(self.broadcaster.send_daily_recap(fake_client, now_utc=night_utc))
        self.assertTrue(res1["ok"])
        self.assertEqual(len(sent_calls), 2)  # vip + free
        res2 = asyncio.run(self.broadcaster.send_daily_recap(fake_client, now_utc=night_utc))
        self.assertEqual(res2["skipped"], "already_sent_today")
        self.assertEqual(len(sent_calls), 2)

        # Deep link /start mi_estado
        dm_texts: list[str] = []

        async def _fake_dm(url: str, json: dict | None = None, **_kwargs):
            if url.endswith("/sendMessage") and json:
                dm_texts.append(str(json.get("text") or ""))
            return _FakeResp(200, {"ok": True, "result": {"message_id": 1}})

        dm_client = AsyncMock()
        dm_client.post.side_effect = _fake_dm
        asyncio.run(
            self.bot._handle_public_command(
                dm_client,
                self.base_settings["telegram_bot_token"],
                "555666777",
                "/start mi_estado",
                self.base_settings,
            )
        )
        self.assertTrue(any("Estado VIP" in t or "acceso VIP" in t for t in dm_texts))


if __name__ == "__main__":
    unittest.main()
