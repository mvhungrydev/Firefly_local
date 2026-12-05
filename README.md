# Firefly on RHEL: serve, client, and one-shot issue

Three scripts for running CyberArk Workload Identity Manager (formerly Venafi Firefly) on RHEL 9 and requesting certificates from it over a private Unix domain socket. There's no systemd unit, no service user, and no container.

| Script | What it does | Needs |
|---|---|---|
| `firefly_serve.py` | Starts Firefly in the foreground, listening only on a Unix socket, until you press Ctrl-C or send SIGTERM | Python 3.9+, standard library only |
| `firefly_client.py` | Requests certificates from the running Firefly and writes `<cn>.crt` and `<cn>.key` | `pip install httpx cryptography` |
| `firefly_issue.py` | **One shot:** starts Firefly, issues the certificates you list, then stops Firefly. Nothing is left running, so it's the easiest choice over SSH | `pip install httpx cryptography`, plus the two scripts above in the same directory |

**Which to use:** to get certificates and be done, use `firefly_issue.py`. To keep Firefly running and request certificates over time (by hand, with curl, or from your own code), use `firefly_serve.py` plus `firefly_client.py`.

### Package contents

| File | |
|---|---|
| `firefly` | Firefly **v1.10.6** standard build, Linux x86-64, statically linked. Copied from `/ko-app/firefly` in `registry.venafi.cloud/public/venafi-images/firefly:v1.10.6`. SHA-256 `0df6d6b511de64c08a347b50240d46f3e2b2a0b18944cfbee7e32e3a0e117a91` |
| `firefly_serve.py` | Server script |
| `firefly_client.py` | Client script |
| `firefly_issue.py` | One-shot script: start, issue, stop |
| `README.md` | This file |

Unzip everything into one directory and run the commands below from there. The bundled binary is used as `./firefly`. If unzip didn't keep the executable bit, run `chmod +x firefly firefly_serve.py firefly_client.py firefly_issue.py`. Using the bundled binary means you also accept the Venafi/CyberArk Terms of Use (see `--accept-terms`).

Keep all three scripts in the same directory: `firefly_issue.py` imports the other two, and so does your own code if you `import firefly_client`. Tested with Firefly **v1.10.6** (standard build) on Python 3.9 and 3.13, with `cryptography` 36.0.1 through 51.

- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Getting the Firefly binary](#getting-the-firefly-binary)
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

Developer mode needs no account and no network.

### Option A: one command (`firefly_issue.py`)

Starts Firefly, issues the certificates, stops Firefly, and gives you your prompt back after a few seconds. Over SSH this is all you need.

```bash
python3 firefly_issue.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly \
  --out certs --cn test.example.com --cn "api.example.com,api.internal"
```

```
--- ./firefly_issue.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly --out certs --cn test.example.com --cn api.example.com,api.internal
Starting Firefly (developer mode)...
Issuing 2 certificate(s) into /home/you/certs:
  ok    test.example.com  SANs: test.example.com  until 2026-12-06 21:52 UTC  (key mode)
  ok    api.example.com  SANs: api.example.com, api.internal  until 2026-12-06 21:52 UTC  (key mode)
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
python3 firefly_serve.py --dev --accept-terms --disable-mlock \
  --firefly-bin ./firefly
```

```
Starting Firefly (developer mode)...
Firefly is ready.
  socket:  /run/user/1000/firefly/rest.sock
  log:     /run/user/1000/firefly/firefly.log
  policy:  Dev Policy (max validity P7D)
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

Press **Ctrl-C** in terminal 1 to stop Firefly. The socket, config and root CA are removed; `firefly.log` is kept.

The client finds the socket automatically when both scripts run as the same user. `--disable-mlock` is only needed when a non-root user hasn't raised the `memlock` limit (see [Troubleshooting](#firefly-exits-failed-to-mlock)).

---

## Requirements

- RHEL 9, or another Linux with `util-linux` (`unshare`) and Python 3.9+. RHEL 9's system `python3` is 3.9, which is fine.
- The standard `firefly` binary: **included in this package** (see [Getting the Firefly binary](#getting-the-firefly-binary))
- For the client, install `httpx` and `cryptography`. On RHEL 9:

  ```bash
  sudo dnf install -y python3-pip python3-cryptography   # RHEL's cryptography package works
  python3 -m pip install --user httpx
  ```

  The client works with `cryptography` 36.0.1 (tested; this is the version range RHEL 9 ships) and with current releases. The server needs no extra packages.
- For developer mode's network isolation as a normal user, unprivileged user namespaces must be enabled. They are by default on RHEL 9. Check that this prints a number greater than 0:

  ```bash
  sysctl user.max_user_namespaces
  ```

  If it's 0, use `--no-isolate`, or run as root.
- You must review and accept the Venafi/CyberArk Terms of Use. `firefly_serve.py` sets `ACCEPT_TERMS=Y` only when you pass `--accept-terms`.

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

## firefly_serve.py

### What it does

1. Creates a private **run directory** with mode `0700`. The default is `$XDG_RUNTIME_DIR/firefly` (`/run/user/<uid>/firefly` on RHEL when you're logged in), or `/tmp/firefly-<uid>` otherwise. If the directory exists with looser permissions, it's tightened to `0700`. If another user owns it, the script refuses to run.
2. Refuses to start if a Firefly is already listening on that socket, and removes a stale socket left by a crash.
3. Writes `config.yaml` (mode `0600`) and starts `firefly run -c config.yaml --metrics-port 0`.
4. Waits until the socket accepts connections, then prints where everything is.
5. Runs in the foreground until **Ctrl-C** or **SIGTERM**. Then it stops Firefly (SIGTERM, then SIGKILL after 10 seconds) and removes the socket, config and root CA, keeping `firefly.log`.
6. If Firefly dies unexpectedly, it prints the last lines of the log with a hint, and exits with code 1.

| File in the run directory | Contents |
|---|---|
| `rest.sock` | The socket clients connect to |
| `config.yaml` | Generated Firefly config (JSON, which is valid YAML) |
| `firefly.log` | Firefly's output. Kept after exit |
| `dev-root-ca.pem` | Developer mode only: the root CA to trust |

**Logging:** only Firefly's own output goes to `firefly.log`. The script's own messages (`Starting…`, the `Firefly is ready.` block, `Stopping…`, error hints) are printed to the terminal and not saved. To keep them, redirect: `python3 firefly_serve.py ... 2>&1 | tee serve.out`. If Firefly fails, the script also prints the last 20 lines of `firefly.log`. (`firefly_issue.py` saves both kinds of log; see below.)

### Running it over SSH

The script holds the terminal while it runs. Use one of these:

```bash
# tmux (recommended): detach and log out; Firefly keeps running
sudo dnf install -y tmux           # if needed
tmux new -s firefly
python3 firefly_serve.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly
# detach: Ctrl-b then d     reattach: tmux attach -t firefly     stop: Ctrl-C inside tmux

# nohup: fire and forget
nohup python3 firefly_serve.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly > serve.out 2>&1 &
pkill -TERM -f firefly_serve.py    # stop it later; cleans up the same as Ctrl-C
```

**Don't leave it in the foreground of an SSH session that might drop.** The script handles SIGINT and SIGTERM but not SIGHUP, which is what a dropped session sends. In testing, a SIGHUP killed the script without cleanup: `rest.sock`, `config.yaml` and `dev-root-ca.pem` were left in the run directory. Firefly runs in its own session, so it can keep running unmanaged. If that happens, run `pkill -f "firefly run"` before starting again. Run the client as the same user who started the server, so it finds `/run/user/<uid>/firefly/rest.sock`; otherwise pass `--socket`.

If you only need certificates and not a running server, `firefly_issue.py` avoids all of this.

### Options

| Option | Mode | Meaning |
|---|---|---|
| `--firefly-bin PATH` | both | Firefly binary (default: `firefly` on `PATH`). Use `./firefly` for the bundled one |
| `--accept-terms` | both | **Required.** Accept the Terms of Use |
| `--run-dir DIR` | both | Run directory (default above). Pass the same path to the client as `--socket DIR/rest.sock` |
| `--disable-mlock` | both | Don't lock memory. Use only if you can't raise `memlock` |
| `--dev` | dev | Developer mode: self-signed CA, local policy |
| `--policy NAME` | dev | Name of the local policy (default `Dev Policy`) |
| `--max-validity DUR` | dev | The policy's maximum validity, ISO 8601 (default `P7D`) |
| `--no-isolate` | dev | Don't use a private network namespace (see below) |
| `--client-id UUID` | control plane | Service account client ID |
| `--key-file PATH` | control plane | Service account private key |
| `--api-url URL` | control plane | Regional API (default `https://api.venafi.cloud`) |
| `--instance-name NAME` | control plane | Unique instance name (default: hostname) |
| `--pkcs11-lib PATH` | control plane + HSM | HSM PKCS#11 library. **Untested**; see [HSM](#using-an-hsm-luna-with-firefly-pkcs11) |

### Behavior to know about

All observed with the real v1.10.6 and v1.13.0 binaries:

- **Firefly always opens TCP ports 8008 and 8080 on `0.0.0.0`.** These are the public `/chain` server and the readiness probe, and they can't be turned off; port `0` just picks a random port. In developer mode the script runs Firefly under `unshare --net`, so no host process can reach them, while the Unix socket still works because it's a file. Control plane mode can't do this because Firefly has to reach the API, so keep those ports blocked with firewalld. The metrics port (9402) is always turned off.
- **The chain is leaf plus issuing CA, with no root.** In developer mode, trust `dev-root-ca.pem`.
- **Validity is capped, not rejected.** Requests longer than the policy's maximum get the maximum.
- **Firefly locks its memory** with `mlockall()` and exits if it can't. See [Troubleshooting](#firefly-exits-failed-to-mlock).

---

## firefly_client.py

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

# Control plane: use a policy name from your CyberArk configuration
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
| `--policy NAME` | `Dev Policy` | Policy to issue under |
| `--validity DUR` | `P1D` | ISO 8601 duration: `PT1H`, `PT12H`, `P1D`, `P7D` |
| `--key-type TYPE` | `EC_P256` | `EC_P256`, `EC_P384`, `RSA_2048`, … The policy must allow it |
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

Failures raise `httpx.HTTPStatusError`. `e.response.text` has Firefly's reason.

---

## firefly_issue.py (one shot)

Starts Firefly, issues every certificate you list, and stops Firefly, all in one command. It imports `firefly_serve.py` and `firefly_client.py`, so keep all three in one directory.

### What it does

1. Creates a private temporary run directory (`/tmp/firefly-issue-XXXX`, mode `0700`), so it never clashes with a `firefly_serve.py` that's already running.
2. Starts Firefly exactly as `firefly_serve.py` would, with the same config, network isolation in developer mode, and checks.
3. Issues each `--cn` in turn. A refused request is reported, and the rest are still issued.
4. **Always** stops Firefly and deletes the temporary directory, whether it succeeded, a request failed, or it was stopped by Ctrl-C, SIGTERM or **SIGHUP** (a dropped SSH session). Tested: a SIGHUP during startup left nothing running and no temporary files.
5. Exits with code `0` if every certificate was issued, `1` otherwise.

### Output and logs

| File | Where | Contents |
|---|---|---|
| `<cn>.crt` | `--out` | Leaf plus issuing CA |
| `<cn>.key` | `--out` | Private key, mode `0600` |
| `dev-root-ca.pem` | `--out` | Developer mode only: the root CA to trust. Saved before the temporary directory is deleted |
| `firefly.log` | the script's directory (or `--log-dir`) | Firefly's own output from the **latest** run (overwritten each run) |
| `firefly_issue.log` | the script's directory (or `--log-dir`) | The script's own messages, **appended** each run with a timestamp on every line, starting with the command line used |

The logs go next to the script no matter which directory you run it from. If that directory isn't writable (for example, you installed the script to `/usr/local/bin`), the script stops before starting Firefly with `can't write logs to ...: Permission denied. Use --log-dir.`

Example `firefly_issue.log`:

```
2026-12-05 15:57:45  --- /home/you/firefly/firefly_issue.py --dev --accept-terms ... --cn a.example.com --cn b.example.com
2026-12-05 15:57:45  Starting Firefly (developer mode)...
2026-12-05 15:57:45  Issuing 2 certificate(s) into /home/you/certs:
2026-12-05 15:57:45    ok    a.example.com  SANs: a.example.com  until 2026-12-06 21:57 UTC  (key mode)
2026-12-05 15:57:45    ok    b.example.com  SANs: b.example.com  until 2026-12-06 21:57 UTC  (key mode)
2026-12-05 15:57:45  Stopping Firefly...
2026-12-05 15:57:45  Done. Firefly stopped. Logs: /home/you/firefly
```

### Examples

```bash
# Two certs, one with extra SANs (first name is the CN)
python3 firefly_issue.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly \
  --out certs --cn test.example.com --cn "api.example.com,api.internal"

# Keep keys local (CSR mode), RSA, 12 hours
python3 firefly_issue.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly \
  --out certs --mode csr --key-type RSA_2048 --validity PT12H --cn csr.example.com

# Control plane
python3 firefly_issue.py --accept-terms --firefly-bin ./firefly \
  --client-id <uuid> --key-file ~/firefly/svc-account.key \
  --policy "My Policy" --out certs --cn app1.example.com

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
| `--policy NAME` | `Dev Policy` | Policy to issue under. In developer mode this also names the local policy, so they always match |
| `--validity DUR` | `P1D` | ISO 8601 duration |
| `--key-type TYPE` | `EC_P256` | The policy must allow it. The developer policy allows `EC_P256` and `RSA_2048` |
| `--mode key\|csr` | `key` | `key`: Firefly generates the key. `csr`: generated locally and never sent |

Firefly options, the same as [`firefly_serve.py`](#options): `--firefly-bin`, `--accept-terms` (required), `--disable-mlock`, `--dev`, `--max-validity`, `--no-isolate`, `--client-id`, `--key-file`, `--api-url`, `--instance-name`, `--pkcs11-lib`. There's no `--run-dir`, because it always uses a temporary directory.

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

- Outbound HTTPS to your region's API:

  | Region | `--api-url` |
  |---|---|
  | US (default) | `https://api.venafi.cloud` |
  | EU | `https://api.venafi.eu` |
  | UK | `https://api.uk.venafi.cloud` |
  | AU | `https://api.au.venafi.cloud` |

- `chmod 600` on the service account key
- Ports 8008 and 8080 will listen on `0.0.0.0`. Check that firewalld isn't opening them with `sudo firewall-cmd --list-all`.

### Run

```bash
python3 firefly_serve.py --accept-terms \
  --firefly-bin ./firefly \
  --client-id 3f1c2a9e-1b2c-4d5e-8f90-123456789abc \
  --key-file ~/firefly/svc-account.key \
  --instance-name rhel-web-01

# other terminal
python3 firefly_client.py --cn app1.example.com --policy "My Policy"
```

The generated config looks like this. There's no `signer` and no `policies`, because both come from the control plane:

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

**About `signer`:** the CyberArk docs list `signer.inMemory: true` as a local setting, but `firefly-pkcs11` v1.5.2 rejected it in control plane mode with `signer: Forbidden: cannot be set when bootstrap.vaas is set`. The script leaves it out. If the standard build on your box asks for it once it can reach the API, add it to `build_config()` in `firefly_serve.py`. It's one line.

---

## Using an HSM (Luna) with firefly-pkcs11

### What changes

Moving the CA key to a Luna HSM changes **the config, the control plane, and the host**. Clients and the socket are unaffected.

| Where | Change |
|---|---|
| Control plane | Set the Sub CA provider to **Require HSM**, and enter the Luna **slot** (partition) and **PIN** there. They are not stored on the RHEL box |
| `config.yaml` | Add `bootstrap.vaas.pkcs11.clientLibraryPath` pointing at the Luna PKCS#11 library. `firefly_serve.py --pkcs11-lib PATH` writes this |
| Binary | Use `firefly-pkcs11`. The standard build has no HSM support |
| RHEL host | Install and configure the Luna client: `/etc/Chrystoki.conf`, NTLS certificates, and a partition assigned to this client. The user running Firefly must be able to use it |
| Scripts | Nothing else. `firefly_client.py` works the same, because HSM mode only changes where Firefly's CA key lives |

So yes: apart from the one `--pkcs11-lib` flag, the changes are in the config and the control plane, plus setting up the Luna client on the host.

### Find the Luna library path

The default path differs between Luna client versions (`/usr/safenet/lunaclient/lib/libCryptoki2_64.so` or `/usr/safenet/lunaclient/libs/64/libCryptoki2_64.so`). Read the path your install actually uses:

```bash
grep LibUNIX64 /etc/Chrystoki.conf
```

Before involving Firefly, confirm the client can reach the partition with the Luna tools (for example, `/usr/safenet/lunaclient/bin/vtl verify`).

### Run

```bash
python3 firefly_serve.py --accept-terms \
  --firefly-bin /usr/local/bin/firefly-pkcs11 \
  --client-id <uuid> --key-file ~/firefly/svc-account.key \
  --instance-name rhel-web-01 \
  --pkcs11-lib /usr/safenet/lunaclient/lib/libCryptoki2_64.so
```

Generated config:

```json
{
  "bootstrap": {"vaas": {
    "url": "https://api.venafi.cloud",
    "auth": {"clientID": "<uuid>", "privateKeyFile": "/home/you/firefly/svc-account.key"},
    "csr": {"instanceNaming": "rhel-web-01"},
    "pkcs11": {"clientLibraryPath": "/usr/safenet/lunaclient/lib/libCryptoki2_64.so"}
  }},
  "server": {"rest": {"uds": {"socketPath": "/run/user/1000/firefly/rest.sock"}}}
}
```

### Limits

- **Untested.** `--pkcs11-lib` only writes the config key and checks that the library file exists. It has never been run against a Luna HSM.
- **`firefly-pkcs11` can't run `--dev`.** Both developer bootstraps are refused (`selfsigned bootstrap is not allowed for pkcs11 supported firefly`). The script prints a hint if you try.
- **Network isolation is off** in control plane mode, as above.

---

## Smoke test

Run these as a normal (non-root) user on RHEL 9 to confirm everything works. Every step and result below was observed in testing with the v1.10.6 binary.

| # | Command | Expected result |
|---|---|---|
| 1 | `sha256sum firefly && ./firefly version` | SHA-256 `0df6d6b5…0e117a91`, and `GitVersion:"v1.10.6"` |
| 2 | `python3 firefly_serve.py --dev --accept-terms --disable-mlock --firefly-bin ./firefly` (leave running) | Prints `Firefly is ready.` and the socket path |
| 3 | `ls -la /run/user/$(id -u)/firefly/` | Directory mode `drwx------`. Contains `rest.sock`, `config.yaml`, `firefly.log`, `dev-root-ca.pem`, `trust/` |
| 4 | `python3 firefly_client.py --cn test.example.com` | Prints the subject, issuer `CN=<hostname> dev CA`, SANs and validity. Writes `test.example.com.crt` and `test.example.com.key` (mode `0600`) |
| 5 | `openssl verify -CAfile /run/user/$(id -u)/firefly/dev-root-ca.pem -untrusted test.example.com.crt test.example.com.crt` | `test.example.com.crt: OK` |
| 6 | `python3 firefly_client.py --cn api.example.com --dns api.example.com --dns api.internal --mode csr --key-type RSA_2048 --validity PT12H` | SANs `api.example.com, api.internal`, valid 12 hours |
| 7 | `python3 firefly_client.py --cn x.example.com --policy Nope` | Exit code 1, `Firefly refused the request (403): ... policy not found` |
| 8 | Run step 2 again in a third terminal | `Firefly is already running on .../rest.sock` |
| 9 | `ss -ltnp \| grep firefly` | No output: no TCP ports visible on the host in developer mode |
| 10 | Ctrl-C in the server terminal | `Stopping Firefly...`. Only `firefly.log` is left in the run directory, and `pgrep -f "firefly run"` finds nothing |
| 11 | Step 2 without `--disable-mlock`, with the default `memlock` limit | Exits with `Hint: Firefly couldn't lock its memory...` |
| 12 | From another directory: `python3 ~/firefly/firefly_issue.py --dev --accept-terms --disable-mlock --firefly-bin ~/firefly/firefly --out certs --cn a.example.com --cn "b.example.com,b.internal"` | Two `ok` lines, `Done. Firefly stopped.`, exit code 0. `certs/` holds both `.crt`/`.key` pairs and `dev-root-ca.pem`. `~/firefly/` holds `firefly.log` and `firefly_issue.log` |
| 13 | `openssl verify -CAfile certs/dev-root-ca.pem -untrusted certs/a.example.com.crt certs/a.example.com.crt` | `certs/a.example.com.crt: OK` |
| 14 | Step 12 with `--key-type EC_P384` | `FAIL ... public key algorithm ECDSA (384) is not allowed`, exit code 1, Firefly still stopped |
| 15 | After 12–14: `pgrep -f "firefly run"; ls -d /tmp/firefly-issue-*` | Nothing found: no process, no temporary directory |
| 16 | `python3 firefly_issue.py --dev --accept-terms --cn x --log-dir /usr/local` | `can't write logs to /usr/local: Permission denied. Use --log-dir.` |

Control plane and HSM can't be smoke-tested without a CyberArk tenant, network access, and (for HSM) a Luna partition. See [What has and hasn't been tested](#what-has-and-hasnt-been-tested).

---

## Troubleshooting

All of these errors were seen during testing. `firefly_serve.py` prints a hint for most of them.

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

### Client: bare `[Errno 13] Permission denied`

This was seen after switching users with `su` (without `-`), which keeps the old user's environment. `SSL_CERT_FILE` or `REQUESTS_CA_BUNDLE` then points at a file the new user can't read, and `httpx` reads it on startup even though the socket uses no TLS. Use `su - user` or `sudo -iu user`, or unset those variables.

### Client: `no Firefly socket at ... Is firefly_serve.py running?`

The server isn't running, or it was started as a different user or with a different `--run-dir`. Pass `--socket` or set `FIREFLY_SOCKET`.

### Client: `permission denied for ...rest.sock`

The run directory is `0700`, so only the user who started the server can connect. That's deliberate, because the socket has no authentication. Run the client as the same user.

### `selfsigned bootstrap is not allowed for pkcs11 supported firefly`

You used `firefly-pkcs11` with `--dev`. Use the standard `firefly` binary.

### `Firefly couldn't log in to the control plane`

The log shows `Post "https://api.../v1/oauth/token/serviceaccount"`. Check outbound HTTPS and proxy settings, `--api-url` for your region, and that `--key-file` matches the public key registered for the service account.

### `--client-id must be a UUID`

Use the service account's client ID, not its name.

### Client: `403 ... policy not found` / `public key algorithm ... is not allowed`

Check `--policy` (in developer mode it must match the server's `--policy`), and use a `--key-type` the policy allows. The developer policy allows `EC_P256` and `RSA_2048`.

---

## What has and hasn't been tested

| Scenario | Status |
|---|---|
| Developer mode, standard `firefly` v1.10.6: serve, client (key and CSR modes, SANs, RSA), curl, stop on SIGINT and SIGTERM | Verified end to end |
| Developer mode as a non-root user with `--disable-mlock` | Verified |
| No host-visible TCP ports in developer mode (`unshare --net`) | Verified |
| Second server refused; another user denied access to the socket | Verified |
| Cleanup after stop (only `firefly.log` left, no Firefly process) | Verified |
| `firefly_issue.py`: several certs, SANs, key and CSR modes, RSA, partial failure, exit codes, as root and non-root | Verified |
| `firefly_issue.py`: cleanup after success, failure and SIGHUP (no process, no temp directory left) | Verified |
| `firefly_issue.py`: logs written to the script's directory when run from elsewhere; unwritable log directory refused | Verified |
| `firefly_serve.py` killed by SIGHUP (dropped SSH session) | Leaves its files behind; not handled. Use tmux/nohup or `firefly_issue.py` |
| Input checks (UUID, missing key file, missing PKCS#11 library, `--dev` with control-plane flags) | Verified |
| Control plane config accepted by the binary up to the API login | Verified |
| Control plane bootstrap and issuance against a live tenant | **Not tested.** Needs network access and a service account |
| Whether the standard build wants `signer` in control plane mode | **Unknown** |
| HSM / Luna with `--pkcs11-lib` | **Not tested** |
