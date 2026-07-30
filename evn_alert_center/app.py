"""NiceGUI entry point for the EVN OT Alert Center."""
from __future__ import annotations

import os
from pathlib import Path

from evn_alert_center.compat import patch_python314
patch_python314()

from nicegui import app, ui

from evn_alert_center.models import EventSource
from evn_alert_center.services import EventService
from evn_alert_center.ui.components import app_header, event_detail_panel, filter_sidebar, install_theme, kpi_card

service = EventService(use_mock=os.environ.get("EVN_ALERT_USE_MOCK", "1") != "0")

FILTERS = {
    "query": "",
    "source": "All",
    "severity": "All",
    "ack": "All",
    "event_type": "All",
    "time_range": "All",
    "auto_scroll": True,
    "active_only": False,
    "tab": "All",
}

COLUMNS = [
    {"name": "time", "label": "Time", "field": "time", "align": "left", "sortable": True},
    {"name": "source", "label": "Source", "field": "source", "align": "left"},
    {"name": "severity", "label": "Severity", "field": "severity", "align": "left"},
    {"name": "region", "label": "Region", "field": "region", "align": "left"},
    {"name": "target", "label": "Site / Node / ROI", "field": "target", "align": "left"},
    {"name": "event_type", "label": "Event Type", "field": "event_type", "align": "left"},
    {"name": "message", "label": "Message", "field": "message", "align": "left"},
    {"name": "ack_status", "label": "ACK Status", "field": "ack_status", "align": "left"},
    {"name": "action", "label": "Action", "field": "action", "align": "center"},
]


def current_events():
    return service.get_filtered(FILTERS)


def selected_event():
    return next((e for e in service.events if e.id == service.selected_event_id), None)


