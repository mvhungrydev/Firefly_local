#!/usr/bin/env python3
"""
Run CyberArk Workload Identity Manager (formerly Venafi Firefly) in the
foreground, listening only on a Unix domain socket, until you stop it
(Ctrl-C or SIGTERM). Request certificates with firefly_client.py.

Firefly's settings (mode, CA, policies, service account) come from a
config file: config.yaml next to this script, or --config FILE. The file
decides the mode:
  bootstrap.selfSigned  developer mode: self-signed CA, local policies
  bootstrap.vaas        control plane mode (CyberArk Certificate Manager SaaS)
See config.controlplane.example.yaml for the control plane version.

  python3 firefly_serve.py --accept-terms --firefly-bin ./firefly
  python3 firefly_serve.py --accept-terms --firefly-bin ./firefly \\
      --config config.controlplane.yaml

The script fills in the paths that depend on the run directory
(server.rest.uds.socketPath and, in developer mode,
bootstrap.selfSigned.trustRootDirectory) and replaces {hostname} in any
string with this machine's hostname. It writes the result to the run
directory as config.effective.yaml and starts Firefly with it.

Files live in a private run directory (mode 0700, default
$XDG_RUNTIME_DIR/firefly, else /tmp/firefly-<uid>):
  rest.sock              the socket clients connect to
  config.effective.yaml  the config Firefly actually runs with
  firefly.log            Firefly's output (kept after exit)
  dev-root-ca.pem        developer mode only: the root CA to trust

Needs Python 3.9+. PyYAML is bundled as the yaml/ folder next to this script.
"""
import argparse
import copy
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

SCRIPT_DIR = Path(__file__).resolve().parent

# PyYAML ships with these scripts as the yaml/ folder next to them, so nothing
# needs installing. Running a script puts its own directory first on sys.path,
# so the bundled copy is found; the fallback covers code that imports this
# module from somewhere else.
try:
    import yaml
except ImportError:
    sys.path.insert(0, str(SCRIPT_DIR))
    try:
        import yaml
    except ImportError:  # pragma: no cover - message for the user
        sys.exit(f"PyYAML not found: the yaml/ folder that ships with these scripts "
                 f"is missing from {SCRIPT_DIR}. Copy it back from the package "
                 f"(or: sudo dnf install -y python3-pyyaml)")
DEFAULT_CONFIG = SCRIPT_DIR / "config.yaml"


def default_run_dir():
    """Same default as firefly_client.py, so the client finds the socket."""
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg):
        return Path(xdg) / "firefly"
    return Path(f"/tmp/firefly-{os.getuid()}")


def load_config(path):
    """Read a Firefly config file. Returns a dict, or raises ValueError."""
    path = Path(path).expanduser()
    try:
        with open(path) as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        raise ValueError(f"config file not found: {path}") from None
    except yaml.YAMLError as e:
        raise ValueError(f"{path} is not valid YAML: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping (key: value)")
    return data


def _fill_hostname(value, hostname):
    if isinstance(value, str):
        return value.replace("{hostname}", hostname)
    if isinstance(value, dict):
        return {k: _fill_hostname(v, hostname) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill_hostname(v, hostname) for v in value]
    return value


