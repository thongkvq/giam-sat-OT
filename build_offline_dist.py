import os
import subprocess
import shutil
import sys
from app_version import APP_VERSION

# Configuration
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
SPEC_FILE = "scada_local_monitor.spec"
BUILD_NAME = f"GIAMSAT_OT_{APP_VERSION}"
DIST_DIR = os.path.join(PROJECT_DIR, "dist", BUILD_NAME)
FINAL_BUNDLE_DIR = os.path.join(PROJECT_DIR, "SCADA_OFFLINE_EXE")

def run_command(cmd):
    print(f"Running: {cmd}")
    process = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in process.stdout:
        print(line, end="")
    process.wait()
    if process.returncode != 0:
        print(f"Error: Command failed with exit code {process.returncode}")
        return False
    return True

def main():
    os.chdir(PROJECT_DIR)
    print("=== SCADA Monitor Offline Bundle Creator ===")
    
    # 1. Check if PyInstaller is available
    try:
        import PyInstaller
        print(f"PyInstaller version: {PyInstaller.__version__}")
    except ImportError:
        print("PyInstaller not found. Installing...")
        run_command("pip install pyinstaller")

    # 1.5 Clean old folders
    print("\n[0/3] Cleaning previous builds...")
    for folder in ["dist", "build"]:
        if os.path.exists(folder):
            print(f"Removing {folder}...")
            # Try multiple times or rename if locked
            try:
                subprocess.run(f'rmdir /s /q "{folder}"', shell=True)
                if os.path.exists(folder):
                    # If still exists, rename it
                    import time
                    new_name = f"{folder}_{int(time.time())}"
                    os.rename(folder, new_name)
                    print(f"Renamed locked {folder} to {new_name}")
            except Exception as e:
                print(f"Warning: Could not fully clean {folder}: {e}")

    # 2. Run PyInstaller
    print(f"\n[1/3] Building EXE folder using {SPEC_FILE}...")
    # We use the spec file which is already configured for offline use
    if not run_command(f"pyinstaller --noconfirm \"{SPEC_FILE}\""):
        print("Build failed.")
        return

    # 3. Create Final Bundle Folder
    print(f"\n[2/3] Creating final bundle at {FINAL_BUNDLE_DIR}...")
    if os.path.exists(FINAL_BUNDLE_DIR):
        try:
            shutil.rmtree(FINAL_BUNDLE_DIR)
        except Exception as e:
            print(f"Error: Could not delete {FINAL_BUNDLE_DIR}: {e}")
            # Try to rename it instead
            backup_name = FINAL_BUNDLE_DIR + "_old"
            if os.path.exists(backup_name): shutil.rmtree(backup_name)
            os.rename(FINAL_BUNDLE_DIR, backup_name)
    
    # Copy the dist folder to the final bundle dir
    # Note: PyInstaller with --onedir puts the app in dist/<name>/
    src_folder = DIST_DIR
    if not os.path.exists(src_folder):
        # Check dist contents if name is different
        if os.path.exists("dist"):
            dist_contents = [d for d in os.listdir("dist") if os.path.isdir(os.path.join("dist", d))]
            if dist_contents:
                src_folder = os.path.join("dist", dist_contents[0])
                print(f"Detected app folder: {src_folder}")

    if os.path.exists(src_folder):
        shutil.copytree(src_folder, FINAL_BUNDLE_DIR, dirs_exist_ok=True)
    else:
        print(f"Error: Could not find source folder in 'dist'.")
        return

    # 4. (SKIP) Copy Playwright Browsers - Relying on System Edge to save 400MB+
    print("\n[2.5/3] Skipping browser bundling (Lite Mode)...")
    print(" - App will use Microsoft Edge pre-installed on Windows.")

    # 5. Add essential config files if missing
    for file in [".env", ".env.enc", "unnamed.ico", "filters.json"]:
        src = os.path.join(PROJECT_DIR, file)
        dst = os.path.join(FINAL_BUNDLE_DIR, file)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)

    # 6. Create a RUN_ME.bat launcher
    print("\n[3/3] Creating launcher...")
    bat_content = f"""@echo off
setlocal
chcp 65001 >nul
title SCADA Monitor - EVN
cls
echo.
echo  ================================================
echo     HE THONG GIAM SAT SCADA MONITOR (LITE)
echo  ================================================
echo.
echo  [*] Su dung Python Portable (Standard CPython)
echo  [*] Su dung Microsoft Edge co san tren Windows
echo  [*] Dang khoi dong ung dung...
echo.

:: Run the main executable
start "" "GIAMSAT_OT_{APP_VERSION}.exe"

echo  [OK] Ung dung da duoc kich hoat.
exit
"""
    with open(os.path.join(FINAL_BUNDLE_DIR, "CHAY_UNG_DUNG.bat"), "w", encoding="utf-8") as f:
        f.write(bat_content)

    print("\n" + "="*60)
    print("LITE BUNDLE READY!")
    print(f"Folder: {FINAL_BUNDLE_DIR}")
    print("Features:")
    print(" - Python: Standard CPython (Portable, No MS Store)")
    print(" - Libs: Fully packaged (CustomTkinter, OpenCV, Playwright)")
    print(" - Browser: Using system Microsoft Edge (Saves ~450MB)")
    print("="*60)
    print("\nYou can now zip 'SCADA_OFFLINE_EXE' for distribution.")


if __name__ == "__main__":
    main()
