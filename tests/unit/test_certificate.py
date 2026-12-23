# SPDX-License-Identifier: MIT
"""A device whose certificate comes from a private authority, on a loopback server."""

from __future__ import annotations

import datetime
import http.server
import ipaddress
import json
import ssl
import tempfile
import threading
import unittest
from pathlib import Path

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils import host
from ansible_collections.bitwisecook.bigip_control.plugins.modules import rest_read
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def certificate(subject: str, key: ec.EllipticCurvePrivateKey, issuer: str,
                signer: ec.EllipticCurvePrivateKey, *, ca: bool) -> bytes:
    def name(text: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])

    now = datetime.datetime.now(datetime.timezone.utc)
    hour = datetime.timedelta(hours=1)
    built = (
        x509.CertificateBuilder().subject_name(name(subject)).issuer_name(name(issuer))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - hour).not_valid_after(now + hour)
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
                       critical=False)
        .add_extension(x509.KeyUsage(
            digital_signature=not ca, key_cert_sign=ca, crl_sign=ca, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            encipher_only=False, decipher_only=False), critical=True)
    )
    if not ca:
        built = built.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False)
    return built.sign(signer, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


class Device(http.server.BaseHTTPRequestHandler):
    requests: list[str] = []

    def do_GET(self) -> None:
        self.requests.append(self.path)
        body = json.dumps({"name": "web"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        pass


class CertificateTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        signer, key, stranger = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
        self.path("ca.pem").write_bytes(certificate("lab", signer, "lab", signer, ca=True))
        self.path("other.pem").write_bytes(certificate("lab", stranger, "lab", stranger, ca=True))
        self.path("device.pem").write_bytes(
            certificate("device", key, "lab", signer, ca=False)
            + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.path("device.pem"))
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Device)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        Device.requests = []
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def path(self, name: str) -> Path:
        return self.folder / name

    def read(self, **trust: object) -> dict:
        return rest_read.read({
            "provider": {"server": "127.0.0.1", "server_port": self.server.server_port,
                         "user": "admin", "password": "dummy", "timeout": 10, **trust},
            "route": "/mgmt/tm/ltm/pool/{resource-id}", "parameters": ["~P~web"], "query": {},
        }, None)

    def test_the_authority_in_ca_file_is_trusted(self) -> None:
        self.assertEqual(self.read(ca_file=str(self.path("ca.pem")))["json"], {"name": "web"})

    def test_a_device_of_another_authority_gets_no_request(self) -> None:
        for trust in ({}, {"ca_file": str(self.path("other.pem"))}):
            with self.assertRaises(host.Failure) as refused:
                self.read(**trust)
            self.assertIn("CERTIFICATE_VERIFY_FAILED", str(refused.exception))
            self.assertEqual(refused.exception.result["code"], "bigip.transport.certificate")
            self.assertIn("is not trusted, so nothing was sent", str(refused.exception))
        self.assertEqual(Device.requests, [])

    def test_a_task_that_the_library_runs_names_the_certificate(self) -> None:
        with self.assertRaises(host.Failure) as refused:
            host.converge({"name": "/P/web", "state": "present", "provider": {
                "server": "127.0.0.1", "server_port": self.server.server_port, "user": "admin", "password": "dummy",
                "timeout": 10, "journal": str(self.path("journal")), "ca_file": str(self.path("other.pem"))}},
                "ltm/pool", {"description": "one"}, {}, check=False)
        self.assertEqual(refused.exception.result["code"], "bigip.transport.certificate")
        self.assertIn("is not trusted, so nothing was sent", str(refused.exception))
        self.assertEqual(Device.requests, [])

    def test_a_file_that_gives_no_trust_is_refused(self) -> None:
        self.path("empty.pem").write_text("no certificate")
        for trust in ({"ca_file": str(self.path("missing.pem"))},
                      {"ca_file": str(self.path("empty.pem"))},
                      {"ca_file": str(self.path("ca.pem")), "validate_certs": False}):
            with self.assertRaises(host.Failure) as refused:
                self.read(**trust)
            self.assertEqual(refused.exception.result["code"], "bigip.connection.ca")
        self.assertEqual(Device.requests, [])


if __name__ == "__main__":
    unittest.main()
