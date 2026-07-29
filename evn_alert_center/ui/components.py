"""Reusable NiceGUI components for the EVN OT Alert Center."""
from __future__ import annotations

from typing import Callable

from nicegui import ui

from evn_alert_center.models import EventSource, Severity, UnifiedEvent


SEVERITY_CLASS = {
    "Critical": "sev-critical",
    "Major": "sev-major",
    "Minor": "sev-warning",
    "Warning": "sev-warning",
    "Info": "sev-info",
    "Restored": "sev-restored",
    "Unknown": "sev-unknown",
}
SOURCE_CLASS = {
    "SolarWinds": "src-solarwinds",
    "Vision SDH": "src-vision",
    "System": "src-system",
    "Test": "src-test",
    "Manual": "src-manual",
}


DASHBOARD_CSS = """
:root {
  --bg: #0B0F14; --card: #151A22; --panel: #1B2230; --border: #263244;
  --text: #E5E7EB; --muted: #94A3B8; --blue: #3B82F6; --green: #10B981;
  --red: #EF4444; --orange: #F59E0B; --yellow: #EAB308; --info: #38BDF8; --gray: #64748B;
}
body { background: radial-gradient(circle at top left, rgba(59,130,246,.12), transparent 36%), var(--bg); color: var(--text); }
.q-page { background: transparent; }
.evn-shell { min-height: 100vh; color: var(--text); font-family: 'Segoe UI Variable', 'Aptos', sans-serif; }
.glass-card { background: rgba(21,26,34,.92); border: 1px solid var(--border); border-radius: 18px; box-shadow: 0 18px 50px rgba(0,0,0,.24); }
.panel { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; }
.kpi { padding: 14px; min-height: 92px; }
.kpi .value { font-size: 28px; font-weight: 800; letter-spacing: -.03em; }
.kpi .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .08em; }
.badge { border-radius: 999px; padding: 3px 9px; font-size: 11px; font-weight: 800; border: 1px solid rgba(255,255,255,.12); }
.sev-critical { background: rgba(239,68,68,.16); color: #fecaca; border-color: rgba(239,68,68,.38); }
.sev-major { background: rgba(245,158,11,.16); color: #fde68a; border-color: rgba(245,158,11,.38); }
.sev-warning { background: rgba(234,179,8,.13); color: #fef08a; border-color: rgba(234,179,8,.35); }
.sev-info { background: rgba(56,189,248,.15); color: #bae6fd; border-color: rgba(56,189,248,.35); }
.sev-restored { background: rgba(16,185,129,.15); color: #bbf7d0; border-color: rgba(16,185,129,.35); }
.sev-unknown { background: rgba(100,116,139,.18); color: #cbd5e1; border-color: rgba(100,116,139,.38); }
.src-solarwinds { background: rgba(59,130,246,.15); color: #bfdbfe; }
.src-vision { background: rgba(16,185,129,.15); color: #a7f3d0; }
.src-system { background: rgba(148,163,184,.14); color: #e2e8f0; }
.src-test { background: rgba(234,179,8,.15); color: #fef08a; }
.src-manual { background: rgba(239,68,68,.16); color: #fecaca; }
.event-table .q-table { background: transparent; color: var(--text); }
.event-table thead tr { position: sticky; top: 0; z-index: 2; background: #111827; }
.event-table th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .08em; }
.event-table td { border-color: rgba(38,50,68,.7); font-size: 12px; }
.event-table tbody tr:hover { background: rgba(59,130,246,.10); }
.unacked-row { background: rgba(239,68,68,.055); }
.new-row { animation: pulseNew 2.5s ease-out 2; }
@keyframes pulseNew { 0% { box-shadow: inset 3px 0 #38BDF8; } 100% { box-shadow: inset 3px 0 transparent; } }
.q-field__control, .q-field__native, .q-field__label { color: var(--text) !important; }
.q-field--outlined .q-field__control:before { border-color: var(--border) !important; }
"""


def install_theme() -> None:
    ui.add_head_html(f"<style>{DASHBOARD_CSS}</style>")


def badge(text: str, css_class: str) -> None:
    ui.html(f'<span class="badge {css_class}">{text}</span>')


def severity_badge(value: str) -> None:
    badge(value, SEVERITY_CLASS.get(value, "sev-unknown"))


def source_badge(value: str) -> None:
    badge(value, SOURCE_CLASS.get(value, "src-system"))


def status_pill(online: bool, text: str) -> None:
    color = "#10B981" if online else "#64748B"
    ui.html(f'<span class="badge" style="background:{color}22;color:{color};border-color:{color}66">● {text}</span>')


def kpi_card(label: str, value: int, accent: str = "#3B82F6") -> None:
    with ui.card().classes("glass-card kpi w-full"):
        ui.label(str(value)).classes("value").style(f"color:{accent}")
        ui.label(label).classes("label")


