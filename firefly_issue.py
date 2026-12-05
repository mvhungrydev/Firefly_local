#!/usr/bin/env python3
"""
One-shot: start Firefly, issue the certificates you ask for, then stop
Firefly. Nothing is left running, so it's safe to run over SSH with no
tmux or nohup.

Uses firefly_serve.py and firefly_client.py, which must sit in the same
directory. Needs: pip install httpx cryptography

Developer mode:
  python3 firefly_issue.py --dev --accept-terms --disable-mlock \\
      --firefly-bin ./firefly --cn test.example.com --cn api.example.com

Control plane mode:
  python3 firefly_issue.py --accept-terms --firefly-bin ./firefly \\
      --client-id <uuid> --key-file ~/firefly/svc-account.key \\
      --policy "My Policy" --cn app1.example.com

Each --cn gets <cn>.crt and <cn>.key in --out. Add SANs to one name with
--cn "api.example.com,api.internal" (the first name is the CN). Firefly runs
in a private temporary directory, so this never clashes with a
firefly_serve.py that is already running. In developer mode the root CA
is saved to <out>/dev-root-ca.pem.

Logs go next to this script (or --log-dir):
  firefly.log        Firefly's own output from the latest run
  firefly_issue.log  this script's messages, appended with timestamps
"""
import argparse
import os
import shutil
import signal
import socket
import sys
import tempfile
import time
from pathlib import Path

import httpx
from cryptography import x509

from firefly_client import FireflyClient, make_key_and_csr
from firefly_serve import FireflyServer


SCRIPT_DIR = Path(__file__).resolve().parent
_logfile = None


def log(msg, err=False):
    """Print to the console and append to firefly_issue.log."""
    print(msg, file=sys.stderr if err else sys.stdout, flush=True)
    if _logfile:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        for line in str(msg).splitlines() or [""]:
            _logfile.write(f"{stamp}  {line}\n")
        _logfile.flush()


def save(out, cn, chain, key, mode):
    crt_file, key_file = out / f"{cn}.crt", out / f"{cn}.key"
    crt_file.write_text(chain)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    leaf_pem = chain.split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n"
    leaf = x509.load_pem_x509_certificate(leaf_pem.encode())
    na = getattr(leaf, "not_valid_after_utc", None) or leaf.not_valid_after
    sans = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    log(f"  ok    {cn}  SANs: {', '.join(sans.value.get_values_for_type(x509.DNSName))}"
          f"  until {na:%Y-%m-%d %H:%M} UTC  ({mode} mode)")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cn", action="append", required=True, metavar="NAME[,SAN...]",
                   help="certificate to issue; repeatable")
    p.add_argument("--out", default=".", help="output directory (default: current)")
    p.add_argument("--log-dir", default=str(SCRIPT_DIR),
                   help="where to write firefly.log and firefly_issue.log "
                        "(default: this script's directory, %(default)s)")
    p.add_argument("--policy", default="Dev Policy",
                   help="policy to issue under (default: %(default)s)")
    p.add_argument("--validity", default="P1D", help="ISO 8601, e.g. PT12H, P1D")
    p.add_argument("--key-type", default="EC_P256", help="EC_P256, RSA_2048, ...")
    p.add_argument("--mode", choices=["key", "csr"], default="key",
                   help="key: Firefly makes the key; csr: key is made here")

    s = p.add_argument_group("Firefly (same as firefly_serve.py)")
    s.add_argument("--firefly-bin", default="firefly")
    s.add_argument("--accept-terms", action="store_true",
                   help="you have reviewed and accept the Venafi/CyberArk Terms of Use")
    s.add_argument("--disable-mlock", action="store_true")
    s.add_argument("--dev", action="store_true", help="developer mode, no account needed")
    s.add_argument("--max-validity", default="P7D", help="dev policy maximum validity")
    s.add_argument("--no-isolate", action="store_true")
    s.add_argument("--client-id")
    s.add_argument("--key-file")
    s.add_argument("--api-url", default="https://api.venafi.cloud")
    s.add_argument("--instance-name", default=socket.gethostname())
    s.add_argument("--pkcs11-lib")
    args = p.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    global _logfile
    log_dir = Path(args.log_dir).expanduser()
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        _logfile = open(log_dir / "firefly_issue.log", "a")
    except OSError as e:
        p.error(f"can't write logs to {log_dir}: {e.strerror}. Use --log-dir.")
    log(f"--- {' '.join(sys.argv)}")
    run_dir = Path(tempfile.mkdtemp(prefix="firefly-issue-"))  # mode 0700

    try:
        server = FireflyServer(
            args.firefly_bin, run_dir, accept_terms=args.accept_terms,
            dev_mode=args.dev, client_id=args.client_id, key_file=args.key_file,
            api_url=args.api_url, instance_name=args.instance_name,
            pkcs11_lib=args.pkcs11_lib, dev_policy_name=args.policy,
            dev_validity=args.max_validity, disable_mlock=args.disable_mlock,
            isolate_network=(args.dev and not args.no_isolate))
    except (ValueError, RuntimeError) as e:
        shutil.rmtree(run_dir, ignore_errors=True)
        p.error(str(e))

    # Ctrl-C, kill, or a dropped SSH session (SIGHUP) all go through the
    # finally block below, so Firefly is always stopped.
    def _stop(signum, frame):
        raise KeyboardInterrupt
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _stop)

    failed = 0
    try:
        log(f"Starting Firefly ({'developer' if args.dev else 'control plane'} mode)...",
            err=True)
        server.start()
        if args.dev and server.root_path.exists():
            shutil.copyfile(server.root_path, out / "dev-root-ca.pem")
        log(f"Issuing {len(args.cn)} certificate(s) into {out.resolve()}:")
        with FireflyClient(str(server.socket_path)) as c:
            for spec in args.cn:
                names = [n.strip() for n in spec.split(",") if n.strip()]
                cn = names[0]
                try:
                    if args.mode == "key":
                        chain, key = c.request_certificate(cn, args.policy, names,
                                                           args.key_type, args.validity)
                    else:
                        key, csr = make_key_and_csr(cn, names, args.key_type)
                        chain = c.sign_csr(csr, args.policy, args.validity)
                    save(out, cn, chain, key, args.mode)
                except httpx.HTTPStatusError as e:
                    failed += 1
                    log(f"  FAIL  {cn}: Firefly refused ({e.response.status_code}): "
                        f"{e.response.text.strip()}", err=True)
    except KeyboardInterrupt:
        log("Interrupted.", err=True)
        failed = failed or 1
    except (RuntimeError, TimeoutError, httpx.TransportError) as e:
        log(e, err=True)
        failed = failed or 1
    finally:
        log("Stopping Firefly...", err=True)
        server.stop()
        if server.log_path.exists():
            shutil.copyfile(server.log_path, log_dir / "firefly.log")
        shutil.rmtree(run_dir, ignore_errors=True)

    if failed:
        log(f"Done with errors: {failed} failed. Firefly log: {log_dir / 'firefly.log'}",
            err=True)
        return 1
    log(f"Done. Firefly stopped. Logs: {log_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