@ui.page("/")
def dashboard_page():
    install_theme()
    table_holder = {"table": None}
    detail_holder = {"drawer": None}
    kpi_holder = {"row": None}
    empty_holder = {"box": None}

    def refresh():
        events = current_events()
        rows = [e.to_row() for e in events]
        if table_holder["table"]:
            table_holder["table"].rows = rows
            table_holder["table"].update()
        if empty_holder["box"]:
            empty_holder["box"].set_visibility(not rows)
        rebuild_kpis()
        rebuild_detail()

    def rebuild_kpis():
        if kpi_holder["row"]:
            kpi_holder["row"].clear()
            with kpi_holder["row"]:
                data = service.kpis()
                for label, key, color in [
                    ("Total Active", "active", "#3B82F6"), ("Unacknowledged", "unacked", "#EF4444"),
                    ("SolarWinds", "solarwinds", "#38BDF8"), ("Vision SDH/ROI", "vision", "#10B981"),
                    ("Node Down", "node_down", "#EF4444"), ("Interface Down", "interface_down", "#F59E0B"),
                    ("Restored", "restored", "#10B981"), ("Critical/Major", "critical_major", "#EAB308"),
                ]:
                    with ui.element("div").classes("col"):
                        kpi_card(label, data[key], color)

    def rebuild_detail():
        if detail_holder["drawer"]:
            detail_holder["drawer"].delete()
        detail_holder["drawer"] = event_detail_panel(selected_event(), service, refresh)

    def on_toggle():
        service.stop() if service.monitoring else service.start()
        refresh()

    def on_row_click(e):
        row = e.args[1] if isinstance(e.args, list) and len(e.args) > 1 else e.args
        service.selected_event_id = row.get("id", "") if isinstance(row, dict) else ""
        rebuild_detail()

    def ack_visible():
        service.ack_all([e.id for e in current_events()])
        refresh()

    def export_visible():
        path = service.export_csv(current_events())
        ui.notify(f"Exported CSV: {path}", type="positive")

    def clear_visible():
        service.clear_displayed([e.id for e in current_events()])
        refresh()

    def generate(source: EventSource | None = None, scenario: str | None = None):
        service.add_event(service.generate_mock_event(source, scenario=scenario))
        refresh()

    with ui.column().classes("evn-shell w-full p-5 gap-4"):
        app_header(service, on_toggle, refresh, service._audio.kill_switch)
        with ui.row().classes("w-full gap-3") as kpi_row:
            kpi_holder["row"] = kpi_row
        with ui.row().classes("w-full gap-4 items-start no-wrap"):
            filter_sidebar(FILTERS, refresh)
            with ui.column().classes("grow gap-3"):
                with ui.card().classes("glass-card w-full p-3"):
                    with ui.row().classes("items-center justify-between w-full"):
                        tabs = ui.tabs(value="All").classes("text-slate-200")
                        with tabs:
                            for name in ["All", "Unacknowledged", "SolarWinds", "Vision SDH", "Node Down", "Interface Down", "Restored"]:
                                ui.tab(name)
                        with ui.row().classes("gap-2"):
                            ui.button("Acknowledge selected", icon="done", on_click=lambda: (service.ack_event(service.selected_event_id), refresh())).props("outline dense")
                            ui.button("Acknowledge all", icon="done_all", on_click=ack_visible).props("outline dense")
                            ui.button("Clear displayed", icon="delete_sweep", on_click=clear_visible).props("outline dense")
                            ui.button("Export CSV", icon="download", on_click=export_visible).props("outline dense")
                            ui.button("Pause live" if not service.live_paused else "Resume live", icon="pause", on_click=lambda: setattr(service, "live_paused", not service.live_paused)).props("outline dense")
                    tabs.on_value_change(lambda e: (FILTERS.update(tab=e.value), refresh()))
                with ui.card().classes("glass-card w-full p-0 event-table"):
                    empty_holder["box"] = ui.column().classes("items-center justify-center w-full p-12 text-center")
                    with empty_holder["box"]:
                        ui.icon("check_circle", size="54px", color="#10B981")
                        ui.label("Không có sự kiện đang hoạt động").classes("text-xl font-bold")
                        ui.label("Hệ thống đang giám sát bình thường").classes("text-slate-400")
                        ui.label(f"Lần cập nhật cuối: {service.last_update:%H:%M:%S}").classes("text-xs text-slate-500")
                    table_holder["table"] = ui.table(columns=COLUMNS, rows=[], row_key="id", pagination={"rowsPerPage": 18}).classes("w-full")
                    table_holder["table"].on("rowClick", on_row_click)
                    table_holder["table"].add_slot("body-cell-source", """
                        <q-td :props="props"><span :class="'badge ' + {'SolarWinds':'src-solarwinds','Vision SDH':'src-vision','System':'src-system','Test':'src-test','Manual':'src-manual'}[props.value]">{{ props.value }}</span></q-td>
                    """)
                    table_holder["table"].add_slot("body-cell-severity", """
                        <q-td :props="props"><span :class="'badge ' + {'Critical':'sev-critical','Major':'sev-major','Minor':'sev-warning','Warning':'sev-warning','Info':'sev-info','Restored':'sev-restored','Unknown':'sev-unknown'}[props.value]">{{ props.value }}</span></q-td>
                    """)
                    table_holder["table"].add_slot("body-cell-action", """
                        <q-td :props="props"><q-btn dense flat color="primary" :label="props.value" @click.stop="$parent.$emit('ack-row', props.row.id)" /></q-td>
                    """)
                    table_holder["table"].on("ack-row", lambda e: (service.ack_event(e.args), refresh()))
                with ui.row().classes("gap-2"):
                    ui.button("Neighbor Down", on_click=lambda: generate(EventSource.SOLARWINDS, "neighbor")).props("outline")
                    ui.button("Interface Down", on_click=lambda: generate(EventSource.SOLARWINDS, "interface_down")).props("outline")
                    ui.button("Interface Up", on_click=lambda: generate(EventSource.SOLARWINDS, "interface_up")).props("outline")
                    ui.button("Node Down", on_click=lambda: generate(EventSource.SOLARWINDS, "node_down")).props("outline")
                    ui.button("Node Up", on_click=lambda: generate(EventSource.SOLARWINDS, "node_up")).props("outline")
                    ui.button("SDH Down", on_click=lambda: generate(EventSource.VISION, "sdh_down")).props("outline")
                    ui.button("SDH Stuck", on_click=lambda: generate(EventSource.VISION, "sdh_stuck")).props("outline")
    rebuild_kpis()
    refresh()
    ui.timer(5.0, lambda: None if service.live_paused else refresh())


@ui.page("/vision")
def vision_page():
    install_theme()
    with page_frame("Vision SDH / ROI", "Live preview, ROI calibration, detection status and recent Vision events"):
        with ui.row().classes("w-full gap-4"):
            with ui.card().classes("glass-card grow p-5"):
                ui.label("Live SDH Preview").classes("text-xl font-bold")
                ui.html('<div style="height:460px;border:1px dashed #263244;border-radius:18px;display:grid;place-items:center;color:#94A3B8;background:#0B0F14">Vision preview appears here after ROI binding</div>')
                ui.button("Bind / Configure ROI", icon="crop_free").props("unelevated")
            recent_event_card("Recent Vision SDH events", [e for e in service.events if e.source == EventSource.VISION])


@ui.page("/solarwinds")
def solarwinds_page():
    install_theme()
    with page_frame("SolarWinds Source", "API/browser scraper configuration and latest sync status"):
        with ui.card().classes("glass-card w-full p-5"):
            ui.input("API endpoint", value=os.environ.get("SOLARWINDS_URL", "https://172.31.1.14")).props("outlined").classes("w-full")
            ui.number("Scan interval", value=int(os.environ.get("POLL_INTERVAL_SECONDS", "30"))).props("outlined")
            ui.label(f"Connection status: {service.status_text}").classes("text-slate-300")
            ui.label(f"Latest sync: {service.last_update:%d/%m/%Y %H:%M:%S}").classes("text-slate-400")
            with ui.row():
                ui.button("Test connection", icon="lan").props("outline")
                ui.button("Save and sync", icon="sync").props("unelevated")
        recent_event_card("Recent SolarWinds events", [e for e in service.events if e.source == EventSource.SOLARWINDS])