def app_header(service, on_toggle: Callable, on_refresh: Callable, on_mute: Callable) -> None:
    with ui.row().classes("items-center justify-between w-full glass-card px-5 py-4"):
        with ui.row().classes("items-center gap-4"):
            ui.icon("monitor_heart", size="32px", color="#38BDF8")
            with ui.column().classes("gap-0"):
                ui.label("EVN OT Alert Center").classes("text-2xl font-black tracking-tight")
                ui.label("Event-log-first NOC Dashboard").classes("text-xs text-slate-400")
            status_pill(service.monitoring, service.status_text)
            ui.label(f"Last update: {service.last_update:%H:%M:%S}").classes("text-xs text-slate-400")
        with ui.row().classes("items-center gap-2"):
            ui.button("Stop monitoring" if service.monitoring else "Start monitoring", icon="play_arrow" if not service.monitoring else "stop", on_click=on_toggle).props("unelevated")
            ui.button("Refresh", icon="refresh", on_click=on_refresh).props("outline")
            ui.button("Tắt chuông", icon="volume_off", on_click=on_mute).props("outline color=negative")


def filter_sidebar(state: dict, on_change: Callable) -> None:
    with ui.card().classes("glass-card w-72 p-4 gap-3"):
        ui.label("Event Filters").classes("text-lg font-bold")
        ui.input("Search site / node / ROI / message", value=state["query"], on_change=lambda e: _set(state, "query", e.value, on_change)).props("outlined dense clearable").classes("w-full")
        ui.select(["All"] + [s.value for s in EventSource], label="Source", value=state["source"], on_change=lambda e: _set(state, "source", e.value, on_change)).props("outlined dense").classes("w-full")
        ui.select(["All"] + [s.value for s in Severity], label="Severity", value=state["severity"], on_change=lambda e: _set(state, "severity", e.value, on_change)).props("outlined dense").classes("w-full")
        ui.select(["All", "Unacknowledged", "Acknowledged"], label="ACK status", value=state["ack"], on_change=lambda e: _set(state, "ack", e.value, on_change)).props("outlined dense").classes("w-full")
        ui.select(["All", "NODE_DOWN", "INTERFACE_DOWN", "NODE_UP", "SDH_DOWN", "SDH_STUCK", "SYSTEM_STATUS", "MANUAL_EMERGENCY"], label="Event type", value=state["event_type"], on_change=lambda e: _set(state, "event_type", e.value, on_change)).props("outlined dense").classes("w-full")
        ui.select(["15m", "1h", "6h", "24h", "All"], label="Time range", value=state["time_range"], on_change=lambda e: _set(state, "time_range", e.value, on_change)).props("outlined dense").classes("w-full")
        ui.switch("Auto-scroll event log", value=state["auto_scroll"], on_change=lambda e: _set(state, "auto_scroll", e.value, on_change))
        ui.switch("Show only active events", value=state["active_only"], on_change=lambda e: _set(state, "active_only", e.value, on_change))
        ui.button("Clear filters", icon="filter_alt_off", on_click=lambda: _clear_filters(state, on_change)).props("outline").classes("w-full")


def _set(state: dict, key: str, value, on_change: Callable) -> None:
    state[key] = value
    on_change()


def _clear_filters(state: dict, on_change: Callable) -> None:
    state.update(query="", source="All", severity="All", ack="All", event_type="All", time_range="All", active_only=False)
    on_change()


def event_detail_panel(event: UnifiedEvent | None, service, refresh: Callable) -> None:
    with ui.card().classes("glass-card w-[420px] p-0 min-h-[680px]") as panel:
        if not event:
            ui.label("Select an event to inspect details").classes("text-slate-400 p-4")
            return panel
        with ui.column().classes("p-5 gap-4 w-full"):
            with ui.row().classes("items-center gap-2"):
                severity_badge(event.severity.value)
                source_badge(event.source.value)
            ui.label(event.message).classes("text-xl font-bold leading-tight")
            ui.separator()
            for label, value in [("Time", event.timestamp.strftime("%d/%m/%Y %H:%M:%S")), ("Region", event.region), ("Site/Node", event.target), ("ROI", event.roi or "-"), ("Type", event.event_type), ("Status", event.status), ("ACK", event.ack_status.value)]:
                with ui.row().classes("justify-between w-full text-sm"):
                    ui.label(label).classes("text-slate-400")
                    ui.label(value).classes("font-semibold")
            if event.source == EventSource.VISION:
                with ui.card().classes("panel w-full p-4"):
                    ui.label("Vision SDH Preview").classes("font-bold")
                    if event.snapshot_path:
                        ui.image(event.snapshot_path).classes("rounded-lg")
                    else:
                        ui.html('<div style="height:150px;border:1px dashed #263244;border-radius:12px;display:grid;place-items:center;color:#94A3B8">No snapshot attached</div>')
                    ui.button("Open Vision page", icon="image_search", on_click=lambda: ui.navigate.to("/vision")).props("outline")
            if event.source == EventSource.SOLARWINDS:
                ui.button("Open SolarWinds page", icon="open_in_new", on_click=lambda: ui.navigate.to("/solarwinds")).props("outline")
            note = ui.textarea("Operator note", value=event.note).props("outlined autogrow").classes("w-full")
            with ui.row().classes("gap-2"):
                ui.button("ACK event", icon="done", on_click=lambda: (service.ack_event(event.id), refresh())).props("unelevated color=positive")
                ui.button("Save note", icon="save", on_click=lambda: setattr(event, "note", note.value)).props("outline")
                ui.button("Mute related", icon="volume_off", on_click=service._audio.kill_switch).props("outline color=warning")
        return panel