class FireflyServer:
    def __init__(self, firefly_bin, run_dir, config, config_dir=None,
                 accept_terms=False, disable_mlock=False, isolate_network=None,
                 startup_timeout=90):
        """config: a dict from load_config(). config_dir: where relative
        paths in it (privateKeyFile, clientLibraryPath) are resolved from."""
        if not accept_terms:
            raise ValueError("You must review and accept the Venafi/CyberArk Terms of Use "
                             "(--accept-terms); Firefly needs ACCEPT_TERMS=Y")
        config = _fill_hostname(copy.deepcopy(config), socket.gethostname())
        config_dir = Path(config_dir or SCRIPT_DIR)
        bootstrap = config.get("bootstrap") or {}
        modes = [m for m in ("selfSigned", "vaas") if m in bootstrap]
        if len(modes) != 1:
            raise ValueError("the config's 'bootstrap' must contain exactly one of "
                             "'selfSigned' (developer mode) or 'vaas' (control plane mode)")
        self.dev_mode = modes[0] == "selfSigned"

        def _resolve(p):
            p = Path(p).expanduser()
            return p if p.is_absolute() else (config_dir / p).resolve()

        if self.dev_mode:
            if not config.get("policies"):
                raise ValueError("developer mode needs at least one entry under 'policies'")
        else:
            vaas = bootstrap["vaas"] or {}
            auth = vaas.get("auth") or {}
            client_id, key_file = auth.get("clientID"), auth.get("privateKeyFile")
            if not (client_id and key_file):
                raise ValueError("control plane mode needs bootstrap.vaas.auth.clientID "
                                 "and bootstrap.vaas.auth.privateKeyFile in the config")
            try:
                uuid.UUID(str(client_id))  # Firefly rejects non-UUID client IDs
            except ValueError:
                raise ValueError(f"bootstrap.vaas.auth.clientID must be a UUID, "
                                 f"got {client_id!r}") from None
            key_file = _resolve(key_file)
            if not key_file.is_file():
                raise ValueError(f"service account key not found: {key_file}")
            auth["privateKeyFile"] = str(key_file)
            lib = (vaas.get("pkcs11") or {}).get("clientLibraryPath")
            if lib:
                lib = _resolve(lib)
                if not lib.is_file():
                    raise ValueError(f"PKCS#11 library not found: {lib}")
                vaas["pkcs11"]["clientLibraryPath"] = str(lib)

        # Firefly always binds its public (/chain) and readiness servers on
        # 0.0.0.0 and they can't be turned off (port 0 = random port). In a
        # private network namespace they're unreachable; the socket is a file,
        # so it still works. Control plane mode needs the network, so it can't.
        if isolate_network is None:
            isolate_network = self.dev_mode
        if isolate_network and not self.dev_mode:
            raise ValueError("network isolation only works in developer mode: control "
                             "plane mode must reach the CyberArk API")
        if isolate_network and not shutil.which("unshare"):
            raise RuntimeError("network isolation needs 'unshare' (util-linux)")

        self.firefly_bin = firefly_bin
        self.run_dir = Path(run_dir).expanduser()
        self.config = config
        self.disable_mlock = disable_mlock
        self.isolate_network = isolate_network
        self.startup_timeout = startup_timeout

        self.socket_path = self.run_dir / "rest.sock"
        self.config_path = self.run_dir / "config.effective.yaml"
        self.log_path = self.run_dir / "firefly.log"
        self.trust_dir = self.run_dir / "trust"
        self.root_path = self.run_dir / "dev-root-ca.pem"
        self.proc = None

    @property
    def policy_names(self):
        """Names of the local policies (developer mode); empty in control plane mode."""
        return [p.get("name") for p in self.config.get("policies") or [] if p.get("name")]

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
        """The config file's contents, with the run-directory paths filled in."""
        cfg = copy.deepcopy(self.config)
        server = cfg.setdefault("server", {})
        rest = server.setdefault("rest", {})
        rest["uds"] = {"socketPath": str(self.socket_path)}
        if self.dev_mode:
            cfg["bootstrap"]["selfSigned"]["trustRootDirectory"] = str(self.trust_dir)
        return cfg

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
        # JSON is valid YAML; Firefly reads it as YAML.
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
            return ("\nHint: this is the firefly-pkcs11 build, which can't run developer "
                    "mode (bootstrap.selfSigned). Use the standard firefly binary.")
        if "cannot be set when bootstrap.vaas is set" in log:
            return "\nHint: remove the 'signer' block from the control plane config."
        if "loading and validating private key" in log:
            return ("\nHint: Firefly couldn't read the service account key "
                    "(bootstrap.vaas.auth.privateKeyFile). It must be a PEM private key.")
        if "oauth/token/serviceaccount" in log:
            return ("\nHint: Firefly couldn't log in to the control plane. Check outbound "
                    "HTTPS, bootstrap.vaas.url for your region, and that privateKeyFile "
                    "matches the service account's registered public key.")
        if "error loading config" in log.lower() or "unknown field" in log.lower():
            return f"\nHint: Firefly rejected the config. Check your config file."
        return ""


def add_server_args(p):
    """Options shared with firefly_issue.py."""
    p.add_argument("--config", default=str(DEFAULT_CONFIG),
                   help="Firefly config file (default: %(default)s)")
    p.add_argument("--firefly-bin", default="firefly", help="path to the Firefly binary")
    p.add_argument("--accept-terms", action="store_true",
                   help="you have reviewed and accept the Venafi/CyberArk Terms of Use")
    p.add_argument("--disable-mlock", action="store_true",
                   help="don't lock memory (only if you can't raise memlock)")
    p.add_argument("--no-isolate", action="store_true",
                   help="developer mode: don't run Firefly in a private network namespace")


def server_from_args(args, run_dir):
    """Build a FireflyServer from parsed arguments. Raises ValueError/RuntimeError."""
    cfg_path = Path(args.config).expanduser().resolve()
    config = load_config(cfg_path)
    return FireflyServer(args.firefly_bin, run_dir, config, config_dir=cfg_path.parent,
                         accept_terms=args.accept_terms, disable_mlock=args.disable_mlock,
                         isolate_network=False if args.no_isolate else None)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    add_server_args(p)
    p.add_argument("--run-dir", default=str(default_run_dir()),
                   help="private directory for the socket, config and log "
                        "(default: %(default)s)")
    args = p.parse_args()

    try:
        server = server_from_args(args, args.run_dir)
    except (ValueError, RuntimeError) as e:
        p.error(str(e))

    mode = "developer" if server.dev_mode else "control plane"
    print(f"Starting Firefly ({mode} mode, config {Path(args.config).expanduser()})...",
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
    if server.dev_mode:
        lines += [f"  policy:  {', '.join(server.policy_names)}",
                  f"  root CA: {server.root_path}"]
    first = (server.policy_names or ["<your policy>"])[0]
    policy_arg = "" if first == "Dev Policy" else f' --policy "{first}"'
    lines += ["",
              "Request a certificate from another terminal:",
              f"  python3 firefly_client.py --cn test.example.com{policy_arg}",
              "",
              "Press Ctrl-C to stop."]
    print("\n".join(lines), flush=True)

    code = server.serve_forever()
    print("Stopping Firefly...", file=sys.stderr)
    server.stop()
    return code


if __name__ == "__main__":
    sys.exit(main())
