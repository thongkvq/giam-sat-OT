# EVN OT Alert Center (NiceGUI)

Modern event-log-first NOC dashboard for GIAMSAT_OT_2.0.

## Migration plan

- Keep the existing CustomTkinter app (`scada_local_monitor.py`, `ui_dashboard.py`) as legacy fallback during migration.
- Use `evn_alert_center/services.py` as the backend adapter layer for existing modules:
  - `scraper/solarwinds_scraper.py` for SolarWinds events.
  - `scraper/vision_monitor.py` for Vision SDH / ROI alarms.
  - `alerts/audio_alert.py` for alarm sound, mute, and TTS controls.
  - `filters/event_filter.py` for station and keyword filtering.
  - `storage/incident_logger.py` for CSV incident persistence.
- Use `evn_alert_center/models.py` as the unified event model so all sources flow into one realtime event log.
- Keep Vision SDH and SolarWinds as separate modules/pages; the dashboard remains event-log-first.
- Later persistence, WebSocket fanout, or database storage can be added behind `EventService` without changing UI components.

## Run

```powershell
pip install -r deployment_kit/requirements.txt
python evn_alert_center.py
```

Open: http://127.0.0.1:8080

By default the dashboard starts with mock/demo events. To connect real backends where configured:

```powershell
$env:EVN_ALERT_USE_MOCK="0"
python evn_alert_center.py
```

## New structure

- `evn_alert_center.py` - convenience launcher.
- `evn_alert_center/app.py` - NiceGUI routes and dashboard composition.
- `evn_alert_center/models.py` - unified event model.
- `evn_alert_center/services.py` - backend adapter and event store.
- `evn_alert_center/ui/components.py` - reusable UI components and dark dashboard theme.
- `evn_alert_center/migration_plan.py` - architecture notes.
