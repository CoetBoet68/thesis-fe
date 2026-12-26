"""Loopback mTLS checks with short-lived test identities and no cluster access."""
import os
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from requests.auth import HTTPBasicAuth

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
with patch.dict(os.environ, clear=True), patch("dotenv.load_dotenv"):
    from services import api_client as bridge

HOST = "thesis-api.assistant.svc.cluster.local"
ORIGIN = "https://" + HOST
QUERY = {"endpoint": "/github/pulls:list"}


def issue(folder, name, issuer=None, purpose=None):
    """Build either a temporary CA or a leaf issued by that CA."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    signer, signing_key = issuer or (subject, key)
    now = datetime.now(timezone.utc)
    ca = issuer is None
    builder = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(signer)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(minutes=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signing_key.public_key()), critical=False)
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True
        )
    else:
        builder = builder.add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    pem = serialization.Encoding.PEM
    (folder / (name + ".crt")).write_bytes(builder.sign(signing_key, hashes.SHA256()).public_bytes(pem))
    if ca:
        return subject, key
    (folder / (name + ".key")).write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(folder / (name + ".crt")), str(folder / (name + ".key"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        # Record booleans only. Never retain header values in the test log.
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.observed.append((
            self.path,
            bool(self.connection.getpeercert()),
            self.headers.get("Authorization", "").startswith("Basic "),
            self.headers.get("X-Provider-Token") == self.server.expected,
        ))
        self.send_response(self.server.code)
        if self.server.code == 307:
            self.send_header("Location", ORIGIN + "/unexpected")
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"upstream":[]}')


class ProviderTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        ca = issue(folder, "test-ca")
        other = issue(folder, "other-ca")
        cls.ca = str(folder / "test-ca.crt")
        cls.other_ca = str(folder / "other-ca.crt")
        cls.client = issue(folder, "bridge", ca, ExtendedKeyUsageOID.CLIENT_AUTH)
        cls.untrusted = issue(folder, "other-client", other, ExtendedKeyUsageOID.CLIENT_AUTH)
        cls.server_cert = issue(folder, HOST, ca, ExtendedKeyUsageOID.SERVER_AUTH)
        cls.wrong_cert = issue(folder, "not-the-service.test", ca, ExtendedKeyUsageOID.SERVER_AUTH)

    def setUp(self):
        self.api = bridge.ApiClient()
        self.api.auth = HTTPBasicAuth("test-service", secrets.token_urlsafe(24))
        self.api.timeout = 3
        self.enterContext(patch.multiple(bridge, TLS_CA=self.ca, TLS_CLIENT=self.client))
        self.token = secrets.token_urlsafe(32)
        self.resolve = self.enterContext(patch.object(bridge, "_resolve", return_value={
            "credentials": {"access_token": self.token},
            "target": {"id": "installation:7:example", "owner": "example", "installation_id": "7"},
        }))
        # No DNS resolution or outbound networking. Keep the original HTTPS URL
        # and SNI so the real Requests/urllib3 stack validates the service name.
        self.connect = self.enterContext(patch("urllib3.util.connection.create_connection", side_effect=self.local))

    def local(self, address, *args, **kwargs):
        self.assertEqual(address, (HOST, 443))
        return socket.create_connection(self.server.server_address, timeout=3)

    def serve(self, cert=None, code=200):
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(*(cert or self.server_cert))
        tls.load_verify_locations(cafile=self.ca)
        tls.verify_mode = ssl.CERT_REQUIRED
        self.server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.server.observed = []
        self.server.expected = self.token
        self.server.code = code
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def test_verified_peer_and_client_identity(self):
        self.assertEqual(self.api.base_url, ORIGIN)
        self.serve()
        with patch.dict(os.environ, HTTPS_PROXY="http://proxy.invalid", REQUESTS_CA_BUNDLE=self.other_ca):
            result = self.api.call_from_mapping(QUERY)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.server.observed, [("/personal/github/pulls:list", True, True, True)])

    def test_bad_origin_or_missing_credentials_never_resolve_or_send(self):
        for url in ("http://" + HOST, ORIGIN + ".invalid", ORIGIN + ":444", ORIGIN + "/extra",
                    ORIGIN + "@evil.test", ORIGIN + "?query", "https://127.0.0.1"):
            with self.subTest(url=url), patch.object(self.api, "base_url", url), self.assertRaises(bridge.Unavailable):
                self.api.call_from_mapping(QUERY)
        for missing in ({"TLS_CA": self.ca + ".missing"}, {"TLS_CLIENT": (self.client[0], self.ca + ".missing")}):
            with patch.multiple(bridge, **missing), self.assertRaises(bridge.Unavailable):
                self.api.call_from_mapping(QUERY)
        self.api.auth = None
        with self.assertRaises(bridge.Unavailable):
            self.api.call_from_mapping(QUERY)
        self.resolve.assert_not_called()
        self.connect.assert_not_called()

    def test_wrong_service_name_never_receives_headers(self):
        self.serve(cert=self.wrong_cert)
        with self.assertRaises(bridge.Unavailable):
            self.api.call_from_mapping(QUERY)
        self.assertEqual(self.server.observed, [])

    def test_untrusted_peers_never_receive_an_http_request(self):
        self.serve()
        for change in ({"TLS_CA": self.other_ca}, {"TLS_CLIENT": self.untrusted}):
            with patch.multiple(bridge, **change), self.assertRaises((bridge.Unavailable, requests.RequestException)):
                self.api.call_from_mapping(QUERY)
        self.assertEqual(self.server.observed, [])

    def test_redirect_is_never_followed(self):
        self.serve(code=307)
        with self.assertRaises(bridge.Unavailable):
            self.api.call_from_mapping(QUERY)
        self.assertEqual(len(self.server.observed), 1)
