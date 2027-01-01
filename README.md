# joan-vss — self-hosted server for Joan 6 with a Home Assistant dashboard page

A self-hosted **Visionect Software Suite (VSS) 7.6.5** in docker compose for **Joan 6** e-ink
tablets without a license, plus a tiny service **joan-page** that renders a page for them:
weather, hourly and daily forecasts, sunrise/sunset, calendar, sensors and the tablet's own
battery level. Runs on any home server (Linux + Docker) next to Home Assistant.

[![CI](https://github.com/ahenobarbus/joan-vss/actions/workflows/ci.yml/badge.svg)](https://github.com/ahenobarbus/joan-vss/actions/workflows/ci.yml)
[Русский](README.ru.md) | **English**

**Status:** running on two Joan 6 units (rev 2.5 B2, 1024×758 panel), December 2026.

<img src="docs/joan6.jpg" alt="Joan 6 showing the page" width="600">

*Joan 6 showing the page: weather, hourly and daily forecast, battery level in the header.*

The repository is cloned onto the server as a whole (`/srv/vss` in the commands below); `.env` is
filled in from `.env.example` and never committed (it is in `.gitignore`). Not affiliated with
Visionect — see [Licenses and terms](#licenses-and-terms).

```
                         +------------------+
 Joan 6 xN --TLS:11113-> | vss 7.6.5        |        +----------------+
 Web UI ----:8081----->  | gateway, engine  |  HTTP  | joan-page      |---> HA REST API
                         | WebKit, admin UI |------> | :8080/?uuid=   |---> Open-Meteo
                         | postgres, redis  |        | static HTML    |---> VSS API
                         +------------------+        +----------------+
```

Web UI — `http://<SERVER_IP>:8081`. joan-page talks to: HA REST API (token) · Open-Meteo (forecast, no key) ·
VSS API `GET /api/device/{uuid}` (battery, API key). Devices connect to the gateway over TLS.

## Contents

| Container | Image | Role | Ports |
|---|---|---|---|
| `vss` | `visionect/visionect-server-v3:7.6.5` | device server: gateway (PV3/TLS), engine + WebKit (rendering), web UI | `8081` UI, `11113` devices (`11112` is the legacy protocol generation, closed) |
| `pdb` | `postgres:16` | VSS database (`koala`) | compose network only |
| `vss-redis` | `redis:7-alpine` | VSS cache/queues | compose network only |
| `joan-page` | `python:3.12-slim` + `joan_page.py` | page for Joan (stdlib only, no dependencies) | `8080` compose network only |

| File | Purpose |
|---|---|
| `README.md` | this file (`README.ru.md` — Russian version) |
| `docker-compose.yml` | the whole stack (same file on the server in `/srv/vss`) |
| `.env.example` | every variable with comments; the real `.env` lives only on the server |
| `joan_page.py` | the page service: HTTP server + CLI for checks (mounted into the container as is) |
| `selftest_joan_page.py` | 94 checks on mocks (HA/Open-Meteo/VSS data, HMAC, CLI, garbage input), no network or servers needed |
| `.github/workflows/ci.yml` | selftest + compose validation on every push |
| `.gitignore` | excludes `.env`, data, Python cache |
| `docs/` | photos: the device with the page, live preview from the VSS UI |

## Why VSS 7.6.5

From **7.7.0** Visionect enforces mandatory licenses: without a valid `VSS_LICENSE_ID` the device
limit drops to 0. **7.6.5** (January 2024) is the last image published on Docker Hub before that;
it works without a license and without a device limit. This is not a crack, it is an old version:
no updates or security patches, and under Visionect's current terms a license is required for
"all versions of VSS" — acceptable for home use, buy a license for commercial use. The current 9.x
only gives a trial for a new instance (see [Moving to VSS 9.x](#moving-to-vss-9x-trial)).

## Fresh install (Linux + Docker Compose, x86_64 or arm64)

You need Docker and the compose plugin. If the server has no SSH/file transfer available, files
can be delivered with heredocs (`sudo tee FILE >/dev/null <<'EOF' … EOF`; avoid `cat |` — under
zsh that variant silently did nothing). Content comes from this repository.

```bash
# 1. Docker + compose (Ubuntu/Debian; for other distros follow Docker's docs)
sudo apt update && sudo apt install -y docker.io docker-compose-v2
sudo usermod -aG docker "$USER" && newgrp docker

# 2. Files in /srv/vss: docker-compose.yml, joan_page.py (heredoc), .env — from .env.example
sudo mkdir -p /srv/vss && sudo chown "$USER":"$(id -gn)" /srv/vss && cd /srv/vss
# … docker-compose.yml and joan_page.py via sudo tee; then:
sudo tee .env >/dev/null <<'EOF'
(.env.example content with HA_TOKEN, VSS_API_KEY, VSS_API_SECRET filled in)
EOF
sudo chown "$USER":"$(id -gn)" .env && chmod 600 .env

# 3. The vss container needs /dev/fuse
ls -l /dev/fuse || sudo modprobe fuse

# 4. Start and verify
docker compose config -q && docker compose up -d
docker compose ps                      # vss, pdb (healthy), vss-redis, joan-page — Up
docker top vss -eo pid,etime,cmd       # networkmanager / gateway / admin / engine — Running
docker exec vss bash -c 'for p in 8081 11113; do (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null && echo "$p open" || echo "$p closed"; done'
```

Web UI: `http://<SERVER_IP>:8081`, login `admin`, the password is set on first sign-in — set it
right away, the port is open to the whole LAN. The **Firmware Server OFFLINE** tile on the Status
page is cosmetic: `firmware.visionect.com:8089` returns 404, no firmware is needed.

### Mandatory step: gateway TLS certificate

Without a certificate the 7.6.5 gateway drops device connections during the TLS handshake — Joan
tablets (and the mobile Configurator) talk to the gateway over TLS. The only hint in `gateway.log`:
`Couldn't get TLS certificate modification time: stat /opt/visionect/vss/certs/server.crt: no such file or directory`.

```bash
cd /srv/vss
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout /tmp/server.key -out /tmp/server.crt -subj "/CN=<SERVER_IP>"
docker cp /tmp/server.crt vss:/opt/visionect/vss/certs/server.crt
docker cp /tmp/server.key vss:/opt/visionect/vss/certs/server.key
rm -f /tmp/server.key /tmp/server.crt
docker compose restart vserver3        # the certificate lives in the vss_vss_certs volume and survives recreation
```

### API key for joan-page

*Users* → a user (a dedicated `joan-page` user is convenient) → generate **API key** and **API
secret** → put them into `.env` (`VSS_API_KEY`, `VSS_API_SECRET`, single-quoted). The admin
password is stored nowhere; the key is revoked by regenerating the secret.

### Home Assistant token

HA → user profile → **Security → Long-lived access tokens** → create → `HA_TOKEN` in `.env`.

## Connecting Joan devices

Bluetooth units (Joan 6 rev 2.5) are set up with the **mobile Joan Configurator**; older ones with
the desktop app over micro-USB (https://files.visionect.com/VisionectConfigurator/).

1. In the app: Wi‑Fi → **Advanced connectivity** → tap the server → **enter the server IP** (port
   11113). Do not pick from "Cloud servers" — that defaults to the Joan cloud.
2. Wi‑Fi requirements: Joan 6 is **2.4 GHz only**, b/g/n, **no Wi‑Fi 6 (ax)**, channels 1–11,
   20 MHz, WPA2‑PSK AES. A wrong band looks like "timeout 11113".
3. First contact: `gateway.log` shows `New PV3 connection from <ip>`, preceded by two lines
   `[error] couldn't get device session "<uuid>": not found` — this is normal (no session yet, VSS
   creates a default one with `http://demo.visionect.com/clock/`).
4. In the web UI: *Set user-friendly name*; *Change display orientation* → **Landscape** (default
   is Portrait 90°); each Joan gets its own URL (see below); *Advanced → Status & Settings* →
   untick *Automatic update to latest firmware* if you want no firmware changes.
5. Battery mode: *Sleep → Periodical*, **30 min** (the minimum in 7.6.5), Sleep Manager is enabled
   in *Settings → Global → Features*; *Settings → Automatic page reload* = **1500 s** (slightly
   shorter than the sync so the frame is fresh by wake-up). Alternative — *Idle Threshold* < 30 min:
   the session is recreated on every sync and the page loads anew.

After any change to the page: *Devices → Restart session* — WebKit keeps the old frame;
*Refresh content* does not reload it.

## The joan-page service

**Device URL:** `http://joan-page:8080/?uuid=<device UUID>` (UUID from the *Devices* list; in the
API the field is called `Uuid`). Without `uuid` everything is the same except the battery level.

**What is on screen** (top to bottom, fluid layout for the whole screen):

| Section | Source | Notes |
|---|---|---|
| Header: date, battery (icon + %, bolt while charging), "Updated HH:MM" | VSS API `GET /api/device/{uuid}` → `Status.Battery`, `Status.IsCharging`/`State` | cached for `CACHE_TTL` |
| Weather: temperature, icon, condition, feels-like/humidity/wind/sunrise-sunset | `WEATHER_ENTITY` (current), `sun.sun`; feels-like — see below | wind converted to `WIND_UNIT` (HA reports km/h) |
| "At home": up to 3 sensors | `INDOOR_ENTITIES` | right of the weather; when empty the weather spans the full width |
| Next hours: time, icon, temperature, precipitation probability (≥10 %) | HA `weather.get_forecasts` hourly → Open-Meteo fallback | `HOURLY_HOURS` columns starting from the next full hour |
| Next days: day, icon, min/max | HA daily → Open-Meteo fallback | `FORECAST_DAYS` |
| Calendar: upcoming events | `CALENDAR_ENTITIES` (`calendar.get_events`) | up to 3, finished events are dropped |
| Sensors: list | `ENTITIES` | |
| HA/VSS errors | | grey box so that they are visible on screen |

Unavailable entities (`unavailable`/`unknown`) are skipped (visible in `--test`). If there is a
calendar or sensors, a "dense" mode kicks in (`html.dense`, scale 0.85).

<img src="docs/page-live-preview.png" alt="Live preview of the page in the VSS web UI" width="600">

*Live preview in the VSS web UI (1024×758).*

**Feels like.** Three sources in order of priority: the `apparent_temperature` attribute of the HA
weather entity (met.no does not provide one); `current.apparent_temperature` from Open-Meteo
(Steadman's model including solar radiation, fetched together with the hourly forecast); otherwise
the Australian Apparent Temperature computed from HA data — `AT = T + 0.33·e − 0.70·v − 4`, where
`e = RH/100 · 6.105 · exp(17.27T/(237.7+T))` is the vapour pressure in hPa and `v` is the wind speed
in m/s (humidity lowers the perceived temperature in heat, wind raises the chill in cold).
`--test` prints which source is in use.

**Layout.** All sizes are in `rem` relative to `html{font-size:2vw}` (1rem = 2 % of the viewport
width), the body is `100vw×100vh`, sections are stretched over the height
(`align-content:space-between`). That is why the page fills any panel — on Joan 6 rev 2.5 it is
**1024×758**, not 800×600 (a fixed 800×600 left ~25 % empty). The global scale is the single `2vw`
value. Font is DejaVu Sans from the VSS container; your own fonts can be dropped into the
`vss_vss_fonts` volume (`/usr/share/fonts/truetype/customfonts`).

**Forecast sources.** Not every HA weather integration provides a forecast (`weather.get_forecasts`
→ 400). `FORECAST_SOURCE=auto` tries HA first, then Open-Meteo (free, no key, coordinates and time
zone from the HA config, WMO codes → HA conditions). `none` disables the forecast.

**VSS API authentication.** HMAC request signing as in the official `libpyvss`:
`Authorization: <key>:<Base64(HMAC-SHA256(secret, "METHOD\n<body>\ncontent-type\n<date>\n/<endpoint>"))>`,
headers `Date` (RFC 1123 GMT), `Content-Type: application/json`. On 401/403 a fallback Basic auth
with `key:secret` is used (VSS accepts that too).

### `.env` variables

The full annotated list is in `.env.example`. Key ones: `HA_URL`, `HA_TOKEN`, `WEATHER_ENTITY`,
`INDOOR_ENTITIES`, `ENTITIES`, `CALENDAR_ENTITIES`, `FORECAST_SOURCE`, `FORECAST_DAYS`,
`HOURLY_HOURS`, `WIND_UNIT`, `VSS_URL`, `VSS_API_KEY`, `VSS_API_SECRET`. Quote values containing
`$` with single quotes (compose would otherwise interpolate). After editing — `docker compose up -d`
(recreates `joan-page`).

### joan-page commands

```bash
docker compose exec joan-page python3 /app/joan_page.py --test   # HA data, forecast (+source), calendar, sensors, VSS devices, errors
docker compose exec joan-page python3 /app/joan_page.py --list   # all HA entity_ids: id, name, state
docker compose exec joan-page python3 /app/joan_page.py --html   # ready HTML to stdout
docker exec vss python3 -c "import urllib.request as u;print(u.urlopen('http://joan-page:8080/?uuid=<UUID>',timeout=8).read()[:600])"  # what VSS sees
```

HTTP inside the compose network: `/` (page), `/health`, `/raw` (data JSON), `/entities` (HA list).
The `vss` container has no `curl`/`ss` — check via its `python3` or `bash /dev/tcp`.

## Operations

```bash
cd /srv/vss
docker compose ps && docker stats --no-stream | grep -E 'vss|joan'
docker logs -f vss                           # supervisord stdout only
ls logs/ && tail -f logs/gateway.log         # real logs: admin, engine, gateway, networkmanager
docker compose exec joan-page python3 /app/joan_page.py --test
```

Memory: VSS idle ≈ 0.55 GB + a WebKit session per device; `joan-page` ≈ 20 MB.

**Updating `joan_page.py` on the server.** Edit here → `python3 selftest_joan_page.py` → copy
the whole file to the server (scp or heredoc; content from this repository):

```bash
# on the server
cd /srv/vss
sudo tee joan_page.py >/dev/null <<'PYEOF'
…joan_page.py content…
PYEOF
docker compose restart joan-page
docker compose exec joan-page python3 /app/joan_page.py --test
```

The file is mounted as `./joan_page.py:/app/joan_page.py:ro` — after the restart the service runs
the new version. Then *Restart session* in VSS. Same for `docker-compose.yml` (then
`docker compose config -q && docker compose up -d`).

**Backup.**

```bash
cd /srv/vss
docker exec pdb pg_dump -U visionect koala > koala-$(date +%F).sql
sudo docker run --rm -v vss_vss_config:/from -v "$PWD/backup:/to" alpine cp -a /from/. /to/config
sudo docker run --rm -v vss_vss_devices:/from -v "$PWD/backup:/to" alpine cp -a /from/. /to/devices
sudo docker run --rm -v vss_vss_certs:/from -v "$PWD/backup:/to" alpine cp -a /from/. /to/certs
```

`docker compose down` keeps the data; `down -v` deletes the VSS volumes (config, devices, certificate).

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Mobile Configurator: "timeout / port 11113" while the port is reachable from the LAN | gateway has no TLS certificate; `gateway.log` shows `Couldn't get TLS certificate modification time` | certificate, see above; then Advanced connectivity → server IP in the app |
| Same, certificate in place | cloud server selected in Advanced connectivity; 5 GHz / ax Wi‑Fi | enter the IP; check Wi‑Fi settings |
| Device does not appear in *Devices* | packets do not arrive | `tail -f logs/gateway.log` during an attempt; `sudo ss -ltnp \| grep 11113`; ufw |
| `[error] couldn't get device session … not found` on first contact | normal | — |
| "Failed to load preview" in the device card | live image API bug ≤7.7.x (fixed in 7.8.0) | cosmetic; live frame on Status → Online devices; the screen is the truth |
| Old page on screen/preview | WebKit has not reloaded the URL | *Devices → Restart session* (plus *Clear web cache* if needed) |
| Battery level missing | no `?uuid=`, no keys or 401 | `--test` prints `VSS: …`; keys in `.env` single-quoted |
| `HA 400` on `get_forecasts` | integration without forecast | `FORECAST_SOURCE=auto` already falls back to Open-Meteo; `none` to disable |
| `ОШИБКА: HA_TOKEN не задан` / `HA 401` | token | create a long-lived token, `docker compose up -d` |
| `VSS 401: API key/secret не приняты` | key/secret | regenerate in *Users*, update `.env` |
| `firmware.visionect.com:8089` OFFLINE on Status | old endpoint | ignore |
| `python3: can't open file '//joan_page.py'` | path | inside the container it is `/app/joan_page.py` |
| Grey box "внутренняя ошибка: …" on screen | unexpected exception in `joan-page` | `docker compose logs joan-page` has the traceback; `--html` reproduces it locally |
| `VSS вернул не JSON` / 401 again after updating the key | VSS redirects to /login — signature rejected | regenerate key/secret, check single quotes in `.env` |

## Moving to VSS 9.x (trial)

In `.env`: `VSS_IMAGE=visionect/visionect-server-v3:latest`, uncomment `VSS_LICENSE_ID` in the
compose file. A new instance starts with a trial; after it ends, devices disconnect unless you pay.
Back up first: the 7.6.5 → 9.x database migration is irreversible. The official 9.x compose uses
postgres:18 with a different volume layout.

## Decisions and limitations

* VSS 7.6.5 is an old unpatched version: do not expose `8081` outside the LAN (no reverse proxy
  to the internet), the container is `privileged` as in the official compose; everything stays
  on the LAN.
* `11112` is closed — it is the first-generation protocol port (Visionect 6" Sign); Joan does
  not need it.
* `postgres`/`redis` are pinned to major versions: a Postgres upgrade means dump/restore.
* `joan-page` is stdlib only (no pip installs in the image), not published outside, tokens only
  in `.env`. The container is locked down: `read_only`, `cap_drop: ALL`, `no-new-privileges`,
  healthcheck against `/health`. `?uuid=` is validated (hex and dashes only — it goes into the
  VSS API request path). Every external source has a fallback and `unavailable` entities are
  skipped — on a "dumb" display errors are shown only when it is really a configuration error;
  any internal error is rendered as a page with an "internal error" box instead of a dropped
  connection.
* `/raw` and `/entities` are debug endpoints (full HA data), reachable only inside the compose network.
* Revoking the API key — regenerate the secret in *Users*; the admin password is never used.
* The default orientation in the UI is Portrait 90°; a horizontally mounted Joan 6 needs Landscape.

## Development

`joan_page.py` is intentionally a single dependency-free file (single-file by design): it is
mounted into the container as is and delivered to the server with one heredoc. Changes are
verified without network or servers:

```bash
python3 selftest_joan_page.py     # 94 checks: HA/Open-Meteo/VSS mocks, HMAC vector, REST, CLI, garbage data
python3 -m py_compile joan_page.py
docker compose --env-file .env.example config -q   # without .env compose complains about unset variables
```

New checks are added to `selftest_joan_page.py` together with changes — it is the only safety net
before the file is copied to the server, where nothing but `--test` exists. The same checks plus
`docker compose config` run in GitHub Actions (`.github/workflows/ci.yml`).

## Project evolution

1. The VSS 7.6.5 stack in docker compose; devices would not connect until the gateway got a TLS certificate.
2. `joan-page`: HA REST → static HTML; the HA weather integration gives no forecast → Open-Meteo fallback.
3. Wind in m/s; large layout + hourly forecast; battery level in the header via the VSS API;
   API key (HMAC) authentication instead of the admin password.
4. Discovered that the Joan 6 rev 2.5 panel is 1024×758: layout moved to `rem` relative to the viewport width.

## Licenses and terms

* This repository contains only its own code and configuration (compose, the page). The VSS image
  is downloaded from Visionect's Docker Hub and distributed under Visionect's terms.
* Using VSS 7.6.5 without a license is at your own risk: under Visionect's current terms a license
  is required for all VSS versions. Buy a license for commercial use.
* "Joan" and "Visionect" are trademarks of their owner; the project is not affiliated with the company.
* The project code is licensed under the MIT License (see `LICENSE`).
