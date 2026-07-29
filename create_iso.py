import pycdlib
import os
import re

def sanitize_iso9660(name):
    # ISO9660 level 1: A-Z, 0-9, _ only. Max 8 chars.
    clean = re.sub(r'[^A-Z0-9_]', '_', name.upper())
    return clean[:8]

def create_scada_iso(source_dir, output_iso):
    iso = pycdlib.PyCdlib()
    # Use Joliet (standard for Windows long filenames)
    iso.new(joliet=3)

    # Dictionary to keep track of used ISO9660 names to avoid collisions
    used_names = {}

    for root, dirs, files in os.walk(source_dir):
        rel_root = os.path.relpath(root, source_dir)
        
        # Build ISO9660 directory path
        if rel_root == ".":
            iso_dir = "/"
            joliet_dir = "/"
        else:
            # We need to build the ISO9660 path segment by segment
            parts = rel_root.split(os.sep)
            iso_parts = [sanitize_iso9660(p) for p in parts]
            iso_dir = "/" + "/".join(iso_parts)
            joliet_dir = "/" + rel_root.replace("\\", "/")

        # For directories, we must add them if they are not the root
        if rel_root != "." and not iso_dir.endswith("/"):
            print(f"Adding DIR: {joliet_dir} (ISO: {iso_dir})")
            try:
                # Note: We don't strictly need to add every parent, but it helps
                iso.add_directory(iso_dir, joliet_path=joliet_dir)
            except Exception:
                pass # Might already exist

        for file in files:
            full_path = os.path.join(root, file)
            
            # Create a safe ISO9660 filename
            name_base, ext = os.path.splitext(file)
            ext = ext.replace(".", "")[:3]
            iso_name = sanitize_iso9660(name_base) + "." + sanitize_iso9660(ext)
            
            iso_file_path = (iso_dir.rstrip("/") + "/" + iso_name) if iso_dir != "/" else ("/" + iso_name)
            joliet_file_path = (joliet_dir.rstrip("/") + "/" + file) if joliet_dir != "/" else ("/" + file)
            
            print(f"Adding FILE: {joliet_file_path}")
            try:
                iso.add_file(full_path, iso_file_path, joliet_path=joliet_file_path)
            except Exception as e:
                print(f"Error adding {joliet_file_path}: {e}")

    print(f"Writing ISO to {output_iso}...")
    iso.write(output_iso)
    iso.close()
    print("ISO Creation Complete!")

if __name__ == "__main__":
    src = "SCADA_PORTABLE"
    out = "SCADA_DISK_IMAGE.iso"
    if os.path.exists(out): os.remove(out)
    create_scada_iso(src, out)
