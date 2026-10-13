"""
scada_local_monitor.py
=======================
Entry point ĐỘC LẬP HOÀN TOÀN cho SCADA Local Monitor.
"""

import sys
import os
import tkinter as tk
import traceback
from datetime import datetime
from app_version import APP_DISPLAY_VERSION, APP_NAME, APP_VERSION

# Đảm bảo terminal hiển thị tiếng Việt chính xác (UTF-8)
try:
    if sys.stdout.encoding.lower() != 'utf-8':
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')
except Exception:
    pass

# Đảm bảo import từ thư mục hiện tại
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

# ─── Cấu hình Playwright (Offline & Portable) ───
if getattr(sys, 'frozen', False):
    # Nếu chạy từ EXE, ưu tiên dùng folder browsers đi kèm
    _EXE_DIR = os.path.dirname(sys.executable)
    _LOCAL_BROWSERS = os.path.join(_EXE_DIR, "playwright_browsers")
    if os.path.exists(_LOCAL_BROWSERS):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _LOCAL_BROWSERS
        print(f"[SCADA] 🌐 Sử dụng Playwright Browsers tại: {_LOCAL_BROWSERS}")
    else:
        # Nếu không có, thử tìm trong folder _internal của PyInstaller (nếu bundle kiểu --onedir)
        _INTERNAL_BROWSERS = os.path.join(_EXE_DIR, "_internal", "playwright_browsers")
        if os.path.exists(_INTERNAL_BROWSERS):
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _INTERNAL_BROWSERS
            print(f"[SCADA] 🌐 Sử dụng Playwright Browsers (internal): {_INTERNAL_BROWSERS}")
else:
    # Nếu chạy script, thử dùng folder cục bộ nếu có
    _LOCAL_BROWSERS = os.path.join(_THIS_DIR, "playwright_browsers")
    if os.path.exists(_LOCAL_BROWSERS):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _LOCAL_BROWSERS
        print(f"[SCADA] 🌐 Sử dụng Playwright Browsers cục bộ: {_LOCAL_BROWSERS}")

# ──────────────────────── IMPORTS ──────────────────────────
import ctypes
try:
    # Ép buộc Windows cung cấp Pixel thật (Real Pixels) thay vì Tọa độ thu phóng (DPI Virtualization)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

try:
    import customtkinter as ctk
    from ui_style import Style
    from ui_dashboard import UIScadaMonitor
except ImportError as e:
    print(f"Lỗi import: {e}")
    ctk = None

def main():
    if "--version" in sys.argv or "-v" in sys.argv:
        print(f"{APP_NAME} {APP_VERSION}")
        return

    if "--selfcheck" in sys.argv:
        import selfcheck
        sys.exit(selfcheck.run())

    # 1. Khởi tạo Bảo mật (Master Password)
    try:
        import security.config_crypto as crypto
        exe_dir = os.path.dirname(sys.executable) if hasattr(sys, 'frozen') else _THIS_DIR

        # Nếu chưa có Master Password (Lần đầu chạy)
        if not crypto.is_initialized():
            # Nếu có file .env plaintext -> Yêu cầu thiết lập pass để mã hóa
            plain_env = os.path.join(exe_dir, ".env")
            if os.path.exists(plain_env):
                print("[SCADA] 🔐 Phát hiện .env mới. Cần thiết lập Mật khẩu chủ để bảo vệ...")
                # Trong môi trường GUI, ta sẽ hiển thị Dialog sau khi CTK khởi tạo
                # Hoặc dùng temporary dialog ở đây.
                # Để đơn giản và chắc chắn, ta sẽ để UI ScadaApp xử lý việc check này khi init.
                pass
        
        # Load các cấu hình KHÔNG nhạy cảm (PUBLIC) nếu có .env.enc
        # Credentials nhạy cảm sẽ chỉ được giải mã khi nhấn "Bắt đầu giám sát"
        if os.path.exists(os.path.join(exe_dir, ".env.enc")):
            # Đọc file .env.enc như text để lấy các field không mã hóa
            with open(os.path.join(exe_dir, ".env.enc"), "r", encoding="utf-8") as f:
                for line in f:
                    if "=" in line and not line.strip().startswith("#"):
                        k, _, v = line.partition("=")
                        k, v = k.strip(), v.strip()
                        if not v.startswith("ENC:"):
                            os.environ[k] = v
            print("[SCADA] 📖 Đã nạp cấu hình công khai (URL, Interval).")

    except Exception as e:
        print(f"[SCADA] Lỗi nạp bảo mật: {e}")

    # 2. Kiểm tra dependencies
    missing = []
    try:
        import playwright
    except ImportError:
        missing.append("playwright")
    
    if not ctk:
        missing.append("customtkinter")

    if missing:
        show_error_popup(f"Thiếu thành phần hệ thống:\n1. {', '.join(missing)}\n\nLưu ý: Ứng dụng cần Microsoft Edge hoặc Chrome để chạy. Nếu máy offline không có mạng, hãy đảm bảo Windows đã được cài Microsoft Edge.")
        return


    # 3. Chạy ứng dụng
    try:
        Style.load_custom_fonts()
        
        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("blue")

        app = ScadaApp()
        app.mainloop()
    except Exception as e:
        show_error_popup(f"Lỗi khởi động: {e}\n\n{traceback.format_exc()}")

