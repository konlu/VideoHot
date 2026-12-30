"""Native macOS WeChat Channels helper (compatible with wx_channel v5.7.9 API).

Provides:
- Selective HTTPS MITM proxy on port 2025 (only intercepts channels.weixin.qq.com
  and res.wx.qq.com; all other HTTPS traffic is transparently TCP-tunneled).
- HTML & JS injection of wx_channel v5.7.9 bridge scripts into WeChat Channels pages.
- Local REST API + RFC 6455 WebSocket Hub (/ws/api) on port 2026.
- Video download & ISAAC64 decryption API on port 2025 (/__wx_channels_api/download_video,
  /__wx_channels_api/batch_progress, /api/downloads/<id>).
- Persistent local Root CA generation, macOS Keychain trust detection & one-click
  installation via native osascript privilege prompt.
- Crash-safe macOS system proxy enable/restore via networksetup.
"""
from __future__ import annotations

import asyncio
import atexit
import base64
import datetime
import gzip
import hashlib
import http.client
import json
import logging
import os
import re
import shlex
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests

try:
    import app_paths
except ImportError:
    from . import app_paths  # type: ignore

logger = logging.getLogger("videohot.wx_helper_macos")

DEFAULT_PROXY_PORT = 2025
DEFAULT_API_PORT = 2026
CA_COMMON_NAME = "VideoHot Channels Helper Root CA"
INJECT_VERSION = "?t=vhmac579"
WX_ENC_PREFIX_LEN = 131072
MITM_HOSTS = frozenset({"channels.weixin.qq.com", "res.wx.qq.com"})
CHANNELS_HTML_PATHS = frozenset({
    "/web/pages/feed",
    "/web/pages/home",
    "/web/pages/profile",
    "/web/pages/account/like",
})
BYPASS_DOMAINS = ("localhost", "127.0.0.1", "*.local", "169.254/16")

_MASK64 = (1 << 64) - 1
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# ============================================================================
# 1. ISAAC64 WeChat Channels Video Decryption (bit-for-bit compatible)
# ============================================================================

class Isaac64:
    """ISAAC64 PRNG matching wx_channel / WechatSphDecrypt for video decryption."""

    def __init__(self, enc_key: int) -> None:
        self.rand_cnt = 255
        self.seed = [0] * 256
        self.mm = [0] * 256
        self.aa = 0
        self.bb = 0
        self.cc = 0
        self._init(enc_key & _MASK64)

    @staticmethod
    def _mix(a: int, b: int, c: int, d: int, e: int, f: int, g: int, h: int):
        m = _MASK64
        a = (a - e) & m; f ^= (h >> 9); h = (h + a) & m
        b = (b - f) & m; g ^= ((a << 9) & m); a = (a + b) & m
        c = (c - g) & m; h ^= (b >> 23); b = (b + c) & m
        d = (d - h) & m; a ^= ((c << 15) & m); c = (c + d) & m
        e = (e - a) & m; b ^= (d >> 14); d = (d + e) & m
        f = (f - b) & m; c ^= ((e << 20) & m); e = (e + f) & m
        g = (g - c) & m; d ^= (f >> 17); f = (f + g) & m
        h = (h - d) & m; e ^= ((g << 14) & m); g = (g + h) & m
        return a, b, c, d, e, f, g, h

    def _init(self, enc_key: int) -> None:
        m = _MASK64
        golden = 0x9E3779B97F4A7C13
        a = b = c = d = e = f = g = h = golden
        self.seed[0] = enc_key
        for _ in range(4):
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
        for i in range(0, 256, 8):
            a = (a + self.seed[i]) & m
            b = (b + self.seed[i + 1]) & m
            c = (c + self.seed[i + 2]) & m
            d = (d + self.seed[i + 3]) & m
            e = (e + self.seed[i + 4]) & m
            f = (f + self.seed[i + 5]) & m
            g = (g + self.seed[i + 6]) & m
            h = (h + self.seed[i + 7]) & m
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
            self.mm[i : i + 8] = [a, b, c, d, e, f, g, h]
        for i in range(0, 256, 8):
            a = (a + self.mm[i]) & m
            b = (b + self.mm[i + 1]) & m
            c = (c + self.mm[i + 2]) & m
            d = (d + self.mm[i + 3]) & m
            e = (e + self.mm[i + 4]) & m
            f = (f + self.mm[i + 5]) & m
            g = (g + self.mm[i + 6]) & m
            h = (h + self.mm[i + 7]) & m
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
            self.mm[i : i + 8] = [a, b, c, d, e, f, g, h]
        self._isaac64()

    def _isaac64(self) -> None:
        m = _MASK64
        self.cc = (self.cc + 1) & m
        self.bb = (self.bb + self.cc) & m
        aa = self.aa
        bb = self.bb
        mm = self.mm
        seed = self.seed
        for i in range(256):
            r = i & 3
            if r == 0:
                aa = (~(aa ^ ((aa << 21) & m))) & m
            elif r == 1:
                aa = (aa ^ (aa >> 5)) & m
            elif r == 2:
                aa = (aa ^ ((aa << 12) & m)) & m
            else:
                aa = (aa ^ (aa >> 33)) & m
            aa = (aa + mm[(i + 128) & 255]) & m
            x = mm[i]
            y = (mm[(x >> 3) & 255] + aa + bb) & m
            mm[i] = y
            bb = (mm[(y >> 11) & 255] + x) & m
            seed[i] = bb
        self.aa = aa
        self.bb = bb

    def next_uint64(self) -> int:
        val = self.seed[self.rand_cnt]
        if self.rand_cnt == 0:
            self._isaac64()
            self.rand_cnt = 255
        else:
            self.rand_cnt -= 1
        return val

    def generate_keystream(self, length: int) -> bytes:
        chunks = []
        remaining = length
        while remaining > 0:
            block = struct.pack(">Q", self.next_uint64())
            if remaining >= 8:
                chunks.append(block)
                remaining -= 8
            else:
                chunks.append(block[:remaining])
                remaining = 0
        return b"".join(chunks)


def decrypt_wx_video_bytes(data: bytes | bytearray, key: int | str, enc_len: int = WX_ENC_PREFIX_LEN) -> bytes:
    """XOR-decrypt the first enc_len bytes of WeChat Channels video data."""
    if not data:
        return bytes(data)
    key_str = str(key or "").strip()
    if not key_str or key_str == "0":
        return bytes(data)
    key_int = int(key_str)
    if key_int <= 0:
        return bytes(data)
    target_len = min(len(data), max(0, int(enc_len)))
    if target_len == 0:
        return bytes(data)
    keystream = Isaac64(key_int).generate_keystream(target_len)
    out = bytearray(data)
    for i in range(target_len):
        out[i] ^= keystream[i]
    return bytes(out)


# ============================================================================
# 2. Local Root CA & Dynamic Leaf TLS Certificates
# ============================================================================

class CertAuthority:
    """Manages persistent Root CA and per-host dynamic leaf certs for MITM."""

    def __init__(self, ca_dir: Path | None = None) -> None:
        self.ca_dir = (ca_dir or (app_paths.data_dir() / "wx-helper-ca")).resolve()
        self.hosts_dir = self.ca_dir / "hosts"
        self.ca_cert_path = self.ca_dir / "ca.crt"
        self.ca_key_path = self.ca_dir / "ca.key"
        self._lock = threading.Lock()
        self._ca_cert = None
        self._ca_key = None
        self._ctx_cache: dict[str, ssl.SSLContext] = {}

    def ensure_ca(self) -> tuple[Path, Path]:
        with self._lock:
            self.ca_dir.mkdir(parents=True, exist_ok=True)
            self.hosts_dir.mkdir(parents=True, exist_ok=True)
            if self.ca_cert_path.is_file() and self.ca_key_path.is_file():
                self._load_ca_locked()
                return self.ca_cert_path, self.ca_key_path

            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.x509.oid import NameOID

            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            now = datetime.datetime.now(datetime.timezone.utc)
            subject = issuer = x509.Name([
                x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VideoHot"),
                x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME),
            ])
            ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(issuer)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        content_commitment=False,
                        key_encipherment=False,
                        data_encipherment=False,
                        key_agreement=False,
                        key_cert_sign=True,
                        crl_sign=True,
                        encipher_only=False,
                        decipher_only=False,
                    ),
                    critical=True,
                )
                .add_extension(ski, critical=False)
                .add_extension(
                    x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                    critical=False,
                )
                .sign(key, hashes.SHA256())
            )
            self.ca_key_path.write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.TraditionalOpenSSL,
                    serialization.NoEncryption(),
                )
            )
            try:
                os.chmod(self.ca_key_path, 0o600)
            except OSError:
                pass
            self.ca_cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            self._ca_cert = cert
            self._ca_key = key
            return self.ca_cert_path, self.ca_key_path

    def _load_ca_locked(self) -> None:
        if self._ca_cert is not None and self._ca_key is not None:
            return
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        self._ca_cert = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
        self._ca_key = serialization.load_pem_private_key(self.ca_key_path.read_bytes(), password=None)

    def get_ca_sha1(self) -> str:
        self.ensure_ca()
        from cryptography.hazmat.primitives import hashes

        assert self._ca_cert is not None
        return self._ca_cert.fingerprint(hashes.SHA1()).hex().upper()

    def get_ssl_context(self, hostname: str) -> ssl.SSLContext:
        host = hostname.strip().lower()
        with self._lock:
            cached = self._ctx_cache.get(host)
            if cached is not None:
                return cached
        self.ensure_ca()
        with self._lock:
            cached = self._ctx_cache.get(host)
            if cached is not None:
                return cached

            from cryptography import x509
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
            from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

            safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", host)
            cert_file = self.hosts_dir / f"{safe_name}.crt"
            key_file = self.hosts_dir / f"{safe_name}.key"

            need_mint = not (cert_file.is_file() and key_file.is_file())
            if not need_mint:
                try:
                    existing = x509.load_pem_x509_certificate(cert_file.read_bytes())
                    existing.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
                    now = datetime.datetime.now(datetime.timezone.utc)
                    if existing.not_valid_after_utc <= now + datetime.timedelta(days=7):
                        need_mint = True
                except Exception:
                    need_mint = True

            if need_mint:
                leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
                now = datetime.datetime.now(datetime.timezone.utc)
                assert self._ca_cert is not None and self._ca_key is not None
                try:
                    ca_ski = self._ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
                    aki = x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski)
                except x509.ExtensionNotFound:
                    aki = x509.AuthorityKeyIdentifier.from_issuer_public_key(self._ca_cert.public_key())
                leaf_cert = (
                    x509.CertificateBuilder()
                    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
                    .issuer_name(self._ca_cert.subject)
                    .public_key(leaf_key.public_key())
                    .serial_number(x509.random_serial_number())
                    .not_valid_before(now - datetime.timedelta(days=1))
                    .not_valid_after(now + datetime.timedelta(days=365))
                    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                    .add_extension(
                        x509.SubjectAlternativeName([x509.DNSName(host)]),
                        critical=False,
                    )
                    .add_extension(
                        x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                        critical=False,
                    )
                    .add_extension(
                        x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()),
                        critical=False,
                    )
                    .add_extension(aki, critical=False)
                    .sign(self._ca_key, hashes.SHA256())
                )
                key_file.write_bytes(
                    leaf_key.private_bytes(
                        serialization.Encoding.PEM,
                        serialization.PrivateFormat.TraditionalOpenSSL,
                        serialization.NoEncryption(),
                    )
                )
                cert_file.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))

            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
            self._ctx_cache[host] = ctx
            return ctx


