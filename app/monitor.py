from __future__ import annotations

import asyncio
import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .adapters import (
    CompraGamerAdapter,
    HardGamersAdapter,
    HcmMusicAdapter,
    MagentoGqlAdapter,
    MegatoneAdapter,
    MercadoLibreAdapter,
    StoreAdapter,
    TiendanubeAdapter,
    VtexAdapter,
    WooStoreAdapter,
    SearsAlgoliaAdapter,
    BodegaAurreraNextAdapter,
    AbcdinHtmlAdapter,
)
from .adapters.base import is_non_ars_currency, is_placeholder_price, is_safe_public_url
from .analytics import classify_error_forensics, classify_liquidity
from .db import Database
from .detector import evaluate_snapshot
from .fx import FxService
from .market import (
    MarketIndex,
    build_market_index,
    compute_csi_effective_deals,
    compute_market_opportunities,
    detect_csi_effective_outliers,
    detect_market_outliers,
    detect_spec_tier_outliers,
    find_cross_store_matches,
)
from .models import ProductSnapshot
from .notifier import EventBus, Notifier
from .stores_catalog import DEFAULT_STORES
from .country import COUNTRY, money

logger = logging.getLogger("monitor-precios")

_MAX_NEG_CACHE_SIZE = 5000
_PER_STORE_TIMEOUT_SEC = 90.0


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
        elif kind == "tiendanube":
            adapters[cfg["id"]] = TiendanubeAdapter(cfg)
        elif kind == "woocommerce":
            adapters[cfg["id"]] = WooStoreAdapter(cfg)
        elif kind == "hcm":
            adapters[cfg["id"]] = HcmMusicAdapter(cfg)
        elif kind == "magento":
            adapters[cfg["id"]] = MagentoGqlAdapter(cfg)
        elif kind == "megatone":
            adapters[cfg["id"]] = MegatoneAdapter(cfg)
        elif kind == "sears_algolia":
            adapters[cfg["id"]] = SearsAlgoliaAdapter(cfg)
        elif kind == "bodega_next":
            adapters[cfg["id"]] = BodegaAurreraNextAdapter(cfg)
        elif kind == "abcdin_html":
            adapters[cfg["id"]] = AbcdinHtmlAdapter(cfg)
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
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._http_client: httpx.AsyncClient | None = None

        self._scan_lock = asyncio.Lock()
        self._outlier_lock = asyncio.Lock()
        self._wake_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._full_scan_due = False

        self.paused: bool = False
        self.scanning: bool = False
        self.scan_mode: str = "idle"  # idle | full | fast
        self.current_store: str = ""
        self.active_stores: set[str] = set()
        self.cycle_progress: dict[str, Any] = {"done": 0, "total": 0}
        self.last_cycle_at: str | None = None
        self.last_fast_at: str | None = None
        self.next_cycle_at: str | None = None
        self.cycles_completed: int = 0
        self.fast_cycles_completed: int = 0
        # Initialize to monotonic() so a fresh boot doesn't immediately stall with daily prune
        self._last_prune_at: float = time.monotonic()

        # MarketIndex & singleflight cache (None = uncached, [] = legitimately empty)
        self._cache_lock = threading.Lock()
        self._cache_epoch: int = 0
        self._catalog_revision: int = 0
        self._last_outlier_revision: int = -1
        self._cached_market_index: MarketIndex | None = None
        self._cached_all_prods: list[dict[str, Any]] | None = None
        self._cached_opportunities: list[dict[str, Any]] | None = None
        self._cached_csi_deals: list[dict[str, Any]] | None = None
        self._cached_benchmarks: list[dict[str, Any]] | None = None

        self._store_failures: dict[str, int] = {}
        self._store_backoff_until: dict[str, float] = {}
        self._neg_delivery_cache: dict[tuple[str, str, int], float] = {}
        self._inflight_alerts: set[tuple[str, str]] = set()
        self.shield_stats: dict[str, int] = {
            "ghosts_blocked": 0,
            "stale_prices_blocked": 0,
            "profile_filtered": 0,
        }

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(connect=10.0, read=20.0, write=10.0, pool=10.0),
                limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
            )
        return self._http_client

    @staticmethod
    def is_turbo_window() -> bool:
        """Peak price-update windows in the active country's local time (see country.peak_windows_local)."""
        local = datetime.now(COUNTRY.tz)
        hm = local.hour * 60 + local.minute
        return any(start <= hm <= end for start, end in COUNTRY.peak_windows_local)

    def start(self) -> None:
        self._stop_event.clear()
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._run_forever(), name="price-monitor-loop")
        if self._fast_task is None or self._fast_task.done():
            self._fast_task = asyncio.create_task(self._run_fast_lane(), name="price-monitor-fast-lane")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        all_tasks: list[asyncio.Task[Any]] = []
        for t in (self._loop_task, self._fast_task):
            if t and not t.done():
                all_tasks.append(t)
        all_tasks.extend(t for t in list(self._bg_tasks) if not t.done())
        if all_tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*all_tasks, return_exceptions=True), timeout=4.0)
            except asyncio.TimeoutError:
                for t in all_tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*all_tasks, return_exceptions=True)
        if self._http_client is not None and not self._http_client.is_closed:
            try:
                await self._http_client.aclose()
            except Exception:
                pass
            self._http_client = None

    def _spawn_bg(self, coro: Any, *, name: str = "monitor-bg") -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    def trigger_store_scan(self, store_id: str) -> None:
        self._spawn_bg(self.scan_cycle(only_store_id=store_id), name=f"scan-{store_id}")

    def pause(self) -> None:
        self.paused = True
        self.event_bus.publish("status", self.get_runtime_status())

    def resume(self) -> None:
        self.paused = False
        self._wake_event.set()
        self.event_bus.publish("status", self.get_runtime_status())

    def trigger_now(self) -> None:
        self._full_scan_due = True
        self._wake_event.set()

    def get_runtime_status(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        turbo_active = bool(settings.get("turbo_hours_enabled", True)) and self.is_turbo_window()
        active_label = (
            ", ".join(sorted(self.active_stores)[:3])
            if self.active_stores
            else self.current_store
        )
        return {
            "paused": self.paused,
            "scanning": self.scanning,
            "scan_mode": self.scan_mode,
            "turbo_active": turbo_active,
            "hunting_profile": settings.get("hunting_profile", "sniper"),
            "current_store": active_label,
            "cycle_progress": dict(self.cycle_progress),
            "last_cycle_at": self.last_cycle_at,
            "last_fast_at": self.last_fast_at,
            "next_cycle_at": self.next_cycle_at,
            "cycles_completed": self.cycles_completed,
            "fast_cycles_completed": self.fast_cycles_completed,
            "opportunities_count": len(self._cached_opportunities) if self._cached_opportunities is not None else 0,
            "csi_deals_count": len(self._cached_csi_deals) if self._cached_csi_deals is not None else 0,
            "shield": dict(self.shield_stats),
        }

    def invalidate_opportunity_caches(self) -> None:
        with self._cache_lock:
            self._cache_epoch += 1
            self._cached_market_index = None
            self._cached_all_prods = None
            self._cached_opportunities = None
            self._cached_csi_deals = None
            self._cached_benchmarks = None
            self._last_outlier_revision = -1

    def _ensure_market_caches_sync(self) -> tuple[MarketIndex, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        with self._cache_lock:
            if (
                self._cached_market_index is not None
                and self._cached_all_prods is not None
                and self._cached_opportunities is not None
                and self._cached_csi_deals is not None
                and self._cached_benchmarks is not None
            ):
                return (
                    self._cached_market_index,
                    self._cached_all_prods,
                    self._cached_opportunities,
                    self._cached_csi_deals,
                    self._cached_benchmarks,
                )
            epoch = self._cache_epoch

        all_prods = self.db.list_all_in_stock_products()
        settings = self.db.get_settings()
        min_ref = float(settings.get("min_reference_price_ars", money(200000.0)))
        csi_rate = float(settings.get("csi_monthly_rate_pct", 2.5))

        mindex = build_market_index(all_prods)
        opps = compute_market_opportunities(
            all_prods,
            min_savings_pct=20.0,
            min_market_median=min_ref,
            csi_monthly_rate_pct=csi_rate,
            limit=100,
            market_index=mindex,
        )
        csi_deals = compute_csi_effective_deals(
            all_prods,
            csi_monthly_rate_pct=csi_rate,
            min_csi=6,
            min_effective_savings_pct=15.0,
            min_market_median=min_ref,
            limit=0,  # do not truncate before detect_csi_effective_outliers
            market_index=mindex,
        )
        _, benchmarks = detect_spec_tier_outliers(all_prods, settings)

        with self._cache_lock:
            if self._cache_epoch == epoch:
                self._cached_market_index = mindex
                self._cached_all_prods = all_prods
                self._cached_opportunities = opps
                self._cached_csi_deals = csi_deals
                self._cached_benchmarks = benchmarks
        return mindex, all_prods, opps, csi_deals, benchmarks

    def get_opportunities_sync(self, limit: int = 80) -> list[dict[str, Any]]:
        _, _, opps, _, _ = self._ensure_market_caches_sync()
        return opps[:limit]

    def get_csi_deals_sync(self, limit: int = 60) -> list[dict[str, Any]]:
        _, _, _, csi_deals, _ = self._ensure_market_caches_sync()
        return csi_deals[:limit]

    def get_spec_benchmarks_sync(self) -> list[dict[str, Any]]:
        _, _, _, _, benchmarks = self._ensure_market_caches_sync()
        return benchmarks

    def compare_product_sync(self, target: dict[str, Any], limit: int = 12) -> list[dict[str, Any]]:
        mindex, all_prods, _, _, _ = self._ensure_market_caches_sync()
        return find_cross_store_matches(target, all_prods, limit=limit, market_index=mindex)

    def _record_store_failure(self, store_id: str, exc: Exception | str) -> None:
        fails = self._store_failures.get(store_id, 0) + 1
        self._store_failures[store_id] = fails
        if fails >= 3:
            backoff = min(3600.0, 60.0 * (2 ** min(fails - 1, 6))) * random.uniform(0.8, 1.2)
            self._store_backoff_until[store_id] = time.monotonic() + backoff
            logger.warning(
                "Circuit breaker paused %s for %.0fs after %d consecutive failures: %s",
                store_id, backoff, fails, exc,
            )

    def _record_store_success(self, store_id: str) -> None:
        self._store_failures[store_id] = 0
        self._store_backoff_until.pop(store_id, None)

    def _cache_neg_delivery(self, key: tuple[str, str, int], ttl_sec: float = 1800.0) -> None:
        now = time.monotonic()
        if len(self._neg_delivery_cache) >= _MAX_NEG_CACHE_SIZE:
            expired = [k for k, exp in self._neg_delivery_cache.items() if exp <= now]
            for k in expired:
                self._neg_delivery_cache.pop(k, None)
            if len(self._neg_delivery_cache) >= _MAX_NEG_CACHE_SIZE:
                oldest = sorted(self._neg_delivery_cache.items(), key=lambda kv: kv[1])[:1000]
                for k, _ in oldest:
                    self._neg_delivery_cache.pop(k, None)
        self._neg_delivery_cache[key] = now + ttl_sec

    def _is_neg_delivery_cached(self, key: tuple[str, str, int]) -> bool:
        exp = self._neg_delivery_cache.get(key)
        if exp is None:
            return False
        if time.monotonic() >= exp:
            self._neg_delivery_cache.pop(key, None)
            return False
        return True

    def _persist_ml_tokens(self, access_token: str, refresh_token: str) -> None:
        self.db.update_settings({"ml_access_token": access_token, "ml_refresh_token": refresh_token})

    async def _run_fast_lane(self) -> None:
        fast_store_ids = (
            "compragamer", "hardgamers", "fravega", "megatone", "cetrogar",
            "provinciacompras", "carrefour", "naldo", "oncity", "rodo",
            "oscarbarbieri", "bringeri", "easy", "masonline", "diaonline",
            "stylestore", "xiaomi_ar", "elmundodeljuguete", "juguetescebra",
            "proyectocolor", "printalot", "tramontina", "tromen", "gobar",
            "cristobalcolon", "erasmo", "sporting", "grid", "norauto",
            "daytona", "kitchenaid", "castillo", "casasilvia", "samsung",
            "sony", "whirlpool", "pcmidi", "bairesrocks", "compasuno",
            "kaironmusic", "showmusic", "ecomusic", "underground", "getback",
        )
        await asyncio.sleep(25.0)
        while not self._stop_event.is_set():
            fast_sec = 60
            try:
                settings = self.db.get_settings()
                turbo = bool(settings.get("turbo_hours_enabled", True)) and self.is_turbo_window()
                fast_sec = (
                    max(20, int(settings.get("turbo_fast_lane_seconds", 30)))
                    if turbo
                    else max(30, int(settings.get("fast_lane_seconds", 60)))
                )
                if (
                    not self.paused
                    and not self._full_scan_due
                    and settings.get("fast_lane_enabled", True)
                    and not self._scan_lock.locked()
                ):
                    changed_any = False
                    async with self._scan_lock:
                        try:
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

                            client = self._get_http_client()
                            if self.fx.is_stale:
                                await self.fx.refresh(client)
                                self.db.save_kv_internal("_fx_rates_cache", self.fx.export_rates())
                            usd_rate = self.fx.get_rate(settings.get("usd_rate_source", "bolsa"))
                            await self._scan_url_watch_rules(client, settings, watch_rules, usd_rate)

                            sem = asyncio.Semaphore(8)

                            async def fast_one(sid: str) -> bool:
                                async with sem:
                                    if self._stop_event.is_set() or self.paused or self._full_scan_due:
                                        return False
                                    adapter = self.adapters[sid]
                                    try:
                                        snaps = await asyncio.wait_for(
                                            adapter.fetch_products(client, settings, fast_only=True),
                                            timeout=_PER_STORE_TIMEOUT_SEC,
                                        )
                                        _, ch = await self._process_snapshots(snaps, settings, watch_rules, client, usd_rate)
                                        if snaps:
                                            self._record_store_success(sid)
                                        return ch > 0
                                    except asyncio.CancelledError:
                                        raise
                                    except Exception as exc:
                                        self._record_store_failure(sid, exc)
                                        logger.debug("Fast-lane error in %s: %s", sid, exc)
                                        return False
                                    finally:
                                        self.cycle_progress["done"] += 1
                                        self.event_bus.publish("status", self.get_runtime_status())

                            if targets:
                                outcomes = await asyncio.gather(*(fast_one(sid) for sid in targets), return_exceptions=True)
                                changed_any = any(o is True for o in outcomes)

                            self.last_fast_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                            self.fast_cycles_completed += 1
                        finally:
                            self.scanning = False
                            self.scan_mode = "idle"
                            self.current_store = ""
                            self.active_stores.clear()
                            self.event_bus.publish("status", self.get_runtime_status())

                    # Decouple heavy cross-store outlier pass from _scan_lock, run ONLY when catalog changed
                    if changed_any and not self._stop_event.is_set() and not self._outlier_lock.locked():
                        usd_rate = self.fx.get_rate(settings.get("usd_rate_source", "bolsa"))
                        self._spawn_bg(
                            self._run_cross_store_outlier_pass(self._get_http_client(), settings, usd_rate),
                            name="fast-outlier-pass",
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled error in fast-lane loop; recovering in 10s")
                await asyncio.sleep(10.0)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=fast_sec)
            except asyncio.TimeoutError:
                pass

    async def _run_forever(self) -> None:
        await asyncio.sleep(1.2)
        while not self._stop_event.is_set():
            interval_min = 5
            try:
                if not self.paused:
                    self._full_scan_due = True
                    await self.scan_cycle(wait_for_lock=True)

                settings = self.db.get_settings()
                interval_min = max(1, int(settings.get("scan_interval_minutes", 5)))
                next_dt = datetime.now(timezone.utc) + timedelta(minutes=interval_min)
                self.next_cycle_at = next_dt.isoformat(timespec="seconds")
                self.event_bus.publish("status", self.get_runtime_status())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled error in main monitor loop; recovering in 15s")
                await asyncio.sleep(15.0)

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
        url: str = "",
    ) -> dict[str, Any]:
        if not settings.get("verify_delivery_before_alert", True):
            return {"supported": False, "deliverable": True, "message": ""}
        cp = str(settings.get("postal_code") or "").strip()
        adapter = self.adapters.get(cand_store_id)
        if not adapter:
            return {"supported": False, "deliverable": True, "message": ""}
        if isinstance(adapter, VtexAdapter) and not cp:
            return {"supported": False, "deliverable": True, "message": ""}
        try:
            return await asyncio.wait_for(
                adapter.check_delivery(
                    client,
                    sku_id=sku_id,
                    seller_id=seller_id,
                    external_id=external_id,
                    postal_code=cp,
                    url=url,
                ),
                timeout=15.0,
            )
        except Exception:
            return {"supported": False, "deliverable": True, "message": ""}

    async def _process_snapshots(
        self,
        snaps: list[ProductSnapshot],
        settings: dict[str, Any],
        watch_rules: list[dict[str, Any]],
        client: httpx.AsyncClient,
        usd_rate: float,
    ) -> tuple[int, int]:
        """Batch-upsert snapshots off the event loop and evaluate alerts. Returns (alerts_created, state_changes)."""
        if not snaps:
            return 0, 0
        valid_snaps = [
            s for s in snaps
            if not is_non_ars_currency(s.currency, "") and not is_placeholder_price(s.price)
        ]
        if not valid_snaps:
            return 0, 0

        cooldown_hours = int(settings.get("alert_cooldown_hours", 6))
        csi_rate = float(settings.get("csi_monthly_rate_pct", 2.5))
        cp_str = str(settings.get("postal_code") or "").strip()

        results, state_changes = await asyncio.to_thread(
            self.db.upsert_products_batch, valid_snaps, csi_monthly_rate_pct=csi_rate
        )
        if state_changes > 0:
            self._catalog_revision += 1

        alerts_created = 0
        for snap, prev, updated in results:
            candidates = evaluate_snapshot(snap, prev, updated, settings, watch_rules, usd_rate=usd_rate)
            for cand in candidates:
                inflight_key = (cand.product_key, cand.alert_type)
                if inflight_key in self._inflight_alerts:
                    continue
                if self.db.should_suppress_alert(cand.product_key, cand.alert_type, cand.price, cooldown_hours):
                    continue
                cp_key = (cand.product_key, cp_str, int(round(cand.price)))
                if self._is_neg_delivery_cached(cp_key):
                    continue

                self._inflight_alerts.add(inflight_key)
                try:
                    delivery = await self._verify_candidate_delivery(
                        cand.store_id,
                        sku_id=str(snap.raw_meta.get("sku_id") or updated.get("sku_id") or ""),
                        seller_id=str(snap.raw_meta.get("seller_id") or updated.get("seller_id") or "1"),
                        external_id=snap.external_id,
                        settings=settings,
                        client=client,
                        url=cand.url or snap.url,
                    )
                    if delivery.get("supported") and not delivery.get("deliverable"):
                        self._cache_neg_delivery(cp_key, 1800.0)
                        self.shield_stats["ghosts_blocked"] += 1
                        logger.info("Suppressed ghost-stock alert for CP %s: %s", delivery.get("postal_code"), cand.title)
                        continue
                    live_chk = float(delivery.get("live_checkout_price") or 0.0)
                    if live_chk > 0 and live_chk > cand.price * 1.15:
                        self._cache_neg_delivery(cp_key, 1800.0)
                        self.shield_stats["stale_prices_blocked"] += 1
                        logger.info("Suppressed stale-cache price (%s vs %s): %s", cand.price, live_chk, cand.title)
                        continue
                    if live_chk > 0 and live_chk < cand.price * 0.92:
                        cand.reason = f"{cand.reason} — ¡Descuento extra en carrito: ${live_chk:,.0f}!".replace(",", COUNTRY.thousands_sep)
                    if delivery.get("message"):
                        cand.reason = f"{cand.reason} — {delivery['message']}"
                    alert_record = self.db.create_alert_if_not_suppressed(cand, cooldown_hours)
                    if alert_record is not None:
                        alerts_created += 1
                        self.notifier.enqueue_alert(alert_record, settings, usd_rate=usd_rate)
                finally:
                    self._inflight_alerts.discard(inflight_key)

        return alerts_created, state_changes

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
        t0 = time.monotonic()
        store_settings = {**settings, "_on_ml_token_refresh": self._persist_ml_tokens} if store_id == "mercadolibre" else settings
        try:
            snaps = await asyncio.wait_for(
                adapter.fetch_products(client, store_settings),
                timeout=_PER_STORE_TIMEOUT_SEC,
            )
            if not snaps:
                stats = self.db.get_dashboard_stats()
                known_count = int((stats["store_counts"].get(store_id) or {}).get("products_count") or 0)
                if known_count >= 10:
                    raise RuntimeError(f"{store_id}: devolvió 0 productos (catálogo previo: {known_count})")

            alerts_created, _ = await self._process_snapshots(snaps, settings, watch_rules, client, usd_rate)
            seen_keys = {s.product_key for s in snaps}
            marked_oos = await asyncio.to_thread(
                self.db.mark_unseen_store_products_out_of_stock, store_id, seen_keys
            )
            if marked_oos:
                self._catalog_revision += 1
                logger.info("Marked %d unseen %s SKUs as out of stock", marked_oos, store_id)
            dur_ms = int((time.monotonic() - t0) * 1000)
            self._record_store_success(store_id)
            self.db.finish_scan_run(
                run_id, status="ok", products_seen=len(snaps), alerts_created=alerts_created, duration_ms=dur_ms
            )
            return {
                "store_id": store_id, "status": "ok", "products_seen": len(snaps),
                "alerts_created": alerts_created, "duration_ms": dur_ms,
            }
        except asyncio.CancelledError:
            dur_ms = int((time.monotonic() - t0) * 1000)
            self.db.finish_scan_run(
                run_id, status="cancelled", products_seen=0, alerts_created=0,
                duration_ms=dur_ms, error_message="Cancelado al cerrar",
            )
            raise
        except Exception as exc:
            dur_ms = int((time.monotonic() - t0) * 1000)
            self._record_store_failure(store_id, exc)
            logger.warning("Error scanning %s: %s", store_id, exc)
            self.db.finish_scan_run(
                run_id, status="error", products_seen=0, alerts_created=0,
                duration_ms=dur_ms, error_message=str(exc),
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
        store_settings = {**settings, "_on_ml_token_refresh": self._persist_ml_tokens}
        for rule in url_rules:
            url = str(rule["target_url"]).strip()
            if not is_safe_public_url(url):
                logger.warning("Skipping unsafe watch rule URL: %s", url)
                continue
            for adapter in self.adapters.values():
                try:
                    snap = await asyncio.wait_for(adapter.fetch_single_url(client, url, store_settings), timeout=15.0)
                except Exception:
                    snap = None
                if snap is not None:
                    created, _ = await self._process_snapshots([snap], settings, watch_rules, client, usd_rate)
                    alerts_total += created
                    break
            await asyncio.sleep(0.2)
        return alerts_total

    async def _run_cross_store_outlier_pass(
        self, client: httpx.AsyncClient, settings: dict[str, Any], usd_rate: float
    ) -> int:
        if self._outlier_lock.locked():
            return 0
        async with self._outlier_lock:
            rev = self._catalog_revision
            if rev == self._last_outlier_revision and self._cached_market_index is not None:
                return 0
            with self._cache_lock:
                epoch = self._cache_epoch

            def _compute_all():
                all_prods = self.db.list_all_in_stock_products()
                min_ref = float(settings.get("min_reference_price_ars", money(200000.0)))
                csi_rate = float(settings.get("csi_monthly_rate_pct", 2.5))
                mindex = build_market_index(all_prods)
                opps = compute_market_opportunities(
                    all_prods,
                    min_savings_pct=20.0,
                    min_market_median=min_ref,
                    csi_monthly_rate_pct=csi_rate,
                    limit=100,
                    market_index=mindex,
                )
                csi_deals = compute_csi_effective_deals(
                    all_prods,
                    csi_monthly_rate_pct=csi_rate,
                    min_csi=6,
                    min_effective_savings_pct=15.0,
                    min_market_median=min_ref,
                    limit=0,
                    market_index=mindex,
                )
                market_cands = (
                    detect_market_outliers(all_prods, settings, market_index=mindex)
                    if settings.get("market_outlier_enabled", True)
                    else []
                )
                spec_cands, benchmarks = detect_spec_tier_outliers(all_prods, settings)
                return all_prods, mindex, opps, csi_deals, market_cands, spec_cands, benchmarks

            all_prods, mindex, opps, csi_deals, market_cands, spec_cands, benchmarks = await asyncio.to_thread(_compute_all)

            with self._cache_lock:
                if self._cache_epoch == epoch:
                    self._cached_all_prods = all_prods
                    self._cached_market_index = mindex
                    self._cached_opportunities = opps
                    self._cached_csi_deals = csi_deals
                    self._cached_benchmarks = benchmarks
                    self._last_outlier_revision = rev

            candidates = list(market_cands)
            seen_pks = {c.product_key for c in candidates}
            for sc in spec_cands:
                if sc.product_key not in seen_pks:
                    candidates.append(sc)
                    seen_pks.add(sc.product_key)
            for cc in detect_csi_effective_outliers(csi_deals, settings):
                if cc.product_key not in seen_pks:
                    candidates.append(cc)
                    seen_pks.add(cc.product_key)

            if not candidates:
                return 0
            cooldown_hours = int(settings.get("alert_cooldown_hours", 6))
            only_high_liq = bool(settings.get("only_high_liquidity_alerts", False))
            min_margin = float(settings.get("min_margin_ars", 0.0))
            cp_str = str(settings.get("postal_code") or "").strip()
            created = 0
            all_by_key = {p["product_key"]: p for p in all_prods}

            for cand in candidates:
                if cand.alert_type == "csi_deal":
                    # Use effective NPV price for margin/forensics instead of sticker cash price
                    prod_row = all_by_key.get(cand.product_key, {})
                    eff_p = float(prod_row.get("effective_price") or cand.price)
                    cand.margin_ars = max(0.0, round(cand.reference_price - eff_p, 2))
                    cand.error_tag = f"{cand.max_csi} CSI"
                else:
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

                inflight_key = (cand.product_key, cand.alert_type)
                if inflight_key in self._inflight_alerts:
                    continue
                if self.db.should_suppress_alert(cand.product_key, cand.alert_type, cand.price, cooldown_hours):
                    continue
                cp_key = (cand.product_key, cp_str, int(round(cand.price)))
                if self._is_neg_delivery_cached(cp_key):
                    continue

                self._inflight_alerts.add(inflight_key)
                try:
                    prod_row = all_by_key.get(cand.product_key, {})
                    delivery = await self._verify_candidate_delivery(
                        cand.store_id,
                        sku_id=str(prod_row.get("sku_id") or ""),
                        seller_id=str(prod_row.get("seller_id") or "1"),
                        external_id=str(prod_row.get("external_id") or ""),
                        settings=settings,
                        client=client,
                        url=cand.url or str(prod_row.get("url") or ""),
                    )
                    if delivery.get("supported") and not delivery.get("deliverable"):
                        self._cache_neg_delivery(cp_key, 1800.0)
                        self.shield_stats["ghosts_blocked"] += 1
                        continue
                    live_chk = float(delivery.get("live_checkout_price") or 0.0)
                    if live_chk > 0 and live_chk > cand.price * 1.15:
                        self._cache_neg_delivery(cp_key, 1800.0)
                        self.shield_stats["stale_prices_blocked"] += 1
                        continue
                    if delivery.get("message"):
                        cand.reason = f"{cand.reason} — {delivery['message']}"
                    alert_record = self.db.create_alert_if_not_suppressed(cand, cooldown_hours)
                    if alert_record is not None:
                        created += 1
                        self.notifier.enqueue_alert(alert_record, settings, usd_rate=usd_rate)
                finally:
                    self._inflight_alerts.discard(inflight_key)
            return created

    async def scan_cycle(
        self, only_store_id: str | None = None, *, wait_for_lock: bool = False
    ) -> dict[str, Any]:
        if self._scan_lock.locked() and not wait_for_lock:
            return {"status": "busy"}

        async with self._scan_lock:
            if not only_store_id:
                self._full_scan_due = False
            results: list[dict[str, Any]] = []
            try:
                self.scanning = True
                self.scan_mode = "full"
                settings = self.db.get_settings()
                watch_rules = self.db.list_watch_rules()
                enabled_map: dict[str, bool] = settings.get("enabled_stores", {})
                now_m = time.monotonic()

                if only_store_id:
                    target_ids = [only_store_id] if only_store_id in self.adapters else []
                else:
                    # Respect circuit-breaker backoff in full scans too!
                    target_ids = [
                        sid for sid in self.adapters
                        if enabled_map.get(sid, False)
                        and now_m >= self._store_backoff_until.get(sid, 0.0)
                    ]

                self.cycle_progress = {"done": 0, "total": len(target_ids)}
                self.event_bus.publish("status", self.get_runtime_status())

                client = self._get_http_client()
                await self.fx.refresh(client)
                self.db.save_kv_internal("_fx_rates_cache", self.fx.export_rates())
                usd_rate = self.fx.get_rate(settings.get("usd_rate_source", "bolsa"))

                sem = asyncio.Semaphore(8)

                async def run_one(sid: str) -> dict[str, Any]:
                    async with sem:
                        self.active_stores.add(self.adapters[sid].store_name)
                        self.event_bus.publish("status", self.get_runtime_status())
                        try:
                            res = await self._scan_single_store(sid, client, settings, watch_rules, usd_rate)
                        finally:
                            self.active_stores.discard(self.adapters[sid].store_name)
                            self.cycle_progress["done"] += 1
                            self.event_bus.publish("status", self.get_runtime_status())
                        self.event_bus.publish("store_done", res)
                        return res

                if target_ids:
                    raw_res = await asyncio.gather(*(run_one(sid) for sid in target_ids), return_exceptions=True)
                    for r in raw_res:
                        if isinstance(r, dict):
                            results.append(r)

                if not only_store_id:
                    await self._scan_url_watch_rules(client, settings, watch_rules, usd_rate)
                    self.current_store = "Comparación cruzada de mercado"
                    self.event_bus.publish("status", self.get_runtime_status())
                    outlier_alerts = await self._run_cross_store_outlier_pass(client, settings, usd_rate)
                    if outlier_alerts:
                        logger.info("Cross-store outlier pass created %d alerts", outlier_alerts)

                now_mono = time.monotonic()
                if now_mono - self._last_prune_at >= 86400:
                    self._last_prune_at = now_mono
                    await asyncio.to_thread(self.db.prune_old_history, 30)

                self.last_cycle_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                if not only_store_id:
                    self.cycles_completed += 1
            finally:
                self.scanning = False
                self.scan_mode = "idle"
                self.current_store = ""
                self.active_stores.clear()
                self.event_bus.publish("cycle_complete", {"results": results})
                self.event_bus.publish("status", self.get_runtime_status())
            return {"status": "ok", "results": results}

    async def probe_url(self, url: str) -> ProductSnapshot | None:
        if not is_safe_public_url(url):
            return None
        settings = {**self.db.get_settings(), "_on_ml_token_refresh": self._persist_ml_tokens}
        client = self._get_http_client()
        for adapter in self.adapters.values():
            try:
                snap = await asyncio.wait_for(adapter.fetch_single_url(client, url, settings), timeout=15.0)
            except Exception:
                snap = None
            if snap is not None:
                return snap
        return None

    async def check_product_delivery(self, product: dict[str, Any], postal_code: str | None = None) -> dict[str, Any]:
        settings = self.db.get_settings()
        cp = (postal_code or settings.get("postal_code") or "").strip()
        adapter = self.adapters.get(product["store_id"])
        if not adapter or not cp:
            return {"supported": False, "deliverable": True, "postal_code": cp, "message": ""}
        client = self._get_http_client()
        return await adapter.check_delivery(
            client,
            sku_id=str(product.get("sku_id") or ""),
            seller_id=str(product.get("seller_id") or "1"),
            external_id=str(product.get("external_id") or ""),
            postal_code=cp,
            url=str(product.get("url") or ""),
        )