def show_error_popup(msg):
    root = tk.Tk()
    root.withdraw()
    from tkinter import messagebox
    messagebox.showerror("Lỗi SCADA Monitor", msg)
    root.destroy()

class ScadaApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"Giám sát mạng OT - ĐIỀU HÀNH CƠ SỞ - EVN SPC - {APP_DISPLAY_VERSION}")
        self.geometry("1200x800")
        self.minsize(1000, 700)
        
        # Setup Icon - Sử dụng get_resource_path để tìm icon trong gói bundle
        ico_path = Style.get_resource_path("unnamed.ico")
        if os.path.exists(ico_path):
            try:
                self.iconbitmap(ico_path)
            except:
                pass

        # Dashboard chính sẽ đảm nhận toàn bộ giao diện (bao gồm cả Topbar)
        self.dashboard = UIScadaMonitor(self)
        self.dashboard.pack(fill="both", expand=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        
        # 4. Kiểm tra Master Password lần đầu chạy (ATTT)
        self.after(500, self._check_first_run_security)

    def _check_first_run_security(self):
        import security.config_crypto as crypto
        from ui_dashboard import MasterPasswordDialog
        from tkinter import messagebox

        if not crypto.is_initialized():
            msg = ("Chào mừng! Đây là lần đầu bạn chạy ứng dụng.\n\n"
                   "Để bảo vệ tài khoản SolarWinds, vui lòng thiết lập Mật khẩu chủ (Master Password).\n"
                   "Mật khẩu này sẽ dùng để mở khóa ứng dụng mỗi khi bạn nhấn 'Bắt đầu giám sát'.")
            messagebox.showinfo("Thiết lập Bảo mật - EVN SCADA", msg)
            
            # Popup yêu cầu nhập Pass mới
            # Ta có thể dùng MasterPasswordDialog nhưng đây là set mới
            dialog = MasterPasswordDialog(self, title="Thiết lập Mật khẩu chủ")
            new_pass = dialog.get_input()
            
            if new_pass:
                if crypto.initialize_master_password(new_pass):
                    # Thử mã hóa file .env nếu có sẵn
                    exe_dir = os.path.dirname(sys.executable) if hasattr(sys, 'frozen') else os.path.dirname(os.path.abspath(__file__))
                    plain_env = os.path.join(exe_dir, ".env")
                    if os.path.exists(plain_env):
                        crypto.encrypt_with_password(new_pass, plain_env)
                    
                    messagebox.showinfo("Thành công", "Đã thiết lập Bảo mật thành công.\nBạn có thể bắt đầu sử dụng.")
                else:
                    messagebox.showerror("Lỗi", "Không thể khởi tạo bảo mật. Ứng dụng sẽ thoát.")
                    self.destroy()
            else:
                messagebox.showwarning("Cảnh báo", "Bạn chưa thiết lập mật khẩu. Ứng dụng yêu cầu mật khẩu để hoạt động.")
                # Nếu không set pass lần đầu, ta cho thoát để ép buộc bảo mật
                self.destroy()

    def _on_close(self):
        try:
            if hasattr(self.dashboard, '_scraper'):
                self.dashboard._scraper.stop()
            if hasattr(self.dashboard, '_vision'):
                self.dashboard._vision.stop()
            if hasattr(self.dashboard, '_audio'):
                self.dashboard._audio.kill_switch()
        except:
            pass
        self.destroy()

if __name__ == "__main__":
    main()