# ============================================================================
# 3. macOS Keychain & System Proxy Integration
# ============================================================================

def is_cert_trusted_macos(ca: CertAuthority | None = None) -> bool:
    """Check whether our Root CA certificate is installed and trusted in user or system Keychain."""
    if sys.platform != "darwin":
        return False
    ca = ca or CertAuthority()
    if not ca.ca_cert_path.is_file():
        return False
    try:
        sha1 = ca.get_ca_sha1()
        # Check both login keychain and System keychain
        login_kc = str(Path.home() / "Library" / "Keychains" / "login.keychain-db")
        keychains = [kc for kc in (login_kc, "/Library/Keychains/System.keychain") if Path(kc).exists()]
        find_res = subprocess.run(
            ["/usr/bin/security", "find-certificate", "-c", CA_COMMON_NAME, "-a", "-Z", *keychains],
            capture_output=True, text=True, timeout=4,
        )
        if find_res.returncode != 0 or sha1 not in find_res.stdout.upper():
            return False
        # Check user trust settings first, then admin trust settings
        for args in (
            ["/usr/bin/security", "dump-trust-settings"],
            ["/usr/bin/security", "dump-trust-settings", "-d"],
        ):
            trust_res = subprocess.run(args, capture_output=True, text=True, timeout=4)
            if trust_res.returncode == 0 and CA_COMMON_NAME in trust_res.stdout:
                return True
        verify_res = subprocess.run(
            ["/usr/bin/security", "verify-cert", "-c", str(ca.ca_cert_path)],
            capture_output=True, text=True, timeout=4,
        )
        return verify_res.returncode == 0
    except Exception:
        return False


def install_cert_macos(ca: CertAuthority | None = None) -> dict[str, Any]:
    """Install & trust the local Root CA in macOS Keychain.

    On modern macOS (Ventura/Sonoma/Sequoia/macOS 26), running `security add-trusted-cert -d`
    via `osascript ... with administrator privileges` fails with:
      SecTrustSettingsSetTrustSettings: The authorization was denied since no user interaction was possible.
    Running `security add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db`
    directly from the GUI app session triggers the native macOS Touch ID / Keychain trust sheet
    and trusts the CA for WeChat, Safari, WKWebView, and Chrome without admin-session errors.
    """
    if sys.platform != "darwin":
        return {"ok": False, "trusted": False, "error": "仅支持 macOS"}
    ca = ca or CertAuthority()
    ca_cert, _ = ca.ensure_ca()
    if is_cert_trusted_macos(ca):
        return {"ok": True, "trusted": True, "cert_path": str(ca_cert), "message": "根证书已安装并受信任"}

    login_kc = str(Path.home() / "Library" / "Keychains" / "login.keychain-db")
    try:
        res = subprocess.run(
            ["/usr/bin/security", "add-trusted-cert", "-r", "trustRoot", "-k", login_kc, str(ca_cert)],
            capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "trusted": False, "cert_path": str(ca_cert), "error": "等待系统授权超时，请重试"}
    except Exception as exc:
        return {"ok": False, "trusted": False, "cert_path": str(ca_cert), "error": str(exc)}

    if res.returncode == 0 and is_cert_trusted_macos(ca):
        return {"ok": True, "trusted": True, "cert_path": str(ca_cert), "message": "根证书已安装并受信任"}

    err = (res.stderr or res.stdout or "").strip()
    if "User canceled" in err or "-128" in err or "canceled" in err.lower():
        return {"ok": False, "trusted": False, "cert_path": str(ca_cert), "error": "已取消证书安装授权"}

    # Fallback: if running outside a GUI session (no user interaction possible),
    # open Terminal.app with the interactive sudo command so the user can approve it in TTY.
    if "no user interaction was possible" in err.lower():
        cmd = (
            f"sudo /usr/bin/security add-trusted-cert -d -r trustRoot "
            f"-k /Library/Keychains/System.keychain {shlex.quote(str(ca_cert))}"
        )
        osa = f'tell application "Terminal"\nactivate\ndo script "{cmd.replace(chr(92), chr(92)*2).replace(chr(34), chr(92)+chr(34))}"\nend tell'
        try:
            subprocess.Popen(["/usr/bin/osascript", "-e", osa])
            return {
                "ok": False,
                "trusted": False,
                "cert_path": str(ca_cert),
                "error": "已在「终端」中打开根证书安装命令，请在终端输入开机密码完成授权后，再回来点击「检查视频号连接」。",
            }
        except Exception:
            pass
        return {
            "ok": False,
            "trusted": False,
            "cert_path": str(ca_cert),
            "error": f"请在终端执行以下命令安装根证书：{cmd}",
        }

    trusted = is_cert_trusted_macos(ca)
    return {
        "ok": trusted,
        "trusted": trusted,
        "cert_path": str(ca_cert),
        "error": "" if trusted else (err or "安装根证书失败"),
        "message": "根证书已安装并受信任" if trusted else "",
    }


def _parse_networksetup_proxy(output: str) -> dict[str, Any]:
    enabled = False
    server = ""
    port = 0
    for line in output.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "enabled":
            enabled = v.lower() == "yes"
        elif k == "server":
            server = v
        elif k == "port":
            try:
                port = int(v)
            except ValueError:
                port = 0
    return {"enabled": enabled, "server": server, "port": port}


