"""Dahua NVR / IP camera HTTP CGI clock reader with Digest Auth support."""

from __future__ import annotations

import hashlib
import os
import re

import aiohttp

_DIGEST_PAIR_RE = re.compile(r'([a-zA-Z0-9_-]+)=("([^"]*)"|([^,\s]+))')
_DAHUA_TIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")


def parse_digest_challenge(header_value: str) -> dict[str, str]:
    """Extract key/value fields from a WWW-Authenticate Digest challenge header."""
    if not header_value or not header_value.lower().startswith("digest "):
        return {}
    raw = header_value[7:]
    result: dict[str, str] = {}
    for match in _DIGEST_PAIR_RE.finditer(raw):
        key = match.group(1).lower()
        val = match.group(3) if match.group(3) is not None else match.group(4)
        result[key] = val
    return result


def _hash_digest(data: str, algorithm: str) -> str:
    alg = algorithm.upper().replace("-SESS", "")
    if alg == "SHA-256":
        return hashlib.sha256(data.encode("utf-8")).hexdigest()
    return hashlib.md5(data.encode("utf-8")).hexdigest()


def build_digest_header(
    method: str,
    uri: str,
    username: str,
    password: str,
    challenge: dict[str, str],
    nc: str = "00000001",
    cnonce: str | None = None,
) -> str:
    """Build an RFC 2617/7616 Digest Authorization header for Dahua CGI requests."""
    realm = challenge.get("realm", "")
    nonce = challenge.get("nonce", "")
    algorithm = challenge.get("algorithm", "MD5")
    qop_raw = challenge.get("qop", "")
    opaque = challenge.get("opaque", "")
    client_nonce = cnonce or os.urandom(8).hex()

    ha1 = _hash_digest(f"{username}:{realm}:{password}", algorithm)
    if algorithm.upper().endswith("-SESS"):
        ha1 = _hash_digest(f"{ha1}:{nonce}:{client_nonce}", algorithm)
    ha2 = _hash_digest(f"{method}:{uri}", algorithm)

    qop_options = [q.strip().lower() for q in qop_raw.split(",") if q.strip()]
    qop = "auth" if "auth" in qop_options else (qop_options[0] if qop_options else "")

    if qop:
        response = _hash_digest(f"{ha1}:{nonce}:{nc}:{client_nonce}:{qop}:{ha2}", algorithm)
    else:
        response = _hash_digest(f"{ha1}:{nonce}:{ha2}", algorithm)

    parts = [
        f'username="{username}"',
        f'realm="{realm}"',
        f'nonce="{nonce}"',
        f'uri="{uri}"',
        f'response="{response}"',
        f"algorithm={algorithm}",
    ]
    if opaque:
        parts.append(f'opaque="{opaque}"')
    if qop:
        parts.append(f"qop={qop}")
        parts.append(f"nc={nc}")
        parts.append(f'cnonce="{client_nonce}"')
    return "Digest " + ", ".join(parts)


def parse_dahua_time_response(body: str) -> str | None:
    """Parse 'result=YYYY-MM-DD HH:MM:SS' from a Dahua getCurrentTime response."""
    if not body:
        return None
    m = _DAHUA_TIME_RE.search(body)
    if not m:
        return None
    return m.group(1).replace("T", " ")


async def fetch_dahua_nvr_time(
    nvr_ip: str,
    username: str,
    password: str,
    http_port: int = 80,
    timeout_seconds: float = 5.0,
) -> tuple[bool, str, str]:
    """Query Dahua NVR current time via HTTP CGI, returning (ok, time_str, detail)."""
    uri = "/cgi-bin/global.cgi?action=getCurrentTime"
    url = f"http://{nvr_ip}:{http_port}{uri}"
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                body = await resp.text(errors="replace")
                if resp.status == 200:
                    parsed = parse_dahua_time_response(body)
                    if parsed:
                        return True, parsed, f"Jam NVR terbaca: {parsed}"
                    return False, "", f"Respons NVR tidak dikenali: {body.strip()[:120]}"

                if resp.status == 401:
                    www_auth = resp.headers.get("WWW-Authenticate", "")
                    challenge = parse_digest_challenge(www_auth)
                    if challenge:
                        auth_hdr = build_digest_header(
                            "GET", uri, username, password, challenge
                        )
                        async with session.get(url, headers={"Authorization": auth_hdr}) as auth_resp:
                            auth_body = await auth_resp.text(errors="replace")
                            if auth_resp.status == 200:
                                parsed = parse_dahua_time_response(auth_body)
                                if parsed:
                                    return True, parsed, f"Jam NVR terbaca: {parsed}"
                                return (
                                    False,
                                    "",
                                    f"Respons NVR tidak dikenali: {auth_body.strip()[:120]}",
                                )
                            return (
                                False,
                                "",
                                f"Autentikasi Digest NVR gagal (HTTP {auth_resp.status}).",
                            )

                    if www_auth.lower().startswith("basic "):
                        basic = aiohttp.BasicAuth(username, password)
                        async with session.get(url, auth=basic) as auth_resp:
                            auth_body = await auth_resp.text(errors="replace")
                            if auth_resp.status == 200:
                                parsed = parse_dahua_time_response(auth_body)
                                if parsed:
                                    return True, parsed, f"Jam NVR terbaca: {parsed}"
                            return (
                                False,
                                "",
                                f"Autentikasi Basic NVR gagal (HTTP {auth_resp.status}).",
                            )

                    return False, "", "Autentikasi NVR ditolak (HTTP 401)."

                return False, "", f"NVR mengembalikan HTTP {resp.status}."
    except Exception as exc:
        return (
            False,
            "",
            f"Tidak dapat menghubungi HTTP NVR {nvr_ip}:{http_port} ({exc}). "
            "Jika hanya port RTSP yang terbuka, gunakan fitur samakan jam CCTV manual.",
        )
