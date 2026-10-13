# ---- Build Spec (Offline-Ready, Secure) ----
# Python: CPython ban python.org (3.12) — KHONG dung Windows Store Python
# Build bang:  python build_offline_dist.py
# Bao gom day du: playwright, cv2, mss, customtkinter, pyttsx3 (Voice TTS)
# ============================================================
import os
import sys
from PyInstaller.utils.hooks import collect_data_files

# PyInstaller chạy spec trong namespace riêng, thư mục dự án không có sẵn trên
# sys.path -> thêm vào để import được app_version.
sys.path.insert(0, os.getcwd())
from app_version import APP_VERSION

sys.setrecursionlimit(5000)

BUILD_NAME = f'GIAMSAT_OT_{APP_VERSION}'
# KHONG dong goi .env (chua mat khau dang ro) vao ban phat hanh.
optional_datas = []

a = Analysis(
    ['scada_local_monitor.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        # --- Resources (Essential) ---
        ('fonts',  'fonts/'),
        ('assets', 'assets/'),
        ('unnamed.ico', '.'),
    ] + optional_datas + collect_data_files('customtkinter'),
    hiddenimports=[
        # Playwright
        'playwright',
        'playwright.sync_api',
        'playwright.async_api',
        'playwright._impl._browser',
        'playwright._impl._browser_context',
        'playwright._impl._network',
        'playwright._impl._page',
        'playwright._impl._frame',
        'playwright._impl._errors',
        'playwright._impl._driver',
        'playwright._impl._connection',
        'playwright._impl._event_context_manager',
        'pyee',
        'pyee.base',
        # OpenCV / NumPy
        'cv2',
        'numpy',
        'numpy.lib.format',
        'numpy.random',
        # PIL / Pillow (Live Thumbnail)
        'PIL',
        'PIL.Image',
        'PIL.ImageStat',
        'PIL.ImageTk',
        'PIL.ImageOps',
        'PIL.ImageDraw',
        # Screen capture
        'mss',
        'mss.windows',
        # CustomTkinter
        'customtkinter',
        'darkdetect',
        # Tkinter
        'tkinter',
        'tkinter.messagebox',
        'tkinter.filedialog',
        '_tkinter',
        # Windows audio/system
        'winsound',
        'ctypes',
        'ctypes.wintypes',
        # Storage
        'csv',
        'openpyxl',
        # Network
        'threading',
        'asyncio',
        'ssl',
        'greenlet',
        'dotenv',
        # Voice TTS (Windows SAPI - offline)
        'pyttsx3',
        'pyttsx3.drivers',
        'pyttsx3.drivers.sapi5',
        'pyttsx3.voice',
        'comtypes',
        'comtypes.client',
        'comtypes.server',
        'comtypes.typeinfo',
        'comtypes.automation',
        'comtypes.persist',
        'comtypes.gen',
        # Security / Crypto
        'security',
        'security.config_crypto',
        'selfcheck',
        'pythoncom',
        'win32gui',
        'cryptography',
        'cryptography.fernet',
        'cryptography.hazmat.primitives.kdf.pbkdf2',
        'cryptography.hazmat.primitives.hashes',
        'cryptography.hazmat.backends',
        'cryptography.hazmat.backends.openssl',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib',
        'streamlit',
        'pandas',
        'scipy',
        'IPython',
        'notebook',
        'PyQt5',
        'PyQt6',
        'wx',
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=BUILD_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # TAT UPX - tranh corrupt cv2/numpy DLL
    console=False,      # Khong hien cua so console
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['unnamed.ico'],
    version='file_version_info.txt',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=BUILD_NAME,
)
