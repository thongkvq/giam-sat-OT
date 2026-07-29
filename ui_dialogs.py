import customtkinter as ctk

from ui_style import Style


class MasterPasswordDialog(ctk.CTkToplevel):
    """Styled modal popup for master password authentication."""

    def __init__(self, parent, title="AUTHENTICATION", is_change=False):
        super().__init__(parent)
        self.title(title)
        self.geometry("400x320") if not is_change else self.geometry("400x420")
        self.resizable(False, False)
        self.is_change = is_change
        self._result = None

        self.configure(fg_color=Style.BG_MAIN)
        self.attributes("-topmost", True)

        self.update_idletasks()
        w, h = (400, 320) if not is_change else (400, 420)
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 2
        self.geometry(f"{w}x{h}+{x}+{y}")

        self.transient(parent)
        self.grab_set()

        self._build_ui()
        self.wait_window()

    def _build_ui(self):
        main = ctk.CTkFrame(self, fg_color=Style.BG_CARD, corner_radius=20)
        main.pack(fill="both", expand=True, padx=20, pady=20)

        ctk.CTkLabel(main, text="🔐 SECURE ACCESS", font=Style.FONT_BOLD_14,
                     text_color=Style.COLOR_PRIMARY).pack(pady=(30, 20))

        if not self.is_change:
            ctk.CTkLabel(main, text="Nhập Mật khẩu chủ để tiếp tục:",
                         font=Style.FONT_MAIN_12, text_color=Style.TEXT_SUB).pack()

            entry_f = ctk.CTkFrame(main, fg_color=Style.BG_MAIN, corner_radius=12, height=50)
            entry_f.pack(fill="x", padx=40, pady=20)
            entry_f.pack_propagate(False)

            self.ent_pass = ctk.CTkEntry(entry_f, show="●", fg_color="transparent", border_width=0,
                                         width=220, font=Style.FONT_TITLE_20, justify="center")
            self.ent_pass.pack(fill="both", expand=True)
            self.ent_pass.focus_set()
        else:
            self._labeled_entry(main, "Mật khẩu hiện tại", "●")
            self.ent_old = self._last_entry
            self._labeled_entry(main, "Mật khẩu mới", "●")
            self.ent_new = self._last_entry

        btn_f = ctk.CTkFrame(main, fg_color="transparent")
        btn_f.pack(side="bottom", fill="x", padx=40, pady=30)

        ctk.CTkButton(btn_f, text="XÁC NHẬN", height=42, corner_radius=10,
                      fg_color=Style.COLOR_PRIMARY, font=Style.FONT_BOLD_12,
                      command=self._on_ok).pack(side="left", fill="x", expand=True, padx=(0, 10))

        ctk.CTkButton(btn_f, text="HỦY", height=42, corner_radius=10,
                      fg_color=Style.BUTTON_NEUTRAL, font=Style.FONT_BOLD_12,
                      command=self.destroy).pack(side="left", fill="x", expand=True)

        self.bind("<Return>", lambda e: self._on_ok())
        self.bind("<Escape>", lambda e: self.destroy())

    def _labeled_entry(self, parent, label, show=None):
        ctk.CTkLabel(parent, text=label, font=Style.FONT_BOLD_11,
                     text_color=Style.TEXT_SUB).pack(anchor="w", padx=40, pady=(10, 0))
        entry_f = ctk.CTkFrame(parent, fg_color=Style.BG_MAIN, corner_radius=10, height=38)
        entry_f.pack(fill="x", padx=40, pady=5)
        entry_f.pack_propagate(False)
        self._last_entry = ctk.CTkEntry(entry_f, show=show, fg_color="transparent",
                                        border_width=0, font=Style.FONT_MAIN_13)
        self._last_entry.pack(fill="both", expand=True, padx=10)

    def _on_ok(self):
        if not self.is_change:
            self._result = self.ent_pass.get()
        else:
            self._result = (self.ent_old.get(), self.ent_new.get())
        self.destroy()

    def get_input(self):
        return self._result