class MacProxyController:
    """Crash-safe macOS system HTTP/HTTPS proxy controller using networksetup.

    Only modifies the primary active network service (detected via default route)
    so it completes in ~0.2s without touching virtual/inactive interfaces.
    Also reports the previous upstream proxy (e.g. Clash 127.0.0.1:7897) so the
    local helper can chain non-Channels traffic transparently without breaking internet.
    """

    def __init__(self, state_file: Path | None = None) -> None:
        self.state_file = (state_file or (app_paths.data_dir() / "wx-helper-proxy-state.json")).resolve()
        self._lock = threading.Lock()
        self._active = False
        self._port = DEFAULT_PROXY_PORT

    @staticmethod
    def _detect_primary_service() -> str | None:
        """Detect the single active macOS network service backing the default route (e.g. Wi-Fi)."""
        if sys.platform != "darwin":
            return None
        try:
            r = subprocess.run(["/sbin/route", "-n", "get", "default"], capture_output=True, text=True, timeout=3)
            iface = ""
            for line in r.stdout.splitlines():
                if "interface:" in line:
                    iface = line.split("interface:", 1)[1].strip()
                    break
            if not iface:
                return None
            hp = subprocess.run(
                ["/usr/sbin/networksetup", "-listallhardwareports"],
                capture_output=True, text=True, timeout=3,
            )
            cur_port = ""
            for line in hp.stdout.splitlines():
                s = line.strip()
                if s.startswith("Hardware Port:"):
                    cur_port = s.split(":", 1)[1].strip()
                elif s.startswith("Device:") and s.split(":", 1)[1].strip() == iface and cur_port:
                    return cur_port
        except Exception:
            pass
        return None

    @staticmethod
    def _list_network_services() -> list[str]:
        if sys.platform != "darwin":
            return []
        primary = MacProxyController._detect_primary_service()
        if primary:
            return [primary]
        try:
            res = subprocess.run(
                ["/usr/sbin/networksetup", "-listallnetworkservices"],
                capture_output=True, text=True, timeout=5,
            )
            if res.returncode != 0:
                return []
            services = []
            for idx, raw in enumerate(res.stdout.splitlines()):
                line = raw.strip()
                if idx == 0 and "denotes" in line.lower():
                    continue
                if not line or line.startswith("*"):
                    continue
                if line in ("Wi-Fi", "Ethernet"):
                    services.append(line)
            return services
        except Exception:
            return []

    @staticmethod
    def _get_service_proxy_state(service: str) -> dict[str, Any] | None:
        try:
            w = subprocess.run(
                ["/usr/sbin/networksetup", "-getwebproxy", service],
                capture_output=True, text=True, timeout=4,
            )
            s = subprocess.run(
                ["/usr/sbin/networksetup", "-getsecurewebproxy", service],
                capture_output=True, text=True, timeout=4,
            )
            b = subprocess.run(
                ["/usr/sbin/networksetup", "-getproxybypassdomains", service],
                capture_output=True, text=True, timeout=4,
            )
            a = subprocess.run(
                ["/usr/sbin/networksetup", "-getautoproxyurl", service],
                capture_output=True, text=True, timeout=4,
            )
            if w.returncode != 0 or s.returncode != 0:
                return None
            bypass = [
                ln.strip() for ln in (b.stdout or "").splitlines()
                if ln.strip() and "there aren't any" not in ln.lower()
            ]
            pac_url = ""
            pac_enabled = False
            if a.returncode == 0:
                for line in a.stdout.splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    kl = k.strip().lower()
                    vs = v.strip()
                    if kl == "url" and vs.lower() != "(null)":
                        pac_url = vs
                    elif kl == "enabled":
                        pac_enabled = vs.lower() == "yes"
            return {
                "web": _parse_networksetup_proxy(w.stdout),
                "secure": _parse_networksetup_proxy(s.stdout),
                "bypass": bypass,
                "auto": {"enabled": pac_enabled, "url": pac_url},
            }
        except Exception:
            return None

    def detect_upstream_proxy(self, exclude_port: int = DEFAULT_PROXY_PORT) -> tuple[str, int] | None:
        """Detect an existing user proxy (e.g. Clash/Shadowrocket 127.0.0.1:7897) to chain to."""
        if sys.platform != "darwin":
            return None
        for svc in self._list_network_services():
            st = self._get_service_proxy_state(svc)
            if not st:
                continue
            for kind in ("secure", "web"):
                entry = st[kind]
                if entry["enabled"] and entry["server"] and entry["port"]:
                    if entry["server"] in ("127.0.0.1", "localhost") and entry["port"] == exclude_port:
                        continue
                    return (str(entry["server"]), int(entry["port"]))
        return None

    def is_proxy_enabled_for_port(self, port: int = DEFAULT_PROXY_PORT) -> bool:
        if sys.platform != "darwin":
            return False
        for svc in self._list_network_services():
            st = self._get_service_proxy_state(svc)
            if not st:
                continue
            sec = st["secure"]
            if sec["enabled"] and sec["server"] in ("127.0.0.1", "localhost") and sec["port"] == port:
                return True
            auto = st.get("auto") or {}
            if auto.get("enabled") and f":{port}/proxy.pac" in str(auto.get("url") or ""):
                return True
        return False

    def enable(self, host: str = "127.0.0.1", port: int = DEFAULT_PROXY_PORT) -> dict[str, Any]:
        """Smart proxy setup:
        - If the active service has NO existing HTTP/HTTPS proxy -> configure PAC
          (http://127.0.0.1:<port>/proxy.pac) so 99.9% of traffic goes DIRECT!
        - If an existing proxy (e.g. Clash/Shadowrocket) is active -> configure
          HTTP/HTTPS proxy and return its upstream address for transparent chaining.
        """
        if sys.platform != "darwin":
            return {"ok": False, "error": "not macOS"}
        with self._lock:
            services = self._list_network_services()
            if not services:
                return {"ok": False, "error": "未找到可用的 macOS 活跃网络服务"}

            saved: dict[str, Any] = {}
            if self.state_file.is_file():
                try:
                    saved = json.loads(self.state_file.read_text(encoding="utf-8"))
                except Exception:
                    saved = {}

            upstream: tuple[str, int] | None = None
            mode = "pac"
            modified: list[str] = []
            errors: list[str] = []
            for svc in services:
                st = self._get_service_proxy_state(svc)
                if st is None:
                    continue
                if svc not in saved:
                    saved[svc] = st
                orig = saved.get(svc) or st
                svc_upstream: tuple[str, int] | None = None
                for kind in ("secure", "web"):
                    entry = (orig.get(kind) or {})
                    if entry.get("enabled") and entry.get("server") and entry.get("port"):
                        if not (entry["server"] in ("127.0.0.1", "localhost") and int(entry["port"]) == port):
                            svc_upstream = (str(entry["server"]), int(entry["port"]))
                            break

                if svc_upstream is not None:
                    mode = "chain"
                    if upstream is None:
                        upstream = svc_upstream
                    bypass = list(dict.fromkeys(list(st["bypass"]) + list(BYPASS_DOMAINS)))
                    cmds = [
                        ["/usr/sbin/networksetup", "-setwebproxy", svc, host, str(port)],
                        ["/usr/sbin/networksetup", "-setsecurewebproxy", svc, host, str(port)],
                        ["/usr/sbin/networksetup", "-setwebproxystate", svc, "on"],
                        ["/usr/sbin/networksetup", "-setsecurewebproxystate", svc, "on"],
                        ["/usr/sbin/networksetup", "-setproxybypassdomains", svc, *bypass],
                    ]
                else:
                    pac_url = f"http://{host}:{port}/proxy.pac"
                    cmds = [
                        ["/usr/sbin/networksetup", "-setautoproxyurl", svc, pac_url],
                        ["/usr/sbin/networksetup", "-setautoproxystate", svc, "on"],
                    ]

                ok_svc = True
                for cmd in cmds:
                    res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                    if res.returncode != 0:
                        ok_svc = False
                        errors.append(f"{svc}: {(res.stderr or res.stdout).strip()}")
                        break
                if ok_svc:
                    modified.append(svc)

            if modified:
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
                self.state_file.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
                self._active = True
                self._port = port
                return {"ok": True, "services": modified, "upstream": upstream, "mode": mode}
            return {"ok": False, "error": "; ".join(errors) or "设置系统代理失败"}

    def restore(self) -> dict[str, Any]:
        if sys.platform != "darwin":
            return {"ok": True, "restored": []}
        with self._lock:
            saved: dict[str, Any] = {}
            if self.state_file.is_file():
                try:
                    saved = json.loads(self.state_file.read_text(encoding="utf-8"))
                except Exception:
                    saved = {}

            restored: list[str] = []
            if saved:
                for svc, st in saved.items():
                    try:
                        web = st.get("web") or {}
                        sec = st.get("secure") or {}
                        bypass = st.get("bypass") or []
                        if web.get("enabled") and web.get("server") and web.get("port"):
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setwebproxy", svc, str(web["server"]), str(web["port"])],
                                capture_output=True, timeout=5,
                            )
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setwebproxystate", svc, "on"],
                                capture_output=True, timeout=5,
                            )
                        else:
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setwebproxystate", svc, "off"],
                                capture_output=True, timeout=5,
                            )
                        if sec.get("enabled") and sec.get("server") and sec.get("port"):
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setsecurewebproxy", svc, str(sec["server"]), str(sec["port"])],
                                capture_output=True, timeout=5,
                            )
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setsecurewebproxystate", svc, "on"],
                                capture_output=True, timeout=5,
                            )
                        else:
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setsecurewebproxystate", svc, "off"],
                                capture_output=True, timeout=5,
                            )
                        if bypass:
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setproxybypassdomains", svc, *bypass],
                                capture_output=True, timeout=5,
                            )
                        else:
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setproxybypassdomains", svc, "Empty"],
                                capture_output=True, timeout=5,
                            )
                        auto = st.get("auto") or {}
                        if auto.get("enabled") and auto.get("url"):
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setautoproxyurl", svc, str(auto["url"])],
                                capture_output=True, timeout=5,
                            )
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setautoproxystate", svc, "on"],
                                capture_output=True, timeout=5,
                            )
                        else:
                            subprocess.run(
                                ["/usr/sbin/networksetup", "-setautoproxystate", svc, "off"],
                                capture_output=True, timeout=5,
                            )
                        restored.append(svc)
                    except Exception:
                        pass
                try:
                    self.state_file.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                # Fallback safety: disable any proxy still pointing to our localhost port
                for svc in self._list_network_services():
                    st = self._get_service_proxy_state(svc)
                    if not st:
                        continue
                    for kind, flag in (("web", "-setwebproxystate"), ("secure", "-setsecurewebproxystate")):
                        entry = st[kind]
                        if entry["enabled"] and entry["server"] in ("127.0.0.1", "localhost") and entry["port"] == self._port:
                            subprocess.run(["/usr/sbin/networksetup", flag, svc, "off"], capture_output=True, timeout=5)
                            if svc not in restored:
                                restored.append(svc)
                    auto = st.get("auto") or {}
                    if auto.get("enabled") and f":{self._port}/proxy.pac" in str(auto.get("url") or ""):
                        subprocess.run(["/usr/sbin/networksetup", "-setautoproxystate", svc, "off"], capture_output=True, timeout=5)
                        if svc not in restored:
                            restored.append(svc)

            self._active = False
            return {"ok": True, "restored": restored}


# ============================================================================
# 4. HTML & JS Injection Engine (ported from wx_channel v5.7.9 script.go)
# ============================================================================

_RE_HTML_SRC_JS = re.compile(r'src="([^"]{1,})\.js"')
_RE_HTML_HREF_JS = re.compile(r'href="([^"]{1,})\.js"')
_RE_JS_DEP = re.compile(r'"js/([^"]{1,})\.js"')
_RE_JS_FROM = re.compile(r'from ?\"([^"]{1,})\.js\"')
_RE_JS_LAZY = re.compile(r'import\("([^"]{1,})\.js"\)')
_RE_JS_IMPORT = re.compile(r'import ?\"([^"]{1,})\.js\"')

_RE_APPEND_BUF = re.compile(r"this\.sourceBuffer\.appendBuffer\(h\),")
_RE_AUTO_CUT = re.compile(r"if\(f\.cmd===re\.MAIN_THREAD_CMD\.AUTO_CUT")
_RE_FINDER_COMMENT_DETAIL = re.compile(r"async\s+finderGetCommentDetail\s*\(([^)]+)\)\s*\{(.*?)\}\s*async", re.S)
_RE_FINDER_COMMENT_LIST = re.compile(r"async\s+finderGetCommentList\s*\(([^)]+)\)\s*\{(.*?)\}\s*async", re.S)
_RE_FINDER_USER_PAGE = re.compile(r"async\s+finderUserPage\s*\(([^)]+)\)\s*\{return(.*?)\}\s*async", re.S)
_RE_FINDER_LIVE_USER_PAGE = re.compile(r"async\s+finderLiveUserPage\s*\(([^)]+)\)\s*\{return(.*?)\}\s*async", re.S)
_RE_EXPORT_BLOCK = re.compile(r"export\s*\{([^}]+)\}")
_RE_EXPORT_OPEN = re.compile(r"export\s*\{")
_RE_WORKER_FMP4 = re.compile(r"fmp4Index:p\.fmp4Index")


