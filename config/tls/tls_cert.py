"""Validate or generate the TLS certificate Traefik serves for every public endpoint.

Run by start.sh inside the prefect image (which ships `cryptography`) so the deploy needs no
openssl on the host and can read root-only key files. The certificate and key are bind mounted
at fixed paths by the caller.

    python tls_cert.py check    --cert C --key K --hosts a.example.com,b.example.com
    python tls_cert.py generate --cert C --key K --hosts a.example.com,b.example.com [--days N]

`check` exits non-zero with a human readable reason if the certificate is missing, unparsable,
not yet valid, expired, does not match the private key, or does not cover every host name.
`generate` writes a self-signed certificate covering every host name.
"""

import argparse
import datetime
import ipaddress
import os
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

EXPIRY_WARNING_DAYS = 14


class CertError(Exception):
    pass


def _now():
    return datetime.datetime.now(datetime.UTC)


def _load_cert_chain(path, label):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise CertError(f"cannot read certificate file {label}: {e.strerror}")
    try:
        chain = x509.load_pem_x509_certificates(data)
    except ValueError as e:
        raise CertError(f"certificate file {label} is not a valid PEM certificate: {e}")
    if not chain:
        raise CertError(f"certificate file {label} contains no certificates")
    return chain


def _load_key(path, label):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as e:
        raise CertError(f"cannot read private key file {label}: {e.strerror}")
    try:
        return serialization.load_pem_private_key(data, password=None)
    except (ValueError, TypeError) as e:
        raise CertError(
            f"private key file {label} is not an unencrypted PEM private key: {e}"
        )


def _public_bytes(key):
    return key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _host_matches(host, pattern):
    """RFC 6125 style match, a wildcard may only stand for the whole left-most label."""
    host, pattern = host.lower().rstrip("."), pattern.lower().rstrip(".")
    if pattern == host:
        return True
    if pattern.startswith("*."):
        suffix = pattern[1:]
        return host.endswith(suffix) and "." not in host[: -len(suffix)] and host[: -len(suffix)] != ""
    return False


def _cert_covers(cert, host):
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip in san.get_values_for_type(x509.IPAddress)
    except ValueError:
        return any(_host_matches(host, name) for name in san.get_values_for_type(x509.DNSName))


def check(cert_path, key_path, hosts, cert_label=None, key_label=None):
    chain = _load_cert_chain(cert_path, cert_label or cert_path)
    leaf = chain[0]
    key = _load_key(key_path, key_label or key_path)

    now = _now()
    if leaf.not_valid_before_utc > now:
        raise CertError(f"certificate is not valid until {leaf.not_valid_before_utc.isoformat()}")
    if leaf.not_valid_after_utc <= now:
        raise CertError(f"certificate expired on {leaf.not_valid_after_utc.isoformat()}")

    if _public_bytes(key.public_key()) != _public_bytes(leaf.public_key()):
        raise CertError("private key does not match the certificate")

    missing = [h for h in hosts if not _cert_covers(leaf, h)]
    if missing:
        raise CertError(
            "certificate subject alternative names do not cover: " + ", ".join(missing)
        )

    days_left = (leaf.not_valid_after_utc - now).days
    if days_left < EXPIRY_WARNING_DAYS:
        print(f"WARNING: certificate expires in {days_left} days", file=sys.stderr)

    issuer = leaf.issuer.rfc4514_string()
    subject = leaf.subject.rfc4514_string()
    print(
        f"Certificate OK: subject='{subject}' issuer='{issuer}' "
        f"expires={leaf.not_valid_after_utc.isoformat()} hosts={','.join(hosts)}"
    )


def _org():
    """The certificate's organisation: the platform's name (PLATFORM_NAME, passed by start.sh)."""
    return os.environ.get("PLATFORM_NAME") or "Data platform"


def generate(cert_path, key_path, hosts, days):
    key = ec.generate_private_key(ec.SECP256R1())
    names = []
    for h in hosts:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            names.append(x509.DNSName(h))
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, f"{_org()} (self-signed)"),
            x509.NameAttribute(NameOID.COMMON_NAME, hosts[0]),
        ]
    )
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        # CA:TRUE (as `openssl req -x509` does) so clients can trust this exact certificate by
        # adding it to their CA bundle, e.g. PREFECT_API_SSL_CERT_FILE or a browser.
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False, key_agreement=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )

    # Write the key with 0600 from the start so it is never world readable.
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    with open(cert_path, "wb") as fh:
        fh.write(cert.public_bytes(serialization.Encoding.PEM))
    print(f"Generated self-signed certificate for {','.join(hosts)} valid for {days} days")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["check", "generate"])
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--hosts", required=True, help="comma separated host names")
    parser.add_argument("--days", type=int, default=825)
    # paths as the operator knows them (on the host), for error messages
    parser.add_argument("--cert-label")
    parser.add_argument("--key-label")
    args = parser.parse_args(argv)

    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
    if not hosts:
        parser.error("--hosts must name at least one host")

    try:
        if args.action == "check":
            check(args.cert, args.key, hosts, args.cert_label, args.key_label)
        else:
            generate(args.cert, args.key, hosts, args.days)
    except CertError as e:
        print(f"ERROR: TLS certificate is not valid: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
