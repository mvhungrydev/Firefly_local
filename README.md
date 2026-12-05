# Firefly on RHEL: serve, client, and one-shot issue

Three scripts for running CyberArk Workload Identity Manager (formerly Venafi Firefly) on RHEL 9 and requesting certificates from it over a private Unix domain socket. Firefly's settings live in an editable `config.yaml`. There's no systemd unit, no service user, and no container.

| Script | What it does | Needs |
|---|---|---|
| `firefly_serve.py` | Starts Firefly with `config.yaml` in the foreground, listening only on a Unix socket, until you press Ctrl-C or send SIGTERM | Python 3.9+ (PyYAML is bundled) |
| `firefly_client.py` | Requests certificates from the running Firefly and writes `<cn>.crt` and `<cn>.key` | `curl`, `cryptography` |
| `firefly_issue.py` | **One shot:** starts Firefly with `config.yaml`, issues the certificates you list, then stops Firefly. Nothing is left running, so it's the easiest choice over SSH | `curl`, `cryptography`, plus the two scripts above and the bundled `yaml/` folder in the same directory |

**Which to use:** to get certificates and be done, use `firefly_issue.py`. To keep Firefly running and request certificates over time (by hand, with curl, or from your own code), use `firefly_serve.py` plus `firefly_client.py`.

### Package contents

| File | |
|---|---|
| `firefly` | Firefly **v1.10.6** standard build, Linux x86-64, statically linked. Copied from `/ko-app/firefly` in `registry.venafi.cloud/public/venafi-images/firefly:v1.10.6`. SHA-256 `0df6d6b511de64c08a347b50240d46f3e2b2a0b18944cfbee7e32e3a0e117a91` |
| `config.yaml` | **Firefly's configuration**, read by `firefly_serve.py` and `firefly_issue.py`. Ships as developer mode (self-signed CA, one policy). Edit it to change policies, key types, validity and the CA. See [config.yaml](#configyaml) |
| `config.controlplane.example.yaml` | Template for control plane mode (CyberArk Certificate Manager SaaS). Copy, fill in, and pass with `--config` |
| `firefly_serve.py` | Server script |
| `firefly_client.py` | Client script |
| `firefly_issue.py` | One-shot script: start, issue, stop |
| `yaml/` | **PyYAML 6.0.2, bundled** (pure Python, MIT licence in `yaml/LICENSE`), so nothing has to be installed to read `config.yaml`. Keep it next to the scripts |
| `README.md` | This file |

Unzip everything into one directory and run the commands below from there. The bundled binary is used as `./firefly`. If unzip didn't keep the executable bit, run `chmod +x firefly firefly_serve.py firefly_client.py firefly_issue.py`. Using the bundled binary means you also accept the Venafi/CyberArk Terms of Use (see `--accept-terms`).

