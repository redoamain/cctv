"""RTSP diagnostic probe, credential redaction, and local Digest/Basic auth proxy."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from nvr_clock import build_digest_header, parse_digest_challenge

logger = logging.getLogger(__name__)

_RTSP_CRED_RE = re.compile(r"(rtsp://[^:/@\s]+:)([^@\s]+)(@)")
_STATUS_LINE_RE = re.compile(r"^RTSP/\d+\.\d+\s+(\d{3})\s*(.*)$")


def redact_rtsp_credentials(text: str) -> str:
    """Replace plaintext RTSP passwords in URLs/logs with '***'."""
    if not text:
        return text
    return _RTSP_CRED_RE.sub(r"\1***\3", text)


@dataclass
class RtspChallengeState:
    scheme: str  # "digest" | "basic"
    challenge: dict[str, str]
    nc: int = 0

    def build_auth_header(self, method: str, uri: str, username: str, password: str) -> str:
        if self.scheme == "basic":
            token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            return f"Basic {token}"
        self.nc += 1
        return build_digest_header(
            method=method,
            uri=uri,
            username=username,
            password=password,
            challenge=self.challenge,
            nc=f"{self.nc:08x}",
        )


def select_auth_challenge(www_auth_headers: list[str]) -> RtspChallengeState | None:
    """Pick the strongest supported WWW-Authenticate challenge from RTSP headers."""
    digest_candidates: list[dict[str, str]] = []
    has_basic = False
    for raw in www_auth_headers:
        val = raw.strip()
        low = val.lower()
        if low.startswith("digest "):
            parsed = parse_digest_challenge(val)
            if parsed.get("nonce"):
                digest_candidates.append(parsed)
        elif low.startswith("basic"):
            has_basic = True

    # Prefer MD5 over SHA-256 only if both are offered; otherwise use whichever is provided.
    for cand in digest_candidates:
        if cand.get("algorithm", "MD5").upper().startswith("MD5"):
            return RtspChallengeState(scheme="digest", challenge=cand)
    if digest_candidates:
        return RtspChallengeState(scheme="digest", challenge=digest_candidates[0])
    if has_basic:
        return RtspChallengeState(scheme="basic", challenge={})
    return None


async def _read_rtsp_message(
    reader: asyncio.StreamReader,
) -> tuple[str, list[tuple[str, str]], bytes]:
    """Read a single RTSP response/request header block and optional body."""
    raw_head = await reader.readuntil(b"\r\n\r\n")
    head_text = raw_head.decode("utf-8", errors="replace")
    lines = head_text.split("\r\n")
    start_line = lines[0] if lines else ""
    headers: list[tuple[str, str]] = []
    content_length = 0
    for line in lines[1:]:
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip()
        headers.append((key, val))
        if key.lower() == "content-length":
            try:
                content_length = max(0, int(val))
            except ValueError:
                content_length = 0
    body = b""
    if content_length > 0:
        body = await reader.readexactly(content_length)
    return start_line, headers, body


def _parse_status_code(status_line: str) -> int:
    m = _STATUS_LINE_RE.match(status_line.strip())
    return int(m.group(1)) if m else 0


def _build_rtsp_request_bytes(
    method: str,
    uri: str,
    cseq: int,
    extra_headers: list[tuple[str, str]] | None = None,
) -> bytes:
    lines = [
        f"{method} {uri} RTSP/1.0",
        f"CSeq: {cseq}",
        "User-Agent: Lavf61.1.102",
    ]
    if extra_headers:
        for k, v in extra_headers:
            lines.append(f"{k}: {v}")
    lines.append("")
    lines.append("")
    return "\r\n".join(lines).encode("utf-8")


async def probe_rtsp_endpoint(
    rtsp_url: str,
    timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    """Probe an RTSP endpoint (OPTIONS + DESCRIBE) to diagnose connectivity and auth."""
    parsed = urlparse(rtsp_url)
    host = parsed.hostname or ""
    port = parsed.port or 554
    username = parsed.username or ""
    password = parsed.password or ""
    path_q = parsed.path or "/"
    if parsed.query:
        path_q = f"{path_q}?{parsed.query}"
    clean_url = f"rtsp://{host}:{port}{path_q}"

    if not host:
        return {"ok": False, "auth_ok": False, "detail": "Host/IP NVR tidak valid."}

    writer: asyncio.StreamWriter | None = None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout_seconds,
        )

        async def _send_and_read(
            method: str,
            cseq: int,
            extra: list[tuple[str, str]] | None = None,
        ) -> tuple[int, str, list[tuple[str, str]], bytes]:
            req = _build_rtsp_request_bytes(method, clean_url, cseq, extra)
            writer.write(req)
            await writer.drain()
            sline, hdrs, body = await asyncio.wait_for(
                _read_rtsp_message(reader),
                timeout=timeout_seconds,
            )
            return _parse_status_code(sline), sline, hdrs, body

        cseq = 1
        code, sline, hdrs, _ = await _send_and_read("OPTIONS", cseq)
        server_hdr = next((v for k, v in hdrs if k.lower() == "server"), "")
        www_hdrs = [v for k, v in hdrs if k.lower() == "www-authenticate"]
        auth_state = select_auth_challenge(www_hdrs) if code == 401 else None

        if code == 401 and auth_state is not None and (username or password):
            cseq += 1
            auth_val = auth_state.build_auth_header("OPTIONS", clean_url, username, password)
            code, sline, hdrs, _ = await _send_and_read(
                "OPTIONS", cseq, [("Authorization", auth_val)]
            )
            if not server_hdr:
                server_hdr = next((v for k, v in hdrs if k.lower() == "server"), "")

        if code == 401:
            schemes = ", ".join(www_hdrs) if www_hdrs else "tidak ada header WWW-Authenticate"
            return {
                "ok": False,
                "auth_ok": False,
                "reachable": True,
                "status_code": 401,
                "server": server_hdr,
                "www_authenticate": www_hdrs,
                "detail": (
                    f"NVR {host}:{port} menolak username/password (OPTIONS 401 Unauthorized · {schemes}). "
                    "Pastikan username/password RTSP benar, akun tidak terkunci, dan user memiliki izin Live/Monitor."
                ),
            }

        # Now test DESCRIBE (checks channel/subtype & stream auth)
        cseq += 1
        desc_hdrs: list[tuple[str, str]] = [("Accept", "application/sdp")]
        if auth_state is not None and (username or password):
            desc_hdrs.append(
                ("Authorization", auth_state.build_auth_header("DESCRIBE", clean_url, username, password))
            )
        d_code, d_sline, d_hdrs, _ = await _send_and_read("DESCRIBE", cseq, desc_hdrs)
        if d_code == 401:
            d_www = [v for k, v in d_hdrs if k.lower() == "www-authenticate"]
            auth_state = select_auth_challenge(d_www) or auth_state
            if auth_state is not None and (username or password):
                cseq += 1
                d_code, d_sline, d_hdrs, _ = await _send_and_read(
                    "DESCRIBE",
                    cseq,
                    [
                        ("Accept", "application/sdp"),
                        ("Authorization", auth_state.build_auth_header("DESCRIBE", clean_url, username, password)),
                    ],
                )
            if not www_hdrs:
                www_hdrs = d_www

        if d_code == 401:
            schemes = ", ".join(www_hdrs) if www_hdrs else "tidak ada header WWW-Authenticate"
            return {
                "ok": False,
                "auth_ok": False,
                "reachable": True,
                "status_code": 401,
                "server": server_hdr,
                "www_authenticate": www_hdrs,
                "detail": (
                    f"NVR {host}:{port} menolak kredensial pada DESCRIBE (401 Unauthorized · {schemes}). "
                    "Periksa username/password atau hak akses channel di NVR."
                ),
            }

        if d_code == 200:
            scheme_info = (
                f"{auth_state.scheme.upper()} ({auth_state.challenge.get('algorithm', 'MD5')})"
                if auth_state and auth_state.scheme == "digest"
                else (auth_state.scheme.upper() if auth_state else "tanpa auth")
            )
            return {
                "ok": True,
                "auth_ok": True,
                "reachable": True,
                "status_code": 200,
                "server": server_hdr,
                "www_authenticate": www_hdrs,
                "auth_scheme": scheme_info,
                "detail": f"Koneksi RTSP ke {host}:{port} berhasil (200 OK · skema {scheme_info}).",
            }

        return {
            "ok": False,
            "auth_ok": d_code not in (401, 403),
            "reachable": True,
            "status_code": d_code,
            "server": server_hdr,
            "www_authenticate": www_hdrs,
            "detail": f"NVR {host}:{port} merespons {d_sline or d_code} pada DESCRIBE (cek channel/subtype).",
        }
    except Exception as exc:
        return {
            "ok": False,
            "auth_ok": False,
            "reachable": False,
            "detail": f"Tidak dapat terhubung ke RTSP {host}:{port} ({exc}).",
        }
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


class RtspAuthProxy:
    """Lightweight local RTSP-over-TCP proxy handling Digest (MD5/SHA-256) and Basic auth."""

    def __init__(self, target_rtsp_url: str) -> None:
        self.target_rtsp_url = target_rtsp_url
        parsed = urlparse(target_rtsp_url)
        self.target_host = parsed.hostname or ""
        self.target_port = parsed.port or 554
        self.username = parsed.username or ""
        self.password = parsed.password or ""
        path_q = parsed.path or "/"
        if parsed.query:
            path_q = f"{path_q}?{parsed.query}"
        self.target_path_query = path_q
        self.target_clean_url = f"rtsp://{self.target_host}:{self.target_port}{path_q}"

        self._server: asyncio.AbstractServer | None = None
        self.local_port: int = 0
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def local_rtsp_url(self) -> str:
        return f"rtsp://127.0.0.1:{self.local_port}{self.target_path_query}"

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.local_port = int(sock.getsockname()[1])
        return self.local_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._server is not None:
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None

    def _rewrite_client_request(
        self,
        start_line: str,
        headers: list[tuple[str, str]],
        body: bytes,
        auth_state: RtspChallengeState | None,
    ) -> tuple[str, str, bytes]:
        parts = start_line.split(" ", 2)
        method = parts[0] if parts else "OPTIONS"
        uri = parts[1] if len(parts) > 1 else self.target_clean_url
        version = parts[2] if len(parts) > 2 else "RTSP/1.0"

        parsed_uri = urlparse(uri)
        if parsed_uri.scheme == "rtsp":
            rewritten_path = parsed_uri.path or "/"
            if parsed_uri.query:
                rewritten_path = f"{rewritten_path}?{parsed_uri.query}"
            target_uri = f"rtsp://{self.target_host}:{self.target_port}{rewritten_path}"
        else:
            target_uri = self.target_clean_url

        out_lines = [f"{method} {target_uri} {version}"]
        has_auth = False
        for k, v in headers:
            if k.lower() == "authorization":
                has_auth = True
            out_lines.append(f"{k}: {v}")
        if not has_auth and auth_state is not None and (self.username or self.password):
            auth_val = auth_state.build_auth_header(method, target_uri, self.username, self.password)
            out_lines.append(f"Authorization: {auth_val}")
        raw = ("\r\n".join(out_lines) + "\r\n\r\n").encode("utf-8") + body
        return method, target_uri, raw

    def _rewrite_server_response(
        self,
        start_line: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> bytes:
        local_prefix = f"rtsp://127.0.0.1:{self.local_port}"
        remote_prefix = f"rtsp://{self.target_host}:{self.target_port}"
        out_lines = [start_line]
        for k, v in headers:
            if k.lower() in {"content-base", "content-location"}:
                v = v.replace(remote_prefix, local_prefix)
            out_lines.append(f"{k}: {v}")
        return ("\r\n".join(out_lines) + "\r\n\r\n").encode("utf-8") + body

    async def _handle_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if task:
            self._tasks.add(task)

        nvr_reader: asyncio.StreamReader | None = None
        nvr_writer: asyncio.StreamWriter | None = None
        try:
            nvr_reader, nvr_writer = await asyncio.wait_for(
                asyncio.open_connection(self.target_host, self.target_port),
                timeout=8.0,
            )
            auth_state: RtspChallengeState | None = None

            # Phase 1: Handle RTSP handshake sequentially until PLAY succeeds (handles 401 retries)
            while True:
                try:
                    sline, hdrs, body = await _read_rtsp_message(client_reader)
                except (asyncio.IncompleteReadError, ConnectionError):
                    return

                method, target_uri, out_bytes = self._rewrite_client_request(
                    sline, hdrs, body, auth_state
                )
                nvr_writer.write(out_bytes)
                await nvr_writer.drain()

                r_sline, r_hdrs, r_body = await _read_rtsp_message(nvr_reader)
                code = _parse_status_code(r_sline)

                if code == 401 and (self.username or self.password):
                    www_hdrs = [v for k, v in r_hdrs if k.lower() == "www-authenticate"]
                    new_auth = select_auth_challenge(www_hdrs)
                    if new_auth is not None:
                        auth_state = new_auth
                        _, _, retry_bytes = self._rewrite_client_request(
                            sline, hdrs, body, auth_state
                        )
                        nvr_writer.write(retry_bytes)
                        await nvr_writer.drain()
                        r_sline, r_hdrs, r_body = await _read_rtsp_message(nvr_reader)
                        code = _parse_status_code(r_sline)

                client_writer.write(self._rewrite_server_response(r_sline, r_hdrs, r_body))
                await client_writer.drain()

                if method.upper() == "PLAY" and 200 <= code < 300:
                    break
                if method.upper() == "TEARDOWN":
                    return

            # Phase 2: Bidirectional RTP-over-TCP streaming & keepalive forwarding
            async def _pipe_nvr_to_client() -> None:
                assert nvr_reader is not None
                while True:
                    chunk = await nvr_reader.read(65536)
                    if not chunk:
                        break
                    client_writer.write(chunk)
                    await client_writer.drain()

            async def _pipe_client_to_nvr() -> None:
                assert nvr_writer is not None
                while True:
                    try:
                        c_sline, c_hdrs, c_body = await _read_rtsp_message(client_reader)
                    except (asyncio.IncompleteReadError, ConnectionError):
                        break
                    _, _, fwd = self._rewrite_client_request(
                        c_sline, c_hdrs, c_body, auth_state
                    )
                    nvr_writer.write(fwd)
                    await nvr_writer.drain()

            t_nvr = asyncio.create_task(_pipe_nvr_to_client())
            t_cli = asyncio.create_task(_pipe_client_to_nvr())
            try:
                _done, pending = await asyncio.wait(
                    {t_nvr, t_cli},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            finally:
                for t in (t_nvr, t_cli):
                    if not t.done():
                        t.cancel()
        except (asyncio.CancelledError, ConnectionError, OSError, asyncio.TimeoutError):
            pass
        finally:
            for w in (client_writer, nvr_writer):
                if w is not None:
                    w.close()
                    try:
                        await w.wait_closed()
                    except Exception:
                        pass
            if task:
                self._tasks.discard(task)
