"""Local TLS identity and user-approved pairing for the desktop helper."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from ipaddress import IPv4Address, IPv4Network
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import tempfile
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from protocol import RequestError, decode_json, encode_json

HEX_SECRET = re.compile(r"[0-9a-f]{64}\Z")
PAIR_LIFETIME = 120
MAX_PENDING = 8
MAX_DEVICES = 32
START_WINDOW = 60
MAX_STARTS = 24
MAX_STARTS_PER_ADDRESS = 4
PRIVATE_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def private_ipv4(address):
    try:
        candidate = IPv4Address(address)
    except ValueError:
        return False
    return any(candidate in network for network in PRIVATE_NETWORKS)


def state_directory():
    import sys

    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "Mobile Slicer Helper"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Mobile Slicer Helper"
    local = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not local.is_absolute():
        local = Path.home() / ".local" / "state"
    return local / "mobile-slicer-helper"


def _check_private(info, predicate):
    if (not predicate(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
        raise OSError("The helper state requires a private file or directory.")


@contextmanager
def state_lease(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_private(root.lstat(), stat.S_ISDIR)
    lock_path = root / "helper.lock"
    try:
        _check_private(lock_path.lstat(), stat.S_ISREG)
    except FileNotFoundError:
        pass
    options = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock_path, options, 0o600), "r+b") as lock:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("Another Mobile Slicer Helper is already running.") from error
        else:
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Another Mobile Slicer Helper is already running.") from error
        yield


def _load(path, maximum):
    info = path.lstat()
    _check_private(info, stat.S_ISREG)
    if info.st_nlink != 1 or info.st_size > maximum:
        raise OSError("Invalid helper state file.")
    with path.open("rb") as file:
        data = file.read(maximum + 1)
    if len(data) > maximum:
        raise OSError("Invalid helper state file.")
    return data


def _save(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix=".helper-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def tls_identity(root):
    path = root / "identity.pem"
    try:
        data = _load(path, 16384)
    except FileNotFoundError:
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Mobile Slicer Helper")])
        now = datetime.now(timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                       .public_key(private.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
                       .add_extension(x509.SubjectAlternativeName([
                           x509.DNSName("localhost"), x509.IPAddress(IPv4Address("127.0.0.1")),
                       ]), critical=False).sign(private, hashes.SHA256()))
        data = certificate.public_bytes(serialization.Encoding.PEM) + private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        )
        _save(path, data)
    certificate = x509.load_pem_x509_certificate(data)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(path, password="")
    return context, certificate.fingerprint(hashes.SHA256()).hex(), certificate.public_bytes(serialization.Encoding.PEM)


def confirmation_code(fingerprint, identifier):
    prefix = hashlib.sha256(f"{fingerprint}:{identifier}".encode("ascii")).digest()[:4]
    return f"{int.from_bytes(prefix, 'big') % 1_000_000:06d}"


@dataclass(frozen=True)
class PairedDevice:
    address: str
    paired_at: int


@dataclass
class PairRequest:
    address: str
    identifier: str
    code: str
    expires: float
    approved: bool = False


class Pairings:
    def __init__(self, path, fingerprint, *, clock=time.monotonic):
        self.path = path
        self.fingerprint = fingerprint
        self.clock = clock
        self.lock = threading.Lock()
        self.pending = {}
        self.starts = deque()
        self.devices = {}
        try:
            stored = decode_json(_load(self.path, 16384))
        except FileNotFoundError:
            return
        if (not isinstance(stored, dict) or stored.keys() != {"fingerprint", "devices"}
                or not isinstance(stored["fingerprint"], str) or not HEX_SECRET.fullmatch(stored["fingerprint"])):
            raise ValueError("Invalid paired device state.")
        if stored["fingerprint"] != fingerprint:
            self._persist({})
            return
        data = stored["devices"]
        if not isinstance(data, dict) or len(data) > MAX_DEVICES:
            raise ValueError("Invalid paired device state.")
        for digest, item in data.items():
            if (not HEX_SECRET.fullmatch(digest) or not isinstance(item, dict)
                    or item.keys() != {"address", "paired_at"}
                    or not isinstance(item["address"], str)
                    or type(item["paired_at"]) is not int or not 0 <= item["paired_at"] <= 253402300799):
                raise ValueError("Invalid paired device state.")
            self.devices[digest] = PairedDevice(str(IPv4Address(item["address"])), item["paired_at"])

    def _expire(self, now):
        self.pending = {identifier: item for identifier, item in self.pending.items() if item.expires > now}
        while self.starts and self.starts[0][0] <= now - START_WINDOW:
            self.starts.popleft()

    def _persist(self, devices):
        _save(self.path, encode_json({
            "fingerprint": self.fingerprint,
            "devices": {key: {"address": device.address, "paired_at": device.paired_at}
                        for key, device in devices.items()},
        }))
        self.devices = devices

    def start(self, address):
        with self.lock:
            now = self.clock()
            self._expire(now)
            if (len(self.starts) >= MAX_STARTS or len(self.pending) >= MAX_PENDING
                    or sum(peer == address for _, peer in self.starts) >= MAX_STARTS_PER_ADDRESS
                    or len(self.devices) >= MAX_DEVICES):
                raise RequestError("Too many pairing requests. Please try again later.", 429)
            codes = {item.code for item in self.pending.values()}
            while True:
                identifier = secrets.token_hex(32)
                code = confirmation_code(self.fingerprint, identifier)
                if identifier not in self.pending and code not in codes:
                    break
            self.starts.append((now, address))
            self.pending[identifier] = PairRequest(address, identifier, code, now + PAIR_LIFETIME)
            return identifier

    def poll(self, identifier):
        with self.lock:
            self._expire(self.clock())
            item = self.pending.get(identifier)
            if item is None:
                raise RequestError("Pairing denied or expired.", 403)
            if not item.approved:
                return None
            if len(self.devices) >= MAX_DEVICES:
                del self.pending[identifier]
                raise RequestError("Pairing denied or expired.", 403)
            token = secrets.token_hex(32)
            devices = self.devices | {self._digest(token): PairedDevice(item.address, int(time.time()))}
            self._persist(devices)
            del self.pending[identifier]
            return token

    def requests(self):
        with self.lock:
            self._expire(self.clock())
            return [(item.identifier, item.code, item.address) for item in self.pending.values() if not item.approved]

    def decide(self, identifier, approve):
        with self.lock:
            self._expire(self.clock())
            item = self.pending.get(identifier)
            if item is not None and not item.approved:
                if approve:
                    item.approved = True
                else:
                    del self.pending[identifier]

    @staticmethod
    def _digest(token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()

    def authorized(self, token):
        if not HEX_SECRET.fullmatch(token):
            return False
        with self.lock:
            return self._digest(token) in self.devices

    def paired(self):
        with self.lock:
            return list(self.devices.items())

    def revoke(self, key):
        with self.lock:
            if key in self.devices:
                devices = self.devices.copy()
                del devices[key]
                self._persist(devices)
