import pyzipper
import os

def create_compatible_zip(source_dir, output_zip, password):
    print(f"Creating Windows-compatible ZIP: {output_zip}...")
    # By NOT using WZ_AES, pyzipper defaults to the legacy ZipCrypto encryption
    # which is natively supported by Windows Explorer.
    with pyzipper.ZipFile(output_zip, 'w', compression=pyzipper.ZIP_DEFLATED) as zf:
        zf.setpassword(password.encode())
        for root, dirs, files in os.walk(source_dir):
            for file in files:
                full_path = os.path.join(root, file)
                rel_path = os.path.relpath(full_path, source_dir)
                print(f"Adding (Legacy Enc): {rel_path}")
                zf.write(full_path, rel_path)
    print("Compatible ZIP Creation Complete!")

if __name__ == "__main__":
    src = "dist/scada_local_monitor"
    out = "SCADA_COMPATIBLE.zip"
    pwd = "123"
    # Ensure old file is gone
    if os.path.exists(out): os.remove(out)
    create_compatible_zip(src, out, pwd)
