"""Đóng gói bản chạy offline (PyInstaller, kiểu thư mục, kèm đủ thư viện).

Chạy bằng Python bản python.org đã cài đủ thư viện (KHÔNG dùng Python của Microsoft Store):
    python build_offline_dist.py

Kết quả:
    dist/GIAMSAT_OT_<phiên bản>/                     thư mục chạy được ngay, không cần mạng
    dist/GIAMSAT_OT_<phiên bản>_<ngày>_offline.zip   gói để chép sang máy khác

PyInstaller làm việc trong thư mục tạm trên ổ cục bộ rồi mới chép sang dist/, vì dự án
có thể nằm trên ổ mạng. Không đụng tới thư mục build/.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime

from app_version import APP_VERSION

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
SPEC_FILE = os.path.join(PROJECT_DIR, "scada_local_monitor.spec")
BUILD_NAME = f"GIAMSAT_OT_{APP_VERSION}"
EXE_NAME = f"{BUILD_NAME}.exe"
DIST_ROOT = os.path.join(PROJECT_DIR, "dist")
WORK_ROOT = os.path.join(tempfile.gettempdir(), "giamsat_ot_build")

# Không bao giờ được nằm trong bản phát hành.
FORBIDDEN_FILES = (".env", ".env.enc", "config.key", "master.meta")

RUN_BAT = f"""@echo off
cd /d "%~dp0"
start "" "{EXE_NAME}"
"""

CHECK_BAT = f"""@echo off
cd /d "%~dp0"
echo Dang kiem tra thu vien, cho khoang 10-20 giay...
start "" /wait "{EXE_NAME}" --selfcheck
if exist selfcheck.txt (start "" notepad selfcheck.txt) else (echo Khong tao duoc selfcheck.txt & pause)
"""

README = f"""GIAM SAT MANG OT - ban chay offline {APP_VERSION} (dong goi ngay {{date}})
====================================================================

Ban nay da kem du Python va moi thu vien trong thu muc _internal.
May chay KHONG can cai Python, KHONG can mang internet.
Python dung de dong goi: CPython {{pyver}} ban python.org (khong phai Microsoft Store).

May chay can co san:
  - Windows 10 hoac 11, 64 bit
  - Microsoft Edge (co san tren Windows)

CACH DUNG
  1. Giai nen ca thu muc vao o cung, vi du D:\\{BUILD_NAME}
     (khong chay thang trong file zip).
  2. Chay KIEM_TRA_THU_VIEN.bat. Cho 10-20 giay, Notepad mo file selfcheck.txt.
     Dong cuoi phai la "KET QUA: DU THU VIEN, CHAY DUOC".
  3. Chay CHAY_UNG_DUNG.bat (hoac {EXE_NAME}).

NANG CAP TU BAN CU (giu nguyen cai dat)
  Du lieu cua nguoi dung nam canh file exe, goi nay KHONG chua cac file do
  nen chep de len thu muc ban cu se khong mat gi:
      .env.enc               tai khoan SolarWinds (da ma hoa) va dia chi may chu
      security\\master.meta   Mat khau chu
      filters.json           blacklist, whitelist, tu khoa chan
      logs\\                  nhat ky su co va anh su co
  Cach lam:
    1. Tat ung dung dang chay.
    2. Chep toan bo noi dung thu muc nay de len thu muc ban cu, chon
       "Replace the files in the destination".
    3. Chay KIEM_TRA_THU_VIEN.bat roi CHAY_UNG_DUNG.bat.
  Neu ban cu con file .env (mat khau dang ro) thi nen xoa di, ung dung chi can .env.enc.

CAI MOI (khong co ban cu)
  Ung dung se hoi dat Mat khau chu o lan chay dau.

