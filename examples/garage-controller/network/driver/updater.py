"""The firmware update channel: the signed manifest, the uploader that sends an image with optional faults, and the
classes of transport failure."""

import base64
import hashlib
import http.client
import select
import socket
import ssl
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

OTA_SLOT_BYTES = 0x1E0000


class Fault(Enum):
    """SIZE_MISMATCH signs a different size, so firmware rejects the signature."""

    WRONG_TOKEN = "wrong_token"
    BAD_SIGNATURE = "bad_signature"
    DIGEST_MISMATCH = "digest_mismatch"
    SIZE_MISMATCH = "size_mismatch"
    CUT_UPLOAD = "cut_upload"
    OVERSIZE = "oversize"
    MISSING_HEADERS = "missing_headers"


@dataclass(frozen=True)
class UploadResult:
    status: int | None
    body: str
    error: str | None
    body_incomplete: bool = False  # the status came, the body did not arrive in full: recorded as such, not as eof


@dataclass(frozen=True)
class Request:
    headers: dict[str, str]
    body: bytes
    cut: bool


def manifest(version: str, size: int, digest: str, target: str) -> bytes:
    """The signed manifest text: the target name, then version, size and digest. The target is the scenario's
    manifest_target (the subject's name); the tools have no default."""
    return f"{target}\n{version}\n{size}\n{digest}\n".encode("ascii")


# How long the client waits, after the headers and the first body byte, for an answer before it sends the rest of
# the body. A refusal that needs no body is answered at once on the device; the device waits 2 s of its own time for
# more body (recv_wait_timeout) before it gives up on a body. The figure comes from the first-byte-to-answer times
# measured on the device.
UPLOAD_ANSWER_WAIT_S = 1.5
# A cut upload (the headers and a prefix of the body, then nothing): the client waits this long for the answer.
CUT_ANSWER_WAIT_S = 10.0
# How long the client waits for the rest of an answer body once its status has come.
BODY_WAIT_S = 5.0
# The rest of the body goes out in chunks of this size, with a look for an answer before each.
UPLOAD_CHUNK = 16384


class OtaUploader:
    def __init__(self, host: str, address: str, device_cert: Path, token: str, signing_key: Path, *, port: int = 443):
        self.host, self.address, self.device_cert = host, address, device_cert
        self.token, self.signing_key, self.port = token, signing_key, port
        self.answer_wait_s = UPLOAD_ANSWER_WAIT_S

    def _prepare(self, image: bytes, version: str, fault: Fault | None, target: str) -> Request:
        digest = hashlib.sha256(image).hexdigest()
        if fault == Fault.DIGEST_MISMATCH:
            digest = ("0" if digest[0] != "0" else "1") + digest[1:]
        size = len(image) + (fault == Fault.SIZE_MISMATCH)
        signed = manifest(version, size, digest, target)
        key = serialization.load_pem_private_key(self.signing_key.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise TypeError("signing key must be P-256")
        signature = key.sign(signed + (b"x" if fault == Fault.BAD_SIGNATURE else b""), ec.ECDSA(hashes.SHA256()))
        token = self.token
        if fault == Fault.WRONG_TOKEN:
            token = ("0" if token[0] != "0" else "1") + token[1:]
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Version": version,
            "X-SHA256": digest,
            "X-Signature": base64.b64encode(signature).decode("ascii"),
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(image)),
        }
        if fault == Fault.MISSING_HEADERS:
            headers = {name: value for name, value in headers.items() if not name.startswith("X-")}
        return Request(headers, image, fault == Fault.CUT_UPLOAD)

    def upload(self, image: bytes, version: str, *, fault: Fault | None = None, target: str) -> UploadResult:
        request = self._prepare(image, version, fault, target)
        context = ssl.create_default_context(cafile=str(self.device_cert))
        # TLS 1.2 at most: after a TLS 1.3 handshake a server may send session tickets, which make the socket readable
        # before any answer (see _answer_within). A server that takes only TLS 1.3 is refused at the handshake: "tls".
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        connection = http.client.HTTPSConnection(self.host, self.port, context=context, timeout=60)
        connection._create_connection = lambda endpoint, timeout, source_address: socket.create_connection(
            (self.address, endpoint[1]), timeout, source_address
        )
        try:
            connection.connect()
            if request.cut:
                # the headers and a prefix of the body, then nothing more: the device waits for the rest and
                # answers when its wait ends; the client waits up to CUT_ANSWER_WAIT_S for that answer
                connection.putrequest("POST", "/update")
                for name, value in request.headers.items():
                    connection.putheader(name, value)
                prefix = request.body[:len(request.body) // 2]
                connection.endheaders(prefix)
                if not self._answer_within(connection, CUT_ANSWER_WAIT_S):
                    return UploadResult(None, "", "timeout")
                return self._response(connection)
            # The headers and the first body byte go in one write: the firmware's handler is not called until a
            # body byte has arrived, so it does not refuse (and answer) on the headers alone. The client then waits
            # up to the hold for an answer (a refusal that needs no body); the rest is sent in chunks, and before
            # each chunk the client looks for an answer and stops sending if one has come.
            connection.putrequest("POST", "/update")
            for name, value in request.headers.items():
                connection.putheader(name, value)
            connection.endheaders(request.body[:1])
            if self._answer_within(connection, self.answer_wait_s):
                return self._response(connection)
            rest = request.body[1:]
            try:
                for offset in range(0, len(rest), UPLOAD_CHUNK):
                    if self._answer_within(connection, 0.0):
                        return self._response(connection)
                    connection.send(rest[offset:offset + UPLOAD_CHUNK])
            except (OSError, http.client.HTTPException) as sending:
                # The server may have answered and closed while the body was still going out: record that
                # answer if it can still be read, else the sending failure.
                try:
                    return self._response(connection)
                except (OSError, http.client.HTTPException):
                    return UploadResult(None, "", classify_transport(sending))
            return self._response(connection)
        except (OSError, http.client.HTTPException) as error:
            return UploadResult(None, "", classify_transport(error))
        finally:
            connection.close()

    @staticmethod
    def _answer_within(connection: http.client.HTTPSConnection, seconds: float) -> bool:
        """True when the server has started answering within `seconds` (the request is already sent)."""
        readable, _, _ = select.select([connection.sock], [], [], seconds)
        return bool(readable)

    @staticmethod
    def _response(connection: http.client.HTTPSConnection) -> UploadResult:
        # http.client drops its own reference to the socket when the answer says the connection will close (HTTP/1.0
        # or Connection: close), so the socket is taken first and the time limit is set on that reference.
        sock = connection.sock
        response = connection.getresponse()
        # The body is read for its declared length. Each read waits at most BODY_WAIT_S (an idle limit, not a deadline
        # for the whole body). A transport failure after the status keeps the status and marks the body incomplete:
        # the status came, and the body did not arrive in full.
        sock.settimeout(BODY_WAIT_S)
        try:
            body = response.read().decode("utf-8", errors="replace")
        except (http.client.HTTPException, OSError):
            return UploadResult(response.status, "", None, body_incomplete=True)
        return UploadResult(response.status, body, None)


def classify_transport(error: BaseException) -> str:
    """Closed class of a transport failure: eof, reset, timeout, refused, tls or other."""
    if isinstance(error, http.client.RemoteDisconnected | http.client.IncompleteRead):
        return "eof"
    if isinstance(error, ssl.SSLError):
        return "tls"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ConnectionRefusedError):
        return "refused"
    if isinstance(error, (ConnectionResetError, BrokenPipeError)):
        return "reset"
    return "other"
