#!/usr/bin/env python3
"""
Request certificates from a Firefly started with firefly_serve.py, over its
Unix domain socket.

Two ways to get a certificate:
  --mode key  Firefly generates the private key and returns it (default)
  --mode csr  the key is generated here and only a CSR is sent

Requires:  pip install httpx cryptography

Examples:
  python3 firefly_client.py --cn test.example.com
  python3 firefly_client.py --cn api.example.com --dns api.example.com --dns api.internal
  python3 firefly_client.py --cn test.example.com --mode csr --validity PT12H
  python3 firefly_client.py --cn app1.example.com --policy "My Policy" --out ./certs

Finds the socket the same way firefly_serve.py places it: --socket, else
$FIREFLY_SOCKET, else $XDG_RUNTIME_DIR/firefly/rest.sock, else
/tmp/firefly-<uid>/rest.sock.
"""
import argparse
import os
import sys
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID


def default_socket():
    if os.environ.get("FIREFLY_SOCKET"):
        return os.environ["FIREFLY_SOCKET"]
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg):
        return os.path.join(xdg, "firefly", "rest.sock")
    return f"/tmp/firefly-{os.getuid()}/rest.sock"


class FireflyClient:
    def __init__(self, socket_path, timeout=30):
        try:
            os.stat(socket_path)
        except PermissionError:
            raise PermissionError(f"permission denied for {socket_path}: the run "
                                  f"directory belongs to the user who started "
                                  f"firefly_serve.py (mode 0700 by design)") from None
        except FileNotFoundError:
            raise FileNotFoundError(f"no Firefly socket at {socket_path}. "
                                    f"Is firefly_serve.py running?") from None
        # Plain http: the Unix socket has no TLS. The hostname is ignored.
        self.http = httpx.Client(transport=httpx.HTTPTransport(uds=socket_path),
                                 base_url="http://firefly", timeout=timeout)

    def close(self):
        self.http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def request_certificate(self, common_name, policy, dns_names=None,
                            key_type="EC_P256", validity="P1D"):
        """Firefly generates the key. Returns (chain_pem, private_key_pem).
        chain_pem is leaf + issuing CA (no root). Validity above the policy's
        maximum is silently capped by Firefly."""
        r = self.http.post("/v1/certificaterequest", json={
            "subject": {"commonName": common_name},
            "altNames": {"dnsNames": dns_names or [common_name]},
            "keyType": key_type,
            "validityPeriod": validity,
            "policyName": policy,
        })
        r.raise_for_status()
        data = r.json()
        return data["certificateChain"], data["privateKey"]

    def sign_csr(self, csr_pem, policy, validity="P1D"):
        """You keep the key; Firefly only signs. Returns chain_pem."""
        r = self.http.post("/v1/certificatesigningrequest", json={
            "request": csr_pem,
            "validityPeriod": validity,
            "policyName": policy,
        })
        r.raise_for_status()
        return r.json()["certificateChain"]


def make_key_and_csr(common_name, dns_names, key_type):
    if key_type.startswith("RSA_"):
        key = rsa.generate_private_key(65537, int(key_type.split("_")[1]))
    else:
        curve = {"EC_P256": ec.SECP256R1(), "EC_P384": ec.SECP384R1(),
                 "EC_P521": ec.SECP521R1()}[key_type]
        key = ec.generate_private_key(curve)
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
           .add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in dns_names]),
                          critical=False)
           .sign(key, hashes.SHA256()))
    key_pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    return key_pem, csr.public_bytes(serialization.Encoding.PEM).decode()


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cn", required=True, help="common name")
    p.add_argument("--dns", action="append", help="DNS SAN, repeatable (default: the CN)")
    p.add_argument("--policy", default="Dev Policy", help="policy name (default: %(default)s)")
    p.add_argument("--validity", default="P1D",
                   help="ISO 8601 duration, e.g. PT1H, P1D (default: %(default)s)")
    p.add_argument("--key-type", default="EC_P256",
                   help="EC_P256, EC_P384, RSA_2048, ... (default: %(default)s)")
    p.add_argument("--mode", choices=["key", "csr"], default="key",
                   help="key: Firefly makes the key; csr: key stays here (default: %(default)s)")
    p.add_argument("--out", default=".", help="output directory (default: current)")
    p.add_argument("--socket", default=default_socket(), help="default: %(default)s")
    args = p.parse_args()
    dns = args.dns or [args.cn]

    try:
        with FireflyClient(args.socket) as c:
            if args.mode == "key":
                chain, key = c.request_certificate(args.cn, args.policy, dns,
                                                   args.key_type, args.validity)
            else:
                key, csr = make_key_and_csr(args.cn, dns, args.key_type)
                chain = c.sign_csr(csr, args.policy, args.validity)
    except (FileNotFoundError, PermissionError) as e:
        sys.exit(str(e))
    except httpx.HTTPStatusError as e:
        sys.exit(f"Firefly refused the request ({e.response.status_code}): "
                 f"{e.response.text.strip()}")
    except httpx.TransportError as e:
        sys.exit(f"Can't talk to Firefly at {args.socket}: {e}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    crt_file, key_file = out / f"{args.cn}.crt", out / f"{args.cn}.key"
    crt_file.write_text(chain)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)  # also tighten a key file left from an earlier run
    with os.fdopen(fd, "w") as f:
        f.write(key)

    # First PEM block is the leaf. (load_pem_x509_certificate, singular, works
    # with the older cryptography that RHEL 9 ships, unlike the plural API.)
    leaf_pem = chain.split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n"
    leaf = x509.load_pem_x509_certificate(leaf_pem.encode())
    # *_utc attributes need cryptography >= 42; fall back for older versions.
    nb = getattr(leaf, "not_valid_before_utc", None) or leaf.not_valid_before
    na = getattr(leaf, "not_valid_after_utc", None) or leaf.not_valid_after
    sans = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    print(f"subject:  {leaf.subject.rfc4514_string()}")
    print(f"issuer:   {leaf.issuer.rfc4514_string()}")
    print(f"SANs:     {', '.join(sans.value.get_values_for_type(x509.DNSName))}")
    print(f"valid:    {nb:%Y-%m-%d %H:%M} -> {na:%Y-%m-%d %H:%M} UTC")
    print(f"serial:   {leaf.serial_number:x}")
    print(f"wrote:    {crt_file}  {key_file} (key mode 0600, {args.mode} mode)")


if __name__ == "__main__":
    main()