class FilterManagerDialog(ctk.CTkToplevel):
    """Popup manager for whitelist, blacklist, and blocked keywords."""

    def __init__(self, parent):
        super().__init__(parent)
        self.owner = parent
        self.title("Bộ lọc trạm")
        self.geometry("920x760")
        self.minsize(860, 680)
        self.configure(fg_color=Style.BG_MAIN)
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        self._build_ui()

    def _build_ui(self):
        shell = ctk.CTkFrame(self, fg_color=Style.BG_CARD, corner_radius=18)
        shell.pack(fill="both", expand=True, padx=18, pady=18)

        header = ctk.CTkFrame(shell, fg_color="transparent")
        header.pack(fill="x", padx=20, pady=(18, 8))
        ctk.CTkLabel(header, text="🎯 BỘ LỌC TRẠM", font=Style.FONT_TITLE_20,
                     text_color=Style.TEXT_MAIN).pack(side="left")
        ctk.CTkButton(header, text="ĐÓNG", width=80, height=34, font=Style.FONT_BOLD_11,
                      fg_color=Style.BUTTON_NEUTRAL, hover_color=Style.SURFACE_CONTAINER_HIGH,
                      command=self.destroy).pack(side="right")

        ctk.CTkLabel(
            shell,
            text="Thêm hoặc xóa nhanh các trạm theo dõi, trạm bỏ qua và từ khóa chặn. Dòng dài sẽ được xuống hàng để không mất nút xóa.",
            font=Style.FONT_MAIN_11, text_color=Style.TEXT_SUB, justify="left", wraplength=820,
        ).pack(anchor="w", padx=20, pady=(0, 12))

        body = ctk.CTkFrame(shell, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        for col in range(3):
            body.grid_columnconfigure(col, weight=1, uniform="filters")
        body.grid_rowconfigure(0, weight=1)

        self._build_section(body, 0, "✅ Trạm giám sát", "Để trống = theo dõi tất cả các trạm.", "Tên trạm...", "whitelist")
        self._build_section(body, 1, "🛡️ Trạm bỏ qua", "Các trạm trong danh sách này sẽ bị loại khỏi giám sát.", "Tên trạm...", "blacklist")
        self._build_section(body, 2, "🚫 Từ khóa chặn", "Chặn sự kiện chứa từ khóa không mong muốn.", "Từ khóa...", "keyword")

        footer = ctk.CTkFrame(shell, fg_color="transparent")
        footer.pack(fill="x", padx=20, pady=(0, 18))
        ctk.CTkButton(
            footer, text="💾 LƯU BỘ LỌC", height=40, font=Style.FONT_BOLD_12,
            fg_color=Style.COLOR_PRIMARY, hover_color=Style.adjust_brightness(Style.COLOR_PRIMARY, 0.1),
            command=self._save,
        ).pack(side="right")

        self.owner._refresh_filters_ui()

    def _build_section(self, parent, column, title, hint, placeholder, key):
        card = ctk.CTkFrame(parent, fg_color=Style.SURFACE_CONTAINER_LOW, corner_radius=14)
        card.grid(row=0, column=column, sticky="nsew", padx=8, pady=4)

        ctk.CTkLabel(card, text=title, font=Style.FONT_BOLD_13, text_color=Style.TEXT_MAIN).pack(anchor="w", padx=14, pady=(14, 6))
        ctk.CTkLabel(card, text=hint, font=Style.FONT_MAIN_11, text_color=Style.TEXT_SUB,
                     justify="left", wraplength=240).pack(anchor="w", padx=14)

        entry_wrap = ctk.CTkFrame(card, fg_color="transparent")
        entry_wrap.pack(fill="x", padx=14, pady=(10, 8))
        entry = ctk.CTkEntry(entry_wrap, placeholder_text=placeholder, font=Style.FONT_MAIN_11, height=34)
        entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

        if key == "whitelist":
            self.owner.ent_whitelist = entry
            add_cmd = self.owner._add_to_whitelist
        elif key == "blacklist":
            self.owner.ent_blacklist = entry
            add_cmd = self.owner._add_to_blacklist
        else:
            self.owner.ent_keyword = entry
            add_cmd = self.owner._add_to_keyword_blacklist

        ctk.CTkButton(entry_wrap, text="THÊM", width=64, height=34, font=Style.FONT_BOLD_11,
                      fg_color=Style.COLOR_PRIMARY, hover_color=Style.adjust_brightness(Style.COLOR_PRIMARY, 0.1),
                      command=add_cmd).pack(side="right")

        table = ctk.CTkScrollableFrame(card, fg_color=Style.BG_CARD, corner_radius=10, height=520)
        table.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        table.grid_columnconfigure(0, weight=1)

        if key == "whitelist":
            self.owner.whitelist_scroll = table
        elif key == "blacklist":
            self.owner.blacklist_scroll = table
        else:
            self.owner.keyword_scroll = table

    def _save(self):
        self.owner._save_filters()
        ctk.CTkButton  # keep customtkinter imported for static analyzers
        from tkinter import messagebox
        messagebox.showinfo("Bộ lọc trạm", "Đã lưu cấu hình bộ lọc.")