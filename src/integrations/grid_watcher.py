"""Background poller: detect grid loss via inverter and auto-log power outages."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import structlog

log = structlog.get_logger()


_GRID_LOSS_KEYWORDS = (
    # English
    "grid lost", "grid loss", "ac loss", "grid disconnect",
    "power off", "off grid", "off-grid",
    "no ac connection", "no ac", "no grid", "grid down",
    "ac fault", "grid fault", "utility loss",
    # Russian — broadened to catch separated phrases like
    # «нет подключения к сети переменного тока AC» (LuxCloud W016 text)
    "пропала", "нет сети", "нет подключения к сети", "сеть пропала",
    "нет напряжения", "отключение сети", "нет переменного тока",
    "сеть отсутствует",
    # Ukrainian
    "відсутн", "немає мережі", "немає підключення",
    "мережа відсутня", "відключення мережі",
    # LuxPower/Lux fault codes — these directly mean grid is gone
    "w016",   # No AC grid connection
    "w017",   # AC grid voltage out of range
    "f016",
    "f017",
)
_GRID_OK_KEYWORDS = (
    "grid connect", "grid restore", "grid restored", "ac connect", "ac connected",
    "ac connection restored", "ac connection ok", "grid ok", "grid available",
    "power on", "on grid", "on-grid", "recovered",
    # Russian
    "восстанов", "сеть восстановлена", "подключение к сети восстановлено",
    "напряжение восстановлено", "сеть появилась", "появилось напряжение",
    # Ukrainian
    "поновлен", "мережа відновлена", "відновлення мережі",
    "мережа з'явилась", "мережа з'явилась",
)


class GridWatcher:
    """
    Every 60 seconds query the inverter. Detect grid loss via TWO channels:

    1) PRIMARY — LuxCloud event log: their own backend marks Grid Lost /
       Grid Restored. Same source as the push-notification you get in the
       Smart Life app. Most reliable.

    2) FALLBACK — battery/inverter state heuristics if events endpoint
       isn't available on this platform.

    Setup-specific note: NO solar panels installed. Battery can only
    charge from grid → battery_charge_w > 0 is a perfect "grid ON" signal.
    """

    # All voltage / battery / current heuristics removed — we now react
    # only to LuxCloud event-log notifications (same source as the
    # owner's SMS). No thresholds needed.

    def __init__(self, memory: Any, devops_agent: Any, bot_manager: Any, chat_id: int, automation_engine: Any = None) -> None:
        self._memory = memory
        self._devops = devops_agent
        self._bots = bot_manager
        self._chat_id = chat_id
        self._automation = automation_engine
        self._outage_active = False  # Mirror of DB state at last tick
        self._last_event_time: str | None = None  # For event-log dedup
        self._battery_alerts_fired: set[int] = set()  # thresholds already pushed this outage
        # Symmetric to fallback close: consecutive ticks where data
        # clearly shows we're on battery without grid → open outage.
        # Three ticks at 30s = 90s confirmation before firing.
        self._discharge_streak: int = 0
        self._last_runtime_push: datetime | None = None
        # Кэш клиента на экземпляр — tick() запускается каждые 30с, а
        # новый LuxCloudClient/TuyaClient — это полный логин/токен заново
        # на каждом тике (2880 раз в сутки только от одной этой задачи).
        self._lux_client: Any = None
        self._tuya_client_cached: Any = None

    async def tick(self) -> None:
        """Event-driven detection: trust ONLY the inverter's own
        notifications (LuxCloud event log). No voltage heuristics, no
        battery-discharge guessing — just like the SMS the inverter
        sends the owner, we react to «grid lost» / «grid restored»
        events and nothing else.

        Battery-percentage alerts during an active outage remain — those
        are read straight from data and don't classify grid state."""
        try:
            if self._lux_client is None:
                from src.config import get_settings
                from src.integrations.luxcloud import LuxCloudClient
                self._lux_client = LuxCloudClient.from_settings(get_settings())
            client = self._lux_client
            if not client:
                return
            data = await client.runtime()
        except Exception:
            log.debug("grid_watcher_tick_skip", reason="lux_unreachable")
            return

        try:
            events = await client.recent_events(hours=2)
        except Exception:
            events = []

        await self._sync_state_with_db()

        if events:
            grid_state_from_event = self._latest_state_from_events(events)
            if grid_state_from_event is False and not self._outage_active:
                # Inverter said: grid lost. Open the outage immediately.
                await self._open()
            elif grid_state_from_event is True and self._outage_active:
                # Inverter said: grid back. Close immediately.
                await self._close()

        # Symmetric fallback OPEN + CLOSE. Events sometimes lag, so we
        # also derive grid state from the data table directly. Anti-flap
        # protection: 3 consecutive ticks of the same signal before
        # opening (90s with 30s ticks) — close on a single tick is fine
        # because mistakenly closing an outage is way less costly than
        # mistakenly opening one (no smart-plug clicks).
        try:
            battery_charge_w = float(data.get("battery_charge_w") or 0)
        except (TypeError, ValueError):
            battery_charge_w = 0.0
        try:
            battery_discharge_w = float(data.get("battery_discharge_w") or 0)
        except (TypeError, ValueError):
            battery_discharge_w = 0.0
        raw = data.get("raw", {}) or {}
        status_now = str(data.get("status") or raw.get("status") or "").lower()
        active_codes = str(
            data.get("active_codes") or raw.get("active_codes") or ""
        ).lower()
        has_grid_loss_alarm = any(
            code in f"{status_now} {active_codes}"
            for code in ("w016", "w017", "f016", "f017")
        )

        if self._outage_active:
            # Расширенный close-сигнал: любой из —
            # a) идёт заряд >100Вт (классика: батарея принимает)
            # b) status=normal + намёк на заряд (>30Вт)
            # c) status=normal без заряда (батарея уже полная, сеть всё равно есть)
            # d) grid_import_w > 50 (дом явно тянет с сети)
            # e) grid_voltage_v > 50 (напряжение в сети присутствует)
            try:
                grid_import_w = float(data.get("grid_import_w") or 0)
            except (TypeError, ValueError):
                grid_import_w = 0.0
            try:
                grid_voltage_v = float(
                    data.get("grid_voltage_v") or raw.get("grid_voltage_v") or 0
                )
            except (TypeError, ValueError):
                grid_voltage_v = 0.0
            grid_back_signal = (
                battery_charge_w > 100
                or (status_now == "normal" and battery_charge_w > 30)
                or status_now == "normal"
                or grid_import_w > 50
                or grid_voltage_v > 50
            )
            if grid_back_signal:
                log.info(
                    "grid_watcher_fallback_close",
                    charge_w=battery_charge_w, status=status_now,
                    grid_import_w=grid_import_w, grid_voltage_v=grid_voltage_v,
                )
                await self._close()
            else:
                # Watchdog: если выключение висит давно, а инвертор уже
                # не репортит ни один из сигналов «нет сети» (no W016/W017,
                # нет разряда батареи, не off-grid) — скорее всего мы
                # пропустили сигнал восстановления (события LuxCloud
                # отстают). Форсим close после 15 минут без явных признаков
                # нет-света.
                await self._maybe_watchdog_close(
                    battery_discharge_w=battery_discharge_w,
                    has_grid_loss_alarm=has_grid_loss_alarm,
                    status_now=status_now,
                )
        else:
            # Open fallback: confirmed grid-loss alarm OR
            # discharge > 50W with no charging (battery is feeding house).
            grid_off_signal = (
                has_grid_loss_alarm
                or (battery_discharge_w > 50 and battery_charge_w < 5)
            )
            if grid_off_signal:
                self._discharge_streak += 1
                if self._discharge_streak >= 3:
                    log.info(
                        "grid_watcher_fallback_open",
                        discharge_w=battery_discharge_w,
                        status=status_now, alarm=has_grid_loss_alarm,
                    )
                    await self._open()
                    self._discharge_streak = 0
            else:
                self._discharge_streak = 0

        # Low-battery alerts during an active outage. Battery % comes
        # straight from data; we don't use it to classify grid state.
        if self._outage_active:
            battery_pct = data.get("battery_pct")
            try:
                battery_pct = float(battery_pct) if battery_pct is not None else None
            except (TypeError, ValueError):
                battery_pct = None
            if battery_pct is not None:
                await self._maybe_battery_alert(battery_pct)
            await self._maybe_push_runtime(data)

    async def _maybe_watchdog_close(
        self,
        battery_discharge_w: float,
        has_grid_loss_alarm: bool,
        status_now: str,
    ) -> None:
        """Если outage висит >15 мин, нет явных сигналов «нет сети»
        (нет W016/W017, батарея не разряжается) — вероятно мы пропустили
        LuxCloud-event о возврате. Форсим close."""
        from sqlalchemy import select
        from src.db.models import PowerOutage
        from src.utils.time import iso_now, now_kyiv
        async with self._memory._engine.connect() as conn:
            row = (await conn.execute(
                select(PowerOutage).where(PowerOutage.ended_at.is_(None))
                .order_by(PowerOutage.id.desc()).limit(1)
            )).first()
        if not row:
            return
        try:
            started = datetime.fromisoformat(row.started_at)
            age_min = (now_kyiv() - started).total_seconds() / 60
        except Exception:
            return
        if age_min < 15:
            return
        # Нет явных признаков что света реально нет?
        no_clear_outage_signal = (
            not has_grid_loss_alarm
            and battery_discharge_w < 20
            and status_now not in ("off-grid", "offgrid", "island", "battery")
        )
        if no_clear_outage_signal:
            log.warning(
                "grid_watcher_watchdog_close",
                age_min=int(age_min), status=status_now,
                discharge_w=battery_discharge_w,
                has_alarm=has_grid_loss_alarm,
            )
            await self._close()

    async def _maybe_push_runtime(self, data: dict) -> None:
        """During an outage, push «осталось Xч до 20%» on first tick
        after opening, then every 30 minutes."""
        # Не вклиниваться когда юзер активно пишет.
        try:
            from src.utils.chat_activity import is_chat_active
            if is_chat_active(within_seconds=90):
                return
        except Exception:
            pass
        from src.utils.time import now_kyiv
        now = now_kyiv()
        if self._last_runtime_push is not None:
            elapsed = (now - self._last_runtime_push).total_seconds() / 60.0
            if elapsed < 30:
                return
        try:
            from src.config import get_settings
            from src.integrations.tuya import TuyaClient
            from src.utils.inverter import runtime_report
            settings = get_settings()
            if self._tuya_client_cached is None:
                self._tuya_client_cached = TuyaClient.from_settings(settings)
            tuya = self._tuya_client_cached
            report = await runtime_report(
                lux_data=data,
                capacity_wh=int(getattr(settings, "battery_capacity_wh", 5184)),
                reserve_pct=int(getattr(settings, "battery_reserve_pct", 20)),
                tuya_client=tuya,
            )
        except Exception:
            log.exception("grid_watcher_runtime_report_failed")
            return
        if not self._bots or not self._chat_id:
            return
        # Не спамить когда оценить нагрузку не удалось (LuxCloud
        # отдаёт 0 Вт и SOC-fallback тоже пуст). Сохраняем
        # _last_runtime_push чтобы повторно не дёргать тот же неудачный
        # тик чаще чем раз в 30 мин.
        if report.get("remaining_min") is None and report.get("load_w", 0) <= 5:
            self._last_runtime_push = now
            log.info(
                "grid_watcher_runtime_skipped_no_load",
                battery_pct=report.get("battery_pct"),
            )
            return
        try:
            await self._bots.send_message(
                agent_id="devops", chat_id=self._chat_id, text=report["text"],
            )
            self._last_runtime_push = now
            log.info(
                "grid_watcher_runtime_pushed",
                battery_pct=report.get("battery_pct"),
                remaining_min=report.get("remaining_min"),
                load_source=report.get("load_source"),
            )
        except Exception:
            log.exception("grid_watcher_runtime_push_failed")

    def _latest_state_from_events(self, events: list[dict]) -> bool | None:
        """Return True if grid is ON, False if OFF, None if no recent grid event."""
        # Walk events newest-first, take first grid-related one.
        # IMPORTANT: check loss keywords FIRST (since 'no ac connection' contains
        # the OK substring 'ac connection'). Also explicitly look at Status field
        # if LuxCloud provides one ('Recovered' / 'Active').
        for ev in events:
            text_blob = " ".join(str(v).lower() for v in (
                ev.get("name") or "", ev.get("type") or "",
                ev.get("code") or "", ev.get("status") or "",
            ))
            raw_status = str((ev.get("raw") or {}).get("status", "")).lower()
            full_blob = f"{text_blob} {raw_status}"

            # LOSS first
            if any(kw in full_blob for kw in _GRID_LOSS_KEYWORDS):
                # But if status says 'recovered', this is actually a closed past event,
                # not a new outage → treat as ON
                if "recovered" in full_blob or "восстанов" in full_blob:
                    ev_time = ev.get("time")
                    if ev_time and ev_time == self._last_event_time:
                        return None
                    self._last_event_time = ev_time
                    return True
                ev_time = ev.get("time")
                if ev_time and ev_time == self._last_event_time:
                    return None
                self._last_event_time = ev_time
                return False
            if any(kw in full_blob for kw in _GRID_OK_KEYWORDS):
                ev_time = ev.get("time")
                if ev_time and ev_time == self._last_event_time:
                    return None
                self._last_event_time = ev_time
                return True
        return None

    async def _sync_state_with_db(self) -> None:
        from sqlalchemy import select
        from src.db.models import PowerOutage
        async with self._memory._engine.connect() as conn:
            row = (await conn.execute(
                select(PowerOutage).where(PowerOutage.ended_at.is_(None)).limit(1)
            )).first()
        self._outage_active = row is not None

    _BATTERY_LEVELS = (
        (30, "⚠️ <b>Батарея 30%</b>\nСвета всё ещё нет. Заряди телефоны, прикинь план."),
        (15, "🟠 <b>Батарея 15%</b>\nПора собрать минимум: фонарь, термос, паверы."),
        (5,  "🔴 <b>Батарея 5%</b>\nИнвертор скоро вырубится. Доставай аварийку."),
    )

    async def _maybe_battery_alert(self, pct: float) -> None:
        for threshold, text in self._BATTERY_LEVELS:
            if pct <= threshold and threshold not in self._battery_alerts_fired:
                self._battery_alerts_fired.add(threshold)
                if self._bots and self._chat_id:
                    try:
                        await self._bots.send_message(
                            agent_id="devops", chat_id=self._chat_id, text=text,
                        )
                    except Exception:
                        log.exception("grid_watcher_battery_alert_failed", threshold=threshold)
                log.info("grid_watcher_battery_alert", threshold=threshold, pct=pct)

    async def _dtek_context(self, kind: str) -> str:
        """Вернуть строку-постскриптум к уведомлению о свете.
        kind: 'off' (свет выключили) / 'on' (вернули)."""
        try:
            from src.config import get_settings
            from src.integrations.dtek_schedule import (
                get_current_slot_status, get_next_on_time, get_next_off_window,
                format_eta_until, find_outage_reason_from_news,
                calc_power_budget,
            )
            from src.utils.time import now_kyiv
            settings_ = get_settings()
            line = int(getattr(settings_, "dtek_line", 2) or 2)
            now = now_kyiv()
            if kind == "off":
                cur = await get_current_slot_status(self._memory, now, line)
                extra_lines: list[str] = []
                planned_off = cur.get("planned_off")
                back_hm = None
                if cur.get("has_schedule"):
                    back_hm = await get_next_on_time(self._memory, now, line)
                # 1) ETA
                if planned_off and back_hm:
                    eta = format_eta_until(back_hm, now)
                    extra_lines.append(
                        f"⏳ По графику — свет вернут в <b>{back_hm}</b> ({eta})."
                    )
                elif cur.get("has_schedule") and not planned_off:
                    # В графике на сейчас света ДОЛЖНО быть, но нет — аварийное
                    extra_lines.append(
                        "💥 <b>В графике сейчас должен быть свет</b> — похоже аварийное."
                    )
                else:
                    extra_lines.append(
                        "📊 Графика ДТЭК на сегодня нет — пришли скрин «графік ДТЕК»."
                    )
                # 2) Причина (ищем в новостях, если аварийное)
                if not planned_off:
                    try:
                        reason = await find_outage_reason_from_news(
                            self._memory, now, lookback_minutes=90,
                        )
                        if reason:
                            extra_lines.append(f"📰 <b>Причина:</b> {reason}")
                        else:
                            extra_lines.append(
                                "📰 Причина пока не объявлена — проверю новости повторно позже."
                            )
                    except Exception:
                        log.exception("dtek_reason_lookup_failed")
                # 3) Power budget
                try:
                    inverter_state = None
                    from src.integrations.luxcloud import LuxCloudClient
                    lux = LuxCloudClient.from_settings(settings_)
                    if lux:
                        inverter_state = await lux.runtime()
                    minutes_until_back = None
                    if back_hm:
                        try:
                            hh, mm = back_hm.split(":")
                            target = now.replace(hour=int(hh), minute=int(mm),
                                                 second=0, microsecond=0)
                            if target <= now:
                                from datetime import timedelta as _td
                                target += _td(days=1)
                            minutes_until_back = max(1,
                                int((target - now).total_seconds() / 60))
                        except Exception:
                            minutes_until_back = None
                    if inverter_state and minutes_until_back:
                        soc = inverter_state.get("battery_pct") or inverter_state.get("soc")
                        budget = calc_power_budget(
                            battery_pct=soc,
                            minutes_until_grid=minutes_until_back,
                            battery_capacity_wh=int(getattr(settings_, "battery_capacity_wh", 5000) or 5000),
                            safe_pct_floor=int(getattr(settings_, "battery_safe_floor_pct", 20) or 20),
                        )
                        if budget:
                            extra_lines.append(
                                f"🔋 <b>Запас на батарее:</b> SOC {budget['battery_pct']}%, "
                                f"до возврата — ~<b>{budget['max_watts']} Вт</b> макс. нагрузка "
                                f"(≈{budget['usable_wh']} Вт·ч до {int(getattr(settings_, 'battery_safe_floor_pct', 20) or 20)}% floor)."
                            )
                except Exception:
                    log.exception("dtek_power_budget_failed")
                return "\n\n" + "\n".join(extra_lines)
            if kind == "on":
                window = await get_next_off_window(self._memory, now, line)
                if window:
                    eta = format_eta_until(window["start"], now)
                    return (
                        f"\n\n📊 Следующее отключение: "
                        f"<b>{window['start']} → {window['end']}</b> ({eta})."
                    )
                return "\n\n📊 До конца суток новых отключений по графику нет."
        except Exception:
            log.exception("grid_watcher_dtek_ctx_failed")
        return ""

    async def _open(self) -> None:
        from sqlalchemy import insert
        from src.db.models import PowerOutage
        from src.utils.time import iso_now, now_kyiv
        async with self._memory._engine.begin() as conn:
            await conn.execute(insert(PowerOutage).values(
                started_at=iso_now(),
                notes="Авто-детект: уведомление инвертора «нет сети»",
            ))
        self._outage_active = True
        self._battery_alerts_fired.clear()
        hm = now_kyiv().strftime("%H:%M")
        ctx = await self._dtek_context("off")
        if self._bots and self._chat_id:
            try:
                await self._bots.send_message(
                    agent_id="devops", chat_id=self._chat_id,
                    text=f"⚡ <b>Света нет</b> ({hm})\nИнвертор сообщил об отключении сети.{ctx}",
                )
            except Exception:
                log.exception("grid_watcher_open_push_failed")
        if self._automation:
            try:
                await self._automation.trigger_power_outage(active=True)
            except Exception:
                log.exception("grid_watcher_open_automation_failed")
        # Send first runtime estimate ~30s later (after a stable load reading)
        self._last_runtime_push = None
        log.info("grid_watcher_outage_opened")

    async def _close(self) -> None:
        from sqlalchemy import select, update as sql_update
        from src.db.models import PowerOutage
        from src.utils.time import iso_now, now_kyiv
        async with self._memory._engine.begin() as conn:
            last = (await conn.execute(
                select(PowerOutage).where(PowerOutage.ended_at.is_(None))
                .order_by(PowerOutage.id.desc()).limit(1)
            )).first()
            duration_min = 0
            if last:
                try:
                    started = datetime.fromisoformat(last.started_at)
                    duration_min = int((now_kyiv() - started).total_seconds() / 60)
                except Exception:
                    duration_min = 0
                await conn.execute(
                    sql_update(PowerOutage).where(PowerOutage.id == last.id).values(
                        ended_at=iso_now(), duration_min=duration_min,
                    )
                )
        self._outage_active = False
        self._battery_alerts_fired.clear()
        hm = now_kyiv().strftime("%H:%M")
        ctx = await self._dtek_context("on")
        dur_txt = f" (пауза {duration_min} мин)" if duration_min else ""
        if self._bots and self._chat_id:
            try:
                await self._bots.send_message(
                    agent_id="devops", chat_id=self._chat_id,
                    text=f"✅ <b>Свет дали</b> ({hm}){dur_txt}\nСеть восстановлена.{ctx}",
                )
            except Exception:
                log.exception("grid_watcher_close_push_failed")
        if self._automation:
            try:
                await self._automation.trigger_power_outage(active=False)
            except Exception:
                log.exception("grid_watcher_close_automation_failed")
        log.info("grid_watcher_outage_closed")


def register_grid_watcher_job(scheduler, watcher: GridWatcher) -> None:
    # 30-second tick (was 60). Power events are tracked closer to real
    # time, dashboard и Prорабaб видит обновления заметно быстрее.
    scheduler.add_job(
        watcher.tick, "interval", seconds=30,
        id="grid_watcher", replace_existing=True,
    )
    log.info("grid_watcher_registered")
