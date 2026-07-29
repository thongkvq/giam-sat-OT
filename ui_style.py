import customtkinter as ctk
import os
import sys
import ctypes

class Style:
    """
    Stitch Design System — Token-based color palette.
    
    TẤT CẢ màu nền/text dùng TUPLE (light, dark) để CustomTkinter
    tự động switch khi gọi ctk.set_appearance_mode().
    Không cần repaint thủ công.
    """

    # ─────────── BACKGROUND & SURFACE (light, dark) ───────────
    BG_MAIN      = ("#e5e7eb",  "#0f1115")
    BG_CARD      = ("#f3f4f6",  "#1a1c23")
    BG_SIDEBAR   = ("#d1d5db",  "#111317")

    # Surfaces for Layering (M3/Stitch Paradigm)
    SURFACE_DIM               = ("#cbd5e1",  "#050A0F")
    SURFACE                   = ("#e5e7eb",  "#0f1115")
    SURFACE_CARD              = ("#f3f4f6",  "#1a1c23")
    SURFACE_HIGH              = ("#94a3b8",  "#2f353b")
    SURFACE_CONTAINER_LOW     = ("#d1d5db",  "#16181f")
    SURFACE_CONTAINER         = ("#cbd5e1",  "#1c1e26")
    SURFACE_CONTAINER_HIGH    = ("#94a3b8",  "#2d3039")
    SURFACE_CONTAINER_HIGHEST = ("#475569",  "#3a3e4a")
    SURFACE_DANGER            = ("#fca5a5",  "#2a0a10")
    SURFACE_DANGER_HOVER      = ("#f87171",  "#3a1016")
    GLASS_BORDER              = ("#94a3b8",  "#22252d")

    # ─────────── TEXT COLORS (light, dark) ───────────
    TEXT_MAIN      = ("#111827",  "#ffffff")
    TEXT_SUB       = ("#4b5563",  "#9ca3af")
    TEXT_PRIMARY   = ("#111827",  "#ffffff")
    TEXT_SECONDARY = ("#4b5563",  "#9ca3af")
    TEXT_ON_ACCENT = "#ffffff"

    # ─────────── SEMANTIC ACCENT (Không đổi theo theme) ───────────
    ACCENT        = "#3b82f6"
    COLOR_PRIMARY = "#3b82f6"
    COLOR_SUCCESS = "#10B981"
    COLOR_DANGER  = "#ef4444"
    COLOR_WARNING = "#F59E0B"
    COLOR_INFO    = "#6366f1"

    # ─────────── INTERACTIVE ELEMENTS (light, dark) ───────────
    BUTTON_NEUTRAL      = ("#cbd5e1",  "#1f2937")
    BUTTON_NEUTRAL_HOVER = ("#94a3b8", "#374151")
    SCROLLBAR_BTN       = ("#475569",  "#2d3339")
    PROGRESS_TRACK      = ("#94a3b8",  "#2d3339")

    # Badge backgrounds (light, dark)
    BADGE_NODE_BG = ("#fee2e2",  "#451a1a")
    BADGE_IF_BG   = ("#fef3c7",  "#453e1a")
    BADGE_UP_BG   = ("#d1fae5",  "#1a452a")
    BADGE_SDH_BG  = ("#dbeafe",  "#1a2a45")

    # Emergency buttons (light, dark) — luôn tối/đỏ để nổi bật
    EMERGENCY_BG       = ("#fde8ec",  "#2a0a0e")
    EMERGENCY_BORDER   = ("#f5c6cb",  "#5e1a1e")
    EMERGENCY_HOVER    = ("#f8d7da",  "#3e1216")

    # Thumbnail placeholder text
    THUMBNAIL_TEXT = ("#6b7280",  "#374151")

    # Legacy alias
    BG_COLOR = ("#e5e7eb", "#0f1115")

    # --- GEOMETRY ---
    CORNER_RADIUS = 16
    BORDER_WIDTH  = 0

    # --- TYPOGRAPHY ---
    FONT_FAMILY  = "Inter"
    FONT_FALLBACK = "Segoe UI"

    FONT_MAIN_13 = (FONT_FAMILY, 13)
    FONT_MAIN_12 = (FONT_FAMILY, 12, "normal")
    FONT_MAIN_11 = (FONT_FAMILY, 11)
    FONT_MAIN_14 = (FONT_FAMILY, 14)

    FONT_BOLD_15 = (FONT_FAMILY, 15, "bold")
    FONT_BOLD_14 = (FONT_FAMILY, 14, "bold")
    FONT_BOLD_13 = (FONT_FAMILY, 13, "bold")
    FONT_BOLD_12 = (FONT_FAMILY, 12, "bold")
    FONT_BOLD_11 = (FONT_FAMILY, 11, "bold")

    FONT_TITLE_24 = (FONT_FAMILY, 24, "bold")
    FONT_TITLE_22 = (FONT_FAMILY, 22, "bold")
    FONT_TITLE_20 = (FONT_FAMILY, 20, "bold")
    FONT_TITLE_18 = (FONT_FAMILY, 18, "bold")

    FONT_METRIC = (FONT_FAMILY, 28, "bold")

    @staticmethod
    def get_resource_path(relative_path):
        """Lấy đường dẫn tuyệt đối đến tài nguyên, hỗ trợ cho PyInstaller."""
        try:
            # PyInstaller tạo một thư mục tạm bợ và lưu đường dẫn trong _MEIPASS
            base_path = sys._MEIPASS
        except Exception:
            base_path = os.path.abspath(".")

        return os.path.join(base_path, relative_path)

    @staticmethod
    def load_custom_fonts():
        """Load Inter fonts from local fonts/ folder."""
        try:
            fonts_loaded = 0
            # Kiểm tra xem có đang chạy trong môi trường PyInstaller không
            if hasattr(sys, '_MEIPASS'):
                fonts_dir = os.path.join(sys._MEIPASS, "fonts")
            else:
                fonts_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
            
            if not os.path.exists(fonts_dir):
                Style.FONT_FAMILY = Style.FONT_FALLBACK
                return
            
            FR_PRIVATE = 0x10
            gdi32 = ctypes.WinDLL("gdi32")
            add_font = gdi32.AddFontResourceExW
            
            for file in os.listdir(fonts_dir):
                if file.lower().endswith(".ttf"):
                    font_path = os.path.join(fonts_dir, file)
                    result = add_font(font_path, FR_PRIVATE, 0)
                    if result > 0:
                        fonts_loaded += result

            if fonts_loaded == 0:
                Style.FONT_FAMILY = Style.FONT_FALLBACK
        except:
            Style.FONT_FAMILY = Style.FONT_FALLBACK

    @staticmethod
    def adjust_brightness(color, factor):
        """
        Adjusts brightness of a hex color or a tuple of (light, dark) hex colors.
        Factor > 0 for lightening, factor < 0 for darkening.
        """
        if isinstance(color, (tuple, list)):
            return tuple(Style.adjust_brightness(c, factor) for c in color)
            
        hex_color = color.lstrip('#')
        rgb = tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))
        new_rgb = []
        for c in rgb:
            val = int(c + (255 - c) * factor) if factor > 0 else int(c * (1 + factor))
            new_rgb.append(max(0, min(255, val)))
        return '#{:02x}{:02x}{:02x}'.format(*new_rgb)
