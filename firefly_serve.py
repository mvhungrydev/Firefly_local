#!/usr/bin/env python3
"""
Run CyberArk Workload Identity Manager (formerly Venafi Firefly) in the
foreground, listening only on a Unix domain socket, until you stop it
(Ctrl-C or SIGTERM). Request certificates with firefly_client.py.

Standard library only; no pip packages needed.

Developer mode (self-signed CA, no account, no network):
  python3 firefly_serve.py --dev --accept-terms --firefly-bin /usr/local/bin/firefly

Control plane mode (CyberArk Certificate Manager SaaS):
  python3 firefly_serve.py --accept-terms --firefly-bin /usr/local/bin/firefly \\
      --client-id <service-account-uuid> --key-file ~/firefly/svc-account.key

Control plane mode with an HSM (e.g. Luna), firefly-pkcs11 binary (UNTESTED):
  python3 firefly_serve.py --accept-terms --firefly-bin /usr/local/bin/firefly-pkcs11 \\
      --client-id <uuid> --key-file ~/firefly/svc-account.key \\
      --pkcs11-lib /usr/safenet/lunaclient/lib/libCryptoki2_64.so

Files live in a private run directory (mode 0700, default
$XDG_RUNTIME_DIR/firefly, else /tmp/firefly-<uid>):
  rest.sock        the socket clients connect to
  config.yaml      generated Firefly config
  firefly.log      Firefly's output (kept after exit)
  dev-root-ca.pem  developer mode only: the root CA to trust
"""
import argparse
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path


def default_run_dir():
    """Same default as firefly_client.py, so the client finds the socket."""
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg):
        return Path(xdg) / "firefly"
    return Path(f"/tmp/firefly-{os.getuid()}")


