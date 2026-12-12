# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""How a refine session encrypts its port: a given certificate, a generated one, or none.

A session that listens beyond the loopback interface uses TLS unless told
not to. Without a certificate of its own, it makes a self-signed one in its
state directory, keeps it across restarts so its fingerprint stays the same,
and prints the fingerprint for clients to compare.
"""

import datetime as dt
import hashlib
import ipaddress
import os
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from datadouble.survey.state import SurveyError

TLS = "tls"
"""The directory, inside a state directory, of a session's generated certificate."""
CERT = "cert.pem"
KEY = "key.pem"

_LIFETIME = dt.timedelta(days=365)
_RENEW = dt.timedelta(days=7)
"""A generated certificate this close to expiring is made again."""


class TlsError(SurveyError):
    """A certificate a session can't use, or TLS options that don't fit together."""


@dataclass(frozen=True, slots=True)
class TlsOptions:
    """What the person starting a session said about TLS."""

    cert: Path | None = None
    key: Path | None = None
    plain: bool = False
    """Serve plain HTTP even beyond loopback."""


@dataclass(frozen=True, slots=True)
class Encryption:
    """The certificate a session serves, and its SHA-256 fingerprint."""

    cert: Path
    key: Path
    fingerprint: str
    generated: bool


def is_loopback(host: str) -> bool:
    """Whether ``host`` is a loopback address or ``localhost``."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def fingerprint(cert: Path) -> str:
    """The SHA-256 fingerprint of the first certificate in ``cert``, as colon-separated hex."""
    der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def encryption(
    options: TlsOptions, host: str, directory: Path, say: Callable[[str], None]
) -> Encryption | None:
    """The certificate a session listening on ``host`` serves, or None for plain HTTP.

    A given certificate is checked against its key. Without one, a session on
    loopback serves plain HTTP, and one beyond it a certificate generated in
    ``directory``. ``plain`` serves plain HTTP anywhere, with a warning
    beyond loopback.
    """
    if (options.cert is None) != (options.key is None):
        message = "--tls-cert and --tls-key go together: give both, or neither"
        raise TlsError(message)
    if options.plain and options.cert is not None:
        message = "--no-tls serves plain HTTP, so it takes no --tls-cert or --tls-key"
        raise TlsError(message)
    if options.plain:
        if not is_loopback(host):
            say(
                f"WARNING: serving plain HTTP on {host}, beyond loopback. Tokens and the survey"
                " cross the network unencrypted, and anyone on the path can read and replay"
                " them. Use TLS unless a tunnel or proxy you trust encrypts the connection"
            )
        return None
    if options.cert is not None and options.key is not None:
        _check(options.cert, options.key)
        return Encryption(options.cert, options.key, fingerprint(options.cert), generated=False)
    if is_loopback(host):
        return None
    return generated(directory / TLS, host)


def _check(cert: Path, key: Path) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        context.load_cert_chain(cert, key)
    except ssl.SSLError:
        reason = "they aren't a PEM certificate and its key"
    except OSError as error:
        reason = (error.strerror or "unreadable").lower()
    else:
        return
    message = f"can't serve TLS with {cert} and {key}: {reason}"
    raise TlsError(message)


def generated(directory: Path, host: str) -> Encryption:
    """The self-signed certificate in ``directory``, made now if it is missing or nearly expired."""
    cert, key = directory / CERT, directory / KEY
    now = dt.datetime.now(dt.UTC)
    if cert.exists() and key.exists():
        loaded = x509.load_pem_x509_certificate(cert.read_bytes())
        _check_pair(loaded, key, directory)
        if loaded.not_valid_after_utc - _RENEW > now:
            return Encryption(cert, key, fingerprint(cert), generated=True)
    directory.mkdir(parents=True, exist_ok=True)
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "datadouble refine session")])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + _LIFETIME)
        .add_extension(x509.SubjectAlternativeName(_names(host)), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(private.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(private.public_key()),
            critical=False,
        )
        .sign(private, hashes.SHA256())
    )
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    # Both are written in full before either replaces its old file, so a crash leaves at worst
    # a new key beside an old certificate, which the check above names when it next starts.
    staged = (_stage(key, pem), _stage(cert, made.public_bytes(serialization.Encoding.PEM)))
    for path, ready in zip((key, cert), staged, strict=True):
        ready.replace(path)
    return Encryption(cert, key, fingerprint(cert), generated=True)


def _check_pair(cert: x509.Certificate, key: Path, directory: Path) -> None:
    """Refuse a generated certificate whose key isn't its own."""
    try:
        private = serialization.load_pem_private_key(key.read_bytes(), password=None)
        matched = private.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        ) == cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    except (ValueError, TypeError):
        matched = False
    if not matched:
        message = (
            f"the key in {directory} doesn't belong to the certificate beside it, perhaps"
            f" from an interrupted write; delete {directory} and serve again to make a new pair"
        )
        raise TlsError(message)


def _names(host: str) -> list[x509.GeneralName]:
    """The names a generated certificate holds: this machine's, loopback's, and ``host``."""
    dns = {"localhost", socket.gethostname().lower(), socket.getfqdn().lower()}
    addresses = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")}
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        dns.add(host.lower())
    else:
        if not address.is_unspecified:
            addresses.add(address)
    names: list[x509.GeneralName] = [x509.DNSName(name) for name in sorted(dns) if name]
    names.extend(x509.IPAddress(address) for address in sorted(addresses, key=str))
    return names


def write_private(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path``, readable by its owner only, replacing it whole."""
    _stage(path, data).replace(path)


def _stage(path: Path, data: bytes) -> Path:
    """Write ``data`` beside ``path``, readable by its owner only, synced; the file written."""
    staged = path.with_name(f".{path.name}.new")
    staged.unlink(missing_ok=True)
    handle = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "wb") as written:
        written.write(data)
        written.flush()
        os.fsync(written.fileno())
    return staged
