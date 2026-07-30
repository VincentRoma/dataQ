"""Pull the Domo session cookie out of the local Chrome cookie store.

macOS Chrome encrypts cookie values with AES-128-CBC. The key is derived with
PBKDF2 from a password stored in the login Keychain under "Chrome Safe Storage".
Reading it triggers a one-time Keychain prompt the user must approve.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# Chrome's hardcoded KDF parameters on macOS.
_SALT = b"saltysalt"
_ITERATIONS = 1003
_KEY_LENGTH = 16
_IV = b" " * 16

# Cookies Domo uses for an authenticated browser session, best candidate first.
SESSION_COOKIE_NAMES = ("DA-SID", "DA-SID-DOMO", "_dara_session", "DA-TOKEN")

CHROME_ROOTS = {
    "Chrome": "~/Library/Application Support/Google/Chrome",
    "Chrome Beta": "~/Library/Application Support/Google/Chrome Beta",
    "Chromium": "~/Library/Application Support/Chromium",
    "Edge": "~/Library/Application Support/Microsoft Edge",
    "Brave": "~/Library/Application Support/BraveSoftware/Brave-Browser",
}

KEYCHAIN_SERVICES = {
    "Chrome": ("Chrome Safe Storage", "Chrome"),
    "Chrome Beta": ("Chrome Safe Storage", "Chrome"),
    "Chromium": ("Chromium Safe Storage", "Chromium"),
    "Edge": ("Microsoft Edge Safe Storage", "Microsoft Edge"),
    "Brave": ("Brave Safe Storage", "Brave"),
}


class CookieError(RuntimeError):
    pass


@dataclass
class CookieHit:
    name: str
    value: str
    host: str
    browser: str
    profile: str


def list_profiles() -> list[dict[str, str]]:
    """Every browser profile we can see on disk, for the UI's picker."""
    found: list[dict[str, str]] = []
    for browser, root in CHROME_ROOTS.items():
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not (child / "Cookies").exists():
                continue
            found.append(
                {
                    "browser": browser,
                    "profile": child.name,
                    "label": f"{browser} — {child.name}",
                    "path": str(child / "Cookies"),
                }
            )
    return found


def _keychain_password(browser: str) -> bytes:
    service, account = KEYCHAIN_SERVICES.get(browser, ("Chrome Safe Storage", "Chrome"))
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-w", "-s", service, "-a", account],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except FileNotFoundError as exc:  # pragma: no cover - macOS only
        raise CookieError("`security` CLI not found; Chrome cookie import needs macOS.") from exc
    except subprocess.TimeoutExpired as exc:
        raise CookieError("Timed out waiting for the Keychain prompt to be approved.") from exc

    if result.returncode != 0:
        raise CookieError(
            f"Could not read the '{service}' Keychain entry. "
            "Approve the Keychain prompt, or paste the token manually."
        )
    return result.stdout.strip().encode("utf-8")


def _derive_key(password: bytes) -> bytes:
    kdf = PBKDF2HMAC(algorithm=SHA1(), length=_KEY_LENGTH, salt=_SALT, iterations=_ITERATIONS)
    return kdf.derive(password)


def _decrypt(encrypted: bytes, key: bytes) -> str:
    if not encrypted:
        return ""
    version, payload = encrypted[:3], encrypted[3:]
    if version not in (b"v10", b"v11"):
        # Unencrypted (rare, older profiles) -- the raw bytes are the value.
        return encrypted.decode("utf-8", errors="replace")

    decryptor = Cipher(algorithms.AES(key), modes.CBC(_IV)).decryptor()
    plaintext = decryptor.update(payload) + decryptor.finalize()

    pad = plaintext[-1] if plaintext else 0
    if 0 < pad <= 16:
        plaintext = plaintext[:-pad]

    # Chrome 130+ prefixes the plaintext with a 32-byte SHA-256 of the host key.
    # Heuristic: a leading run of non-printable bytes that long is that hash.
    if len(plaintext) > 32 and not _is_printable(plaintext[:32]):
        plaintext = plaintext[32:]

    return plaintext.decode("utf-8", errors="replace")


def _is_printable(data: bytes) -> bool:
    return all(32 <= b < 127 for b in data)


def read_domo_cookie(instance: str, browser: str = "Chrome", profile: str = "Default") -> CookieHit:
    """Find the best session cookie for `<instance>.domo.com`."""
    if not instance:
        raise CookieError("Set your Domo instance (the subdomain of *.domo.com) first.")

    instance = instance.strip().replace(".domo.com", "").strip("/")
    root = CHROME_ROOTS.get(browser)
    if root is None:
        raise CookieError(f"Unknown browser {browser!r}.")

    db_path = Path(root).expanduser() / profile / "Cookies"
    if not db_path.exists():
        raise CookieError(f"No cookie database at {db_path}.")

    key = _derive_key(_keychain_password(browser))

    # Chrome holds a lock on the live DB; work off a snapshot.
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "Cookies"
        shutil.copy2(db_path, copy)
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, copy.with_name(copy.name + suffix))

        conn = sqlite3.connect(str(copy))
        try:
            rows = conn.execute(
                "SELECT name, host_key, encrypted_value, value FROM cookies "
                "WHERE host_key LIKE ? OR host_key LIKE ?",
                (f"%{instance}.domo.com", "%.domo.com"),
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise CookieError(f"Could not read the cookie database: {exc}") from exc
        finally:
            conn.close()

    if not rows:
        raise CookieError(
            f"No *.domo.com cookies in {browser}/{profile}. "
            f"Log in to {instance}.domo.com in that profile, then retry."
        )

    candidates: dict[str, CookieHit] = {}
    for name, host, encrypted, plain in rows:
        if name not in SESSION_COOKIE_NAMES:
            continue
        value = _decrypt(encrypted, key) or (plain or "")
        if not value:
            continue
        # Prefer a cookie scoped to the exact instance over a wildcard domain one.
        existing = candidates.get(name)
        if existing is None or (instance in host and instance not in existing.host):
            candidates[name] = CookieHit(name, value, host, browser, profile)

    for name in SESSION_COOKIE_NAMES:
        if name in candidates:
            return candidates[name]

    seen = sorted({r[0] for r in rows})
    raise CookieError(
        "Found Domo cookies but none of the known session cookies "
        f"({', '.join(SESSION_COOKIE_NAMES)}). Present: {', '.join(seen[:20])}."
    )
