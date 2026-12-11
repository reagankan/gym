# Gym Tracker — Oracle Cloud (OCI) Deployment Runbook

End-to-end runbook for standing up a new OCI box for the gym tracker, from an empty
account to a working `http://<IP>/gym/`. Each section is **description → CLI → expected output**.

> **Status:** written 2026-12-11. The `oci` CLI steps follow the documented CLI usage but have
> **not yet been run end-to-end** from this runbook. The app-deploy steps (`setup.sh`,
> `deploy.sh`) match what was used on the current box. Update this file the first time you run it.

**Current box (for reference)**

| Item | Value |
|---|---|
| Instance | `instance-20260207-0921`, `VM.Standard.E2.1.Micro` (1 OCPU, 1 GB RAM), Always Free |
| Region | `eu-amsterdam-1` (home region) |
| OS / Python | Ubuntu 20.04, Python 3.8 (code must stay 3.8-compatible while this box is in use) |
| Public IP | `141.148.236.230`, user `ubuntu` |
| SSH key | `~/shared/instance-keys/instance-20260207-0921/ssh-key-2026-02-07.key` (never commit) |
| Co-tenants | arbitrage repo: dashboards, cron collectors, and `nginx-multi.conf` (owns `/gym/` routing) |

**Secrets rule:** nothing secret goes in this repo — no OCI API keys, SSH keys, `.htpasswd`, or tokens.
Keys live in shared storage (`~/shared/...`) and are passed by path through environment variables
(`OCI_CLI_CONFIG_FILE`, `GYM_SSH_KEY`).

---

## 1. Setup Oracle account

**Description**
Create the OCI account (one-time). The **home region cannot be changed later**, and Always Free
compute only runs in the home region, so pick it deliberately (ours: `eu-amsterdam-1`).

Always Free limits, from Oracle's docs at the time of writing (check
<https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm>):
- 2 × AMD `VM.Standard.E2.1.Micro` (1 GB RAM each)
- Ampere `VM.Standard.A1.Flex`: 4 OCPU and 24 GB RAM in total, split across up to 4 VMs
- 200 GB block storage in total (boot volumes count; each is ≥ ~47 GB), so at most about 4 boxes

**CLI**
No CLI; this is done in the browser:
1. Go to <https://signup.cloud.oracle.com/> and sign up (a card is needed for verification; Always Free is not charged).
2. Choose home region **Netherlands Northwest (Amsterdam)**.
3. Sign in at <https://cloud.oracle.com/?region=eu-amsterdam-1>.

**Output**
- The console loads, and the top-right region picker shows *Netherlands Northwest (Amsterdam)*.
- Profile menu → *Tenancy: <name>* shows the **tenancy OCID** (`ocid1.tenancy.oc1..aaaa...`). Note it down.
- Note: if `www.oracle.com` shows "Technical Difficulties", that is the marketing site only. Use
  `cloud.oracle.com` directly, and check <https://ocistatus.oraclecloud.com/> for real outages.

---

## 2. API keys

**Description**
The CLI authenticates with an API signing key pair tied to your OCI user. The private key gives the
same access as your console login, so keep it out of every repo. (Optional, for least privilege:
create a dedicated IAM user or group with only compute and network policies, and make its key instead.)
We store it in shared storage so it survives AgentSpace restarts.

**CLI**
Console: Profile (top right) → *My profile* → *API keys* → *Add API key* → *Generate API key pair*
→ **Download private key** → *Add*. Then copy the "Configuration file preview" it shows.

```bash
mkdir -p ~/shared/.oci && chmod 700 ~/shared/.oci
mv ~/Downloads/<downloaded-key>.pem ~/shared/.oci/oci_api_key.pem   # or upload it to the space
chmod 600 ~/shared/.oci/oci_api_key.pem

# Paste the console's config preview, fixing key_file to the real path:
cat > ~/shared/.oci/config <<'EOF'
[DEFAULT]
user=ocid1.user.oc1..<from preview>
fingerprint=<from preview>
tenancy=ocid1.tenancy.oc1..<from preview>
region=eu-amsterdam-1
key_file=~/shared/.oci/oci_api_key.pem
EOF
chmod 600 ~/shared/.oci/config

# Point the CLI at it (add to ~/.zshrc so every session picks it up)
export OCI_CLI_CONFIG_FILE=~/shared/.oci/config
```