@ui.page("/settings")
def settings_page():
    install_theme()
    with page_frame("Settings", "Modern configuration area for audio, Vision, filters, tests and logs"):
        with ui.tabs().classes("text-slate-200") as tabs:
            for name in ["SolarWinds", "Audio alerts", "Vision SDH detection", "Filters", "Test tools", "System logs"]:
                ui.tab(name)
        with ui.tab_panels(tabs, value="SolarWinds").classes("w-full bg-transparent"):
            with ui.tab_panel("SolarWinds"):
                settings_card("SolarWinds", ["API endpoint", "Scan interval", "Connection status", "Test connection", "Save and sync configuration"])
            with ui.tab_panel("Audio alerts"):
                audio_settings()
            with ui.tab_panel("Vision SDH detection"):
                settings_card("Vision Detection", ["Scan interval", "Image processing mode", "Thresholds", "Detection sensitivity", "Consecutive frame count", "Dangling/falling alarm toggle", "ROI configuration entry points"])
            with ui.tab_panel("Filters"):
                settings_card("Filter Rules", ["Whitelist stations", "Blacklist stations", "Blocked keywords", "Source-specific filtering rules"])
            with ui.tab_panel("Test tools"):
                test_tools()
            with ui.tab_panel("System logs"):
                system_logs()


def page_frame(title: str, subtitle: str):
    with ui.column().classes("evn-shell w-full p-5 gap-4"):
        app_header(service, lambda: service.stop() if service.monitoring else service.start(), lambda: None, service._audio.kill_switch)
        ui.button("Back to dashboard", icon="arrow_back", on_click=lambda: ui.navigate.to("/")).props("flat")
        with ui.card().classes("glass-card w-full p-5"):
            ui.label(title).classes("text-3xl font-black")
            ui.label(subtitle).classes("text-slate-400")
            yield


def recent_event_card(title: str, events):
    with ui.card().classes("glass-card w-[430px] p-5"):
        ui.label(title).classes("text-xl font-bold")
        for event in events[:8]:
            with ui.row().classes("items-center justify-between w-full border-b border-slate-800 py-2"):
                ui.label(event.target).classes("font-semibold")
                ui.label(event.severity.value).classes("text-xs text-slate-400")


def settings_card(title: str, rows: list[str]):
    with ui.card().classes("glass-card w-full p-5"):
        ui.label(title).classes("text-xl font-bold")
        for row in rows:
            ui.input(row).props("outlined dense").classes("w-full")


def audio_settings():
    with ui.card().classes("glass-card w-full p-5"):
        ui.label("Audio Control Card").classes("text-xl font-bold")
        ui.slider(min=0, max=100, value=80).props("label-always label-color=primary")
        ui.switch("TTS toggle", value=True)
        ui.slider(min=80, max=350, value=165).props("label-always")
        for label in ["Test gong", "Test bell", "Test beep", "Mute all", "Unmute all"]:
            ui.button(label).props("outline").classes("mr-2")


def test_tools():
    with ui.card().classes("glass-card w-full p-5"):
        for label, source, scenario in [
            ("Neighbor Down", EventSource.SOLARWINDS, "neighbor"),
            ("Interface Down", EventSource.SOLARWINDS, "interface_down"),
            ("Interface Up", EventSource.SOLARWINDS, "interface_up"),
            ("Node Down", EventSource.SOLARWINDS, "node_down"),
            ("Node Up", EventSource.SOLARWINDS, "node_up"),
            ("SDH Down", EventSource.VISION, "sdh_down"),
            ("SDH Stuck", EventSource.VISION, "sdh_stuck"),
            ("Emergency", EventSource.MANUAL, None),
        ]:
            ui.button(label, on_click=lambda s=source, c=scenario: service.add_event(service.generate_mock_event(s, scenario=c))).props("outline").classes("mr-2")


def system_logs():
    with ui.card().classes("glass-card w-full p-5"):
        ui.input("Search logs").props("outlined dense").classes("w-full")
        ui.select(["All", "Info", "Warning", "Error"], value="All", label="Level").props("outlined dense")
        ui.table(columns=[{"name":"time","label":"Time","field":"time"},{"name":"level","label":"Level","field":"level"},{"name":"message","label":"Message","field":"message"}], rows=service.system_logs).classes("w-full")


@app.on_shutdown
def shutdown():
    service.stop()


if __name__ in {"__main__", "__mp_main__"}:
    ui.run(title="EVN OT Alert Center", host="127.0.0.1", port=8080, reload=False, dark=True)



