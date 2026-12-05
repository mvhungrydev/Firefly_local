# Testing Firefly scripts in a RHEL 9 UBI container (Docker Desktop)

This guide runs Red Hat's free **UBI 9 standard** image (`registry.access.redhat.com/ubi9/ubi`, no login needed) on Docker Desktop, copies the Firefly package into it, sets up a Python virtual environment, and runs the README's developer-mode smoke test from a shell inside the container.

Host commands are **PowerShell** (Docker Desktop on Windows). Container commands are **bash**.

---

## 0. What you need

- Docker Desktop running (Linux containers mode).
- The Firefly package unzipped on your PC, for example `C:\firefly`, containing:
  `firefly`, `config.yaml`, `config.controlplane.example.yaml`, `firefly_serve.py`, `firefly_client.py`, `firefly_issue.py`, `README.md`, and the **`yaml/` folder** (bundled PyYAML, so it needs no install), plus `firefly-pkcs11` if you have it.

---

## 1. Pull the image

```powershell
docker pull registry.access.redhat.com/ubi9/ubi:latest
```

## 2. Start a long-running container

```powershell
docker run -d --name firefly-rhel9 --hostname rhel-web-01 `
  --platform linux/amd64 `
  --ulimit memlock=-1:-1 `
  registry.access.redhat.com/ubi9/ubi:latest sleep infinity
```

What the flags do:

- `--hostname rhel-web-01`: the dev CA is named `<hostname> dev CA`, so the output matches the README.
- `--platform linux/amd64`: the Firefly binary is x86-64.
- `--ulimit memlock=-1:-1`: lets Firefly lock its memory, so you **don't** need `--disable-mlock`.
- `sleep infinity`: keeps the container running so you can open shells into it.
- No `-p`: ports 8008/8080, which Firefly always opens, stay inside the container's network and can't be reached from your PC.

Check it's running:

```powershell
docker ps --filter name=firefly-rhel9
```

## 3. Copy the package into the container

```powershell
docker cp C:\firefly firefly-rhel9:/opt/firefly-pkg
```

## 4. Open a root shell and prepare the system

Open a shell in the container, either:

- **Docker Desktop:** Containers → `firefly-rhel9` → **Exec** tab, or
- **PowerShell:** `docker exec -it firefly-rhel9 bash`

As root, install the tools and create a normal user (the README's main test case is a non-root user):

```bash
cat /etc/redhat-release                      # Red Hat Enterprise Linux release 9.x
dnf install -y python3 python3-pip openssl
dnf install -y procps-ng iproute || echo "optional tools not available; skip steps that use pgrep/ss"