def _resolve_assets_dir() -> Path:
    candidates = [
        app_paths.webapp_dir() / "wx_helper_assets",
        Path(__file__).resolve().parent / "wx_helper_assets",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[0]


class ChannelsScriptInjector:
    """Injects wx_channel v5.7.9 bridge scripts into WeChat Channels HTML & JS."""

    ASSET_ORDER = (
        "mitt.umd.js",
        "eventbus.js",
        "utils.js",
        "api_client.js",
        "keep_alive.js",
        "FileSaver.min.js",
        "core.js",
        "decrypt.js",
        "download.js",
        "batch_download.js",
        "feed.js",
        "profile.js",
        "home.js",
    )

    def __init__(self, assets_dir: Path | None = None, version: str = INJECT_VERSION) -> None:
        self.assets_dir = assets_dir or _resolve_assets_dir()
        self.version = version
        self._scripts: dict[str, str] = {}
        self._load_assets()

    def _load_assets(self) -> None:
        for name in self.ASSET_ORDER:
            p = self.assets_dir / name
            if p.is_file():
                self._scripts[name] = p.read_text(encoding="utf-8", errors="replace")
            else:
                self._scripts[name] = ""

    def build_injected_scripts(self, api_port: int = DEFAULT_API_PORT, local_token: str = "") -> str:
        parts: list[str] = []
        bootstrap = [
            f"window.__WX_API_PORT__ = {int(api_port)};",
            f"try {{ localStorage.setItem('__wx_api_ws_port', '{int(api_port)}'); }} catch (e) {{}}",
        ]
        if local_token:
            bootstrap.append(f"window.__WX_LOCAL_TOKEN__ = {json.dumps(local_token)};")
        parts.append(f"<script>{''.join(bootstrap)}</script>")

        for name in self.ASSET_ORDER:
            content = self._scripts.get(name, "")
            if content:
                parts.append(f"<script>{content}</script>")
        return "\n".join(parts)

    def rewrite_html(
        self,
        host: str,
        path: str,
        body: bytes,
        content_type: str,
        *,
        api_port: int = DEFAULT_API_PORT,
        local_token: str = "",
    ) -> tuple[bytes, bool]:
        if "text/html" not in (content_type or "").lower():
            return body, False
        if host.lower() != "channels.weixin.qq.com":
            return body, False

        html = body.decode("utf-8", errors="replace")
        v = self.version
        html = _RE_HTML_SRC_JS.sub(lambda m: f'src="{m.group(1)}.js{v}"', html)
        html = _RE_HTML_HREF_JS.sub(lambda m: f'href="{m.group(1)}.js{v}"', html)

        norm_path = path.rstrip("/") or "/"
        if norm_path in CHANNELS_HTML_PATHS or norm_path.startswith("/web/pages/"):
            injected = self.build_injected_scripts(api_port=api_port, local_token=local_token)
            if "<head>" in html:
                html = html.replace("<head>", "<head>\n" + injected, 1)
            else:
                html = injected + "\n" + html
        return html.encode("utf-8"), True

    def rewrite_js(self, host: str, path: str, body: bytes, content_type: str) -> tuple[bytes, bool, bool]:
        """Returns (new_body, modified, force_no_cache)."""
        ct = (content_type or "").lower()
        if not ("javascript" in ct or "ecmascript" in ct or "text/js" in ct or path.endswith(".js")):
            return body, False, False

        content = body.decode("utf-8", errors="replace")
        v = self.version
        content = _RE_JS_FROM.sub(lambda m: f'from"{m.group(1)}.js{v}"', content)
        content = _RE_JS_DEP.sub(lambda m: f'"js/{m.group(1)}.js{v}"', content)
        content = _RE_JS_LAZY.sub(lambda m: f'import("{m.group(1)}.js{v}")', content)
        content = _RE_JS_IMPORT.sub(lambda m: f'import"{m.group(1)}.js{v}"', content)

        no_cache = False
        if "/t/wx_fed/finder/web/web-finder/res/js/index.publish" in path:
            content = _RE_APPEND_BUF.sub(
                "(() => { if (window.__wx_channels_store__) { window.__wx_channels_store__.buffers.push(h); } })(),this.sourceBuffer.appendBuffer(h),",
                content,
            )
            content = _RE_AUTO_CUT.sub(
                'if(f.cmd==="CUT"){if(window.__wx_channels_store__&&window.__wx_channels_store__.profile){window.__wx_channels_store__.keys[window.__wx_channels_store__.profile.key]=f.decryptor_array;}}\nif(f.cmd===re.MAIN_THREAD_CMD.AUTO_CUT',
                content,
            )
            return content.encode("utf-8"), True, True

        if "/t/wx_fed/finder/web/web-finder/res/js/virtual_svg-icons-register" in path:
            content = _RE_FINDER_COMMENT_DETAIL.sub(
                lambda m: (
                    f"async finderGetCommentDetail({m.group(1)}){{"
                    f"var result=await(async()=>{{{m.group(2)}}})();"
                    f"var feed=result&&result.data&&result.data.object;"
                    f"if(window.WXU&&feed)WXU.emit(WXU.Events.FeedProfileLoaded,feed);"
                    f"return result;}}async"
                ),
                content,
            )
            content = _RE_FINDER_COMMENT_LIST.sub(
                lambda m: (
                    f"async finderGetCommentList({m.group(1)}){{"
                    f"var result=await(async()=>{{{m.group(2)}}})();"
                    f"if(window.WXU&&result&&result.data)WXU.emit(WXU.Events.FeedCommentListLoaded,result.data);"
                    f"return result;}}async"
                ),
                content,
            )
            content = _RE_FINDER_USER_PAGE.sub(
                lambda m: (
                    f"async finderUserPage({m.group(1)}){{"
                    f"var result=await(async()=>{{return{m.group(2)}}})();"
                    f"if(window.WXU&&result&&result.data&&result.data.object)WXU.emit(WXU.Events.UserFeedsLoaded,result.data.object);"
                    f"return result;}}async"
                ),
                content,
            )
            content = _RE_FINDER_LIVE_USER_PAGE.sub(
                lambda m: (
                    f"async finderLiveUserPage({m.group(1)}){{"
                    f"var result=await(async()=>{{return{m.group(2)}}})();"
                    f"if(window.WXU&&result&&result.data&&result.data.object)WXU.emit(WXU.Events.UserLiveReplayLoaded,result.data.object);"
                    f"return result;}}async"
                ),
                content,
            )
            m_export = _RE_EXPORT_BLOCK.search(content)
            if m_export:
                locals_list = []
                for item in m_export.group(1).split(","):
                    p = item.strip()
                    if not p:
                        continue
                    local = p.split(" as ", 1)[0].strip() if " as " in p else p
                    if local:
                        locals_list.append(local)
                if locals_list:
                    api_obj = "{" + ",".join(locals_list) + "}"
                    inject_stmt = f";if(window.WXU)WXU.emit(WXU.Events.APILoaded,{api_obj});export{{"
                    content = _RE_EXPORT_OPEN.sub(lambda _: inject_stmt, content, count=1)
            return content.encode("utf-8"), True, True

        if "worker_release" in path:
            content = _RE_WORKER_FMP4.sub("decryptor_array:p.decryptor_array,fmp4Index:p.fmp4Index", content)
            return content.encode("utf-8"), True, True

        if "connect.publish" in path:
            no_cache = True

        return content.encode("utf-8"), True, no_cache


# ============================================================================
# 5. Video Download & ISAAC64 Decrypt Manager (Port 2025 API)
# ============================================================================

def _safe_filename(name: str, fallback: str = "video") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:80] or fallback)


class DownloadManager:
    """Manages WeChat Channels video downloads + ISAAC64 decryption."""

    def __init__(self, download_dir: Path | None = None) -> None:
        self.download_dir = (download_dir or app_paths.wx_downloads_dir()).resolve()
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.records_path = self.download_dir / "records.json"
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, dict[str, Any]] = {}
        self._load_records()

    def _load_records(self) -> None:
        if not self.records_path.is_file():
            return
        try:
            raw = json.loads(self.records_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._records = raw
        except Exception:
            self._records = {}

    def _save_records_locked(self) -> None:
        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.records_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._records, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.records_path)
        except Exception:
            pass

    def get_record(self, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._records.get(str(video_id))
            return dict(rec) if rec else None

    def get_batch_progress(self) -> dict[str, Any]:
        with self._lock:
            tasks = [dict(t) for t in self._tasks.values()]
        current = next((t for t in tasks if t.get("status") == "downloading"), None)
        return {"tasks": tasks, "currentTask": current}

    def start_download(self, body: dict[str, Any]) -> dict[str, Any]:
        video_url = str(body.get("videoUrl") or body.get("url") or "").strip()
        video_id = str(body.get("videoId") or body.get("id") or "").strip()
        title = str(body.get("title") or "").strip()
        author = str(body.get("author") or "").strip()
        key = str(body.get("key") or body.get("decodeKey") or "").strip()

        if not video_url or not video_id:
            return {"code": 400, "success": False, "error": "videoUrl and videoId are required"}

        with self._lock:
            existing = self._records.get(video_id)
            if existing and existing.get("status") == "completed":
                p = Path(existing.get("filePath") or "")
                if p.is_file() and p.stat().st_size > 0:
                    return {"code": 0, "success": True, "data": dict(existing)}
            task = {
                "id": video_id,
                "videoId": video_id,
                "title": title,
                "author": author,
                "status": "downloading",
                "progress": 0,
                "downloadedMB": 0.0,
                "totalMB": 0.0,
            }
            self._tasks[video_id] = task
            self._records[video_id] = {
                "videoId": video_id,
                "title": title,
                "author": author,
                "status": "downloading",
                "filePath": "",
                "errorMessage": "",
            }
            self._save_records_locked()

        threading.Thread(
            target=self._download_worker,
            args=(video_id, video_url, title, author, key),
            name=f"wx-dl-{video_id[:12]}",
            daemon=True,
        ).start()
        return {"code": 0, "success": True, "data": {"videoId": video_id, "status": "downloading"}}

    def _download_worker(self, video_id: str, video_url: str, title: str, author: str, key: str) -> None:
        self.download_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{_safe_filename(title or video_id, video_id)}_{_safe_filename(video_id, 'v')[:24]}.mp4"
        final_path = self.download_dir / fname
        tmp_path = self.download_dir / (fname + ".part")
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Referer": "https://channels.weixin.qq.com/",
            }
            with requests.get(video_url, headers=headers, stream=True, timeout=(15, 120)) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                key_int = int(key) if key.isdigit() and int(key) > 0 else 0
                keystream = Isaac64(key_int).generate_keystream(WX_ENC_PREFIX_LEN) if key_int else b""

                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        if keystream and downloaded < WX_ENC_PREFIX_LEN:
                            buf = bytearray(chunk)
                            limit = min(len(buf), WX_ENC_PREFIX_LEN - downloaded)
                            for i in range(limit):
                                buf[i] ^= keystream[downloaded + i]
                            fh.write(buf)
                        else:
                            fh.write(chunk)
                        downloaded += len(chunk)
                        with self._lock:
                            t = self._tasks.get(video_id)
                            if t:
                                t["downloadedMB"] = round(downloaded / (1024 * 1024), 2)
                                if total > 0:
                                    t["totalMB"] = round(total / (1024 * 1024), 2)
                                    t["progress"] = min(99, int(downloaded * 100 / total))

            tmp_path.replace(final_path)
            with self._lock:
                self._records[video_id] = {
                    "videoId": video_id,
                    "title": title,
                    "author": author,
                    "status": "completed",
                    "filePath": str(final_path),
                    "errorMessage": "",
                    "decrypted": bool(key_int),
                }
                if video_id in self._tasks:
                    self._tasks[video_id]["status"] = "completed"
                    self._tasks[video_id]["progress"] = 100
                self._save_records_locked()
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                self._records[video_id] = {
                    "videoId": video_id,
                    "title": title,
                    "author": author,
                    "status": "failed",
                    "filePath": "",
                    "errorMessage": str(exc),
                }
                if video_id in self._tasks:
                    self._tasks[video_id]["status"] = "failed"
                self._save_records_locked()