THU VIEN KEM THEO
{{libs}}
"""

LIBS = (
    "customtkinter", "playwright", "opencv-python", "numpy", "Pillow", "mss", "pywin32",
    "pyttsx3", "comtypes", "openpyxl", "cryptography", "python-dotenv", "pyinstaller",
)


def fail(message):
    print(f"\nLỖI: {message}")
    sys.exit(1)


def check_python():
    exe = os.path.realpath(sys.executable).lower()
    base = os.path.realpath(sys.base_prefix).lower()
    if "windowsapps" in exe or "windowsapps" in base:
        fail("Đang chạy bằng Python của Microsoft Store. Hãy dùng Python bản python.org.")
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        fail("Python này chưa có PyInstaller (pip install pyinstaller).")
    print(f"Python {sys.version.split()[0]} tại {sys.base_prefix}")


def library_versions():
    from importlib import metadata

    lines = []
    for name in LIBS:
        try:
            lines.append(f"  - {name} {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            fail(f"Thiếu thư viện {name} trong Python đang dùng.")
    return "\n".join(lines)


def run_pyinstaller():
    shutil.rmtree(WORK_ROOT, ignore_errors=True)
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", os.path.join(WORK_ROOT, "dist"),
        "--workpath", os.path.join(WORK_ROOT, "work"),
        SPEC_FILE,
    ]
    print("Chạy:", " ".join(cmd))
    if subprocess.call(cmd, cwd=PROJECT_DIR) != 0:
        fail("PyInstaller báo lỗi.")
    built = os.path.join(WORK_ROOT, "dist", BUILD_NAME)
    if not os.path.isfile(os.path.join(built, EXE_NAME)):
        fail(f"Không thấy {EXE_NAME} sau khi build.")
    return built


def add_extras(folder, libs):
    # Không đặt filters.json cạnh exe: chép đè lên bản cũ sẽ xoá mất blacklist/whitelist
    # của người dùng. Ứng dụng tự tạo file này khi lưu bộ lọc lần đầu.
    stray = os.path.join(folder, "filters.json")
    if os.path.exists(stray):
        os.remove(stray)
    os.makedirs(os.path.join(folder, "logs"), exist_ok=True)
    os.makedirs(os.path.join(folder, "security"), exist_ok=True)
    texts = {
        "CHAY_UNG_DUNG.bat": RUN_BAT,
        "KIEM_TRA_THU_VIEN.bat": CHECK_BAT,
        "HUONG_DAN.txt": README.format(
            date=datetime.now().strftime("%d/%m/%Y"), pyver=sys.version.split()[0], libs=libs
        ),
    }
    for name, text in texts.items():
        with open(os.path.join(folder, name), "w", encoding="ascii", newline="\r\n") as f:
            f.write(text)


def check_no_secrets(folder):
    found = [
        os.path.join(root, name)
        for root, _, files in os.walk(folder)
        for name in files
        if name.lower() in FORBIDDEN_FILES
    ]
    if found:
        fail("Bản build lẫn file nhạy cảm: " + ", ".join(found))


def self_check(folder):
    print("Chạy tự kiểm tra của bản vừa build...")
    code = subprocess.call([os.path.join(folder, EXE_NAME), "--selfcheck"], cwd=folder)
    report = os.path.join(folder, "selfcheck.txt")
    if os.path.exists(report):
        with open(report, encoding="utf-8") as f:
            sys.stdout.buffer.write(f.read().encode("utf-8", "replace"))
        os.remove(report)
    if code != 0:
        fail("Bản build không qua được tự kiểm tra.")


def make_zip(folder, zip_path):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, dirs, files in os.walk(folder):
            rel_root = os.path.relpath(root, os.path.dirname(folder))
            if not files and not dirs:
                zf.writestr(rel_root.replace(os.sep, "/") + "/", "")
            for name in files:
                zf.write(os.path.join(root, name), os.path.join(rel_root, name))


def main():
    os.chdir(PROJECT_DIR)
    print("=== Đóng gói bản offline Giám sát mạng OT ===")
    check_python()
    libs = library_versions()

    built = run_pyinstaller()
    add_extras(built, libs)
    check_no_secrets(built)
    self_check(built)

    os.makedirs(DIST_ROOT, exist_ok=True)
    zip_path = os.path.join(DIST_ROOT, f"{BUILD_NAME}_{datetime.now():%Y-%m-%d}_offline.zip")
    print("Nén gói...")
    local_zip = os.path.join(WORK_ROOT, os.path.basename(zip_path))
    make_zip(built, local_zip)
    shutil.copy2(local_zip, zip_path)

    final = os.path.join(DIST_ROOT, BUILD_NAME)
    print(f"Chép thư mục sang {final} ...")
    shutil.rmtree(final, ignore_errors=True)
    shutil.copytree(built, final)

    files = sum(len(f) for _, _, f in os.walk(final))
    size = sum(os.path.getsize(os.path.join(r, n)) for r, _, f in os.walk(final) for n in f)
    print("\nXONG")
    print(f"  Thư mục: {final}  ({files} file, {size / 1e6:.0f} MB)")
    print(f"  Gói zip: {zip_path}  ({os.path.getsize(zip_path) / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
