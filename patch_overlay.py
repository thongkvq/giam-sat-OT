"""patch_overlay.py — Thay thế _show_overlay_window bằng state('zoomed')"""
import re

with open('ui_dashboard.py', encoding='utf-8') as f:
    content = f.read()

# Tìm và thay thế toàn bộ _show_overlay_window
OLD_MARKER = '    def _show_overlay_window(self, root):'
END_MARKER = '\n    def _on_overlay_press(self, event):'

start = content.find(OLD_MARKER)
end   = content.find(END_MARKER)

if start == -1 or end == -1:
    print(f"ERROR: marker not found! start={start}, end={end}")
    exit(1)

new_method = '''    def _show_overlay_window(self, root):
        """
        Tao overlay maximized + topmost.
        Dung state zoomed thay vi fullscreen - reliable nhat tren Windows.
        """
        self.overlay = tk.Toplevel(root)
        self.overlay.title("ROI Selector")
        self.overlay.attributes("-topmost", True)
        self.overlay.attributes("-alpha",   0.35)
        self.overlay.configure(bg="#000814")
        self.overlay.config(cursor="crosshair")
        self.overlay.state("zoomed")       # Maximize native Windows
        self.overlay.update()              # Render de lay kich thuoc thuc

        sw = self.overlay.winfo_width()
        sh = self.overlay.winfo_height()
        self._overlay_left = self.overlay.winfo_x()
        self._overlay_top  = self.overlay.winfo_y()
        self._overlay_sw   = sw
        self._overlay_sh   = sh
        print(f"[Overlay] Kich thuoc: {sw}x{sh} @ ({self._overlay_left},{self._overlay_top})")

        # Canvas fill toan bo
        self.canvas = tk.Canvas(
            self.overlay, bg="#000814",
            highlightthickness=0, cursor="crosshair"
        )
        self.canvas.pack(fill="both", expand=True)

        # Banner huong dan
        self.canvas.create_rectangle(0, 0, sw, 64, fill="#001d3d", outline="")
        self.canvas.create_text(
            sw // 2, 32,
            text="CHON VUNG BAN DO  -  Keo chuot de khoanh  |  ESC huy",
            fill="#00b4d8", font=("Segoe UI", 14, "bold"),
        )
        # Cross-hair lines
        self.canvas.create_line(0, sh // 2, sw, sh // 2, fill="#334466", width=1, dash=(6, 6))
        self.canvas.create_line(sw // 2, 0, sw // 2, sh, fill="#334466", width=1, dash=(6, 6))

        self.start_x = self.start_y = self.rect = None

        self.canvas.bind("<ButtonPress-1>",   self._on_overlay_press)
        self.canvas.bind("<B1-Motion>",        self._on_overlay_drag)
        self.canvas.bind("<ButtonRelease-1>",  self._on_overlay_release)
        self.overlay.bind("<Escape>",          self._cancel_overlay)

        self.overlay.lift()
        self.overlay.focus_force()
        print("[Overlay] Overlay hien thi OK!")
'''

new_content = content[:start] + new_method + END_MARKER + content[end + len(END_MARKER):]

# Also fix _start_vision_overlay to add print
new_content = new_content.replace(
    '    def _start_vision_overlay(self):\n        """\n        Tao overlay chon vung ROI',
    '    def _start_vision_overlay(self):\n        """\n        Tao overlay chon vung ROI (PATCHED)',
)
# Add print to _start_vision_overlay
new_content = new_content.replace(
    '        root = self.winfo_toplevel()\n        self._show_overlay_window(root)',
    '        print("[Overlay] _start_vision_overlay called")\n        root = self.winfo_toplevel()\n        self._show_overlay_window(root)',
    1
)

with open('ui_dashboard.py', 'w', encoding='utf-8') as f:
    f.write(new_content)

print("PATCH DONE!")
print(f"  Replaced _show_overlay_window at position {start}")
