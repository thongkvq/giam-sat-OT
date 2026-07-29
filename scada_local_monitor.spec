# ---- Build Spec (Offline-Ready, Secure) ----
# Python: .venv (cpython-3.14) — KHONG dung Windows Store Python
# Bao gom day du: playwright, cv2, mss, customtkinter, pyttsx3 (Voice TTS)
# ============================================================
import os
import sys

sys.setrecursionlimit(5000)

# ---- Duong dan venv (.venv - Python 3.14, KHONG phai Windows Store) ----
_VENV = os.path.join(os.path.abspath('.'), '.venv', 'Lib', 'site-packages')

ctk_path           = os.path.join(_VENV, 'customtkinter')
darkdetect_path    = os.path.join(_VENV, 'darkdetect')
playwright_path    = os.path.join(_VENV, 'playwright')
cv2_path           = os.path.join(_VENV, 'cv2')
mss_path           = os.path.join(_VENV, 'mss')
pyttsx3_path       = os.path.join(_VENV, 'pyttsx3')
comtypes_path      = os.path.join(_VENV, 'comtypes')
cryptography_path  = os.path.join(_VENV, 'cryptography')
PIL_path           = os.path.join(_VENV, 'PIL')

a = Analysis(
    ['scada_local_monitor.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        # --- Resources (Essential) ---
        ('fonts',  'fonts/'),
        ('assets', 'assets/'),
        ('filters.json', '.'),
        ('.env',   '.'),
        # --- Special package data (if needed) ---
        (ctk_path, 'customtkinter/'), # CustomTkinter needs themes
    ],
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
        'certifi',
        'greenlet',
        'dotenv',
        'python_dotenv',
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
    name='GIAMSAT_OT_2.0',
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
    name='GIAMSAT_OT_2.0',
)