**Output**
```
$ ls -l ~/shared/.oci
-rw------- 1 reaganka ... config
-rw------- 1 reaganka ... oci_api_key.pem
```
The fingerprint in `config` matches the one listed under *API keys* in the console.

---

## 3. Setup (OCI CLI installation)

**Description**
Install `oci-cli` in its own Python environment (kept away from the app environments) and check that it
can authenticate. The API key and config from section 2 must already exist.

**CLI**
```bash
python3 -m venv ~/shared/.venvs/oci
~/shared/.venvs/oci/bin/pip install --upgrade pip oci-cli
alias oci=~/shared/.venvs/oci/bin/oci        # add to ~/.zshrc too
export OCI_CLI_CONFIG_FILE=~/shared/.oci/config

oci --version
oci iam region list --output table
oci iam availability-domain list --query 'data[].name'
```

**Output**
```
3.x.x
+-----+-------------------+
| key | name              |
| AMS | eu-amsterdam-1    |
...
[
  "XXXX:EU-AMSTERDAM-1-AD-1"
]
```
Common errors:
- `NotAuthenticated` / `401`: the fingerprint doesn't match the key, or `key_file` points at the wrong path.
- `ConfigFileNotFound`: `OCI_CLI_CONFIG_FILE` isn't exported in this shell.
- A warning about config file permissions: run `chmod 600 ~/shared/.oci/config ~/shared/.oci/oci_api_key.pem`.

---

## 4. Infra

Set these once per shell. Everything goes in the root compartment (the tenancy).

```bash
export C=$(grep '^tenancy=' ~/shared/.oci/config | cut -d= -f2)   # compartment = tenancy (root)
export AD=$(oci iam availability-domain list --compartment-id "$C" --query 'data[0].name' --raw-output)
echo "$C $AD"
```

### 4.1 Networking

**Description**
A new box needs a VCN (the virtual network), a public subnet, an internet gateway with a default route, and a
security list allowing **22 (SSH)** and **80 (HTTP)** in. To reuse the existing VCN instead, skip to
*Reuse existing* below and just add port 80 to its security list.

Two firewalls are involved: the OCI **security list** (outside the VM) *and* **iptables inside the VM**.
OCI's Ubuntu images ship an iptables `REJECT` at INPUT rule 5. `oracle/setup.sh` inserts the port-80
`ACCEPT` before that rule (handled in section 5).

**CLI**
```bash
# VCN
VCN=$(oci network vcn create --compartment-id "$C" --display-name gym-vcn \
  --cidr-blocks '["10.0.0.0/16"]' --dns-label gymvcn \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)

# Internet gateway + default route on the VCN's default route table
IGW=$(oci network internet-gateway create --compartment-id "$C" --vcn-id "$VCN" \
  --display-name gym-igw --is-enabled true \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)
RT=$(oci network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"' --raw-output)
oci network route-table update --rt-id "$RT" --force \
  --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]"

# Security list: all egress; ingress TCP 22 and 80 from anywhere
SL=$(oci network security-list create --compartment-id "$C" --vcn-id "$VCN" --display-name gym-sl \
  --egress-security-rules '[{"destination":"0.0.0.0/0","protocol":"all"}]' \
  --ingress-security-rules '[
    {"source":"0.0.0.0/0","protocol":"6","tcpOptions":{"destinationPortRange":{"min":22,"max":22}}},
    {"source":"0.0.0.0/0","protocol":"6","tcpOptions":{"destinationPortRange":{"min":80,"max":80}}}]' \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)

# Public subnet
SUBNET=$(oci network subnet create --compartment-id "$C" --vcn-id "$VCN" --display-name gym-subnet \
  --cidr-block 10.0.0.0/24 --dns-label gymsub \
  --route-table-id "$RT" --security-list-ids "[\"$SL\"]" \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)

echo "VCN=$VCN IGW=$IGW RT=$RT SL=$SL SUBNET=$SUBNET"
```

*Reuse existing:* find the current subnet and use it as `SUBNET`:
```bash
oci network subnet list --compartment-id "$C" --query 'data[].{name:"display-name",id:id}' --output table
```