class FireflyServer:
    def __init__(self, firefly_bin, run_dir, accept_terms=False, dev_mode=False,
                 client_id=None, key_file=None, api_url="https://api.venafi.cloud",
                 instance_name=None, pkcs11_lib=None,
                 dev_policy_name="Dev Policy", dev_validity="P7D",
                 disable_mlock=False, isolate_network=None, startup_timeout=90):
        if not accept_terms:
            raise ValueError("You must review and accept the Venafi/CyberArk Terms of Use "
                             "(--accept-terms); Firefly needs ACCEPT_TERMS=Y")
        if dev_mode and (client_id or key_file or pkcs11_lib):
            raise ValueError("--client-id, --key-file and --pkcs11-lib are for control "
                             "plane mode, not --dev")
        if not dev_mode:
            if not (client_id and key_file):
                raise ValueError("control plane mode needs --client-id and --key-file "
                                 "(or use --dev)")
            try:
                uuid.UUID(client_id)  # Firefly rejects non-UUID client IDs
            except ValueError:
                raise ValueError(f"--client-id must be a UUID, got {client_id!r}") from None
            key_file = Path(key_file).expanduser().resolve()
            if not key_file.is_file():
                raise ValueError(f"service account key not found: {key_file}")
        if pkcs11_lib:
            pkcs11_lib = Path(pkcs11_lib).expanduser().resolve()
            if not pkcs11_lib.is_file():
                raise ValueError(f"PKCS#11 library not found: {pkcs11_lib}")

        # Firefly always binds its public (/chain) and readiness servers on
        # 0.0.0.0 and they can't be turned off (port 0 = random port). In a
        # private network namespace they're unreachable; the socket is a file,
        # so it still works. Control plane mode needs the network, so it can't.
        if isolate_network is None:
            isolate_network = dev_mode
        if isolate_network and not dev_mode:
            raise ValueError("network isolation only works in --dev: control plane "
                             "mode must reach the CyberArk API")
        if isolate_network and not shutil.which("unshare"):
            raise RuntimeError("network isolation needs 'unshare' (util-linux)")

        self.firefly_bin = firefly_bin
        self.run_dir = Path(run_dir).expanduser()
        self.dev_mode = dev_mode
        self.client_id = client_id
        self.key_file = key_file
        self.api_url = api_url
        # The control plane appends a suffix and uses the result as the CN
        # of Firefly's CA certificate, so make it unique per host.
        self.instance_name = instance_name or socket.gethostname()
        self.pkcs11_lib = pkcs11_lib
        self.dev_policy_name = dev_policy_name
        self.dev_validity = dev_validity
        self.disable_mlock = disable_mlock
        self.isolate_network = isolate_network
        self.startup_timeout = startup_timeout

        self.socket_path = self.run_dir / "rest.sock"
        self.config_path = self.run_dir / "config.yaml"
        self.log_path = self.run_dir / "firefly.log"
        self.trust_dir = self.run_dir / "trust"
        self.root_path = self.run_dir / "dev-root-ca.pem"
        self.proc = None

    # ---- run directory ---------------------------------------------------

    def _prepare_run_dir(self):
        """Create the run dir 0700, refuse unsafe or in-use ones."""
        self.run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = self.run_dir.stat()
        if st.st_uid != os.getuid():
            raise RuntimeError(f"{self.run_dir} is owned by another user")
        if stat.S_IMODE(st.st_mode) & 0o077:
            # The socket has no authentication: this directory is the only
            # thing keeping other users out. Fix it rather than run exposed.
            os.chmod(self.run_dir, 0o700)
        if self.socket_path.exists():
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(str(self.socket_path))
                raise RuntimeError(f"Firefly is already running on {self.socket_path}")
            except OSError:
                pass  # stale socket from a previous run
        self._clean_run_dir(keep_log=False)

    def _clean_run_dir(self, keep_log=True):
        for p in (self.socket_path, self.config_path, self.root_path):
            p.unlink(missing_ok=True)
        shutil.rmtree(self.trust_dir, ignore_errors=True)
        if not keep_log:
            self.log_path.unlink(missing_ok=True)

    # ---- config and command ----------------------------------------------

    def build_config(self):
        server = {"rest": {"uds": {"socketPath": str(self.socket_path)}}}
        if not self.dev_mode:
            vaas = {
                "url": self.api_url,
                "auth": {"clientID": self.client_id, "privateKeyFile": str(self.key_file)},
                "csr": {"instanceNaming": self.instance_name},
            }
            if self.pkcs11_lib:
                # HSM mode. Slot and PIN live in the control plane's Sub CA
                # provider ("Require HSM"), not here. UNTESTED.
                vaas["pkcs11"] = {"clientLibraryPath": str(self.pkcs11_lib)}
            # No "signer" block: firefly-pkcs11 v1.5.2 rejects it with vaas
            # ("cannot be set when bootstrap.vaas is set").
            return {"bootstrap": {"vaas": vaas}, "server": server}

        return {
            "bootstrap": {"selfSigned": {
                "csr": {"commonName": f"{self.instance_name} dev CA",
                        "privateKey": {"algorithm": "ECDSA", "size": 256},
                        "duration": "720h"},
                "trustRootDirectory": str(self.trust_dir),
            }},
            "signer": {"inMemory": True},
            "server": server,
            "policies": [{
                "name": self.dev_policy_name,
                "keyUsages": ["digitalSignature", "keyEncipherment"],
                "extendedKeyUsages": ["SERVER_AUTH", "CLIENT_AUTH"],
                "keyAlgorithm": {"allowedValues": ["EC_P256", "RSA_2048"],
                                 "defaultValue": "EC_P256"},
                "validityPeriod": self.dev_validity,
            }],
        }

    def command(self):
        cmd = [self.firefly_bin, "run", "-c", str(self.config_path),
               "--metrics-port", "0"]  # metrics default to 0.0.0.0:9402
        if self.disable_mlock:
            cmd.append("--disable-mlock")  # CA key may then be swapped to disk
        if self.isolate_network:
            prefix = ["unshare", "--net"]
            if os.geteuid() != 0:
                prefix.append("--map-root-user")  # unprivileged user namespace
            cmd = prefix + cmd
        return cmd

    # ---- lifecycle -------------------------------------------------------

    def start(self):
        self._prepare_run_dir()
        if self.dev_mode:
            self.trust_dir.mkdir(mode=0o700)
        # JSON is valid YAML, so no PyYAML dependency.
        fd = os.open(self.config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.build_config(), f, indent=2)

        self._log = open(self.log_path, "w")
        self.proc = subprocess.Popen(
            self.command(), stdout=self._log, stderr=subprocess.STDOUT,
            start_new_session=True,  # we forward Ctrl-C ourselves, cleanly
            env={**os.environ, "ACCEPT_TERMS": "Y"},
        )
        try:
            self._wait_until_ready()
            if self.dev_mode:
                roots = sorted(self.trust_dir.glob("*.pem"))
                if roots:
                    shutil.copyfile(roots[-1], self.root_path)
        except BaseException:
            self.stop()
            raise

    def _wait_until_ready(self):
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"Firefly exited with code {self.proc.returncode}."
                                   f"{self._hint()}\n--- {self.log_path} ---\n{self._log_tail()}")
            if self.socket_path.exists():
                try:
                    with socket.socket(socket.AF_UNIX) as s:
                        s.connect(str(self.socket_path))
                    return
                except OSError:
                    pass
            time.sleep(0.5)
        raise TimeoutError(f"Firefly not ready after {self.startup_timeout}s."
                           f"\n--- {self.log_path} ---\n{self._log_tail()}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if getattr(self, "_log", None):
            self._log.close()
        self._clean_run_dir(keep_log=True)

    def serve_forever(self):
        """Block until SIGINT/SIGTERM or Firefly exits. Returns an exit code."""
        def _stop(signum, frame):
            raise KeyboardInterrupt
        # Install for both: SIGINT may arrive ignored (e.g. started with &
        # from a script), and then Ctrl-C/kill -INT would do nothing.
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
        try:
            while self.proc.poll() is None:
                time.sleep(0.5)
        except KeyboardInterrupt:
            return 0
        print(f"Firefly exited unexpectedly (code {self.proc.returncode})."
              f"{self._hint()}\n--- {self.log_path} ---\n{self._log_tail()}", file=sys.stderr)
        return 1

    # ---- diagnostics -----------------------------------------------------

    def _log_tail(self, n=20):
        try:
            return "\n".join(self.log_path.read_text().splitlines()[-n:])
        except OSError:
            return "(no log)"

    def _hint(self):
        log = self._log_tail(200)
        if "failed to mlock" in log:
            return ("\nHint: Firefly couldn't lock its memory. Raise the memlock limit "
                    "(/etc/security/limits.d: '<user> - memlock unlimited'), run as "
                    "root, or pass --disable-mlock.")
        if "not allowed for pkcs11 supported firefly" in log:
            return ("\nHint: this is the firefly-pkcs11 build, which can't run --dev. "
                    "Use the standard firefly binary from the container image.")
        if "cannot be set when bootstrap.vaas is set" in log:
            return "\nHint: remove the 'signer' block from the control plane config."
        if "oauth/token/serviceaccount" in log:
            return ("\nHint: Firefly couldn't log in to the control plane. Check outbound "
                    "HTTPS, --api-url for your region, and that --key-file matches the "
                    "service account's registered public key.")
        return ""


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--firefly-bin", default="firefly", help="path to the Firefly binary")
    p.add_argument("--accept-terms", action="store_true",
                   help="you have reviewed and accept the Venafi/CyberArk Terms of Use")
    p.add_argument("--run-dir", default=str(default_run_dir()),
                   help="private directory for the socket, config and log "
                        "(default: %(default)s)")
    p.add_argument("--disable-mlock", action="store_true",
                   help="don't lock memory (only if you can't raise memlock)")

    dev = p.add_argument_group("developer mode")
    dev.add_argument("--dev", action="store_true",
                     help="self-signed CA, local policy, no account or network")
    dev.add_argument("--policy", default="Dev Policy", help="dev policy name (default: %(default)s)")
    dev.add_argument("--max-validity", default="P7D",
                     help="dev policy's maximum validity, ISO 8601 (default: %(default)s)")
    dev.add_argument("--no-isolate", action="store_true",
                     help="don't run Firefly in a private network namespace")

    cp = p.add_argument_group("control plane mode")
    cp.add_argument("--client-id", help="service account client ID (UUID)")
    cp.add_argument("--key-file", help="service account private key")
    cp.add_argument("--api-url", default="https://api.venafi.cloud",
                    help="regional API (default: %(default)s)")
    cp.add_argument("--instance-name", default=socket.gethostname(),
                    help="unique instance name (default: %(default)s)")
    cp.add_argument("--pkcs11-lib",
                    help="HSM PKCS#11 library; needs firefly-pkcs11 and a 'Require HSM' "
                         "Sub CA provider (UNTESTED)")
    args = p.parse_args()

    try:
        server = FireflyServer(
            args.firefly_bin, args.run_dir, accept_terms=args.accept_terms,
            dev_mode=args.dev, client_id=args.client_id, key_file=args.key_file,
            api_url=args.api_url, instance_name=args.instance_name,
            pkcs11_lib=args.pkcs11_lib, dev_policy_name=args.policy,
            dev_validity=args.max_validity, disable_mlock=args.disable_mlock,
            isolate_network=(args.dev and not args.no_isolate),
        )
    except (ValueError, RuntimeError) as e:
        p.error(str(e))

    print(f"Starting Firefly ({'developer' if args.dev else 'control plane'} mode)...",
          file=sys.stderr)
    try:
        server.start()
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, TimeoutError) as e:
        print(e, file=sys.stderr)
        return 1

    lines = [
        "Firefly is ready.",
        f"  socket:  {server.socket_path}",
        f"  log:     {server.log_path}",
    ]
    if args.dev:
        lines += [f"  policy:  {args.policy} (max validity {args.max_validity})",
                  f"  root CA: {server.root_path}"]
    lines += ["",
              "Request a certificate from another terminal:",
              f"  python3 firefly_client.py --cn test.example.com"
              + ("" if args.dev else " --policy \"<your policy>\""),
              "",
              "Press Ctrl-C to stop."]
    print("\n".join(lines), flush=True)

    code = server.serve_forever()
    print("Stopping Firefly...", file=sys.stderr)
    server.stop()
    return code


if __name__ == "__main__":
    sys.exit(main())
