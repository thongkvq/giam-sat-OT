"""Migration notes for the NiceGUI rewrite.

Current state:
- scada_local_monitor.py and ui_dashboard.py own the old CustomTkinter shell.
- scraper/solarwinds_scraper.py, scraper/vision_monitor.py, alerts/audio_alert.py,
  filters/event_filter.py and storage/incident_logger.py are reusable backend modules.

Target structure:
- evn_alert_center/models.py: unified event model for SolarWinds, Vision, System, Test and Manual events.
- evn_alert_center/services.py: adapter layer that normalizes backend callbacks into one event store.
- evn_alert_center/ui/components.py: reusable NiceGUI dashboard components.
- evn_alert_center/app.py: event-log-first browser dashboard and module pages.

Migration plan:
1. Run the new NiceGUI shell in parallel with the legacy Tkinter executable.
2. Keep backend modules untouched; connect them through EventService callbacks.
3. Move credentials/security handling into service startup, not UI widgets.
4. Replace legacy ROI-first layout with the event-log-first NOC dashboard.
5. Add persistence/WebSocket/database later behind EventService without changing UI components.
"""
