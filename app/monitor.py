from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .adapters import (
    CompraGamerAdapter,
    HardGamersAdapter,
    MercadoLibreAdapter,
    StoreAdapter,
    VtexAdapter,
)
from .analytics import classify_error_forensics, classify_liquidity
from .db import Database
from .detector import evaluate_snapshot
from .fx import FxService
from .market import (
    compute_market_opportunities,
    detect_market_outliers,
    detect_spec_tier_outliers,
)
from .models import ProductSnapshot
from .notifier import EventBus, Notifier
from .stores_catalog import DEFAULT_STORES

logger = logging.getLogger("monitor-precios")


def build_adapters() -> dict[str, StoreAdapter]:
    adapters: dict[str, StoreAdapter] = {}
    for cfg in DEFAULT_STORES:
        kind = cfg["adapter"]
        if kind == "vtex":
            adapters[cfg["id"]] = VtexAdapter(cfg)
        elif kind == "compragamer":
            adapters[cfg["id"]] = CompraGamerAdapter(cfg)
        elif kind == "hardgamers":
            adapters[cfg["id"]] = HardGamersAdapter(cfg)
        elif kind == "mercadolibre":
            adapters[cfg["id"]] = MercadoLibreAdapter(cfg)
    return adapters


class PriceMonitorService:
    def __init__(self, db: Database, event_bus: EventBus, notifier: Notifier, fx: FxService) -> None:
        self.db = db
        self.event_bus = event_bus
        self.notifier = notifier
        self.fx = fx
        self.adapters = build_adapters()

        self._loop_task: asyncio.Task[None] | None = None
        self._fast_task: asyncio.Task[None] | None = None
        self._scan_lock = asyncio.Lock()
        self._wake_event = asyncio.Event()
        self._stop_event = asyncio.Event()

        self.paused: bool = False
        self.scanning: bool = False
        self.scan_mode: str = "idle"  # idle | full | fast
        self.current_store: str = ""
        self.cycle_progress: dict[str, Any] = {"done": 0, "total": 0}
        self.last_cycle_at: str | None = None
        self.last_fast_at: str | None = None
        self.next_cycle_at: str | None = None
        self.cycles_completed: int = 0
        self.fast_cycles_completed: int = 0
        self._last_prune_at: float = 0.0
        self._cached_opportunities: list[dict[str, Any]] = []
        self._cached_benchmarks: list[dict[str, Any]] = []
        self._store_failures: dict[str, int] = {}
        self._store_backoff_until: dict[str, float] = {}
        self.shield_stats: dict[str, int] = {
            "ghosts_blocked": 0,
            "stale_prices_blocked": 0,
            "profile_filtered": 0,
        }

    @staticmethod
    def is_turbo_window() -> bool:
        """Argentina peak price-update windows: 23:50-01:45 & 08:55-11:30 ART (UTC-3)."""
        art = datetime.now(timezone(timedelta(hours=-3)))
        hm = art.hour * 60 + art.minute
        return hm >= (23 * 60 + 50) or hm <= (1 * 60 + 45) or (8 * 60 + 55 <= hm <= 11 * 60 + 30)

    def start(self) -> None:
        self._stop_event.clear()
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._run_forever(), name="price-monitor-loop")
        if self._fast_task is None or self._fast_task.done():
            self._fast_task = asyncio.create_task(self._run_fast_lane(), name="price-monitor-fast-lane")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        for task in (self._loop_task, self._fast_task):
            if task and not task.done():
                try:
                    await asyncio.wait_for(task, timeout=4.0)
                except asyncio.TimeoutError:
                    task.cancel()

    def pause(self) -> None:
        self.paused = True
        self.event_bus.publish("status", self.get_runtime_status())

    def resume(self) -> None:
        self.paused = False
        self._wake_event.set()
        self.event_bus.publish("status", self.get_runtime_status())

    def trigger_now(self) -> None:
        self._wake_event.set()

    def get_runtime_status(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        turbo_active = bool(settings.get("turbo_hours_enabled", True)) and self.is_turbo_window()
        return {
            "paused": self.paused,
            "scanning": self.scanning,
            "scan_mode": self.scan_mode,
            "turbo_active": turbo_active,
            "hunting_profile": settings.get("hunting_profile", "sniper"),
            "current_store": self.current_store,
            "cycle_progress": self.cycle_progress,
            "last_cycle_at": self.last_cycle_at,
            "last_fast_at": self.last_fast_at,
            "next_cycle_at": self.next_cycle_at,
            "cycles_completed": self.cycles_completed,
            "fast_cycles_completed": self.fast_cycles_completed,
            "opportunities_count": len(self._cached_opportunities),
            "shield": dict(self.shield_stats),
        }

    def get_opportunities_sync(self, limit: int = 60) -> list[dict[str, Any]]:
        if not self._cached_opportunities:
            all_prods = self.db.list_all_in_stock_products()
            min_ref = float(self.db.get_settings().get("min_reference_price_ars", 200000.0))
            self._cached_opportunities = compute_market_opportunities(
                all_prods, min_savings_pct=25.0, min_market_median=min_ref, limit=80
            )
        return self._cached_opportunities[:limit]

    def get_spec_benchmarks_sync(self) -> list[dict[str, Any]]:
        if not self._cached_benchmarks:
            all_prods = self.db.list_all_in_stock_products()
            _, benchmarks = detect_spec_tier_outliers(all_prods, self.db.get_settings())
            self._cached_benchmarks = benchmarks
        return self._cached_benchmarks

    async def _run_fast_lane(self) -> None:
        """Parallel high-frequency sniper lane: accelerates to 30s during Turbo Hours (midnight & morning)."""
        fast_store_ids = (
            "compragamer",
            "hardgamers",
            "fravega",
            "provinciacompras",
            "carrefour",
            "naldo",
            "oncity",
            "samsung",
            "sony",
        )
        await asyncio.sleep(25.0)
        while not self._stop_event.is_set():
            settings = self.db.get_settings()
            turbo = bool(settings.get("turbo_hours_enabled", True)) and self.is_turbo_window()
            fast_sec = (
                max(20, int(settings.get("turbo_fast_lane_seconds", 30)))
                if turbo
                else max(30, int(settings.get("fast_lane_seconds", 60)))
            )
            if not self.paused and settings.get("fast_lane_enabled", True) and not self._scan_lock.locked():
                async with self._scan_lock:
                    self.scanning = True
                    self.scan_mode = "fast"
                    enabled_map: dict[str, bool] = settings.get("enabled_stores", {})
                    watch_rules = self.db.list_watch_rules()
                    now_m = time.monotonic()
                    targets = [
                        sid
                        for sid in fast_store_ids
                        if sid in self.adapters
                        and enabled_map.get(sid, False)
                        and now_m >= self._store_backoff_until.get(sid, 0.0)
                    ]
                    self.cycle_progress = {"done": 0, "total": len(targets)}
                    self.current_store = "Modo Turbo en paralelo" if turbo else "Carril rápido en paralelo"
                    self.event_bus.publish("status", self.get_runtime_status())

                    limits = httpx.Limits(max_connections=20, max_keepalive_connections=10)
                    sem = asyncio.Semaphore(5)
                    async with httpx.AsyncClient(follow_redirects=True, limits=limits) as client:
                        usd_rate = self.fx.get_rate(settings.get("usd_rate_source", "bolsa"))
                        await self._scan_url_watch_rules(client, settings, watch_rules, usd_rate)

                        async def fast_one(sid: str) -> None:
                            async with sem:
                                if self._stop_event.is_set() or self.paused:
                                    return
                                adapter = self.adapters[sid]
                                try:
                                    if isinstance(adapter, (VtexAdapter, HardGamersAdapter)):
                                        snaps = await adapter.fetch_products(client, settings, fast_only=True)
                                    else:
                                        snaps = await adapter.fetch_products(client, settings)
                                    await self._process_snapshots(snaps, settings, watch_rules, client, usd_rate)
                                except Exception:
                                    pass
                                self.cycle_progress["done"] += 1
                                self.event_bus.publish("status", self.get_runtime_status())

                        if targets:
                            await asyncio.gather(*(fast_one(sid) for sid in targets))
                        await self._run_cross_store_outlier_pass(client, settings, usd_rate)

                    self.scanning = False
                    self.scan_mode = "idle"
                    self.current_store = ""
                    self.last_fast_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    self.fast_cycles_completed += 1
                    self.event_bus.publish("status", self.get_runtime_status())

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=fast_sec)
            except asyncio.TimeoutError:
                pass

    async def _run_forever(self) -> None:
        await asyncio.sleep(1.2)
        while not self._stop_event.is_set():
            if not self.paused:
                await self.scan_cycle()

            settings = self.db.get_settings()
            interval_min = max(1, int(settings.get("scan_interval_minutes", 5)))
            next_dt = datetime.now(timezone.utc) + timedelta(minutes=interval_min)
            self.next_cycle_at = next_dt.isoformat(timespec="seconds")
            self.event_bus.publish("status", self.get_runtime_status())

            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=interval_min * 60)
            except asyncio.TimeoutError:
                pass

    async def _verify_candidate_delivery(
        self,
        cand_store_id: str,
        *,
        sku_id: str,
        seller_id: str,
        external_id: str,
        settings: dict[str, Any],
        client: httpx.AsyncClient,
    ) -> dict[str, Any]:
        if not settings.get("verify_delivery_before_alert", True):
            return {"supported": False, "deliverable": True, "message": ""}
        cp = str(settings.get("postal_code") or "").strip()
        if not cp:
            return {"supported": False, "deliverable": True, "message": ""}
        adapter = self.adapters.get(cand_store_id)
        if not adapter:
            return {"supported": False, "deliverable": True, "message": ""}
        return await adapter.check_delivery(
            client,
            sku_id=sku_id,
            seller_id=seller_id,
            external_id=external_id,
            postal_code=cp,
        )

    async def _process_snapshots(
        self,
        snaps: list[ProductSnapshot],
        settings: dict[str, Any],
        watch_rules: list[dict[str, Any]],
        client: httpx.AsyncClient,
        usd_rate: float,
    ) -> int:
        cooldown_hours = int(settings.get("alert_cooldown_hours", 6))
        csi_rate = float(settings.get("csi_monthly_rate_pct", 2.5))
        alerts_created = 0

        for snap in snaps:
            prev, updated = self.db.upsert_product(snap, csi_monthly_rate_pct=csi_rate)
            candidates = evaluate_snapshot(snap, prev, updated, settings, watch_rules, usd_rate=usd_rate)
            for cand in candidates:
                if self.db.should_suppress_alert(
                    cand.product_key, cand.alert_type, cand.price, cooldown_hours
                ):
                    continue
                delivery = await self._verify_candidate_delivery(
                    cand.store_id,
                    sku_id=str(snap.raw_meta.get("sku_id") or updated.get("sku_id") or ""),
                    seller_id=str(snap.raw_meta.get("seller_id") or updated.get("seller_id") or "1"),
                    external_id=snap.external_id,
                    settings=settings,
                    client=client,
                )
                if delivery.get("supported") and not delivery.get("deliverable"):
                    self.shield_stats["ghosts_blocked"] += 1
                    logger.info("Suppressed unbuyable/ghost-stock alert for CP %s: %s", delivery.get("postal_code"), cand.title)
                    continue
                live_chk = float(delivery.get("live_checkout_price") or 0.0)
                if live_chk > 0 and live_chk > cand.price * 1.15:
                    self.shield_stats["stale_prices_blocked"] += 1
                    logger.info(
                        "Suppressed stale-cache price alert (%s vs checkout %s): %s",
                        cand.price,
                        live_chk,
                        cand.title,
                    )
                    continue
                if live_chk > 0 and live_chk < cand.price * 0.92:
                    cand.reason = f"{cand.reason} — ¡Descuento extra en carrito: ${live_chk:,.0f}!".replace(",", ".")
                if delivery.get("message"):
                    cand.reason = f"{cand.reason} — {delivery['message']}"
                alert_record = self.db.create_alert(cand)
                alerts_created += 1
                await self.notifier.notify_alert(alert_record, settings, client, usd_rate=usd_rate)

        return alerts_created

    async def _scan_single_store(
        self,
        store_id: str,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        watch_rules: list[dict[str, Any]],
        usd_rate: float,
    ) -> dict[str, Any]:
        adapter = self.adapters[store_id]
        run_id = self.db.start_scan_run(adapter.store_id, adapter.store_name)
        ml_token_before = settings.get("ml_access_token", "")
        t0 = time.monotonic()
        try:
            snaps = await adapter.fetch_products(client, settings)
            if adapter.store_id == "mercadolibre" and settings.get("ml_access_token") != ml_token_before:
                self.db.update_settings(
                    {
                        "ml_access_token": settings.get("ml_access_token", ""),
                        "ml_refresh_token": settings.get("ml_refresh_token", ""),
                    }
                )
            alerts_created = await self._process_snapshots(snaps, settings, watch_rules, client, usd_rate)
            dur_ms = int((time.monotonic() - t0) * 1000)
            self._store_failures[store_id] = 0
            self._store_backoff_until.pop(store_id, None)
            self.db.finish_scan_run(
                run_id,
                status="ok",
                products_seen=len(snaps),
                alerts_created=alerts_created,
                duration_ms=dur_ms,
            )
            return {
                "store_id": store_id,
                "status": "ok",
                "products_seen": len(snaps),
                "alerts_created": alerts_created,
                "duration_ms": dur_ms,
            }
        except Exception as exc:
            dur_ms = int((time.monotonic() - t0) * 1000)
            fails = self._store_failures.get(store_id, 0) + 1
            self._store_failures[store_id] = fails
            if fails >= 3:
                self._store_backoff_until[store_id] = time.monotonic() + 600.0
                logger.warning("Circuit breaker paused %s for 10m after %d consecutive failures", store_id, fails)
            logger.warning("Error scanning %s: %s", store_id, exc)
            self.db.finish_scan_run(
                run_id,
                status="error",
                products_seen=0,
                alerts_created=0,
                duration_ms=dur_ms,
                error_message=str(exc),
            )
            return {"store_id": store_id, "status": "error", "duration_ms": dur_ms, "error": str(exc)}

    async def _scan_url_watch_rules(
        self,
        client: httpx.AsyncClient,
        settings: dict[str, Any],
        watch_rules: list[dict[str, Any]],
        usd_rate: float,
    ) -> int:
        url_rules = [r for r in watch_rules if r.get("enabled") and r.get("rule_type") == "url" and r.get("target_url")]
        if not url_rules:
            return 0
        alerts_total = 0
        for rule in url_rules:
            url = str(rule["target_url"]).strip()
            for adapter in self.adapters.values():
                snap = await adapter.fetch_single_url(client, url, settings)
                if snap is not None:
                    alerts_total += await self._process_snapshots([snap], settings, watch_rules, client, usd_rate)
                    break
            await asyncio.sleep(0.2)
        return alerts_total

    async def _run_cross_store_outlier_pass(
        self, client: httpx.AsyncClient, settings: dict[str, Any], usd_rate: float
    ) -> int:
        all_prods = await asyncio.to_thread(self.db.list_all_in_stock_products)
        min_ref = float(settings.get("min_reference_price_ars", 200000.0))
        self._cached_opportunities = await asyncio.to_thread(
            compute_market_opportunities, all_prods, min_savings_pct=25.0, min_market_median=min_ref, limit=80
        )

        candidates = []
        if settings.get("market_outlier_enabled", True):
            candidates.extend(await asyncio.to_thread(detect_market_outliers, all_prods, settings))

        spec_cands, benchmarks = await asyncio.to_thread(detect_spec_tier_outliers, all_prods, settings)
        self._cached_benchmarks = benchmarks
        seen_pks = {c.product_key for c in candidates}
        for sc in spec_cands:
            if sc.product_key not in seen_pks:
                candidates.append(sc)
                seen_pks.add(sc.product_key)

        if not candidates:
            return 0
        cooldown_hours = int(settings.get("alert_cooldown_hours", 6))
        only_high_liq = bool(settings.get("only_high_liquidity_alerts", False))
        min_margin = float(settings.get("min_margin_ars", 0.0))
        created = 0
        all_by_key = {p["product_key"]: p for p in all_prods}
        for cand in candidates:
            forensics = classify_error_forensics(cand.price, cand.reference_price, usd_rate=usd_rate)
            cand.error_tag = forensics["tag"]
            cand.margin_ars = forensics["margin_ars"]
            cand.liquidity = classify_liquidity(cand.title)

            if only_high_liq and cand.liquidity != "alta":
                self.shield_stats["profile_filtered"] += 1
                continue
            if cand.margin_ars < min_margin:
                self.shield_stats["profile_filtered"] += 1
                continue
            if self.db.should_suppress_alert(cand.product_key, cand.alert_type, cand.price, cooldown_hours):
                continue
            prod_row = all_by_key.get(cand.product_key, {})
            delivery = await self._verify_candidate_delivery(
                cand.store_id,
                sku_id=str(prod_row.get("sku_id") or ""),
                seller_id=str(prod_row.get("seller_id") or "1"),
                external_id=str(prod_row.get("external_id") or ""),
                settings=settings,
                client=client,
            )
            if delivery.get("supported") and not delivery.get("deliverable"):
                self.shield_stats["ghosts_blocked"] += 1
                continue
            live_chk = float(delivery.get("live_checkout_price") or 0.0)
            if live_chk > 0 and live_chk > cand.price * 1.15:
                self.shield_stats["stale_prices_blocked"] += 1
                continue
            if delivery.get("message"):
                cand.reason = f"{cand.reason} — {delivery['message']}"
            alert_record = self.db.create_alert(cand)
            created += 1
            await self.notifier.notify_alert(alert_record, settings, client, usd_rate=usd_rate)
        return created

    async def scan_cycle(self, only_store_id: str | None = None) -> dict[str, Any]:
        if self._scan_lock.locked():
            return {"status": "busy"}

        async with self._scan_lock:
            self.scanning = True
            self.scan_mode = "full"
            settings = self.db.get_settings()
            watch_rules = self.db.list_watch_rules()
            enabled_map: dict[str, bool] = settings.get("enabled_stores", {})

            if only_store_id:
                target_ids = [only_store_id] if only_store_id in self.adapters else []
            else:
                target_ids = [sid for sid in self.adapters if enabled_map.get(sid, False)]

            self.cycle_progress = {"done": 0, "total": len(target_ids)}
            self.event_bus.publish("status", self.get_runtime_status())

            results: list[dict[str, Any]] = []
            sem = asyncio.Semaphore(5)

            limits = httpx.Limits(max_connections=20, max_keepalive_connections=10)
            async with httpx.AsyncClient(follow_redirects=True, limits=limits) as client:
                await self.fx.refresh(client)
                usd_rate = self.fx.get_rate(settings.get("usd_rate_source", "bolsa"))

                async def run_one(sid: str) -> dict[str, Any]:
                    async with sem:
                        self.current_store = self.adapters[sid].store_name
                        self.event_bus.publish("status", self.get_runtime_status())
                        res = await self._scan_single_store(sid, client, settings, watch_rules, usd_rate)
                        self.cycle_progress["done"] += 1
                        self.event_bus.publish("store_done", res)
                        self.event_bus.publish("status", self.get_runtime_status())
                        return res

                if target_ids:
                    results = list(await asyncio.gather(*(run_one(sid) for sid in target_ids)))

                if not only_store_id:
                    await self._scan_url_watch_rules(client, settings, watch_rules, usd_rate)
                    self.current_store = "Comparación cruzada de mercado"
                    self.event_bus.publish("status", self.get_runtime_status())
                    outlier_alerts = await self._run_cross_store_outlier_pass(client, settings, usd_rate)
                    if outlier_alerts:
                        logger.info("Cross-store outlier pass created %d alerts", outlier_alerts)

            # Daily maintenance pruning so SQLite stays tiny during 24/7 operation
            now_mono = time.monotonic()
            if now_mono - self._last_prune_at >= 86400:
                self._last_prune_at = now_mono
                await asyncio.to_thread(self.db.prune_old_history, 30)

            self.scanning = False
            self.scan_mode = "idle"
            self.current_store = ""
            self.last_cycle_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if not only_store_id:
                self.cycles_completed += 1
            self.event_bus.publish("cycle_complete", {"results": results})
            self.event_bus.publish("status", self.get_runtime_status())
            return {"status": "ok", "results": results}

    async def probe_url(self, url: str) -> ProductSnapshot | None:
        settings = self.db.get_settings()
        async with httpx.AsyncClient(follow_redirects=True) as client:
            for adapter in self.adapters.values():
                snap = await adapter.fetch_single_url(client, url, settings)
                if snap is not None:
                    return snap
        return None

    async def check_product_delivery(self, product: dict[str, Any], postal_code: str | None = None) -> dict[str, Any]:
        settings = self.db.get_settings()
        cp = (postal_code or settings.get("postal_code") or "").strip()
        adapter = self.adapters.get(product["store_id"])
        if not adapter or not cp:
            return {"supported": False, "deliverable": True, "postal_code": cp, "message": ""}
        async with httpx.AsyncClient(follow_redirects=True) as client:
            return await adapter.check_delivery(
                client,
                sku_id=str(product.get("sku_id") or ""),
                seller_id=str(product.get("seller_id") or "1"),
                external_id=str(product.get("external_id") or ""),
                postal_code=cp,
            )
