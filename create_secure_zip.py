import pyzipper
import os

def create_secure_zip(source_dir, output_zip, password):
    print(f"Creating secure ZIP: {output_zip}...")
    with pyzipper.AESZipFile(output_zip, 'w', compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as zf:
        zf.setpassword(password.encode())
        for root, dirs, files in os.walk(source_dir):
            for file in files:
                full_path = os.path.join(root, file)
                rel_path = os.path.relpath(full_path, source_dir)
                print(f"Encrypting: {rel_path}")
                zf.write(full_path, rel_path)
    print("Secure ZIP Creation Complete!")

if __name__ == "__main__":
    src = "SCADA_PORTABLE"
    out = "SCADA_SECURE.zip"
    pwd = "123"
    create_secure_zip(src, out, pwd)