Keep the scripts, the `yaml/` folder and `config.yaml` in the same directory: the scripts read `config.yaml` from their own directory by default, load PyYAML from the bundled `yaml/` folder, `firefly_issue.py` imports the other two scripts, and so does your own code if you `import firefly_client`. Tested with Firefly **v1.10.6** (standard build) on Python 3.9 (with RHEL 9's `cryptography` 36.0.1) and Python 3.13 (`cryptography` 50), using the bundled PyYAML 6.0.2 with no PyYAML installed.

- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Getting the Firefly binary](#getting-the-firefly-binary)
- [config.yaml](#configyaml)
- [firefly_serve.py](#firefly_servepy)
- [firefly_client.py](#firefly_clientpy)
- [firefly_issue.py (one shot)](#firefly_issuepy-one-shot)
- [Smoke test](#smoke-test)
- [Control plane mode](#control-plane-mode)
- [Using an HSM (Luna) with firefly-pkcs11](#using-an-hsm-luna-with-firefly-pkcs11)
- [Troubleshooting](#troubleshooting)
- [What has and hasn't been tested](#what-has-and-hasnt-been-tested)

---

## Quick start

The shipped `config.yaml` is developer mode, which needs no account and no network.

### Option A: one command (`firefly_issue.py`)

Starts Firefly, issues the certificates, stops Firefly, and gives you your prompt back after a few seconds. Over SSH this is all you need.

```bash
python3 firefly_issue.py --accept-terms --disable-mlock --firefly-bin ./firefly \
  --out certs --cn test.example.com --cn "api.example.com,api.internal"
```

```
--- ./firefly_issue.py --accept-terms --disable-mlock --firefly-bin ./firefly --out certs --cn test.example.com --cn api.example.com,api.internal
Starting Firefly (developer mode, config /home/you/firefly/config.yaml)...
Issuing 2 certificate(s) under policy "Dev Policy" into /home/you/firefly/certs:
  ok    test.example.com  SANs: test.example.com  until 2026-12-06 22:40 UTC  (key mode)
  ok    api.example.com  SANs: api.example.com, api.internal  until 2026-12-06 22:40 UTC  (key mode)
Stopping Firefly...
Done. Firefly stopped. Logs: /home/you/firefly
```

Check one against the dev root, which is saved next to the certificates:

```bash
openssl verify -CAfile certs/dev-root-ca.pem -untrusted certs/test.example.com.crt certs/test.example.com.crt
```

See [firefly_issue.py](#firefly_issuepy-one-shot) for all options and where the logs go.

### Option B: long-running server (`firefly_serve.py` + `firefly_client.py`)

`firefly_serve.py` runs in the **foreground** and holds its terminal until you stop it. Over SSH, either open a second SSH session for the client, or run the server inside `tmux` (see [Running it over SSH](#running-it-over-ssh)).

**Terminal 1: start Firefly**

```bash
python3 firefly_serve.py --accept-terms --disable-mlock --firefly-bin ./firefly
```

```
Starting Firefly (developer mode, config /home/you/firefly/config.yaml)...
Firefly is ready.
  socket:  /run/user/1000/firefly/rest.sock
  log:     /run/user/1000/firefly/firefly.log
  policy:  Dev Policy
  root CA: /run/user/1000/firefly/dev-root-ca.pem

Request a certificate from another terminal:
  python3 firefly_client.py --cn test.example.com

Press Ctrl-C to stop.
```

**Terminal 2: request a test certificate**

```bash
python3 firefly_client.py --cn test.example.com
```

```
subject:  CN=test.example.com
issuer:   CN=rhel-web-01 dev CA
SANs:     test.example.com
valid:    2026-12-05 21:18 -> 2026-12-06 21:18 UTC
serial:   8001723008565bfc19f86b45e9fc61fa
wrote:    test.example.com.crt  test.example.com.key (key mode 0600, key mode)
```

**Check it against the dev root:**

```bash
openssl verify -CAfile /run/user/$(id -u)/firefly/dev-root-ca.pem \
  -untrusted test.example.com.crt test.example.com.crt
```

Press **Ctrl-C** in terminal 1 to stop Firefly. The socket, effective config and root CA are removed; `firefly.log` is kept. Your `config.yaml` is never changed.

The client finds the socket automatically when both scripts run as the same user. `--disable-mlock` is only needed when a non-root user hasn't raised the `memlock` limit (see [Troubleshooting](#firefly-exits-failed-to-mlock)).

---

## Requirements

- RHEL 9, or another Linux with `util-linux` (`unshare`) and Python 3.9+. RHEL 9's system `python3` is 3.9, which is fine.
- The standard `firefly` binary: **included in this package** (see [Getting the Firefly binary](#getting-the-firefly-binary))
- Packages. PyYAML is **bundled** as the `yaml/` folder, so it doesn't need installing. The rest comes from RHEL 9's own repositories; no pip and no internet access to PyPI are needed:

  ```bash
  rpm -q python3-cryptography curl     # often both installed already
  sudo dnf install -y python3-cryptography curl   # for any that are missing
  ```

  | Package | Needed by |
  |---|---|
  | PyYAML: **bundled** in `yaml/`, nothing to install | `firefly_serve.py`, `firefly_issue.py`: to read `config.yaml` |
  | `curl` | `firefly_client.py`, `firefly_issue.py`: to talk to the socket (`--unix-socket`, any curl since 7.40) |
  | `cryptography` (`python3-cryptography`) | `firefly_client.py`, `firefly_issue.py`: to read the issued certificate and, in CSR mode, to make the key |

  Tested with RHEL 9's `cryptography` 36.0.1 and with current releases. If the `yaml/` folder is missing, the scripts say so; without curl, the client says `curl not found`.
- For developer mode's network isolation as a normal user, unprivileged user namespaces must be enabled. They are by default on RHEL 9. Check that this prints a number greater than 0:

  ```bash
  sysctl user.max_user_namespaces
  ```

  If it's 0, use `--no-isolate`, or run as root.
- You must review and accept the Venafi/CyberArk Terms of Use. The scripts set `ACCEPT_TERMS=Y` only when you pass `--accept-terms`.

---

## Getting the Firefly binary

**The v1.10.6 standard binary is included in this package as `./firefly`.** Check it before use:

```bash
sha256sum firefly     # 0df6d6b511de64c08a347b50240d46f3e2b2a0b18944cfbee7e32e3a0e117a91
./firefly version     # GitVersion:"v1.10.6"
```

Optionally, install it system-wide with `sudo install -m 0755 firefly /usr/local/bin/firefly` and pass `--firefly-bin /usr/local/bin/firefly` instead.

The rest of this section explains where it came from, and how to get a different version.

There are two builds:

| Build | Where | Modes |
|---|---|---|
| `firefly` (standard) | Only inside the container image, at `/ko-app/firefly` | Developer and control plane |
| `firefly-pkcs11` | Direct download: `https://dl.venafi.cloud/firefly/<version or latest>/firefly-pkcs11_linux_amd64.zip` | **Control plane only.** Needed for an HSM |

**Copy the standard binary out of the image** with Docker Desktop on Windows (PowerShell) or Podman on RHEL:

```powershell
docker pull registry.venafi.cloud/public/venafi-images/firefly:v1.10.6
docker image inspect --format "{{.Config.Entrypoint}}" registry.venafi.cloud/public/venafi-images/firefly:v1.10.6
# -> [/ko-app/firefly]
docker create --name ff110 registry.venafi.cloud/public/venafi-images/firefly:v1.10.6
docker cp ff110:/ko-app/firefly .\firefly
docker rm ff110
tar -czf firefly-v1.10.6.tar.gz firefly
```

`Compress-Archive` fails on this file because its timestamp is 1970. Use `tar`, or first run `(Get-Item .\firefly).LastWriteTime = Get-Date`.

Then on RHEL: `tar -xzf firefly-v1.10.6.tar.gz && chmod +x firefly`.

It's a statically linked Go binary with no library dependencies.

---

## config.yaml

`config.yaml` is Firefly's own configuration file, in Firefly's own format. `firefly_serve.py` and `firefly_issue.py` read it from **their own directory** by default, whatever directory you run them from. Use `--config FILE` for a different file.

### Which mode

The `bootstrap` section decides the mode. It must contain exactly one of these:

| `bootstrap` contains | Mode | Shipped as |
|---|---|---|
| `selfSigned` | **Developer:** self-signed CA and the local policies listed under `policies`. No account, no network | `config.yaml` |
| `vaas` | **Control plane:** CA and policies come from your CyberArk Certificate Manager SaaS tenant | `config.controlplane.example.yaml` (see [Control plane mode](#control-plane-mode)) |

### The shipped developer config

```yaml
bootstrap:
  selfSigned:
    csr:
      commonName: "{hostname} dev CA"   # CN of Firefly's issuing CA
      privateKey:
        algorithm: ECDSA
        size: 256
      duration: 720h                    # lifetime of the dev CA (30 days)

signer:
  inMemory: true

policies:
  - name: Dev Policy
    keyUsages: [digitalSignature, keyEncipherment]
    extendedKeyUsages: [SERVER_AUTH, CLIENT_AUTH]
    keyAlgorithm:
      allowedValues: [EC_P256, RSA_2048]   # what --key-type may be
      defaultValue: EC_P256
    validityPeriod: P7D                     # maximum validity; longer requests are capped
```

(The file itself has these lists one item per line, with comments.)

### What the scripts fill in

Leave these out of your file. The scripts add them, because they depend on the user and the run directory:

| Setting | Filled in with |
|---|---|
| `server.rest.uds.socketPath` | `<run dir>/rest.sock` |
| `bootstrap.selfSigned.trustRootDirectory` | `<run dir>/trust` (developer mode) |
| `{hostname}` anywhere in a value | This machine's hostname |
| Relative `privateKeyFile` / `clientLibraryPath` | Resolved from the config file's directory; `~` works too |

The result is written to the run directory as **`config.effective.yaml`** (mode `0600`) and Firefly runs with that. It's deleted when Firefly stops. Your `config.yaml` is only ever read, never changed. To see exactly what Firefly is running with, while `firefly_serve.py` is up:

```bash
cat /run/user/$(id -u)/firefly/config.effective.yaml
```

### Common edits

- **Rename the policy:** change `name:`. Clients then pass it with `--policy "<name>"`. `firefly_issue.py` uses the first policy in the file automatically.
- **Change the maximum validity:** change `validityPeriod:` (ISO 8601, e.g. `P1D`, `P30D`).
- **Allow another key type:** add it under `allowedValues:`, e.g. `EC_P384`.
- **More than one policy:** add another `- name: ...` entry under `policies:`.
- **Keep several configs:** copy the file (e.g. `web.yaml`) and pass `--config web.yaml`.

The scripts check that the file is valid YAML, that `bootstrap` has exactly one mode, that developer mode has at least one policy, and the control plane basics (UUID client ID, key file and PKCS#11 library exist). Everything else is checked by Firefly itself when it starts; if it rejects the file, the script shows the end of `firefly.log`.

---

## firefly_serve.py

### What it does

1. Reads `config.yaml` (or `--config`) and checks it, as described in [config.yaml](#configyaml).
2. Creates a private **run directory** with mode `0700`. The default is `$XDG_RUNTIME_DIR/firefly` (`/run/user/<uid>/firefly` on RHEL when you're logged in), or `/tmp/firefly-<uid>` otherwise. If the directory exists with looser permissions, it's tightened to `0700`. If another user owns it, the script refuses to run.
3. Refuses to start if a Firefly is already listening on that socket, and removes a stale socket left by a crash.
4. Writes `config.effective.yaml` (mode `0600`) and starts `firefly run -c config.effective.yaml --metrics-port 0`.
5. Waits until the socket accepts connections, then prints where everything is.
6. Runs in the foreground until **Ctrl-C** or **SIGTERM**. Then it stops Firefly (SIGTERM, then SIGKILL after 10 seconds) and removes the socket, effective config and root CA, keeping `firefly.log`.
7. If Firefly dies unexpectedly, it prints the last lines of the log with a hint, and exits with code 1.

| File in the run directory | Contents |
|---|---|
| `rest.sock` | The socket clients connect to |
| `config.effective.yaml` | Your config plus the filled-in paths: what Firefly actually runs with. Removed on stop |
| `firefly.log` | Firefly's output. Kept after exit |
| `dev-root-ca.pem` | Developer mode only: the root CA to trust |

**Logging:** only Firefly's own output goes to `firefly.log`. The script's own messages (`Starting…`, the `Firefly is ready.` block, `Stopping…`, error hints) are printed to the terminal and not saved. To keep them, redirect: `python3 firefly_serve.py ... 2>&1 | tee serve.out`. If Firefly fails, the script also prints the last 20 lines of `firefly.log`. (`firefly_issue.py` saves both kinds of log; see below.)

### Running it over SSH

The script holds the terminal while it runs. Use one of these:

```bash
# tmux (recommended): detach and log out; Firefly keeps running
sudo dnf install -y tmux           # if needed
tmux new -s firefly
python3 firefly_serve.py --accept-terms --disable-mlock --firefly-bin ./firefly
# detach: Ctrl-b then d     reattach: tmux attach -t firefly     stop: Ctrl-C inside tmux

# nohup: fire and forget
nohup python3 firefly_serve.py --accept-terms --disable-mlock --firefly-bin ./firefly > serve.out 2>&1 &
pkill -TERM -f firefly_serve.py    # stop it later; cleans up the same as Ctrl-C
```

**Don't leave it in the foreground of an SSH session that might drop.** The script handles SIGINT and SIGTERM but not SIGHUP, which is what a dropped session sends. In testing, a SIGHUP killed the script without cleanup: the socket, effective config and `dev-root-ca.pem` were left in the run directory. Firefly runs in its own session, so it can keep running unmanaged. If that happens, run `pkill -f "firefly run"` before starting again. Run the client as the same user who started the server, so it finds `/run/user/<uid>/firefly/rest.sock`; otherwise pass `--socket`.

If you only need certificates and not a running server, `firefly_issue.py` avoids all of this.

### Options

Firefly's settings (mode, CA, policies, service account, HSM) are in the config file, not on the command line.

| Option | Meaning |
|---|---|
| `--config FILE` | Firefly config file (default: `config.yaml` in the script's directory) |
| `--firefly-bin PATH` | Firefly binary (default: `firefly` on `PATH`). Use `./firefly` for the bundled one |
| `--accept-terms` | **Required.** Accept the Terms of Use |
| `--run-dir DIR` | Run directory (default above). Pass the same path to the client as `--socket DIR/rest.sock` |
| `--disable-mlock` | Don't lock memory. Use only if you can't raise `memlock` |
| `--no-isolate` | Developer mode: don't use a private network namespace (see below) |

### Behavior to know about

All observed with the real v1.10.6 and v1.13.0 binaries:

- **Firefly always opens TCP ports 8008 and 8080 on `0.0.0.0`.** These are the public `/chain` server and the readiness probe, and they can't be turned off; port `0` just picks a random port. In developer mode the script runs Firefly under `unshare --net`, so no host process can reach them, while the Unix socket still works because it's a file. Control plane mode can't do this because Firefly has to reach the API, so keep those ports blocked with firewalld. The metrics port (9402) is always turned off.
- **The chain is leaf plus issuing CA, with no root.** In developer mode, trust `dev-root-ca.pem`.
- **Validity is capped, not rejected.** Requests longer than the policy's `validityPeriod` get the maximum.
- **Firefly locks its memory** with `mlockall()` and exits if it can't. See [Troubleshooting](#firefly-exits-failed-to-mlock).

---

## firefly_client.py

The client doesn't read `config.yaml`. It only needs the socket and a policy name that exists in the config Firefly is running with.

### Examples

```bash
# Firefly generates the key (default mode), 1-day cert
python3 firefly_client.py --cn test.example.com

# Short-lived cert into a folder
python3 firefly_client.py --cn test.example.com --validity PT1H --out ./certs

# Several SANs
python3 firefly_client.py --cn api.example.com --dns api.example.com --dns api.internal

# Keep the private key local: generate it here and send only a CSR
python3 firefly_client.py --cn test.example.com --mode csr

# RSA instead of EC
python3 firefly_client.py --cn legacy.example.com --key-type RSA_2048

# A policy you renamed or added in config.yaml, or one from your CyberArk configuration
python3 firefly_client.py --cn app1.example.com --policy "My Policy"

# Run dir in a non-default place, or Firefly started by a script
python3 firefly_client.py --cn test.example.com --socket /srv/firefly/rest.sock
export FIREFLY_SOCKET=/srv/firefly/rest.sock    # same thing via environment
```

### Options

| Option | Default | Meaning |
|---|---|---|
| `--cn NAME` | required | Common name |
| `--dns NAME` | the CN | DNS SAN. Repeat for more |
| `--policy NAME` | `Dev Policy` | Policy to issue under. Must match a policy name in the config Firefly runs with |
| `--validity DUR` | `P1D` | ISO 8601 duration: `PT1H`, `PT12H`, `P1D`, `P7D` |
| `--key-type TYPE` | `EC_P256` | `EC_P256`, `EC_P384`, `RSA_2048`, … The policy's `allowedValues` must include it |
| `--mode key\|csr` | `key` | `key`: Firefly generates the key. `csr`: the key is generated locally and never sent |
| `--out DIR` | current directory | Where to write `<cn>.crt` and `<cn>.key`. The key is created with mode `0600` |
| `--socket PATH` | auto | `$FIREFLY_SOCKET`, else `$XDG_RUNTIME_DIR/firefly/rest.sock`, else `/tmp/firefly-<uid>/rest.sock` |

Errors from Firefly are shown as-is. For example:

```
Firefly refused the request (403): {"error":"failed to issue certificate","error_description":"failed to apply policies: policy not found"}
```

### Without the client: curl

```bash
SOCK=/run/user/$(id -u)/firefly/rest.sock

# Firefly generates the key
curl -s --unix-socket $SOCK -X POST http://firefly/v1/certificaterequest \
  -H 'Content-Type: application/json' \
  -d '{"subject":{"commonName":"curl.example.com"},
       "altNames":{"dnsNames":["curl.example.com"]},
       "keyType":"EC_P256","validityPeriod":"PT1H","policyName":"Dev Policy"}'
# -> {"certificateChain":"-----BEGIN CERTIFICATE-----...","privateKey":"-----BEGIN PRIVATE KEY-----..."}

# Sign your own CSR (note: the field is "request", not "csr")
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -keyout my.key -subj "/CN=csr.example.com" -out my.csr
jq -n --rawfile csr my.csr '{request:$csr, validityPeriod:"PT1H", policyName:"Dev Policy"}' |
  curl -s --unix-socket $SOCK -X POST http://firefly/v1/certificatesigningrequest \
    -H 'Content-Type: application/json' -d @-
```

Use plain `http://`. The socket has no TLS, and the hostname is ignored.

### From your own Python code

```python
from firefly_client import FireflyClient, default_socket

with FireflyClient(default_socket()) as ff:
    chain_pem, key_pem = ff.request_certificate("app1.example.com", "Dev Policy",
                                                dns_names=["app1.example.com"],
                                                validity="PT12H")
    chain_pem = ff.sign_csr(csr_pem, "Dev Policy")
```

Requests go through the system `curl` (with `--noproxy '*'` and `~/.curlrc` ignored), so no extra Python packages are needed. A refused request raises `firefly_client.FireflyRefused`, with `e.status_code` and `e.text` (Firefly's reason). If Firefly can't be reached, it raises `firefly_client.FireflyUnavailable`.

---

## firefly_issue.py (one shot)

Starts Firefly with `config.yaml`, issues every certificate you list, and stops Firefly, all in one command. It imports `firefly_serve.py` and `firefly_client.py`, so keep all three, and `config.yaml`, in one directory.

### What it does

1. Reads and checks the config exactly as `firefly_serve.py` does (`config.yaml` next to the script, or `--config`).
2. Creates a private temporary run directory (`/tmp/firefly-issue-XXXX`, mode `0700`), so it never clashes with a `firefly_serve.py` that's already running.
3. Starts Firefly exactly as `firefly_serve.py` would, with network isolation in developer mode.
4. Issues each `--cn` in turn under `--policy`, or by default the first policy in the config. A refused request is reported, and the rest are still issued.
5. **Always** stops Firefly and deletes the temporary directory (including `config.effective.yaml`), whether it succeeded, a request failed, or it was stopped by Ctrl-C, SIGTERM or **SIGHUP** (a dropped SSH session). Tested: a SIGHUP during startup left nothing running and no temporary files.
6. Exits with code `0` if every certificate was issued, `1` if any failed or Firefly couldn't start, `130` if it was interrupted, and `2` for a bad config or bad options.

### Output and logs

| File | Where | Contents |
|---|---|---|
| `<cn>.crt` | `--out` | Leaf plus issuing CA |
| `<cn>.key` | `--out` | Private key, mode `0600` |
| `dev-root-ca.pem` | `--out` | Developer mode only: the root CA to trust. Saved before the temporary directory is deleted. **Every run makes a new dev CA** and overwrites this file, so certificates from an earlier run into the same `--out` no longer verify against it. Use a separate `--out` per run, or issue everything in one run |
| `firefly.log` | the script's directory (or `--log-dir`) | Firefly's own output from the **latest** run (overwritten each run) |
| `firefly_issue.log` | the script's directory (or `--log-dir`) | The script's own messages, **appended** each run with a timestamp on every line, starting with the command line used |

The logs go next to the script no matter which directory you run it from. If that directory isn't writable (for example, you installed the script to `/usr/local/bin`), the script stops before starting Firefly with `can't write logs to ...: Permission denied. Use --log-dir.`

Example `firefly_issue.log`:

```
2026-12-05 15:57:45  --- /home/you/firefly/firefly_issue.py --accept-terms ... --cn a.example.com --cn b.example.com
2026-12-05 15:57:45  Starting Firefly (developer mode, config /home/you/firefly/config.yaml)...
2026-12-05 15:57:45  Issuing 2 certificate(s) under policy "Dev Policy" into /home/you/certs:
2026-12-05 15:57:45    ok    a.example.com  SANs: a.example.com  until 2026-12-06 21:57 UTC  (key mode)
2026-12-05 15:57:45    ok    b.example.com  SANs: b.example.com  until 2026-12-06 21:57 UTC  (key mode)
2026-12-05 15:57:45  Stopping Firefly...
2026-12-05 15:57:45  Done. Firefly stopped. Logs: /home/you/firefly
```

### Examples

```bash
# Two certs, one with extra SANs (first name is the CN), using config.yaml
python3 firefly_issue.py --accept-terms --disable-mlock --firefly-bin ./firefly \
  --out certs --cn test.example.com --cn "api.example.com,api.internal"

# Keep keys local (CSR mode), RSA, 12 hours
python3 firefly_issue.py --accept-terms --disable-mlock --firefly-bin ./firefly \
  --out certs --mode csr --key-type RSA_2048 --validity PT12H --cn csr.example.com

# Your own config file (its first policy is used)
python3 firefly_issue.py --accept-terms --disable-mlock --firefly-bin ./firefly \
  --config web.yaml --out certs --cn www.example.com

# Control plane: --policy is required (a policy from your CyberArk configuration)
python3 firefly_issue.py --accept-terms --firefly-bin ./firefly \
  --config config.controlplane.yaml --policy "My Policy" --out certs --cn app1.example.com

# Logs somewhere else
python3 firefly_issue.py ... --log-dir ~/firefly-logs
```

### Options

Certificate options:

| Option | Default | Meaning |
|---|---|---|
| `--cn NAME[,SAN...]` | required | Certificate to issue. Repeat for more. Extra comma-separated names become DNS SANs; with none, the SAN is the CN |
| `--out DIR` | current directory | Where to write certificates, keys and `dev-root-ca.pem` |
| `--log-dir DIR` | the script's directory | Where to write `firefly.log` and `firefly_issue.log` |
| `--policy NAME` | the first policy in the config | Policy to issue under. **Required** in control plane mode |
| `--validity DUR` | `P1D` | ISO 8601 duration. Capped to the policy's `validityPeriod` |
| `--key-type TYPE` | `EC_P256` | Must be in the policy's `allowedValues` |
| `--mode key\|csr` | `key` | `key`: Firefly generates the key. `csr`: generated locally and never sent |

Firefly options, the same as [`firefly_serve.py`](#options): `--config`, `--firefly-bin`, `--accept-terms` (required), `--disable-mlock`, `--no-isolate`. There's no `--run-dir`, because it always uses a temporary directory.

---

## Smoke test

Run these as a normal (non-root) user on RHEL 9 to confirm everything works. Every step and result below was observed in testing with the v1.10.6 binary.

| # | Command | Expected result |
|---|---|---|
| 1 | `sha256sum firefly && ./firefly version` | SHA-256 `0df6d6b5…0e117a91`, and `GitVersion:"v1.10.6"` |
| 2 | `python3 firefly_serve.py --accept-terms --disable-mlock --firefly-bin ./firefly` (leave running) | Prints `Starting Firefly (developer mode, config …/config.yaml)`, `Firefly is ready.`, the socket path and `policy:  Dev Policy` |
| 3 | `ls -la /run/user/$(id -u)/firefly/` | Directory mode `drwx------`. Contains `rest.sock`, `config.effective.yaml` (mode `0600`), `firefly.log`, `dev-root-ca.pem`, `trust/` |
| 4 | `python3 firefly_client.py --cn test.example.com` | Prints the subject, issuer `CN=<hostname> dev CA`, SANs and validity. Writes `test.example.com.crt` and `test.example.com.key` (mode `0600`) |
| 5 | `openssl verify -CAfile /run/user/$(id -u)/firefly/dev-root-ca.pem -untrusted test.example.com.crt test.example.com.crt` | `test.example.com.crt: OK` |
| 6 | `python3 firefly_client.py --cn api.example.com --dns api.example.com --dns api.internal --mode csr --key-type RSA_2048 --validity PT12H` | SANs `api.example.com, api.internal`, valid 12 hours |
| 7 | `python3 firefly_client.py --cn x.example.com --policy Nope` | Exit code 1, `Firefly refused the request (403): ... policy not found` |
| 8 | Run step 2 again in a third terminal | `Firefly is already running on .../rest.sock` |
| 9 | `ss -ltnp \| grep firefly` | No output: no TCP ports visible on the host in developer mode |
| 10 | Ctrl-C in the server terminal | `Stopping Firefly...`. Only `firefly.log` is left in the run directory, and `pgrep -f "firefly run"` finds nothing. `config.yaml` is unchanged |
| 11 | Step 2 without `--disable-mlock`, with the default `memlock` limit | Exits with `Hint: Firefly couldn't lock its memory...` |
| 12 | From another directory: `python3 ~/firefly/firefly_issue.py --accept-terms --disable-mlock --firefly-bin ~/firefly/firefly --out certs --cn a.example.com --cn "b.example.com,b.internal"` | `under policy "Dev Policy"`, two `ok` lines, `Done. Firefly stopped.`, exit code 0. `certs/` holds both `.crt`/`.key` pairs and `dev-root-ca.pem`. `~/firefly/` holds `firefly.log` and `firefly_issue.log` |
| 13 | `openssl verify -CAfile certs/dev-root-ca.pem -untrusted certs/a.example.com.crt certs/a.example.com.crt` | `certs/a.example.com.crt: OK` |
| 14 | Step 12 with `--key-type EC_P384` | `FAIL ... public key algorithm ECDSA (384) is not allowed`, exit code 1, Firefly still stopped |
| 15 | After 12–14: `pgrep -f "firefly run"; ls -d /tmp/firefly-issue-*` | Nothing found: no process, no temporary directory |
| 16 | `python3 firefly_issue.py --accept-terms --cn x --log-dir /usr/local` | `can't write logs to /usr/local: Permission denied. Use --log-dir.` |
| 17 | `cp config.yaml my.yaml`, then in `my.yaml` rename the policy to `Web Servers`, set `validityPeriod: P2D` and add `EC_P384` under `allowedValues`. Run step 12 with `--config ~/firefly/my.yaml --key-type EC_P384 --validity P30D` | `under policy "Web Servers"`, both certificates `ok` with EC P-384 keys, valid 2 days (capped from 30) |
| 18 | `python3 firefly_serve.py --accept-terms --config nope.yaml` | `config file not found: …/nope.yaml` |

Control plane and HSM can't be smoke-tested without a CyberArk tenant, network access, and (for HSM) a Luna partition. See [What has and hasn't been tested](#what-has-and-hasnt-been-tested).

---

## Control plane mode

Real certificates from your CyberArk Certificate Manager SaaS tenant.

### In CyberArk Certificate Manager SaaS

Workload Identity Manager is an add-on, so your tenant needs it. Create:

1. **A Sub CA provider**, which issues Firefly's intermediate CA
2. **Policies**, which set what Firefly may issue. Clients pass the policy name with `--policy`
3. **A configuration** that links the Sub CA provider and policies
4. **A Workload Identity Manager service account** linked to that configuration. Generate a key pair on the RHEL box, register the public key, and note the **client ID** (a UUID)

### On RHEL

- Outbound HTTPS to your region's API. Set it as `bootstrap.vaas.url` in the config:

  | Region | `url` |
  |---|---|
  | US (default) | `https://api.venafi.cloud` |
  | EU | `https://api.venafi.eu` |
  | UK | `https://api.uk.venafi.cloud` |
  | AU | `https://api.au.venafi.cloud` |

- `chmod 600` on the service account key
- Ports 8008 and 8080 will listen on `0.0.0.0`. Check that firewalld isn't opening them with `sudo firewall-cmd --list-all`.

### Config

Copy the template and fill it in:

```bash
cp config.controlplane.example.yaml config.controlplane.yaml
vi config.controlplane.yaml
```

```yaml
bootstrap:
  vaas:
    url: https://api.venafi.cloud
    auth:
      clientID: 3f1c2a9e-1b2c-4d5e-8f90-123456789abc   # service account client ID (a UUID)
      privateKeyFile: ~/firefly/svc-account.key        # chmod 600
    csr:
      instanceNaming: "{hostname}"   # unique per host; used in the CN of Firefly's CA
```

There's no `signer` and no `policies` section, because both come from the control plane. To keep it as your default instead of passing `--config` every time, save it as `config.yaml` (keep a copy of the developer one if you still want it).

### Run

```bash
python3 firefly_serve.py --accept-terms --firefly-bin ./firefly --config config.controlplane.yaml

# other terminal
python3 firefly_client.py --cn app1.example.com --policy "My Policy"

# or in one shot
python3 firefly_issue.py --accept-terms --firefly-bin ./firefly \
  --config config.controlplane.yaml --policy "My Policy" --out certs --cn app1.example.com
```

The effective config Firefly runs with adds the socket path, the hostname and the absolute key path:

```json
{
  "bootstrap": {"vaas": {
    "url": "https://api.venafi.cloud",
    "auth": {"clientID": "3f1c2a9e-...", "privateKeyFile": "/home/you/firefly/svc-account.key"},
    "csr": {"instanceNaming": "rhel-web-01"}
  }},
  "server": {"rest": {"uds": {"socketPath": "/run/user/1000/firefly/rest.sock"}}}
}
```

**About `signer`:** the CyberArk docs list `signer.inMemory: true` as a local setting, but `firefly-pkcs11` v1.5.2 rejected it in control plane mode with `signer: Forbidden: cannot be set when bootstrap.vaas is set`. The template leaves it out. If the standard build on your box asks for it once it can reach the API, add `signer: {inMemory: true}` to your control plane config. No script change is needed.

---

## Using an HSM (Luna) with firefly-pkcs11

### What changes

Moving the CA key to a Luna HSM changes **the config, the control plane, and the host**. Clients and the socket are unaffected.

| Where | Change |
|---|---|
| Control plane | Set the Sub CA provider to **Require HSM**, and enter the Luna **slot** (partition) and **PIN** there. They are not stored on the RHEL box |
| Your control plane config | Uncomment the `pkcs11:` block under `bootstrap.vaas` and set `clientLibraryPath` to the Luna PKCS#11 library |
| Binary | Use `firefly-pkcs11`. The standard build has no HSM support |
| RHEL host | Install and configure the Luna client: `/etc/Chrystoki.conf`, NTLS certificates, and a partition assigned to this client. The user running Firefly must be able to use it |
| Scripts | Nothing. `firefly_client.py` works the same, because HSM mode only changes where Firefly's CA key lives |

So the changes are all in the config file and the control plane, plus setting up the Luna client on the host.

### Find the Luna library path

The default path differs between Luna client versions (`/usr/safenet/lunaclient/lib/libCryptoki2_64.so` or `/usr/safenet/lunaclient/libs/64/libCryptoki2_64.so`). Read the path your install actually uses:

```bash
grep LibUNIX64 /etc/Chrystoki.conf
```

Before involving Firefly, confirm the client can reach the partition with the Luna tools (for example, `/usr/safenet/lunaclient/bin/vtl verify`).

### Config and run

Keep a separate config for HSM mode, so the regular control plane config stays usable with the standard binary:

```bash
cp config.controlplane.yaml config.controlplane-hsm.yaml
vi config.controlplane-hsm.yaml
```

Add the `pkcs11:` block under `bootstrap.vaas`, keeping your `url`, `auth` and `csr` settings as they are:

```yaml
bootstrap:
  vaas:
    # ... url, auth, csr as before ...
    pkcs11:
      clientLibraryPath: /usr/safenet/lunaclient/lib/libCryptoki2_64.so   # grep LibUNIX64 /etc/Chrystoki.conf
```

Start Firefly with the `firefly-pkcs11` binary and that config. Requesting certificates is unchanged:

```bash
python3 firefly_serve.py --accept-terms --firefly-bin ./firefly-pkcs11 --config config.controlplane-hsm.yaml
python3 firefly_client.py --cn app1.example.com --policy "My Policy"    # unchanged
```

**Use the `firefly-pkcs11` binary every time you use this config.** In testing, the standard `firefly` binary also accepted the `pkcs11:` block without any error, so the scripts won't warn you if you start it with the wrong one.

### Limits

- **Untested.** The scripts only check that the `clientLibraryPath` file exists. This has never been run against a Luna HSM.
- **`firefly-pkcs11` can't run developer mode.** Both developer bootstraps (`selfSigned`) are refused (`selfsigned bootstrap is not allowed for pkcs11 supported firefly`). The script prints a hint if you try.
- **Network isolation is off** in control plane mode, as above.

---

## Troubleshooting

All of these errors were seen during testing. The scripts print a hint for most of them.

### `PyYAML not found: the yaml/ folder that ships with these scripts is missing`

The bundled `yaml/` folder isn't next to the scripts. Copy it back from the package (it must sit in the same directory as `firefly_serve.py`). Installing `python3-pyyaml` with `dnf` also works.

### `config file not found` / `is not valid YAML` / `'bootstrap' must contain exactly one of ...`

The scripts look for `config.yaml` **in their own directory**, not the directory you're in. Keep `config.yaml` next to the scripts, or pass `--config`. For YAML errors, the message gives the line and column; the usual cause is indentation (use spaces, not tabs). `bootstrap` needs exactly one of `selfSigned` (developer) or `vaas` (control plane).

### `Hint: Firefly rejected the config`

The file is valid YAML but Firefly doesn't accept a setting in it. The end of `firefly.log` (printed with the hint) names the setting.

### Firefly exits: `failed to mlock`

```
"failed to mlock; exiting for security" err="failed to mlockall(): cannot allocate memory"
```

RHEL's default `memlock` limit for normal users is 8 MB. Fix it in one of these ways:

```bash
# preferred: raise the limit, then log out and back in
echo "$USER - memlock unlimited" | sudo tee /etc/security/limits.d/90-firefly.conf
```

You can also run as root, or pass `--disable-mlock`, in which case Firefly's CA key could be swapped to disk.

### `Firefly is already running on .../rest.sock`

Another `firefly_serve.py` is using the same run directory. Stop it, or use `--run-dir` for a second instance.

### `Firefly is already running` after an SSH session dropped

`firefly_serve.py` was in the foreground when the session ended, so it was killed without cleanup (see [Running it over SSH](#running-it-over-ssh)). Run `pkill -f "firefly run"` and start again, this time in `tmux` or with `nohup`.

### `can't write logs to ...: Permission denied. Use --log-dir.`

`firefly_issue.py` writes its logs next to itself, and that directory isn't writable by you. Pass `--log-dir` with a directory you own, or keep the scripts in your home directory.

### Client: `curl not found`

Install it: `sudo dnf install -y curl`. On RHEL 9 it's almost always present already.

### Client: `Can't talk to Firefly at ...: curl: (7) ... Couldn't connect to server`

The socket file exists but nothing is listening on it, usually because Firefly crashed. Check `firefly.log` in the run directory and start `firefly_serve.py` again.

### Client: `no Firefly socket at ... Is firefly_serve.py running?`

The server isn't running, or it was started as a different user or with a different `--run-dir`. Pass `--socket` or set `FIREFLY_SOCKET`.

### Client: `permission denied for ...rest.sock`

The run directory is `0700`, so only the user who started the server can connect. That's deliberate, because the socket has no authentication. Run the client as the same user.

### `selfsigned bootstrap is not allowed for pkcs11 supported firefly`

You used `firefly-pkcs11` with a developer config (`bootstrap.selfSigned`). Use the standard `firefly` binary.

### `Firefly couldn't read the service account key`

`bootstrap.vaas.auth.privateKeyFile` exists but isn't a PEM private key. Check the path in your config.

### `Firefly couldn't log in to the control plane`

The log shows `Post "https://api.../v1/oauth/token/serviceaccount"`. Check outbound HTTPS and proxy settings, `bootstrap.vaas.url` for your region, and that `privateKeyFile` matches the public key registered for the service account.

### `bootstrap.vaas.auth.clientID must be a UUID`

Use the service account's client ID, not its name.

### `control plane mode needs --policy`

`firefly_issue.py` can't guess a policy in control plane mode, because the policies live in your CyberArk configuration. Pass `--policy "<name>"`.

### Client: `403 ... policy not found` / `public key algorithm ... is not allowed`

The policy name must match a `name:` under `policies` in the config Firefly is running with, and `--key-type` must be in that policy's `allowedValues`. The shipped developer policy is `Dev Policy` and allows `EC_P256` and `RSA_2048`.

---

## What has and hasn't been tested

| Scenario | Status |
|---|---|
| Developer mode with the shipped `config.yaml`, standard `firefly` v1.10.6: serve, client (key and CSR modes, SANs, RSA), curl, stop on SIGINT and SIGTERM | Verified end to end |
| Edited config (renamed policy, shorter `validityPeriod`, extra key type) via `--config`; `{hostname}` filled in; effective config written and removed | Verified |
| Config checks: missing file, invalid YAML, no or two bootstrap modes, non-UUID client ID, missing key file, missing PKCS#11 library | Verified |
| Python 3.9 with RHEL 9's `cryptography` 36.0.1 and the bundled PyYAML 6.0.2 (no PyYAML installed), fresh non-root user | Verified |
| Developer mode as a non-root user with `--disable-mlock` | Verified |
| No host-visible TCP ports in developer mode (`unshare --net`) | Verified |
| Second server refused; another user denied access to the socket | Verified |
| Cleanup after stop (only `firefly.log` left, no Firefly process) | Verified |
| `firefly_issue.py`: several certs, SANs, key and CSR modes, RSA, partial failure, exit codes, as root and non-root | Verified |
| `firefly_issue.py`: cleanup after success, failure and SIGHUP (no process, no temp directory left) | Verified |
| `firefly_issue.py`: logs written to the script's directory when run from elsewhere; unwritable log directory refused | Verified |
| `firefly_serve.py` killed by SIGHUP (dropped SSH session) | Leaves its files behind; not handled. Use tmux/nohup or `firefly_issue.py` |
| Control plane config file accepted by the binary up to the API login | Verified |
| Control plane bootstrap and issuance against a live tenant | **Not tested.** Needs network access and a service account |
| Whether the standard build wants `signer` in control plane mode | **Unknown** |
| HSM / Luna with `pkcs11.clientLibraryPath` | **Not tested** |
| On an actual RHEL 9 host | **Not in the latest round:** tested on Ubuntu 24.04 with RHEL 9's Python and `cryptography` versions. Container images couldn't be downloaded in the test environment |