**Output**
```
VCN=ocid1.vcn.oc1.eu-amsterdam-1.aaaa... IGW=ocid1.internetgateway... RT=ocid1.routetable...
SL=ocid1.securitylist... SUBNET=ocid1.subnet.oc1.eu-amsterdam-1.aaaa...
```
Each `create` waits until `"lifecycle-state": "AVAILABLE"`. Save these IDs in your notes (not in the repo).
Common errors: `LimitExceeded` on VCNs (the free tier allows a few). If you hit it, reuse the existing VCN.

### 4.2 Compute

**Description**
Launch the VM. **Recommended:** `VM.Standard.A1.Flex` (ARM) with 2 OCPU / 12 GB. 1 GB RAM was the root
cause of repeated gunicorn `WORKER TIMEOUT`/`SIGKILL` and a full outage on the current box.
A1 capacity in Amsterdam is often exhausted ("Out of host capacity"). Retry later or try another
AD; the fallback is a second `VM.Standard.E2.1.Micro` (x86, 1 GB, so add swap in section 5).
Ubuntu 22.04 ships Python 3.10.

The SSH key is the instance login key. Reuse the existing `.pub` or generate a new pair into
`~/shared/instance-keys/<name>/` (never into the repo).

**CLI**
```bash
SHAPE=VM.Standard.A1.Flex                 # fallback: VM.Standard.E2.1.Micro (drop --shape-config)
IMG=$(oci compute image list --compartment-id "$C" \
  --operating-system "Canonical Ubuntu" --operating-system-version "22.04" --shape "$SHAPE" \
  --sort-by TIMECREATED --sort-order DESC --limit 1 --query 'data[0].id' --raw-output)

# Optional new SSH key
mkdir -p ~/shared/instance-keys/gym-oracle-2
ssh-keygen -t ed25519 -N '' -f ~/shared/instance-keys/gym-oracle-2/id_ed25519

INST=$(oci compute instance launch --compartment-id "$C" --availability-domain "$AD" \
  --display-name gym-oracle-2 --shape "$SHAPE" --shape-config '{"ocpus":2,"memoryInGBs":12}' \
  --image-id "$IMG" --subnet-id "$SUBNET" --assign-public-ip true \
  --boot-volume-size-in-gbs 100 \
  --ssh-authorized-keys-file ~/shared/instance-keys/gym-oracle-2/id_ed25519.pub \
  --wait-for-state RUNNING --query 'data.id' --raw-output)

IP=$(oci compute instance list-vnics --instance-id "$INST" --query 'data[0]."public-ip"' --raw-output)
echo "INST=$INST IP=$IP"
ssh -i ~/shared/instance-keys/gym-oracle-2/id_ed25519 ubuntu@"$IP" 'uname -m; lsb_release -ds; free -m; df -h /'
```

**Output**
```
INST=ocid1.instance.oc1.eu-amsterdam-1.aaaa... IP=<public ip>
aarch64
Ubuntu 22.04.x LTS
Mem: 11xxx ...
/dev/sda1  97G  ...
```
Common errors:
- `InternalError ... Out of host capacity`: A1 capacity is exhausted. Retry, or use the E2.1.Micro fallback.
- `LimitExceeded`: you're over the free-tier OCPU, RAM or storage limits (count the existing box's 47 GB boot volume).
- SSH timeout: check that the security list has port 22, the route table has `0.0.0.0/0 → IGW`, and that you used `--assign-public-ip true`.
- Reboot a hung box without the console: `oci compute instance action --instance-id "$INST" --action SOFTRESET`
  (`RESET` = hard reset).

---

## 5. App deploy (gym)

**Description**
First-time install on a fresh box. `scripts/deploy.sh` alone isn't enough the first time: it expects
`/opt/gym/venv` and the `gym-server` unit to exist already. So: copy the code → run `oracle/setup.sh` once
(apt packages, venv, systemd, nginx, htpasswd, iptables port 80) → after that, `deploy.sh` for every update.

The SSH key is passed by path through `GYM_SSH_KEY`, and the host through `GYM_HOST`. Nothing is stored in the repo,
and the script's default `~/.ssh/oracle-gym.key` doesn't need to exist.

