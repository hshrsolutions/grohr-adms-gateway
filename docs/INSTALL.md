# Installing the GroHR ADMS Gateway on site

One small always-on computer on the customer's network runs the gateway. It:

1. **receives punches** from ZKTeco / eSSL devices (ADMS "push", e.g. eSSL MB360) on the LAN,
2. **keeps them safely** in a local spool (a punch is acknowledged to the device only after it is on disk),
3. **forwards them** to GroSuite over HTTPS (Biometric Hub, or HRMS directly), retrying through outages,
4. optionally **serves the kiosk page** to old screens that cannot open HTTPS themselves
   (Windows Embedded CE 6.0 thin clients such as the N380 — see the Smart Access Display `KIOSK-LITE.md`).

| Platform | Download | Runs as |
|---|---|---|
| Windows 10 / 11 / Server 2016+ (64-bit) | `grohr-adms-gateway-<ver>-windows-x64.zip` | Windows service, virtual account `NT SERVICE\GroHRADMSGateway` |
| Linux x86-64 (Ubuntu 20.04+, Debian 11+, RHEL 9+) | `…-linux-x64.tar.gz` | systemd unit `grohr-adms-gateway`, user `grohr-adms` |
| Linux ARM64 (Raspberry Pi 4/5 with 64-bit OS, ARM mini-PCs) | `…-linux-arm64.tar.gz` | systemd, as above |
| macOS (Apple silicon / Intel; built and service-tested on macOS 15) | `…-macos-arm64.tar.gz` / `…-macos-x64.tar.gz` | launchd daemon `in.grosuite.adms-gateway` |
| Docker (amd64 / arm64) | `ghcr.io/hshrsolutions/grohr-adms-gateway:<ver>` | container user 10001 |

Minimum: 1 CPU core, 512 MB RAM, 1 GB free disk, a **fixed LAN IP** (or DHCP reservation), correct clock (NTP).
Check every download: compare its SHA-256 with `SHA256SUMS` from the same release.

## 0. Before you start (GroSuite side, done by GroSuite support)
- An **API user** for this gateway with role *Biometric Integration* (Hub) and its API key + secret.
- A **Biometric Connector** for this site in the Hub (its name is the `--connector` value), and each device
  registered as a *Biometric Device* with its serial number, connectivity *Via Connector* + that connector,
  time zone, and latitude/longitude if HR Settings asks for a location on check-ins.
- Employees enrolled (device user ID ↔ employee) in the Hub.

## 1. Windows
Open **PowerShell as Administrator**:
```powershell
Expand-Archive .\grohr-adms-gateway-0.2.0-windows-x64.zip -DestinationPath $env:TEMP\adms
cd $env:TEMP\adms\grohr-adms-gateway-0.2.0-windows-x64
.\grohr-adms-gateway.exe init --server https://app.grosuite.in --connector <connector> `
    --device <DEVICE_SERIAL>:"Main gate" --kiosk          # asks for the API key and secret
.\grohr-adms-gateway.exe doctor
.\grohr-adms-gateway.exe service install
```
`service install` copies the program to `C:\Program Files\GroHR ADMS Gateway`, registers the service (delayed
automatic start, restarts on failure), gives the service account access to the data folder
`C:\ProgramData\GroHR ADMS Gateway`, locks `secrets.env` to SYSTEM + Administrators + the service, and opens the
port in Windows Firewall **for the local subnet only** (`--no-firewall` to skip). The download folder can be deleted.
Logs: `C:\ProgramData\GroHR ADMS Gateway\gateway.log`; service start/stop/failures also in *Event Viewer →
Windows Logs → Application*.

Windows SmartScreen may warn about an unsigned program the first time: *More info → Run anyway*
(builds are not code-signed yet).

## 2. Linux (x86-64 or ARM64)
```bash
tar xzf grohr-adms-gateway-0.2.0-linux-x64.tar.gz
cd grohr-adms-gateway-0.2.0-linux-x64
sudo ./grohr-adms-gateway init --server https://app.grosuite.in --connector <connector> \
     --device <DEVICE_SERIAL>:"Main gate" --kiosk
