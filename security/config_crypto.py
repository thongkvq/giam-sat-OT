"""
security/config_crypto.py
==========================
Module mã hóa credentials SolarWinds theo tiêu chuẩn ATTT ngành Điện lực.

Cơ chế (Nâng cấp v2):
  - Dùng Master Password (Mật khẩu chủ) thay vì gắn cứng phần cứng.
  - Key Derivation: PBKDF2-HMAC-SHA256 (390k iterations) + Random Salt.
  - Mã hóa: Fernet (AES-128-CBC + HMAC-SHA256).
  - Credentials CHỈ được giải mã trong RAM khi có Master Pass.
  - File meta: `security/master.meta` (Chứa salt và hash mật khẩu).
"""

import os
import sys
import re
import base64
import json
import hashlib
from typing import Optional, Tuple

# ─── Constants ──────────────────────────────────────────────────────────────
_META_FILENAME  = "master.meta"
_ENC_FILENAME   = ".env.enc"

# Fields được mã hóa (sensitive)
_SENSITIVE_KEYS = {"SOLARWINDS_USER", "SOLARWINDS_PASS"}

# ─── Lazy import cryptography ────────────────────────────────────────────────
_CRYPTO_AVAILABLE = False
try:
    from cryptography.fernet import Fernet, InvalidToken
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes
    _CRYPTO_AVAILABLE = True
except ImportError:
    pass


# ─── Key Derivation ──────────────────────────────────────────────────────────

def derive_key(password: str, salt: bytes) -> bytes:
    """Biến Master Password thành Fernet key dùng PBKDF2."""
    if not _CRYPTO_AVAILABLE:
        raise RuntimeError("Thư viện 'cryptography' chưa được cài đặt.")

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=390_000,
    )
    raw = kdf.derive(password.encode())
    return base64.urlsafe_b64encode(raw)

def hash_password(password: str, salt: bytes) -> str:
    """Tạo hash để kiểm tra tính đúng đắn của mật khẩu (không lưu plaintext)."""
    return hashlib.sha256(password.encode() + salt).hexdigest()


# ─── File Management ──────────────────────────────────────────────────────────

def _get_base_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    # Nếu là code thường, lùi ra ngoài thư mục security/
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def _get_security_dir() -> str:
    return os.path.join(_get_base_dir(), "security")

def _get_meta_path() -> str:
    return os.path.join(_get_security_dir(), _META_FILENAME)


# ─── Master Password Management ──────────────────────────────────────────────

def is_initialized() -> bool:
    """Kiểm tra xem đã thiết lập Master Password chưa."""
    return os.path.exists(_get_meta_path())

def initialize_master_password(password: str) -> bool:
    """Thiết lập mật khẩu chủ lần đầu. Sinh salt và lưu hash."""
    try:
        os.makedirs(_get_security_dir(), exist_ok=True)
        salt = os.urandom(16)
        pw_hash = hash_password(password, salt)
        
        meta = {
            "salt": base64.b64encode(salt).decode(),
            "hash": pw_hash
        }
        
        with open(_get_meta_path(), "w", encoding="utf-8") as f:
            json.dump(meta, f)
            
        print("[Crypto] [OK] Đã thiết lập Mật khẩu chủ.")
        return True
    except Exception as e:
        print(f"[Crypto] [ERR] Không thể khởi tạo: {e}")
        return False

def verify_password(password: str) -> bool:
    """Kiểm tra mật khẩu nhập vào có khớp với hash đã lưu không."""
    if not is_initialized():
        return False
    try:
        with open(_get_meta_path(), "r", encoding="utf-8") as f:
            meta = json.load(f)
        
        salt = base64.b64decode(meta["salt"])
        return hash_password(password, salt) == meta["hash"]
    except Exception:
        return False


# ─── Core Cryptography Logic ────────────────────────────────────────────────

def encrypt_with_password(password: str, env_path: str = None) -> bool:
    """Dùng password để mã hóa file .env -> .env.enc."""
    if not verify_password(password):
        return False
    
    base_dir = _get_base_dir()
    env_path = env_path or os.path.join(base_dir, ".env")
    if not os.path.exists(env_path):
        return False

    # Lấy salt để derive key
    with open(_get_meta_path(), "r") as f:
        meta = json.load(f)
    salt = base64.b64decode(meta["salt"])
    
    key = derive_key(password, salt)
    fernet = Fernet(key)
    
    lines_out = []
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                lines_out.append(line)
                continue
            
            key_name, _, value = stripped.partition("=")
            key_name = key_name.strip()
            value = value.strip()
            
            if key_name in _SENSITIVE_KEYS and value:
                encrypted = fernet.encrypt(value.encode()).decode()
                lines_out.append(f"{key_name}=ENC:{encrypted}\n")
            else:
                lines_out.append(line)

    enc_path = os.path.join(base_dir, _ENC_FILENAME)
    with open(enc_path, "w", encoding="utf-8") as f:
        f.writelines(lines_out)
    
    print("[Crypto] [OK] Đã mã hóa .env thành .env.enc")
    return True

def decrypt_credentials(password: str) -> dict:
    """Giải mã credentials trong RAM sử dụng password."""
    if not verify_password(password):
        raise ValueError("Sai Master Password!")

    base_dir = _get_base_dir()
    enc_path = os.path.join(base_dir, _ENC_FILENAME)
    if not os.path.exists(enc_path):
        return {}

    # Lấy salt
    with open(_get_meta_path(), "r") as f:
        meta = json.load(f)
    salt = base64.b64decode(meta["salt"])
    
    key = derive_key(password, salt)
    fernet = Fernet(key)
    
    config = {}
    with open(enc_path, "r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            
            key_name, _, value = stripped.partition("=")
            k_name = key_name.strip()
            val = value.strip()
            
            if val.startswith("ENC:"):
                try:
                    plaintext = fernet.decrypt(val[4:].encode()).decode()
                    config[k_name] = plaintext
                except InvalidToken:
                    raise ValueError("Không thể giải mã: Token không hợp lệ.")
            else:
                config[k_name] = val
    return config

def change_master_password(old_pass: str, new_pass: str) -> bool:
    """
    Doi Master Password:
    1. Giai ma bang pass cu.
    2. Khoi tao meta moi voi pass moi.
    3. Ma hoa lai bang pass moi.
    """
    try:
        # Giai ma du lieu hien tai vao RAM
        creds = decrypt_credentials(old_pass)
        
        # Thiet lap pass moi (ghi de meta)
        if not initialize_master_password(new_pass):
            return False
            
        # Ma hoa lai
        base_dir = _get_base_dir()
        enc_path = os.path.join(base_dir, _ENC_FILENAME)
        
        # Tao lai file .env.enc truc tiep tu RAM thay vi file .env (de an toan)
        with open(_get_meta_path(), "r") as f:
            meta = json.load(f)
        salt = base64.b64decode(meta["salt"])
        key = derive_key(new_pass, salt)
        fernet = Fernet(key)
        
        lines = ["# SCADA Secured Config (v2 Master Password)\n"]
        for k, v in creds.items():
            if k in _SENSITIVE_KEYS:
                enc = fernet.encrypt(v.encode()).decode()
                lines.append(f"{k}=ENC:{enc}\n")
            else:
                lines.append(f"{k}={v}\n")
                
        with open(enc_path, "w", encoding="utf-8") as f:
            f.writelines(lines)
            
        print("[Crypto] [OK] Đổi mật khẩu chủ thành công.")
        return True
    except Exception as e:
        print(f"[Crypto] [ERR] Không thể đổi mật khẩu: {e}")
        return False