Gotchas:
- `setup.sh` installs `oracle/nginx-gym.conf`, which serves the app at **`/`**. On the shared box,
  `/gym/` routing comes from the arbitrage repo's `nginx-multi.conf`. `deploy.sh`'s health check uses
  `/gym/api/health`, so on a gym-only box either install `nginx-multi.conf` or check `/api/health` by hand.
- `setup.sh` sets basic auth to **admin/admin**. Change it right away (CLI below).
- `deploy.sh` excludes `imgs/`, so charts are regenerated on the server (last step).
- 1 GB boxes: add swap and consider `-w 1` in `oracle/gym-server.service`.

**CLI**
```bash
export GYM_SSH_KEY=~/shared/instance-keys/gym-oracle-2/id_ed25519   # current box: .../ssh-key-2026-02-07.key
export GYM_HOST=<public ip>                                         # current box: 141.148.236.230
cd ~/shared/gym

# 1. First-time only: copy code, then bootstrap
ssh -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'sudo mkdir -p /opt/gym && sudo chown ubuntu:ubuntu /opt/gym'
rsync -az --exclude '.venv*' --exclude venv --exclude '__pycache__' --exclude .git --exclude '.agents/' \
  --exclude imgs/ -e "ssh -i $GYM_SSH_KEY" ./ ubuntu@"$GYM_HOST":/opt/gym/
ssh -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'sudo bash /opt/gym/oracle/setup.sh'
ssh -t -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'sudo htpasswd /etc/nginx/.htpasswd admin'   # set a real password

# 1 GB boxes only: 2 GB swap
ssh -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo "/swapfile none swap sw 0 0" | sudo tee -a /etc/fstab'

# 2. Every update after that
bash scripts/deploy.sh

# 3. Regenerate charts (same as the UI's "Update Graphs" button)
ssh -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'curl -sN -X POST --max-time 1800 http://127.0.0.1:8080/api/process-cache-stream | tail -1'
```

**Output**
```
=== Setup Complete ===          (setup.sh; gym-server and nginx both "active (running)")
=== Deploying gym tracker to <ip> ===
Files synced.
Service restarted. Waiting for startup...
=== Deploy successful! (HTTP 200) ===
data: {"current": N, "total": N, "done": true, "file": "workouts_start_..._num_511.json"}
```
Check with: `curl http://<ip>/gym/api/health` → `{"exercises":N,"status":"ok",...}`, and the UI loads
after the basic-auth prompt.

Common errors:
- `Deploy FAILED (HTTP 502)`: gunicorn workers are crashing. Run
  `ssh ... 'sudo journalctl -u gym-server -n 50 --no-pager'`. Seen before: Python-version syntax (code
  must parse on the box's Python), and `ModuleNotFoundError: macnotesapp` (the server stubs it; it's macOS-only).
- Chart regeneration stops partway (`WORKER TIMEOUT` in the journal): one request plots every exercise
  (~420 charts at ~0.8 s each on the Micro), so gunicorn's `--timeout` must cover it (600 s in
  `oracle/gym-server.service`). After changing the unit, run
  `sudo cp /opt/gym/oracle/gym-server.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart gym-server`.
  `deploy.sh` does **not** reinstall the unit.
- `{"error": "... missing 1 required positional argument ..."}` from regeneration: `server.py`'s calls into
  `main.py` / `plot_utils.py` are out of date after a refactor. Run regeneration after every deploy to catch this.
- `No space left on device`: run `df -h /`. The arbitrage DB backups filled the shared box once (Dec 2026).

---

## 6. Operations checklist

**Description**
Lessons from the Dec 2026 outage: disk 100% full since Jul 28 (daily 4 GB full-copy SQLite backups whose
cleanup was chained `cp ... && find -delete`, so it never ran once `cp` failed), a 1 GB box with no swap,
and code that was never redeployed.

**CLI**
```bash
ssh -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'df -h /; free -m; systemctl is-active gym-server nginx; crontab -l'
ssh -i "$GYM_SSH_KEY" ubuntu@"$GYM_HOST" 'sudo du -xh --max-depth=2 / 2>/dev/null | sort -rh | head'
```

**Output**
Disk use under 80%, swap present on 1 GB boxes, both services `active`, and backup cron jobs that keep a fixed
number of copies and run cleanup unconditionally (`;`, not `&&`).