sudo ./grohr-adms-gateway doctor
sudo ./grohr-adms-gateway service install
```
Program → `/opt/grohr-adms-gateway`, data → `/var/lib/grohr-adms-gateway` (owned by system user `grohr-adms`),
unit → `/etc/systemd/system/grohr-adms-gateway.service` (sandboxed: read-only system, writable data folder only).
Logs: `/var/lib/grohr-adms-gateway/gateway.log` and `journalctl -u grohr-adms-gateway`.
If a firewall is on: `sudo ufw allow from 192.168.0.0/16 to any port 8090 proto tcp` (adjust to the LAN).

## 3. macOS
```bash
tar xzf grohr-adms-gateway-0.2.0-macos-arm64.tar.gz && cd grohr-adms-gateway-0.2.0-macos-arm64
xattr -dr com.apple.quarantine .            # unsigned build downloaded from the internet
sudo ./grohr-adms-gateway init --server https://app.grosuite.in --connector <connector> --device <SERIAL> --kiosk
sudo ./grohr-adms-gateway doctor
sudo ./grohr-adms-gateway service install
```
Program → `/usr/local/lib/grohr-adms-gateway`, data → `/Library/Application Support/GroHR ADMS Gateway`,
daemon → `/Library/LaunchDaemons/in.grosuite.adms-gateway.plist`. Keep the Mac from sleeping
(*System Settings → Energy → Prevent automatic sleeping*).

## 4. Docker
```bash
docker volume create adms-data
docker run --rm -it -v adms-data:/data ghcr.io/hshrsolutions/grohr-adms-gateway:0.2.0 \
  init --config /data/config.json --server https://app.grosuite.in --connector <connector> --device <SERIAL> --kiosk
docker run -d --name adms --restart unless-stopped -p 8090:8090 -v adms-data:/data \
  ghcr.io/hshrsolutions/grohr-adms-gateway:0.2.0
docker exec adms grohr-adms-gateway doctor
```
With `--kiosk` in Docker, set `kiosk_proxy.allow_cidrs` to include the Docker bridge network (screens appear to come
from the bridge gateway address) or run with `--network host` on Linux.

## 5. Point the devices at the gateway
On each ZKTeco / eSSL device: *COMM → Cloud Server Setting* (or *ADMS*): **Server address** = the gateway's LAN IP,
**Port** = 8090, **Enable domain name** off, **HTTPS** off. `doctor` prints the exact address.
Then on the device: set NTP / correct time and time zone.
The first contact appears in the log as the device's serial; it must be in `devices` (the `--device` value).

## 6. Kiosk screens (optional, `--kiosk`)
Old screens open **`http://<gateway-ip>:8090/`** (it redirects to `/kiosk-lite`). Only the kiosk pages are passed
through; only screens on the private networks in `kiosk_proxy.allow_cidrs` are served. If the internet is down the
screen shows "Connecting to the server…" and recovers by itself; punches are still recorded.

## 7. Check it works
- `grohr-adms-gateway status` — spool counts, last error, device last-seen, clock lag, kiosk proxy counters.
- Punch on a device → `status` shows `delivered` going up → the punch appears in the Hub (*Biometric Punch*).
- `doctor` any time something looks wrong.

## Upgrade
Download the new version, then (as Administrator / sudo) from its folder: `grohr-adms-gateway service install`.
It stops the service, replaces the program, and starts it again; config, secrets and the spool are kept, and
punches that arrive meanwhile are kept on the device until the gateway answers again.

## Uninstall
`grohr-adms-gateway service uninstall` removes the service (and the Windows firewall rule). The program folder and the
data folder are left in place on purpose — delete them by hand once the spool shows nothing pending.