# ============================================================================
# 6. RFC 6455 WebSocket Hub & API Server (Port 2026)
# ============================================================================

class WsClient:
    """Represents a connected WeChat Channels page over WebSocket."""

    def __init__(self, client_id: str, remote_addr: str, writer: asyncio.StreamWriter) -> None:
        self.id = client_id
        self.remote_addr = remote_addr
        self.writer = writer
        self.closed = False
        self.page_path = ""
        self.href = ""
        self.api_ready = False
        self.api_functional = False
        self.methods: dict[str, bool] = {}
        self.active_requests = 0
        self.last_seen = time.monotonic()
        self.last_seen_iso = _utc_iso()
        self._write_lock = asyncio.Lock()

    def touch(self) -> None:
        self.last_seen = time.monotonic()
        self.last_seen_iso = _utc_iso()

    def is_fresh(self, timeout: float = 90.0) -> bool:
        return (not self.closed) and ((time.monotonic() - self.last_seen) <= timeout)

    def supports_key(self, key: str) -> bool:
        if not self.api_ready:
            return False
        if key == "key:channels:contact_list":
            return bool(self.methods.get("finderSearch"))
        if key == "key:channels:feed_list":
            return bool(self.methods.get("finderUserPage"))
        if key in ("key:channels:feed_profile", "key:channels:shared_feed_profile", "key:channels:shared_feed_resolve"):
            return bool(self.methods.get("finderGetCommentDetail"))
        if key == "key:channels:fetch_feed_comment_list":
            return bool(self.methods.get("finderGetCommentList"))
        return True

    def to_status(self, liveness_timeout: float = 90.0) -> dict[str, Any]:
        fresh = self.is_fresh(liveness_timeout)
        return {
            "id": self.id,
            "remote_addr": self.remote_addr,
            "page_path": self.page_path,
            "href": self.href,
            "api_ready": self.api_ready,
            "api_functional": self.api_functional,
            "fresh": fresh,
            "methods": dict(self.methods),
            "active_requests": self.active_requests,
            "last_seen_at": self.last_seen_iso,
            "supports_search": bool(self.methods.get("finderSearch")),
            "supports_feed": bool(self.methods.get("finderUserPage")),
            "supports_profile": bool(self.methods.get("finderGetCommentDetail")),
            "supports_comment": bool(self.methods.get("finderGetCommentList")),
        }

    async def send_json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        frame = _ws_encode_frame(0x1, data)
        async with self._write_lock:
            if self.closed:
                raise ConnectionError("websocket client closed")
            self.writer.write(frame)
            await self.writer.drain()

    async def send_pong(self, payload: bytes = b"") -> None:
        frame = _ws_encode_frame(0xA, payload)
        async with self._write_lock:
            if not self.closed:
                self.writer.write(frame)
                await self.writer.drain()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.writer.write(_ws_encode_frame(0x8, b""))
            await self.writer.drain()
        except Exception:
            pass
        try:
            self.writer.close()
        except Exception:
            pass


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ws_encode_frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


async def _ws_read_frame(reader: asyncio.StreamReader) -> tuple[bool, int, bytes] | None:
    try:
        head = await reader.readexactly(2)
    except (asyncio.IncompleteReadError, ConnectionError, OSError):
        return None
    b1, b2 = head[0], head[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length else b""
    if masked and payload:
        n = len(payload)
        mask_rep = (mask_key * ((n >> 2) + 1))[:n]
        payload = (int.from_bytes(payload, "big") ^ int.from_bytes(mask_rep, "big")).to_bytes(n, "big")
    return fin, opcode, payload


class WsHub:
    """Routes HTTP API calls to connected WeChat Channels WebSocket clients."""

    def __init__(self, liveness_timeout: float = 90.0) -> None:
        self.liveness_timeout = liveness_timeout
        self._clients: dict[str, WsClient] = {}
        self._pending: dict[str, asyncio.Future] = {}
        self._seq = 0
        self._radar_targets: list[dict[str, Any]] = []

    def register(self, client: WsClient) -> None:
        self._clients[client.id] = client

    def unregister(self, client: WsClient) -> None:
        self._clients.pop(client.id, None)
        client.closed = True

    def handle_text_message(self, client: WsClient, raw_text: str) -> dict[str, Any] | None:
        client.touch()
        try:
            msg = json.loads(raw_text)
        except ValueError:
            return None
        msg_type = msg.get("type")
        data = msg.get("data")
        if msg_type == "ping":
            return {"type": "pong"}
        if msg_type == "client_state" and isinstance(data, dict):
            client.page_path = str(data.get("pagePath") or "")
            client.href = str(data.get("href") or "")
            client.api_ready = bool(data.get("apiReady"))
            client.api_functional = bool(data.get("apiFunctional"))
            methods = data.get("methods")
            if isinstance(methods, dict):
                client.methods = {str(k): bool(v) for k, v in methods.items()}
            return None
        if msg_type == "api_response" and isinstance(data, dict):
            req_id = str(data.get("id") or "")
            fut = self._pending.pop(req_id, None)
            if fut and not fut.done():
                fut.set_result(data)
            return None
        return None

    def _select_client(self, key: str) -> WsClient | None:
        candidates = [
            c for c in self._clients.values()
            if c.is_fresh(self.liveness_timeout) and c.supports_key(key)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda c: (c.active_requests, -c.last_seen))
        return candidates[0]

    async def call_api(self, key: str, body: dict[str, Any], timeout: float = 45.0) -> dict[str, Any]:
        client = self._select_client(key)
        if client is None:
            raise LookupError("no ready client")
        self._seq += 1
        req_id = f"mac_{int(time.time() * 1000)}_{self._seq}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        client.active_requests += 1
        try:
            await client.send_json({
                "type": "api_call",
                "data": {"id": req_id, "key": key, "body": body},
            })
            resp = await asyncio.wait_for(fut, timeout=timeout)
            err_code = int(resp.get("errCode") or 0)
            if err_code != 0:
                raise RuntimeError(str(resp.get("errMsg") or f"page api error {err_code}"))
            return resp.get("data")
        finally:
            self._pending.pop(req_id, None)
            client.active_requests = max(0, client.active_requests - 1)

    def status_payload(self, *, proxy_enabled: bool, cert_trusted: bool) -> dict[str, Any]:
        client_list = [c.to_status(self.liveness_timeout) for c in self._clients.values() if not c.closed]
        fresh_clients = sum(1 for c in client_list if c["fresh"])
        ready_clients = sum(1 for c in client_list if c["fresh"] and c["api_ready"])
        search_ready = sum(1 for c in client_list if c["fresh"] and c["supports_search"])
        share_ready = sum(1 for c in client_list if c["fresh"] and c["supports_profile"])
        return {
            "clients": len(client_list),
            "fresh_clients": fresh_clients,
            "ready_clients": ready_clients,
            "search_ready_clients": search_ready,
            "connected": search_ready > 0,
            "client_list": client_list,
            "platforms": [
                {
                    "platform": "wxchannels",
                    "key": "wxchannels:page",
                    "name": "WeChat Channels page",
                    "status": "available" if ready_clients > 0 else "unavailable",
                    "available": ready_clients > 0,
                    "fresh_clients": fresh_clients,
                    "ready_clients": ready_clients,
                },
                {
                    "platform": "wxchannels",
                    "key": "wxchannels:sph",
                    "name": "WeChat Channels shared link",
                    "status": "available" if share_ready > 0 else "unavailable",
                    "available": share_ready > 0,
                    "fresh_clients": fresh_clients,
                    "ready_clients": share_ready,
                },
            ],
            "runtime": {
                "platform": sys.platform,
                "injection": {
                    "started": True,
                    "proxy_enabled": proxy_enabled,
                    "cert_trusted": cert_trusted,
                },
            },
        }


# ============================================================================
# 7. HTTP Parsing Helpers & Selective MITM Proxy + API Servers
# ============================================================================

async def _read_http_request(reader: asyncio.StreamReader, max_body: int = 10 * 1024 * 1024):
    """Read an HTTP/1.x request line, headers, and body."""
    try:
        raw_head = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError):
        return None
    head_text = raw_head[:-4].decode("latin-1", errors="replace")
    lines = head_text.split("\r\n")
    if not lines or " " not in lines[0]:
        return None
    parts = lines[0].split(" ", 2)
    if len(parts) < 2:
        return None
    method = parts[0].upper()
    target = parts[1]
    version = parts[2] if len(parts) > 2 else "HTTP/1.1"
    headers: dict[str, str] = {}
    raw_headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k_s = k.strip()
        v_s = v.strip()
        raw_headers.append((k_s, v_s))
        headers[k_s.lower()] = v_s

    body = b""
    if headers.get("transfer-encoding", "").lower() == "chunked":
        chunks = []
        total = 0
        while True:
            size_line = await reader.readuntil(b"\r\n")
            size = int(size_line.strip().split(b";", 1)[0], 16)
            if size == 0:
                await reader.readuntil(b"\r\n")
                break
            total += size
            if total > max_body:
                raise ValueError("request body too large")
            chunk = await reader.readexactly(size)
            await reader.readexactly(2)
            chunks.append(chunk)
        body = b"".join(chunks)
    elif "content-length" in headers:
        try:
            length = int(headers["content-length"])
        except ValueError:
            length = 0
        if length > max_body:
            raise ValueError("request body too large")
        if length > 0:
            body = await reader.readexactly(length)

    return method, target, version, headers, raw_headers, body


def _http_json_response(
    status_code: int,
    payload: Any,
    *,
    reason: str = "OK",
    extra_headers: dict[str, str] | None = None,
) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = [
        f"HTTP/1.1 {status_code} {reason}",
        "Content-Type: application/json; charset=utf-8",
        f"Content-Length: {len(body)}",
        "Access-Control-Allow-Origin: *",
        "Access-Control-Allow-Headers: Content-Type, X-Local-Auth",
        "Access-Control-Allow-Methods: GET, POST, PUT, PATCH, DELETE, OPTIONS",
        "Connection: close",
    ]
    if extra_headers:
        for k, v in extra_headers.items():
            hdrs.append(f"{k}: {v}")
    return ("\r\n".join(hdrs) + "\r\n\r\n").encode("latin-1") + body


