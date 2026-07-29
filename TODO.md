# SCADA Local Monitor - Project TODO & Status

## 🚀 Recent Accomplishments (v2.0 Hardened)
- [x] **Multi-Monitor ROI Selection**: Refactored overlay system to support multi-monitor setups with DPI awareness. Sync mouse events across all physical screens.
- [x] **Performance Optimization**:
    - [x] **Vision AI**: Migrated `_analyze_simple` to `numpy` (CPU usage reduced by >90%).
    - [x] **SSD Protection**: Conditional logging (debug images only on incident).
- [x] **UI/UX Hardening**:
    - [x] **Non-blocking TTS**: Restarting Voice TTS no longer freezes the UI thread.
    - [x] **UTF-8 Support**: Persistent terminal encoding fix for Windows console logs.
- [x] **Offline Deployment**:
    - [x] **EXE Build**: Successfully bundled with PyInstaller 6.x in Portable Directory mode.
    - [x] **Zero Dependencies**: Configured Playwright to use system Edge (No 150MB overhead).

## 🛠️ Maintenance & Optimization (Future)
- [ ] **Adaptive Thresholding**: Implement auto-brightness adjustment for Vision Monitor to handle different VNC screen brightness.
- [ ] **Remote Incident Logger**: Add support for sending incidents to a centralized SQL or Webhooks endpoint.
- [ ] **Auto-Cleanup**: Script to archive/delete logs and incident images older than 30 days.
- [ ] **Theme Customization**: Allow user to switch between "Midnight Blue" and "Classic Dark" themes from UI.
- [ ] **Power Management**: Prevent Windows from sleeping while monitoring is active.

## 📦 Technical Environment (For Devs)
- **Runtime**: Python 3.11/3.14 (Venv recommended)
- **GUI**: CustomTkinter
- **Vision**: OpenCV + NumPy + MSS
- **Scraper**: Playwright (System Edge Channel)
- **Audio**: winsound (WAV) + MCI (MP3) + pyttsx3 (SAPI5)
- **Build**: PyInstaller 6.x

---
*Last updated: 2026-04-18*
