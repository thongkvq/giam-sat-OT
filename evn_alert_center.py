"""Convenience launcher for the NiceGUI EVN OT Alert Center."""
from evn_alert_center.compat import patch_python314

patch_python314()

from evn_alert_center.app import ui

if __name__ == "__main__":
    ui.run(title="EVN OT Alert Center", host="127.0.0.1", port=int(os.environ.get("EVN_ALERT_PORT", "8080")), reload=False, dark=True)