def _decompress_body(body: bytes, encoding: str) -> bytes:
    enc = (encoding or "").lower().strip()
    if not enc or enc == "identity":
        return body
    if "gzip" in enc:
        try:
            return gzip.decompress(body)
        except Exception:
            return body
    if "deflate" in enc:
        try:
            return zlib.decompress(body)
        except Exception:
            try:
                return zlib.decompress(body, -zlib.MAX_WBITS)
            except Exception:
                return body
    return body


async def _pipe_streams(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await src.read(65536)
            if not data:
                break
            dst.write(data)
            await dst.drain()
    except Exception:
        pass
    finally:
        try:
            dst.close()
        except Exception:
            pass


class MacWxHelperServer:
    """Runs the MITM proxy (port 2025) and API/WS server (port 2026) in an asyncio loop."""

    def __init__(
        self,
        *,
        proxy_port: int = DEFAULT_PROXY_PORT,
        api_port: int = DEFAULT_API_PORT,
        host: str = "127.0.0.1",
        token: str = "",
        ca: CertAuthority | None = None,
        injector: ChannelsScriptInjector | None = None,
        downloads: DownloadManager | None = None,
        proxy_controller: MacProxyController | None = None,
        manage_system_proxy: bool = True,
    ) -> None:
        self.host = host
        self.proxy_port = int(proxy_port)
        self.api_port = int(api_port)
        self.token = token.strip()
        self.ca = ca or CertAuthority()
        self.injector = injector or ChannelsScriptInjector()
        self.downloads = downloads or DownloadManager()
        self.proxy_controller = proxy_controller or MacProxyController()
        self.manage_system_proxy = manage_system_proxy
        self.hub = WsHub()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._start_error: Exception | None = None
        self._proxy_server: asyncio.AbstractServer | None = None
        self._api_server: asyncio.AbstractServer | None = None
        self._running = False
        self._proxy_enabled = False
        self._proxy_mode = "manual"
        self._upstream_proxy: tuple[str, int] | None = None
        self._log_path = app_paths.data_dir() / "logs" / "wx_helper_macos.log"

    def _log(self, msg: str) -> None:
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{ts}] {msg}\n")
        except Exception:
            pass

    @property
    def running(self) -> bool:
        return self._running

    def start(self, *, enable_system_proxy: bool | None = None, wait_timeout: float = 5.0) -> dict[str, Any]:
        if self._running:
            return {"ok": True, "already_running": True, "proxy_port": self.proxy_port, "api_port": self.api_port}
        self.ca.ensure_ca()
        self._ready_event.clear()
        self._start_error = None
        use_sys_proxy = self.manage_system_proxy if enable_system_proxy is None else enable_system_proxy
        self.manage_system_proxy = bool(use_sys_proxy)

        # Always detect existing user proxy (e.g. Clash 127.0.0.1:7897) BEFORE modifying system proxy
        if sys.platform == "darwin":
            self._upstream_proxy = self.proxy_controller.detect_upstream_proxy(exclude_port=self.proxy_port)

        self._thread = threading.Thread(target=self._run_loop, name="vca-wx-helper-macos", daemon=True)
        self._thread.start()
        if not self._ready_event.wait(timeout=wait_timeout):
            return {"ok": False, "error": "启动视频号助手超时"}
        if self._start_error is not None:
            return {"ok": False, "error": str(self._start_error)}

        proxy_res: dict[str, Any] = {"ok": True}
        if use_sys_proxy and sys.platform == "darwin":
            proxy_res = self.proxy_controller.enable(self.host, self.proxy_port)
            self._proxy_enabled = bool(proxy_res.get("ok"))
            self._proxy_mode = str(proxy_res.get("mode") or "pac") if self._proxy_enabled else "manual"
            if proxy_res.get("upstream"):
                self._upstream_proxy = proxy_res["upstream"]
        else:
            self._proxy_enabled = False
            self._proxy_mode = "manual"

        self._log(
            f"started proxy=:{self.proxy_port} api=:{self.api_port} "
            f"sys_proxy={self._proxy_enabled} mode={self._proxy_mode} upstream={self._upstream_proxy}"
        )
        return {
            "ok": True,
            "proxy_port": self.proxy_port,
            "api_port": self.api_port,
            "proxy_enabled": self._proxy_enabled,
            "proxy_mode": self._proxy_mode,
            "upstream_proxy": f"{self._upstream_proxy[0]}:{self._upstream_proxy[1]}" if self._upstream_proxy else "",
            "proxy_error": "" if proxy_res.get("ok") else str(proxy_res.get("error") or ""),
        }

    def stop(self) -> dict[str, Any]:
        self._running = False
        restore_res = {"ok": True, "restored": []}
        if self.manage_system_proxy and sys.platform == "darwin":
            restore_res = self.proxy_controller.restore()
            self._proxy_enabled = False

        loop = self._loop
        if loop and loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._shutdown_servers(), loop)
            try:
                fut.result(timeout=3.0)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        self._loop = None
        return {"ok": True, "restored": restore_res.get("restored", [])}

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._start_servers())
            self._running = True
            self._ready_event.set()
            loop.run_forever()
        except Exception as exc:
            self._start_error = exc
            self._ready_event.set()
        finally:
            try:
                loop.run_until_complete(self._shutdown_servers())
            except Exception:
                pass
            loop.close()
            self._running = False

    async def _start_servers(self) -> None:
        self._proxy_server = await asyncio.start_server(
            self._handle_proxy_client, self.host, self.proxy_port, limit=16 * 1024 * 1024,
        )
        self._api_server = await asyncio.start_server(
            self._handle_api_client, self.host, self.api_port, limit=16 * 1024 * 1024,
        )
        # Update actual bound ports if port=0 was passed (for unit tests)
        if self._proxy_server.sockets:
            self.proxy_port = self._proxy_server.sockets[0].getsockname()[1]
        if self._api_server.sockets:
            self.api_port = self._api_server.sockets[0].getsockname()[1]

    async def _shutdown_servers(self) -> None:
        for srv in (self._proxy_server, self._api_server):
            if srv is not None:
                srv.close()
                try:
                    await srv.wait_closed()
                except Exception:
                    pass
        self._proxy_server = None
        self._api_server = None
        for client in list(self.hub._clients.values()):
            await client.close()

    def _check_auth(self, headers: dict[str, str], query: dict[str, list[str]]) -> bool:
        if not self.token:
            return True
        if headers.get("x-local-auth", "") == self.token:
            return True
        toks = query.get("token") or []
        return bool(toks and toks[0] == self.token)

    # ---- Port 2025: Selective MITM Proxy + Download API ----

    async def _handle_proxy_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req = await _read_http_request(reader)
            if req is None:
                return
            method, target, version, headers, raw_headers, body = req

            if method == "CONNECT":
                await self._handle_connect(target, reader, writer)
                return

            # Direct local HTTP request (not proxy absolute-URI)
            if target.startswith("/"):
                resp = await self._dispatch_local_2025(method, target, headers, body)
                writer.write(resp)
                await writer.drain()
                return

            # Plain HTTP proxy request (e.g. GET http://example.com/path HTTP/1.1)
            parsed = urlparse(target)
            if parsed.hostname in ("127.0.0.1", "localhost") and (parsed.port or 80) == self.proxy_port:
                rel = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = await self._dispatch_local_2025(method, rel, headers, body)
                writer.write(resp)
                await writer.drain()
                return

            await self._forward_plain_http(method, parsed, raw_headers, body, writer)
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_connect(self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host, _, port_str = target.rpartition(":")
        if not host:
            host, port = target, 443
        else:
            try:
                port = int(port_str)
            except ValueError:
                port = 443
        host_clean = host.strip("[]").lower()

        if host_clean not in MITM_HOSTS:
            # Transparent TCP tunnel — ZERO TLS interception for non-Channels traffic.
            # If user had an upstream proxy (e.g. Clash/Shadowrocket), chain through it,
            # and automatically fall back to direct TCP if the upstream proxy was turned off!
            up_reader = None
            up_writer = None
            if self._upstream_proxy:
                try:
                    u_host, u_port = self._upstream_proxy
                    up_reader, up_writer = await asyncio.wait_for(
                        asyncio.open_connection(u_host, u_port), timeout=6.0,
                    )
                    up_writer.write(
                        f"CONNECT {host_clean}:{port} HTTP/1.1\r\nHost: {host_clean}:{port}\r\n\r\n".encode("latin-1")
                    )
                    await up_writer.drain()
                    up_head = await asyncio.wait_for(up_reader.readuntil(b"\r\n\r\n"), timeout=6.0)
                    if b" 200 " not in up_head.split(b"\r\n", 1)[0]:
                        up_writer.close()
                        up_reader = up_writer = None
                except Exception:
                    if up_writer is not None:
                        try:
                            up_writer.close()
                        except Exception:
                            pass
                    up_reader = up_writer = None
            if up_reader is None or up_writer is None:
                try:
                    up_reader, up_writer = await asyncio.wait_for(
                        asyncio.open_connection(host_clean, port), timeout=15.0,
                    )
                except Exception:
                    writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(
                _pipe_streams(reader, up_writer),
                _pipe_streams(up_reader, writer),
                return_exceptions=True,
            )
            return

        # Selective MITM for channels.weixin.qq.com & res.wx.qq.com
        self._log(f"MITM CONNECT {host_clean}:{port}")
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()

        loop = asyncio.get_running_loop()
        ssl_ctx = self.ca.get_ssl_context(host_clean)
        transport = writer.transport
        protocol = transport.get_protocol()
        try:
            new_transport = await loop.start_tls(transport, protocol, ssl_ctx, server_side=True)
        except Exception as exc:
            self._log(f"MITM TLS handshake failed for {host_clean}: {exc}")
            return
        tls_writer = asyncio.StreamWriter(new_transport, protocol, reader, loop)

        try:
            req = await _read_http_request(reader)
            if req is not None:
                method, path, _ver, headers, raw_headers, body = req
                if path.startswith("/__wx_channels_api/"):
                    resp_bytes = await self._dispatch_local_2025(method, path, headers, body)
                else:
                    resp_bytes = await asyncio.to_thread(
                        self._upstream_https_fetch_and_rewrite,
                        host_clean, port, method, path, raw_headers, body,
                    )
                tls_writer.write(resp_bytes)
                await tls_writer.drain()
        except Exception as exc:
            self._log(f"MITM request error for {host_clean}: {exc}")
        finally:
            try:
                tls_writer.close()
            except Exception:
                pass

    def _upstream_https_fetch_and_rewrite(
        self,
        host: str,
        port: int,
        method: str,
        path: str,
        raw_headers: list[tuple[str, str]],
        body: bytes,
    ) -> bytes:
        conn = http.client.HTTPSConnection(host, port, timeout=30)
        try:
            fwd_headers: dict[str, str] = {}
            for k, v in raw_headers:
                kl = k.lower()
                if kl in ("proxy-connection", "proxy-authorization", "keep-alive", "transfer-encoding"):
                    continue
                if kl == "accept-encoding":
                    # Request gzip/identity only so we can cleanly decompress without brotli dependency
                    fwd_headers[k] = "gzip, deflate"
                    continue
                fwd_headers[k] = v
            fwd_headers.setdefault("Host", host)
            conn.request(method, path, body=body if body else None, headers=fwd_headers)
            resp = conn.getresponse()
            raw_body = resp.read()
            resp_headers = resp.getheaders()
            status = resp.status
            reason = resp.reason or "OK"
        except Exception as exc:
            err = f"Upstream error: {exc}".encode("utf-8")
            return (
                f"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain\r\n"
                f"Content-Length: {len(err)}\r\nConnection: close\r\n\r\n"
            ).encode("latin-1") + err
        finally:
            try:
                conn.close()
            except Exception:
                pass

        ct = ""
        ce = ""
        for k, v in resp_headers:
            kl = k.lower()
            if kl == "content-type":
                ct = v
            elif kl == "content-encoding":
                ce = v

        parsed_path = urlparse(path).path
        should_inspect = (
            status == 200
            and (
                ("text/html" in ct.lower() and host == "channels.weixin.qq.com")
                or ("javascript" in ct.lower() or "ecmascript" in ct.lower() or parsed_path.endswith(".js"))
            )
        )

        out_body = raw_body
        modified = False
        force_no_cache = False
        if should_inspect:
            plain = _decompress_body(raw_body, ce)
            if "text/html" in ct.lower() and host == "channels.weixin.qq.com":
                out_body, modified = self.injector.rewrite_html(
                    host, parsed_path, plain, ct, api_port=self.api_port, local_token=self.token,
                )
                force_no_cache = modified
            else:
                out_body, modified, force_no_cache = self.injector.rewrite_js(host, parsed_path, plain, ct)

        out_headers: list[str] = [f"HTTP/1.1 {status} {reason}"]
        for k, v in resp_headers:
            kl = k.lower()
            if kl in ("transfer-encoding", "content-length", "connection"):
                continue
            if modified and kl in ("content-encoding", "etag", "content-security-policy", "content-security-policy-report-only"):
                continue
            if force_no_cache and kl in ("cache-control", "pragma", "expires"):
                continue
            out_headers.append(f"{k}: {v}")

        if force_no_cache:
            out_headers.append("Cache-Control: no-cache, no-store, must-revalidate")
            out_headers.append("Pragma: no-cache")
            out_headers.append("Expires: 0")
        out_headers.append(f"Content-Length: {len(out_body)}")
        out_headers.append("Connection: close")
        return ("\r\n".join(out_headers) + "\r\n\r\n").encode("latin-1") + out_body

    async def _forward_plain_http(
        self,
        method: str,
        parsed,
        raw_headers: list[tuple[str, str]],
        body: bytes,
        writer: asyncio.StreamWriter,
    ) -> None:
        host = parsed.hostname or ""
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        def _fetch() -> bytes:
            conn = http.client.HTTPConnection(host, port, timeout=20)
            try:
                fwd = {k: v for k, v in raw_headers if k.lower() not in ("proxy-connection", "proxy-authorization")}
                conn.request(method, path, body=body if body else None, headers=fwd)
                resp = conn.getresponse()
                data = resp.read()
                hdrs = [f"HTTP/1.1 {resp.status} {resp.reason}"]
                for k, v in resp.getheaders():
                    if k.lower() not in ("transfer-encoding", "content-length", "connection"):
                        hdrs.append(f"{k}: {v}")
                hdrs.append(f"Content-Length: {len(data)}")
                hdrs.append("Connection: close")
                return ("\r\n".join(hdrs) + "\r\n\r\n").encode("latin-1") + data
            finally:
                conn.close()

        resp_bytes = await asyncio.to_thread(_fetch)
        writer.write(resp_bytes)
        await writer.drain()

    async def _dispatch_local_2025(self, method: str, target: str, headers: dict[str, str], body: bytes) -> bytes:
        if method == "OPTIONS":
            return _http_json_response(200, {"ok": True})
        parsed = urlparse(target)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/proxy.pac":
            pac = (
                "function FindProxyForURL(url, host) {\n"
                '  if (host === "channels.weixin.qq.com" || host === "res.wx.qq.com") {\n'
                f'    return "PROXY {self.host}:{self.proxy_port}";\n'
                "  }\n"
                '  return "DIRECT";\n'
                "}\n"
            ).encode("utf-8")
            hdrs = [
                "HTTP/1.1 200 OK",
                "Content-Type: application/x-ns-proxy-autoconfig; charset=utf-8",
                f"Content-Length: {len(pac)}",
                "Cache-Control: no-cache",
                "Connection: close",
            ]
            return ("\r\n".join(hdrs) + "\r\n\r\n").encode("latin-1") + pac

        if path == "/__wx_channels_api/download_video" and method == "POST":
            if not self._check_auth(headers, query):
                return _http_json_response(401, {"code": 401, "message": "unauthorized"}, reason="Unauthorized")
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except ValueError:
                return _http_json_response(400, {"code": 400, "success": False, "error": "invalid json"}, reason="Bad Request")
            res = self.downloads.start_download(payload)
            return _http_json_response(200 if res.get("code") == 0 else 400, res)

        if path == "/__wx_channels_api/batch_progress":
            if not self._check_auth(headers, query):
                return _http_json_response(401, {"code": 401, "message": "unauthorized"}, reason="Unauthorized")
            return _http_json_response(200, {"code": 0, "data": self.downloads.get_batch_progress()})

        if path.startswith("/api/downloads/"):
            if not self._check_auth(headers, query):
                return _http_json_response(401, {"code": 401, "message": "unauthorized"}, reason="Unauthorized")
            video_id = unquote(path[len("/api/downloads/"):]).strip("/")
            rec = self.downloads.get_record(video_id)
            if not rec:
                return _http_json_response(404, {"code": 404, "message": "not found"}, reason="Not Found")
            return _http_json_response(200, {"code": 0, "data": rec})

        if path.startswith("/__wx_channels_api/"):
            return _http_json_response(200, {"code": 0, "ok": True})

        if path == "/api/health":
            return _http_json_response(200, {"code": 0, "ok": True, "platform": sys.platform})

        return _http_json_response(404, {"code": 404, "message": "not found"}, reason="Not Found")

    # ---- Port 2026: REST API + RFC 6455 WebSocket Hub ----

    async def _handle_api_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req = await _read_http_request(reader)
            if req is None:
                return
            method, target, _ver, headers, _raw_headers, body = req
            parsed = urlparse(target)
            path = parsed.path
            query = parse_qs(parsed.query)

            if headers.get("upgrade", "").lower() == "websocket" and path in ("/ws/api", "/ws"):
                await self._handle_websocket(reader, writer, headers, query)
                return

            resp = await self._dispatch_api_2026(method, path, query, headers, body)
            writer.write(resp)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_websocket(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        headers: dict[str, str],
        query: dict[str, list[str]],
    ) -> None:
        if not self._check_auth(headers, query):
            writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        ws_key = headers.get("sec-websocket-key", "")
        if not ws_key:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return

        accept = base64.b64encode(hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(handshake.encode("ascii"))
        await writer.drain()

        peer = writer.get_extra_info("peername")
        remote = f"{peer[0]}:{peer[1]}" if isinstance(peer, tuple) and len(peer) >= 2 else "local"
        client = WsClient(f"c_{id(writer)}_{int(time.time() * 1000)}", remote, writer)
        self.hub.register(client)
        self._log(f"WS connected: {remote}")
        frag_chunks: list[bytes] = []
        frag_active = False
        try:
            while not client.closed:
                frame = await _ws_read_frame(reader)
                if frame is None:
                    break
                fin, opcode, payload = frame
                if opcode == 0x8:  # Close
                    break
                if opcode == 0x9:  # Ping (control frame, may interleave fragments)
                    await client.send_pong(payload)
                    client.touch()
                elif opcode == 0xA:  # Pong
                    client.touch()
                elif opcode in (0x1, 0x2):  # Text / Binary start
                    if fin:
                        frag_chunks.clear()
                        frag_active = False
                        full_payload = payload
                    else:
                        frag_chunks = [payload]
                        frag_active = True
                        continue
                    reply = self.hub.handle_text_message(client, full_payload.decode("utf-8", errors="replace"))
                    if reply is not None:
                        await client.send_json(reply)
                elif opcode == 0x0 and frag_active:  # Continuation frame
                    frag_chunks.append(payload)
                    if fin:
                        full_payload = b"".join(frag_chunks)
                        frag_chunks.clear()
                        frag_active = False
                        reply = self.hub.handle_text_message(client, full_payload.decode("utf-8", errors="replace"))
                        if reply is not None:
                            await client.send_json(reply)
        finally:
            self.hub.unregister(client)
            await client.close()

    async def _dispatch_api_2026(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        headers: dict[str, str],
        body: bytes,
    ) -> bytes:
        if method == "OPTIONS":
            return _http_json_response(200, {"ok": True})
        if not self._check_auth(headers, query):
            return _http_json_response(401, {"code": 401, "message": "unauthorized"}, reason="Unauthorized")

        def _json_body() -> dict[str, Any]:
            if not body:
                return {}
            try:
                obj = json.loads(body.decode("utf-8"))
                return obj if isinstance(obj, dict) else {}
            except ValueError:
                return {}

        def _param(name: str, default: str = "") -> str:
            if method == "POST":
                data = _json_body()
                if name in data and data[name] is not None:
                    return str(data[name])
            vals = query.get(name)
            return vals[0] if vals else default

        if path == "/api/health":
            return _http_json_response(200, {"code": 0, "ok": True, "platform": sys.platform})

        if path == "/api/channels/status":
            cert_trusted = is_cert_trusted_macos(self.ca) if sys.platform == "darwin" else True
            data = self.hub.status_payload(proxy_enabled=self._proxy_enabled, cert_trusted=cert_trusted)
            return _http_json_response(200, {"code": 0, "data": data})

        if path == "/api/channels/contact/search":
            keyword = _param("keyword").strip()
            if not keyword:
                return _http_json_response(400, {"code": 400, "message": "keyword is required"}, reason="Bad Request")
            next_marker = _param("next_marker")
            return await self._proxy_ws_api(
                "key:channels:contact_list",
                {"keyword": keyword, "type": 1, "next_marker": next_marker},
            )

        if path == "/api/channels/feed/search":
            keyword = _param("keyword").strip()
            if not keyword:
                return _http_json_response(400, {"code": 400, "message": "keyword is required"}, reason="Bad Request")
            next_marker = _param("next_marker")
            return await self._proxy_ws_api(
                "key:channels:contact_list",
                {"keyword": keyword, "type": 3, "next_marker": next_marker},
            )

        if path == "/api/channels/contact/feed/list":
            username = _param("username").strip()
            if not username:
                return _http_json_response(400, {"code": 400, "message": "username is required"}, reason="Bad Request")
            next_marker = _param("next_marker")
            return await self._proxy_ws_api(
                "key:channels:feed_list",
                {"username": username, "next_marker": next_marker},
            )

        if path == "/api/channels/feed/profile":
            req_body = {
                "objectId": _param("object_id") or _param("objectId"),
                "nonceId": _param("nonce_id") or _param("nonceId"),
                "url": _param("url"),
            }
            key = "key:channels:shared_feed_profile" if "/sph/" in req_body["url"] else "key:channels:feed_profile"
            return await self._proxy_ws_api(key, req_body)

        if path == "/api/channels/shared_feed/profile":
            req_body = {
                "objectId": _param("object_id") or _param("objectId"),
                "nonceId": _param("nonce_id") or _param("nonceId"),
                "url": _param("url"),
            }
            return await self._proxy_ws_api("key:channels:shared_feed_profile", req_body)

        if path == "/api/channels/share/resolve" and method == "POST":
            payload = _json_body()
            urls = payload.get("urls") or []
            if not isinstance(urls, list) or not urls:
                return _http_json_response(400, {"code": 400, "message": "urls is required"}, reason="Bad Request")
            resolved = []
            failed = []
            for raw_url in urls[:50]:
                u = str(raw_url or "").strip()
                if not u:
                    continue
                try:
                    data = await self.hub.call_api("key:channels:shared_feed_resolve", {"url": u}, timeout=25.0)
                    obj = (data or {}).get("data", data)
                    if isinstance(obj, dict) and isinstance(obj.get("object"), dict):
                        feed = obj["object"]
                        desc = feed.get("objectDesc") or {}
                        media = (desc.get("media") or [{}])[0]
                        contact = feed.get("contact") or {}
                        resolved.append({
                            "inputUrl": u,
                            "channel": "page",
                            "id": str(feed.get("id") or ""),
                            "title": desc.get("description") or "",
                            "authorName": contact.get("nickname") or feed.get("nickname") or "",
                            "url": (media.get("url") or "") + (media.get("urlToken") or ""),
                            "key": str(media.get("decodeKey") or ""),
                            "coverUrl": media.get("coverUrl") or media.get("thumbUrl") or "",
                            "object": feed,
                        })
                    else:
                        failed.append({"inputUrl": u, "errorCode": "empty", "error": "未解析到视频内容"})
                except Exception as exc:
                    failed.append({"inputUrl": u, "errorCode": "resolve_failed", "error": str(exc)})
            return _http_json_response(200, {"code": 0, "data": {"resolved": resolved, "failed": failed}})

        if path.startswith("/api/v1/radar/targets"):
            if method == "GET":
                return _http_json_response(200, {"code": 0, "data": list(self.hub._radar_targets)})
            if method == "POST":
                item = _json_body()
                item.setdefault("id", f"t_{len(self.hub._radar_targets) + 1}")
                self.hub._radar_targets.append(item)
                return _http_json_response(200, {"code": 0, "data": item})
            return _http_json_response(200, {"code": 0, "data": {"ok": True}})

        if path.startswith("/api/downloads/"):
            video_id = unquote(path[len("/api/downloads/"):]).strip("/")
            rec = self.downloads.get_record(video_id)
            if not rec:
                return _http_json_response(404, {"code": 404, "message": "not found"}, reason="Not Found")
            return _http_json_response(200, {"code": 0, "data": rec})

        return _http_json_response(404, {"code": 404, "message": f"unknown endpoint: {path}"}, reason="Not Found")

    async def _proxy_ws_api(self, key: str, body: dict[str, Any]) -> bytes:
        try:
            data = await self.hub.call_api(key, body, timeout=45.0)
            return _http_json_response(200, {"code": 0, "data": data})
        except LookupError:
            return _http_json_response(
                503,
                {"code": 503, "message": "No ready WeChat page is available. Please open Channels in WeChat."},
                reason="Service Unavailable",
            )
        except asyncio.TimeoutError:
            return _http_json_response(504, {"code": 504, "message": "WeChat Channels page timed out"}, reason="Gateway Timeout")
        except Exception as exc:
            return _http_json_response(500, {"code": 500, "message": str(exc)}, reason="Internal Server Error")


# ============================================================================
# 8. Singleton Manager for VideoHot Integration
# ============================================================================

_MANAGER_LOCK = threading.RLock()
_HELPER_INSTANCE: MacWxHelperServer | None = None
_ATEXIT_REGISTERED = False


def get_helper_status(proxy_port: int = DEFAULT_PROXY_PORT, api_port: int = DEFAULT_API_PORT) -> dict[str, Any]:
    ca = CertAuthority()
    ca_exists = ca.ca_cert_path.is_file()
    trusted = is_cert_trusted_macos(ca) if ca_exists else False
    ctrl = MacProxyController()
    with _MANAGER_LOCK:
        inst = _HELPER_INSTANCE
        running = bool(inst and inst.running)
        p_port = inst.proxy_port if inst else proxy_port
        a_port = inst.api_port if inst else api_port
        proxy_mode = inst._proxy_mode if inst else "manual"
        upstream = (
            f"{inst._upstream_proxy[0]}:{inst._upstream_proxy[1]}"
            if (inst and inst._upstream_proxy)
            else ""
        )
    proxy_enabled = ctrl.is_proxy_enabled_for_port(p_port) if sys.platform == "darwin" else False
    return {
        "platform": sys.platform,
        "running": running,
        "proxy_port": p_port,
        "api_port": a_port,
        "cert_exists": ca_exists,
        "cert_path": str(ca.ca_cert_path),
        "cert_trusted": trusted,
        "proxy_enabled": proxy_enabled,
        "proxy_mode": proxy_mode,
        "upstream_proxy": upstream,
    }


def start_helper(
    *,
    proxy_port: int = DEFAULT_PROXY_PORT,
    api_port: int = DEFAULT_API_PORT,
    token: str = "",
    enable_system_proxy: bool = True,
) -> dict[str, Any]:
    global _HELPER_INSTANCE, _ATEXIT_REGISTERED
    already = False
    res: dict[str, Any] = {"ok": True}
    with _MANAGER_LOCK:
        if _HELPER_INSTANCE is not None and _HELPER_INSTANCE.running:
            already = True
        else:
            inst = MacWxHelperServer(
                proxy_port=proxy_port,
                api_port=api_port,
                token=token,
                manage_system_proxy=enable_system_proxy,
            )
            res = inst.start(enable_system_proxy=enable_system_proxy)
            if not res.get("ok"):
                return res
            _HELPER_INSTANCE = inst
            if not _ATEXIT_REGISTERED:
                atexit.register(stop_helper)
                _ATEXIT_REGISTERED = True
    status = get_helper_status(proxy_port, api_port)
    if already:
        return {"ok": True, "already_running": True, **status}
    return {**res, **status}


def restore_stale_proxy_if_needed(proxy_port: int = DEFAULT_PROXY_PORT) -> dict[str, Any]:
    """Heal leftover system proxy settings if a previous process crashed without clean shutdown."""
    if sys.platform != "darwin":
        return {"ok": True, "restored": []}
    ctrl = MacProxyController()
    ctrl._port = int(proxy_port)
    if not ctrl.state_file.is_file():
        return {"ok": True, "restored": []}
    # Only restore when nothing is currently listening on the helper proxy port.
    try:
        with socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=0.2):
            return {"ok": True, "restored": [], "active": True}
    except OSError:
        return ctrl.restore()


def stop_helper() -> dict[str, Any]:
    global _HELPER_INSTANCE
    with _MANAGER_LOCK:
        inst = _HELPER_INSTANCE
        _HELPER_INSTANCE = None
    if inst is not None:
        res = inst.stop()
        return {**res, "running": False}
    # Even if not running in this process, restore any lingering proxy snapshot
    restore_res = MacProxyController().restore() if sys.platform == "darwin" else {"ok": True, "restored": []}
    return {"ok": True, "running": False, "restored": restore_res.get("restored", [])}


def _main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="VideoHot macOS WeChat Channels helper")
    parser.add_argument("--proxy-port", type=int, default=DEFAULT_PROXY_PORT)
    parser.add_argument("--api-port", type=int, default=DEFAULT_API_PORT)
    parser.add_argument("--token", default="")
    parser.add_argument("--no-system-proxy", action="store_true")
    parser.add_argument("--install-cert", action="store_true")
    parser.add_argument("--restore-proxy", action="store_true")
    args = parser.parse_args()

    if args.restore_proxy:
        print(json.dumps(MacProxyController().restore(), ensure_ascii=False))
        return 0
    if args.install_cert:
        res = install_cert_macos()
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    res = start_helper(
        proxy_port=args.proxy_port,
        api_port=args.api_port,
        token=args.token,
        enable_system_proxy=not args.no_system_proxy,
    )
    if not res.get("ok"):
        print(json.dumps(res, ensure_ascii=False), file=sys.stderr)
        return 1
    print(f"VideoHot macOS Channels helper listening on proxy :{args.proxy_port} and api :{args.api_port}", flush=True)

    stop_flag = threading.Event()

    def _on_sig(_signum, _frame):
        stop_flag.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)
    try:
        while not stop_flag.is_set():
            stop_flag.wait(0.5)
    finally:
        stop_helper()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