useradd -m mike
mkdir -p /home/mike/firefly
cp -r /opt/firefly-pkg/. /home/mike/firefly/
sed -i 's/\r$//' /home/mike/firefly/*.py /home/mike/firefly/*.yaml   # strip Windows line endings, if any
chmod +x /home/mike/firefly/firefly /home/mike/firefly/*.py
chown -R mike:mike /home/mike/firefly
exit
```

`curl` is already in the image (as `curl-minimal`, which supports `--unix-socket`).

## 5. Open a shell as the user

From PowerShell (or the Docker Desktop Exec tab, then `su - mike`):

```powershell
docker exec -it -u mike -w /home/mike/firefly firefly-rhel9 bash
```

Use this command for every new shell from now on.

## 6. Create the Python virtual environment

PyYAML doesn't need installing: the scripts load it from the bundled `yaml/` folder. The venv only needs `cryptography`, pinned to the version RHEL 9 ships:

```bash
python3 -m venv ~/firefly/.venv
source ~/firefly/.venv/bin/activate
pip install --upgrade pip
pip install "cryptography==36.0.1"
python3 -c "import sys,cryptography; print(sys.version.split()[0], cryptography.__version__)"
# expected: 3.9.x 36.0.1
(cd ~/firefly && python3 -c "import yaml; print('bundled PyYAML', yaml.__version__, yaml.__file__)")
# expected: bundled PyYAML 6.0.2 /home/mike/firefly/yaml/__init__.py
```

Activate it in every new shell: `source ~/firefly/.venv/bin/activate`.

## 7. Check the binary

```bash
sha256sum firefly     # 0df6d6b511de64c08a347b50240d46f3e2b2a0b18944cfbee7e32e3a0e117a91
./firefly version     # GitVersion:"v1.10.6"
ulimit -l             # unlimited
```

## 8. Quick test: one shot

```bash
python3 firefly_issue.py --accept-terms --no-isolate --firefly-bin ./firefly \
  --out certs --cn test.example.com --cn "api.example.com,api.internal"
openssl verify -CAfile certs/dev-root-ca.pem -untrusted certs/test.example.com.crt certs/test.example.com.crt
```

Expected: two `ok` lines, `Done. Firefly stopped.`, then `certs/test.example.com.crt: OK`.

## 9. Full smoke test

The README's smoke test, adjusted for the container:

- Add **`--no-isolate`** to each `firefly_serve.py` / `firefly_issue.py` command. Docker doesn't let a process inside a container create its own network namespace, which is what the scripts' isolation uses. The container's own network already keeps Firefly's TCP ports off your PC.
- **`--disable-mlock` isn't needed**, because of `--ulimit memlock=-1:-1`.
- `docker exec` shells have no `$XDG_RUNTIME_DIR`, so the run directory is **`/tmp/firefly-$(id -u)`**, not `/run/user/<uid>/firefly`.

In every shell, set:

```bash
source ~/firefly/.venv/bin/activate
RD=/tmp/firefly-$(id -u)
```

### Terminal 1: server

```bash
python3 firefly_serve.py --accept-terms --no-isolate --firefly-bin ./firefly
```

Expect `Firefly is ready.`, `socket: /tmp/firefly-<uid>/rest.sock`, `policy: Dev Policy`. Leave it running.

### Terminal 2: tests

Open a second shell with the command from step 5.

| # | Command | Expected |
|---|---|---|
| 3 | `ls -la $RD` | `drwx------`; `rest.sock`, `config.effective.yaml` (`-rw-------`), `firefly.log`, `dev-root-ca.pem`, `trust/` |
| 4 | `python3 firefly_client.py --cn test.example.com` | issuer `CN=rhel-web-01 dev CA`; writes `.crt` and `.key` (mode 0600) |
| 5 | `openssl verify -CAfile $RD/dev-root-ca.pem -untrusted test.example.com.crt test.example.com.crt` | `OK` |
| 6 | `python3 firefly_client.py --cn api.example.com --dns api.example.com --dns api.internal --mode csr --key-type RSA_2048 --validity PT12H` | SANs `api.example.com, api.internal`, valid 12 h, `csr mode` |
| 7 | `python3 firefly_client.py --cn x.example.com --policy Nope; echo $?` | `403 ... policy not found`, exit `1` |
| 8 | `python3 firefly_serve.py --accept-terms --no-isolate --firefly-bin ./firefly` | `Firefly is already running on ...` |
| 9 | `ss -ltnp` | 8008/8080 listen **inside the container** (expected with `--no-isolate`); `docker port firefly-rhel9` on the host shows nothing published |

curl check (README "Without the client"):

```bash
curl -s --unix-socket $RD/rest.sock -X POST http://firefly/v1/certificaterequest \
  -H 'Content-Type: application/json' \
  -d '{"subject":{"commonName":"curl.example.com"},"altNames":{"dnsNames":["curl.example.com"]},"keyType":"EC_P256","validityPeriod":"PT1H","policyName":"Dev Policy"}'
```

Expect JSON with `certificateChain` and `privateKey`.

**Step 10:** press **Ctrl-C** in terminal 1. Expect `Stopping Firefly...`; `ls $RD` shows only `firefly.log`; `pgrep -af "firefly run"` finds nothing.

### One-shot steps (any terminal)

| # | Command | Expected |
|---|---|---|
| 12 | `cd /tmp && python3 ~/firefly/firefly_issue.py --accept-terms --no-isolate --firefly-bin ~/firefly/firefly --out certs --cn a.example.com --cn "b.example.com,b.internal"; echo $?` | two `ok`, exit 0; `~/firefly/` holds `firefly.log` and `firefly_issue.log` |
| 13 | `openssl verify -CAfile certs/dev-root-ca.pem -untrusted certs/a.example.com.crt certs/a.example.com.crt` | `OK` |
| 14 | Step 12 with `--key-type EC_P384` | `FAIL ... ECDSA (384) is not allowed`, exit 1 |
| 15 | `pgrep -f "firefly run"; ls -d /tmp/firefly-issue-*` | nothing found |
| 16 | `python3 ~/firefly/firefly_issue.py --accept-terms --cn x --log-dir /usr/local` | `can't write logs to /usr/local: Permission denied` |
| 17 | `cp ~/firefly/config.yaml ~/firefly/my.yaml`, then edit `my.yaml`: policy name `Web Servers`, `validityPeriod: P2D`, add `- EC_P384` under `allowedValues`. Run step 12 with `--config ~/firefly/my.yaml --key-type EC_P384 --validity P30D --out certs17` | `under policy "Web Servers"`, EC P-384 keys, valid 2 days (capped from 30) |
| 18 | `python3 ~/firefly/firefly_serve.py --accept-terms --config nope.yaml` | `config file not found` |

**Step 11 (memlock failure)** needs a container without the raised limit:

```powershell
docker run -d --name firefly-rhel9-nolock --hostname rhel-web-01 --platform linux/amd64 `
  registry.access.redhat.com/ubi9/ubi:latest sleep infinity
```

Repeat steps 3–6 against `firefly-rhel9-nolock`, then:

```bash
python3 firefly_serve.py --accept-terms --no-isolate --firefly-bin ./firefly
```

Expect `Hint: Firefly couldn't lock its memory...`. Remove it afterwards with `docker rm -f firefly-rhel9-nolock`.

## 10. Stop, restart, clean up

```powershell
docker stop firefly-rhel9        # pause; files are kept
docker start firefly-rhel9       # resume, then docker exec again (step 5)
docker cp firefly-rhel9:/home/mike/firefly/certs C:\firefly\certs-from-container   # copy certs out
docker rm -f firefly-rhel9       # delete the container and everything in it
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `unshare: unshare failed: Operation not permitted` | You left out `--no-isolate`. Add it |
| `failed to mlock` | Container was started without `--ulimit memlock=-1:-1`. Recreate it (step 2) |
| `pip install` can't reach PyPI | Check Docker Desktop's proxy settings (Settings → Resources → Proxies) |
| `PyYAML not found: the yaml/ folder ... is missing` | The `yaml/` folder wasn't copied. Make sure it's inside `C:\firefly` and redo step 3 and the copy in step 4 |
| `/usr/bin/env: 'python3\r'` or YAML errors | Windows line endings: run the `sed` line from step 4 |
| `permission denied for ...rest.sock` | You opened the shell as root. Use `-u mike` (step 5) |
| `no Firefly socket at /run/user/...` | Pass `--socket /tmp/firefly-$(id -u)/rest.sock` |
| `exec format error` running `./firefly` | Recreate the container with `--platform linux/amd64` |
