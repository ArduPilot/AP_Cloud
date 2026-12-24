# AP_Cloud

A self-hosted data server for ArduPilot vehicles. It stores flight logs (`.bin`), telemetry logs
(`.tlog`), video, photos and derived files (e.g. Gaussian splats), organises them by vehicle and
flight, runs processing scripts on new files, and links to ArduPilot's existing browser viewers.

* Installs on a home server, an AWS EC2 instance or a Google Cloud VM, either as two systemd services
  (recommended for a production server) or with `docker compose up`.
* SQLite and local disk by default; Postgres and S3-compatible storage are options.
* No passwords: people sign in with OpenID Connect (Google by default); cameras and other
  machines use per-vehicle upload tokens.
* Everything arrives through one resumable upload API, the open tus protocol (cameras, SupportProxy, browser, scripts).

Licence: GPLv3.

## Quick start (local)

Requires Docker with the Compose plugin.

```sh
git clone https://github.com/ArduPilot/AP_Cloud && cd AP_Cloud
docker compose up -d --build
docker compose exec app ap-cloud setup-link
```

The first build also builds the video viewer (a pinned AP_CameraGimbal commit) and takes a few
minutes. Open `https://localhost` (Caddy uses a local self-signed certificate: accept the warning).

Sign-in needs a Google OAuth client ([Registering a Google OAuth client](#registering-a-google-oauth-client)).
Open the link the last command printed: it asks for the client ID and secret; then you sign in and
become the administrator. (To get a new link later, run the last command again.)

Without OIDC you can still try the API: create a vehicle and token on the command line,

```sh
docker compose exec app ap-cloud create-vehicle Plane1
APCLOUD_URL=https://localhost APCLOUD_TOKEN=<token> python3 tools/upload.py flight.bin --folder Plane1
```

(`tools/upload.py` is a stdlib-only reference client; `tools/upload.py --watch ~/Logs` keeps uploading whatever is dropped into that one folder (to a pending *Unknown* vehicle unless the autopilot is known) and sends each file once; it skips files the server already has,
resumes after a dropout and verifies the SHA-256.) Use `http://localhost:8000` with a plain
`ap-cloud serve` for development without Caddy.

### Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'          # Python 3.10+ works; the Docker image uses 3.12
export APCLOUD_DATA_DIR=./data APCLOUD_BASE_URL=http://localhost:8000
ap-cloud serve &             # migrates the database, prints the setup URL
ap-cloud worker              # in a second terminal: runs processors
pytest
```

`ffmpeg`/`ffprobe` must be installed for the video processor and its tests. The test fixtures in
`tests/fixtures/` are small synthetic files in the real formats (regenerate with
`python tests/make_fixtures.py`); they are not SITL recordings.

## Deploying on a VM with a domain (AWS EC2, Google Cloud, home server)

Two ways, with the same result. The **systemd** install (the same way SupportProxy is run) is
recommended for a server you keep: the program is a few files and two services you can inspect with
`systemctl` and `journalctl`. **Docker** is the quickest way to try it, or to run it somewhere that
already runs everything in containers.

Both need:

1. A small VM (1–2 vCPU, 2 GB RAM is enough; size the disk for your video). Open inbound TCP **80
   and 443** (EC2 security group / GCP firewall rule / router).
2. A DNS name pointing at the VM's public IP (use a static/elastic IP).
3. A Google OAuth client for sign-in ([below](#registering-a-google-oauth-client)).

`APCLOUD_BASE_URL` must be the exact public URL, for example `https://files.example.org`: it is used
for OIDC redirects, upload URLs and signed links.

### Installing with systemd (Ubuntu 24.04 / Debian 12)

The commands assume the layout the unit files in [`systemd/`](systemd) expect: program in
`/opt/ap-cloud`, data in `/var/lib/ap-cloud`, settings in `/etc/ap-cloud/env`, a
service user `apcloud`. Edit the units if yours differs.

1. **Packages.** `ffmpeg` makes video thumbnails; `util-linux` lets processors run without network
   access; Caddy is the web server in front (it gets and renews the HTTPS certificate by itself).

   ```sh
   sudo apt update
   sudo apt install git python3-venv ffmpeg util-linux caddy
   ```

2. **Get the source** (anywhere; SupportProxy keeps it in the home directory) and **install it**
   into its own Python environment:

   ```sh
   git clone https://github.com/ArduPilot/AP_Cloud ~/AP_Cloud
   cd ~/AP_Cloud
   sudo python3 -m venv /opt/ap-cloud/venv
   sudo /opt/ap-cloud/venv/bin/pip install .
   sudo cp -R processors /opt/ap-cloud/processors
   ```

3. **Create the service user and data folder.**

   ```sh
   sudo adduser --system --group --home /var/lib/ap-cloud apcloud
   ```

4. **Write the settings** to `/etc/ap-cloud/env`. This file holds the Google client secret, so
   only root and the service may read it:

   ```sh
   sudo install -d -m 755 /etc/ap-cloud
   sudo install -m 640 -o root -g apcloud /dev/null /etc/ap-cloud/env
   sudo nano /etc/ap-cloud/env
   ```

   ```sh
   APCLOUD_DATA_DIR=/var/lib/ap-cloud
   APCLOUD_SHIPPED_PROCESSORS_DIR=/opt/ap-cloud/processors
   APCLOUD_BASE_URL=https://files.example.org
   APCLOUD_OIDC_CLIENT_ID=1234567890-abc123.apps.googleusercontent.com
   APCLOUD_OIDC_CLIENT_SECRET=GOCSPX-...
   APCLOUD_SIGNUP_POLICY=invite
   ```

   One `NAME=value` per line, with no quotes, no spaces around `=` and no comment after a value.
   [`.env.example`](.env.example) and the [Configuration](#configuration) table list the other
   settings (S3 storage, retention and so on).

5. **Install the two services and start them.**

   ```sh
   sudo cp systemd/ap-cloud.service systemd/ap-cloud-worker.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now ap-cloud ap-cloud-worker
   systemctl status ap-cloud ap-cloud-worker
   ```

   `ap-cloud` is the web app; it listens only on `127.0.0.1:8000`. `ap-cloud-worker`
   runs the processors on new files. They are separate so that one can be restarted without
   stopping the other.

6. **Put Caddy in front.** Copy [`systemd/Caddyfile`](systemd/Caddyfile) over `/etc/caddy/Caddyfile`,
   replace `files.example.org` with your name, and reload:

   ```sh
   sudo cp systemd/Caddyfile /etc/caddy/Caddyfile
   sudo nano /etc/caddy/Caddyfile
   sudo systemctl reload caddy
   ```

7. **The video viewer** (optional; the viewer pages are missing without it) is built from AP_CameraGimbal
   and needs Node 22 or later. Where that is installed, build it into a folder of your own and copy
   it over (or build it on another machine and copy the folder to the server):

   ```sh
   sh scripts/build_viewer.sh ~/viewer-dist
   sudo rm -rf /opt/ap-cloud/viewer && sudo cp -R ~/viewer-dist /opt/ap-cloud/viewer
   ```

   Then add `APCLOUD_VIEWER_DIR=/opt/ap-cloud/viewer` to the settings file and
   `sudo systemctl restart ap-cloud`.

8. **Last step: sign in.** Get your one-time setup link (the server has no users yet, so this link is the only way to become its administrator):

   ```sh
   sudo systemd-run --quiet --pipe --wait -p User=apcloud -p EnvironmentFile=/etc/ap-cloud/env -p WorkingDirectory=/var/lib/ap-cloud /opt/ap-cloud/venv/bin/ap-cloud setup-link
   ```

   Open it (the address in it should be your public name; if it shows another, check
   `APCLOUD_BASE_URL`), press **Sign in** and you become the administrator.

Useful afterwards:

```sh
journalctl -u ap-cloud -f             # web app log
journalctl -u ap-cloud-worker -f      # processor log
sudo systemctl restart ap-cloud       # after changing /etc/ap-cloud/env
sh scripts/update_server.sh                # update: git pull, reinstall, restart (add --viewer to rebuild the viewer)
```

Everything that matters (the database, the uploaded files, the signing key) is in
`/var/lib/ap-cloud`; back that folder up (see [Backups](#backups)).

### Installing with Docker

1. Install Docker with the Compose plugin.
2. `cp .env.example .env` and set `APCLOUD_DOMAIN`, `APCLOUD_BASE_URL=https://<domain>` and the OIDC
   client ID/secret.
3. `docker compose up -d --build`. Caddy obtains a Let's Encrypt certificate automatically.
4. `docker compose logs app`, open the setup URL, sign in.

## Registering a Google OAuth client

People sign in with their Google account. For that, Google must know about this server: you register
it once as an "OAuth client" in the Google Cloud Console and copy two values (a client ID and a
client secret) into `.env`. It takes about ten minutes and costs nothing; no billing account is
needed. Google changes the Console's layout from time to time, so a menu may be named slightly
differently from below (for example "OAuth consent screen" is now often called "Google Auth
Platform"); the steps and the values you enter stay the same.

You need a Google account to own the registration. Use one you will keep, as the registration
belongs to it.

### 1. Create a project

Everything in the Cloud Console lives in a *project*. Make a new one for this server.

1. Open <https://console.cloud.google.com/> and sign in. Accept the terms of service if asked.
2. At the top left, to the right of the "Google Cloud" logo, click the **project picker** (it shows
   the current project's name, or "Select a project").
3. In the window that opens, click **New project**.
4. Project name: for example `AP Cloud`. Leave *Organization* and *Location* as they are.
   Click **Create**.
5. Wait a few seconds, then click the project picker again and **select the new project**. Its name
   must show at the top of the page; the pages below only work for the selected project.

### 2. Set up the consent screen

This is the page people see when Google asks "Sign in to *AP Cloud*?".

1. Open <https://console.cloud.google.com/apis/credentials/consent>. (Or: the navigation menu at the
   top left → **APIs & Services** → **OAuth consent screen**.)
2. A new project shows a **Get started** button. Click it.
3. *App information*: **App name** `AP Cloud` (people see this), **User support email** your
   own address (pick it from the list). Click **Next**.
4. *Audience*: choose **External** (it just means "any Google account", which is what you want
   unless everyone is in one Google Workspace organisation). Click **Next**.
5. *Contact information*: your email address. Click **Next**.
6. Tick the box agreeing to the Google API Services User Data Policy and click **Continue**, then
   **Create**.
7. *Scopes*: nothing to add. The server asks only for `openid`, `email` and `profile`, which Google
   always allows without a review. (If a "Data access" or "Scopes" page offers them, you may add
   those three; do not add any others.)
8. *Who can sign in*: while the app is in **Testing** (the default), only the Google accounts listed
   as **Test users** can reach the sign-in page. Open **Audience** (or "Test users"), click
   **Add users**, enter your own address and anyone else who will sign in, and click **Save**.
   This is separate from the server's own list of people (the Admin page, below). To let any Google
   account reach the sign-in page instead, click **Publish app** and confirm; the server's invite
   list then decides who gets in.

### 3. Create the OAuth client

1. Open <https://console.cloud.google.com/apis/credentials>. (Or: navigation menu → **APIs &
   Services** → **Credentials**; with the newer layout: **Google Auth Platform** → **Clients**.)
2. Click **Create credentials** at the top and choose **OAuth client ID**. (Newer layout: **Create
   client**.)
3. **Application type**: choose **Web application**.
4. **Name**: `AP Cloud web`. This is only a label for you.
5. Leave **Authorised JavaScript origins** empty.
6. Under **Authorised redirect URIs** click **Add URI** and enter exactly
   `https://<your-domain>/auth/callback`, for example `https://files.example.org/auth/callback`.
   The address must be the same as `APCLOUD_BASE_URL` followed by `/auth/callback`: the same
   `https://`, the same name, no trailing slash, no extra path.
   * For a trial on your own computer add **both** `https://localhost/auth/callback` (what
     `docker compose up` serves) and `http://localhost:8000/auth/callback` (running the app
     directly). Google accepts `localhost` without a real domain; it does not accept an IP address
     or a plain `http://` address for any other name.
   * You may add several URIs (a trial and the real server) to the same client.
7. Click **Create**.
8. A window shows **Your client ID** and **Your client secret**. Copy both now into a safe place
   (a password manager). The client ID looks like `1234567890-abc123.apps.googleusercontent.com`;
   the secret is a shorter string beginning `GOCSPX-`. You can see them again later by clicking the
   client's name in the list; **Download JSON** also saves both.

Treat the client secret like a password: do not commit it or paste it into a chat. If it leaks,
open the client in the Console and add a new secret (and delete the old one).

### 4. Give the values to the server

Start the server (see the install steps above) with no sign-in settings. It has a one-time setup link
URL in its log; only someone who opens that URL can set sign-in up (and so become the administrator):

```sh
docker compose exec app ap-cloud setup-link                                                               # Docker
sudo systemd-run --quiet --pipe --wait -p User=apcloud -p EnvironmentFile=/etc/ap-cloud/env -p WorkingDirectory=/var/lib/ap-cloud /opt/ap-cloud/venv/bin/ap-cloud setup-link   # systemd
```

Open that URL. The page is **Set up sign-in**: paste the **client ID** and **client secret**, press
**Save**, then **Sign in** with your Google account. You are now the administrator. Later,
administrators can change them under **Admin → Sign-in**; the secret is stored encrypted and never
shown again (leave the box blank to keep it).

To set them in the settings file instead (`.env` for Docker, `/etc/ap-cloud/env` for systemd),
before the first start:

```sh
APCLOUD_OIDC_CLIENT_ID=1234567890-abc123.apps.googleusercontent.com
APCLOUD_OIDC_CLIENT_SECRET=GOCSPX-...
```

Then open the one-time setup link and press **Sign in**; you become the administrator:

```sh
docker compose exec app ap-cloud setup-link                                                               # Docker
sudo systemd-run --quiet --pipe --wait -p User=apcloud -p EnvironmentFile=/etc/ap-cloud/env -p WorkingDirectory=/var/lib/ap-cloud /opt/ap-cloud/venv/bin/ap-cloud setup-link   # systemd
```

Values saved on the Admin page win over the settings file. If a wrong value leaves nobody able to
sign in, remove the saved values:

```sh
docker compose exec app ap-cloud oidc-reset             # Docker
sudo systemd-run --quiet --pipe --wait -p User=apcloud -p EnvironmentFile=/etc/ap-cloud/env -p WorkingDirectory=/var/lib/ap-cloud /opt/ap-cloud/venv/bin/ap-cloud oidc-reset   # systemd
```

If Google shows an error instead of the sign-in page:

| Message | Cause |
| --- | --- |
| *Error 400: redirect_uri_mismatch* | The redirect URI in step 3 is not exactly `APCLOUD_BASE_URL` + `/auth/callback`. Open the client in the Console and compare character by character (https vs http, trailing slash, `www.`). Changes can take a few minutes to apply. |
| *Error 403: access_denied* or "has not completed the Google verification process" | The app is in Testing and your account is not a test user (step 2.8), or you pressed Cancel. |
| *Error 401: invalid_client* | The client ID or secret in `.env` is wrong or was copied with a space; the container must be restarted after editing `.env`. |
| The sign-in page appears, then this server says you may not sign in | Google accepted you; the server's own list did not. Use the setup URL for the first person, then the **Admin** page (below). |

Other providers use the same three settings with a different issuer URL:

| Provider | `APCLOUD_OIDC_ISSUER` |
| --- | --- |
| Google | `https://accounts.google.com` (default) |
| Microsoft Entra ID | `https://login.microsoftonline.com/<tenant-id>/v2.0` |
| Keycloak | `https://<host>/realms/<realm>` |
| GitHub (OAuth2, special-cased) | `github` (callback `https://<domain>/auth/callback`) |

**Who may sign in:** the first person to use the setup URL becomes admin. Afterwards, with the
default `APCLOUD_SIGNUP_POLICY=invite`, an admin adds a person's email on the **Admin** page and
assigns a role (the email must be verified by the provider). With `viewer`, anyone who can
authenticate becomes a read-only viewer — only use that on a private identity provider.

Roles: **admin** (everything), **member** (upload, view, manage vehicles they created), **viewer**
(read-only). Per-vehicle access lists are not implemented yet; the permission checks are in
`app/auth.py` (`can_manage_vehicle`) so they can be extended.

## Setting up an AP_CameraGimbal camera

1. In AP_Cloud: **Vehicles → add vehicle** (e.g. `Plane1`) → **Create upload token**. Copy the
   token now; it is shown once and only its hash is stored.
2. The vehicle page lists the three values for the camera's *Cloud Upload* tab:
   **Server URL** (`APCLOUD_BASE_URL`), **Folder** (the vehicle name, optionally with subfolders such as
   `Plane1/2026-06-01`), and **Token**.
3. Revoke or replace tokens on the same page at any time. Tokens can only upload, and only into
   their own vehicle's folder.

### Languages

The pages are in English or Japanese. The drop-down at the top right switches between them and remembers the choice in a cookie; until it is used the browser's language decides. To add or improve a translation, edit `app/locale/ja.py` (English text on the left, the translation on the right; a missing entry is shown in English). A test fails when a page asks for a text that has no entry. Messages for administrators about the SupportProxy certificate, and errors from the API, are in English only.

### Logs

Administrators have a **Logs** page (in the top bar after Admin). Pick a log from the drop-down, press **Refresh** to read the newest lines (up to 500), or **Download** them. The web server and the worker each write their log to `<data_dir>/logs/` (`APCLOUD_LOG_DIR` changes the place; 1 MiB per file, three older copies kept). The other entries come from the database: the recent processing jobs, with the output of failed ones, and the result of the SupportProxy certificate check.

### A SupportProxy link for each vehicle

When [SupportProxy](https://github.com/ArduPilot/SupportProxy) runs on the same machine, each confirmed vehicle
gets its own entry in it (a telemetry and video link). The vehicle page shows it under **Support link**: the
address, the vehicle and engineer ports, the video port, the passphrase and the `[support_proxy]` settings
to paste into the camera's `camera.ini` (administrators only; **Remove link** deletes the entry). A vehicle
that has no link yet has a **Create support link** button.

The **Open support proxy** button opens SupportProxy's web page (`https://<host>:8443/` unless `APCLOUD_SUPPORT_WEB_URL` says otherwise); sign in with the engineer port and the passphrase shown.

The Dashboard starts with a **Live** table of the vehicles that were connected to SupportProxy in the last minute (it is not shown when there are none). Each row has the status, the last known position (click it to see it on OpenStreetMap), a **Watch live** button that opens SupportProxy's Video page, and what a ground station needs to connect: the host, the UDPCl port and, for administrators, the passphrase. It is refreshed every 5 seconds while the page is open, using `keydb.py stats`.

Each Live row also has **Open in viewer**, which opens the video viewer (`/viewer/`) on the vehicle's live stream. That needs the video ports to serve TLS, so SupportProxy needs a certificate. When Caddy already has one for the host, this gives SupportProxy a copy and restarts it when Caddy renews:

```bash
sudo install -m 755 scripts/supportproxy-cert-sync.sh /usr/local/sbin/
sed 's/HOSTNAME/proxy.example.org/' scripts/systemd/supportproxy-cert-sync.service | sudo tee /etc/systemd/system/supportproxy-cert-sync.service
sudo install -m 644 scripts/systemd/supportproxy-cert-sync.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now supportproxy-cert-sync.timer
sudo systemctl start supportproxy-cert-sync.service    # the first run, now
```

Add `APCLOUD_SUPPORT_CERT_STATUS=/var/lib/ap-cloud-status/proxy-cert.json` to the settings file and restart. The timer runs on the 1st and 15th of each month. If a run fails, or the certificate is within 14 days of expiring, administrators see a message under **Needs attention** on the Dashboard; the details are in `journalctl -u supportproxy-cert-sync`.

Set it up once, on the machine. SupportProxy is installed as the user `support` in `/home/support`:

```
echo 'apcloud ALL=(support) NOPASSWD: /home/support/SupportProxy/venv/bin/python /home/support/SupportProxy/keydb.py *' | sudo tee /etc/sudoers.d/ap-cloud-support
sudo chmod 440 /etc/sudoers.d/ap-cloud-support
echo 'APCLOUD_SUPPORT_KEYDB_CMD=sudo -n -u support /home/support/SupportProxy/venv/bin/python /home/support/SupportProxy/keydb.py --keydb /home/support/proxy/keys.tdb' | sudo tee -a /etc/ap-cloud/env
echo 'APCLOUD_SUPPORT_HOST=your.domain.name' | sudo tee -a /etc/ap-cloud/env
sudo systemctl restart ap-cloud
```

Vehicles use ports `10101…10200` (vehicle), `11101…11200` (engineer) and `40101…40200` (video, one each), so
open those on the firewall. Change the ranges with `APCLOUD_SUPPORT_PORT1_BASE`, `APCLOUD_SUPPORT_PORT_COUNT` and
`APCLOUD_SUPPORT_VIDEO_BASE`.

### Vehicles, autopilots and new vehicles

A vehicle is identified by its **autopilot**, not by MAVLink `sysid`. ArduPilot logs the board name
and the STM32 unique id at boot (`CubeOrange 0034002B 32385110 31333631`, the same string
WebTools/LogFinder groups logs by). `bin_summary` reads it from the `.bin` `MSG` lines and
`tlog_split` from the boot `STATUSTEXT`; every flight then records `summary.autopilot =
{board, cpu_id}`. The first time a flight of a vehicle shows a CPU id it is linked to that vehicle,
and a vehicle can have **several** (when a flight controller is replaced the new one is simply
added, with first/last-seen times). The vehicle type (`copter`, `heli`, `plane`, `rover`, `boat`,
`sub`, `blimp`, `tracker`) is learned the same way and can be changed on the vehicle page; it picks
the default picture.

Normally pilots upload with a token for their vehicle. To let uploads for vehicles the server has
never seen be accepted, create a token **for any vehicle** (*Admin → Upload tokens for any vehicle*,
or `ap-cloud create-token`). Uploading for an unknown folder name with such a token creates a
**pending** vehicle: its logs are processed as usual, and it is listed under *Needs attention* on
the dashboard until a member confirms it. If one of its autopilots has also flown under another
vehicle, the dashboard says so, so a renamed or duplicated vehicle is easy to spot. (A token
bound to one vehicle never creates vehicles.)

Each vehicle can have a picture (JPEG, PNG, WebP or GIF up to 10 MB, re-encoded to a JPEG no larger
than 1280 px); without one a default picture for its type is shown.

(The C++ uploader backend lives in AP_CameraGimbal; it needs only a tus client, described below.)

## Upload API v1

Uploads use **[tus 1.0](https://tus.io/protocols/resumable-upload)**, the open resumable-upload
protocol, so any tus client works (tus-js-client, Uppy, tuspy, ...), as does the small stdlib client
in `tools/upload.py`. Auth: `Authorization: Bearer <upload token>` (or a signed-in session plus an
`X-CSRF-Token` header). Every request except `OPTIONS` carries `Tus-Resumable: 1.0.0`.

Extensions: `creation`, `creation-with-upload`, `expiration`, `termination` and `checksum` (`sha1` and `sha256`).
`OPTIONS /api/v1/uploads` lists them and `Tus-Max-Size`. Deferred length is not supported.

1. `GET /api/v1/files/{folder}/{name}` (not part of tus) → `404`, or `200 {"size", "sha256", "file_id"}`.
   If both match the local file, skip the upload.
2. `POST /api/v1/uploads` with `Upload-Length: <bytes>` and `Upload-Metadata` (comma-separated
   `key base64(value)` pairs) → `201` with `Location: <upload url>` (absolute). Keys:

   | Key | Meaning |
   | --- | --- |
   | `filename` | required; the file's name |
   | `folder` | the vehicle name plus subfolders; may be left out when the token belongs to one vehicle |
   | `sha256` | optional; the whole file's digest, checked at the end (otherwise it is computed here) |
   | anything else | stored with the file as uploader metadata and passed to processors (camera model, `recording_start_utc`, `recording_end_utc`, ...) |

   Sending the first bytes in the same request (`Content-Type: application/offset+octet-stream`)
   works too (creation-with-upload). A zero-byte file is stored by the create request.
3. `PATCH {upload url}` with `Upload-Offset`, `Content-Type: application/offset+octet-stream` and the
   bytes → `204` with the new `Upload-Offset`. An `Upload-Checksum: sha256 <base64>` header checks that
   chunk (`460` and the chunk is discarded on a mismatch).
   * `HEAD {upload url}` → `Upload-Offset` and `Upload-Length`; use it to resume after a dropout.
     Bytes that arrived before a connection dropped are kept.
   * an offset that is not the stored one → `409`; more bytes than `Upload-Length` → `413`
   * the last chunk makes the server check the SHA-256 (if one was given): a mismatch returns `422`
     and the partial upload is discarded. On success the `204` carries `X-File-Id`.
   * `DELETE {upload url}` → `204`, abandons the upload (termination)
4. Errors, for mapping to the camera's `ca_put_result`:

   | Status | Meaning | Camera result |
   | --- | --- | --- |
   | 401, 403 | bad/revoked token, or folder not allowed for this token | FAILED (fix settings) |
   | 400, 412, 413, 415 | this file cannot be accepted (bad name/metadata, too large, blocked type, wrong tus version) | REJECTED |
   | 422, 460 | SHA-256 mismatch (corrupted in transit) | FAILED (retry) |
   | 5xx, network error | server problem | FAILED (retry later) |

5. **Conflict policy:** uploading a path that exists with *different* content keeps both files: the
   new one is stored as `name~<first 8 of sha256>.ext`. Identical content changes nothing.
   Nothing is ever overwritten.
6. Incomplete uploads expire after 24 h without activity (`APCLOUD_UPLOAD_EXPIRY_HOURS`, reported in
   `Upload-Expires`) and are removed.

`folder` is the vehicle name plus up to three subfolder levels (4 levels in total,
`APCLOUD_MAX_FOLDER_DEPTH`). Names starting with `.`, `..`, backslashes and control characters are
refused. Maximum file size defaults to 50 GiB (`APCLOUD_MAX_UPLOAD_SIZE`).

**Known limits of the upload API**

* **One web worker.** The per-upload write lock lives in the app process. Run a single `app` process
  (the default); with several workers two `PATCH` requests for the same upload could write to the same
  staged file. Moving the lock to the database is needed before scaling out.
* **Slow links and the database pool.** A `PATCH` holds a database connection while its body arrives, so
  enough simultaneous slow uploads can use up the pool and delay page loads and lookups. Clients should
  send chunks of a few MiB (the reference clients use 8 MiB) rather than whole files, which keeps each
  request short. There is no limit yet on total staged bytes across uploads.
* **Browser uploads from another origin** are not supported: CORS covers downloads only, so the tus
  methods and headers (`POST`, `PATCH`, `DELETE`, `Upload-*`, `Tus-Resumable`) are not allowed for other
  sites. Same-origin pages, cameras and scripts are unaffected.
* **Optional tus parts not implemented:** `Upload-Defer-Length`, `concatenation`, `X-HTTP-Method-Override`,
  and checksum algorithms other than `sha1` and `sha256`.
* **A finished upload is gone.** Once the last byte is stored the upload URL returns `404`; ask
  `GET /api/v1/files/{folder}/{name}?sha256=<digest>` whether the file arrived if the final answer was
  lost. With `sha256` the answer also finds the file when a different file already held the name and this
  one was kept as `name~<hash>.ext`; the response's `path` says where.

## Processors

Scripts that run on new files. Shipped ones live in `/app/processors/`; your own go in
`/data/processors/` (a script with the same name replaces the shipped one; an **empty file with
that name disables it**). Header comments declare a script:

```python
# match: *.bin *.tlog
# produces: flight-summary
# class: light            (light | heavy)
# timeout: 600            (seconds, optional)
# network: no             (optional)
```

Invoked as `script <input_file> <metadata.json> <output_dir>`. `metadata.json` holds the file
record, vehicle, flight (if known) and the uploader's metadata. Exit code 0 = success; stdout and
stderr are stored with the job. Files written to `output_dir` become derived files (stored under
`<folder>/.derived/<name>/`) with provenance (parent file, processor, processor hash). An optional
`output_dir/result.json` can set:

* `file_metadata`: merged into the input file's metadata (use `start_utc`/`end_utc` so the file can
  be matched to flights)
* `flights`: list of `{start_utc, end_utc, summary, track, attach_input, outputs}`; each is merged
  into an overlapping flight of that vehicle (±`APCLOUD_FLIGHT_MATCH_MARGIN_S`) or creates one
* `attach_to_flight`: `{start_utc, end_utc}` to attach the input to an overlapping flight
* `output_metadata`: per output file, e.g. `{"kind": "tlog", "role": "thumbnail"}`

Rules: jobs are unique per (vehicle, input SHA-256, processor, processor hash), so nothing runs
twice. If a script changes, its old jobs become **stale** and can be re-run with the button on the
flight page or `ap-cloud rerun`. A processor never runs on its own outputs, and chains are
limited to `APCLOUD_MAX_CHAIN_DEPTH` (3). Light jobs run `APCLOUD_LIGHT_CONCURRENCY` (2) at a time; heavy
jobs run one at a time and only if `APCLOUD_HEAVY_ENABLED=true`. Timeouts are enforced.

Sandboxing: scripts run as the unprivileged container user in a scratch directory with a scrubbed
environment, CPU-time and memory limits (`APCLOUD_PROCESSOR_MEMORY_MB`), their own process group (killed
on timeout), and — where the container allows user namespaces (`unshare -rn`) — no network.
**Where it does not, scripts are not network-isolated**: the shipped scripts never use the network,
but treat scripts you add as trusted code. Uploaded files are untrusted input; upload tokens and
viewers can never add or change processors (only someone with write access to `/data/processors` can).

Shipped: `bin_summary` (.bin → UTC range, duration, distance, bbox, firmware, vehicle type,
autopilot board + CPU id, simplified track), `tlog_split` (.tlog → flights by arm/disarm; multi-flight logs also get one
`.tlog` per flight), `photo_thumbnail` (thumbnail + EXIF time/GPS; uses the GPS UTC time when
present, otherwise EXIF local time **assumed to be UTC**), `video_telemetry` (ffprobe metadata,
thumbnail, and the recorded flight: start/end time and GPS track from the telemetry AP_CameraGimbal
embeds in the video — APCG JSON in .mp4, MISB ST0601 KLV in .ts; otherwise the upload metadata or the
container's `creation_time`). Also planned: .bin → Parquet, GPU splat generation.

Commands: `ap-cloud processors | rerun [--processor NAME] [--file ID] [--all] | scan | worker`.

## Viewing

* **Dashboard** (home page): what happened in the last 24 hours, 7 days or 30 days: flights,
  flight time, distance, vehicles flown, files uploaded, and a *Needs attention* area for pending
  vehicles, newly seen autopilots and failed processing jobs.
* **Vehicles**: a scrolling list of every vehicle (ten rows visible) with the selected vehicle's
  details below: picture, type, flight count, total time and distance, last flight, last location,
  autopilots, and its own small flight and file lists with links to all of them.
* Every list is a [Tabulator](https://tabulator.info/) grid, the same component WebTools/LogFinder
  uses: click a column header to sort, and long lists page. The title bar and menu follow
  SupportProxy. Tabulator, htmx, Leaflet and the ArduPilot logo are vendored under `app/static` (no CDN).
* **Flights** (list, filters, map) → **flight page** (summary, track, every file with its
  processing state, one *Open* button (UAV Log Viewer for logs, the video viewer for `.ts` and `.mp4`), *Download*, *Share link*) → photo
  gallery.
* **Files** lists every file of every vehicle (newest first) with its vehicle, folder, type, size,
  flight date (when it was recorded) and upload date. Every column has a filter box; typing `-` in one
  finds the empty ones, e.g. files with no flight. **Click a row** to see what we know about the
  file (type, flight time, distance, location, autopilot, firmware, processing) and to change its
  **vehicle, folder and flight** below the grid. Moving a file that belongs to a flight to another
  vehicle moves the whole flight, and files derived from a file move with it. Choose *(new
  vehicle…)* to create a vehicle from the file. Members and admins can edit; viewers can look.
  The panel always lists the file's processing (processor, state, **Re-run**); re-running updates in
  place. Admins also get a **Delete** button (removing derived files too). ↑ / ↓ move through the
  selected grid on any page.
* **Upload** has Browse and Upload at the top. Files go to a new *pending* vehicle (or to the
  vehicle you came from via a vehicle page's Upload button), are processed once, and appear in a grid
  where you set their vehicle, folder and flight. A log whose autopilot is already known is added to
  that vehicle automatically. A log with no GPS fix (a bench log) creates no flight, but still names
  its autopilot, type and firmware. Uploads use the same tus API as the cameras.
  **Admin**: users and roles, processors, storage use, retention.
* **Bundled viewer.** The Docker build fetches a pinned AP_CameraGimbal commit
  (`VIEWER_COMMIT` build arg in the `Dockerfile`), builds `tools/viewer` and serves it at
  `/viewer/` on the same origin, so CORS/CSP are not a problem. Without Docker, build it yourself
  (`VIEWER_BASE_PATH=/viewer/ npm run build`, Node 24) and set `APCLOUD_VIEWER_DIR` to the `dist/`
  folder (or put it in `/data/viewer`).
* **WebSplat** (Gaussian splats built in the user's browser) is served at `/websplat/` on the same origin,
  because the viewer's **Create splat → Go** hands the open recording over to it and only accepts a page
  on its own origin. It is not built into the Docker image (its training stage needs a Rust/wasm
  package). Build a release with `tools/GaussianSplat/WebSplat/app/scripts/deploy.sh` in AP_CameraGimbal
  and put the release folder it prints in `./websplat` next to `docker-compose.yml` (or set
  `APCLOUD_WEBSPLAT_HOST_DIR`); Compose mounts it read-only. Without Docker, set `APCLOUD_WEBSPLAT_DIR` to it
  (or copy it to `/data/websplat`).
  Results are downloads in that tab (`splat.ply`, `splat.spz`); they are not saved here automatically.
* **.bin and .tlog logs** open in the UAV Log Viewer at `https://plot.ardupilot.org/?file=<signed log URL>`
  (set `public_log_viewer_url` to use your own copy). The viewer fetches the log itself, so
  `APCLOUD_BASE_URL` must be reachable from the browser and this origin must be allowed by CORS (see below).
* **`.ts` and `.mp4` video** get an *Open* button, to the bundled viewer: `/viewer/?url=<signed video URL>&log=<signed log URL>`.
  It runs on this server's own origin, so there is no mixed-content or CSP problem (the public
  `https://plot.ardupilot.org/video/` viewer cannot fetch from an http server or from hosts missing from its CSP).
  Other video types (mp4, mov, …) are download-only.
* File downloads send CORS headers for the instance's own origin, `https://plot.ardupilot.org`
  and `APCLOUD_CORS_ORIGINS` (comma-separated). Only media types play inline; everything else is
  served as an attachment.
* `GET /api/v1/flights/{id}/manifest.json` lists a flight's files (kind, time range, signed URL).
* **Share links** are HMAC-signed and expire (default 7 days, `APCLOUD_SIGNED_URL_TTL_HOURS`; the
  flight page lets you choose). A signed file URL is `/f/<id>/<name>?exp=…&sig=…`; a flight share
  link opens a read-only page with the track and signed file links. They are stateless: they cannot
  be revoked individually, but changing `APCLOUD_SECRET_KEY` (or deleting `/data/secret_key`)
  invalidates all of them and all sessions. **That key also encrypts the sign-in client secret saved
  through the web page and the SupportProxy passphrases.** If sign-in was set up on the web page, first
  set `APCLOUD_OIDC_CLIENT_ID` and `APCLOUD_OIDC_CLIENT_SECRET` (and `APCLOUD_OIDC_ISSUER` when it is not
  Google) in the settings file, then change the key and restart, sign in, and save the sign-in settings
  again under Admin. Stored SupportProxy passphrases stop working: remove and create the support link
  again for each vehicle.

## Configuration

Everything is an environment variable `APCLOUD_<NAME>` or a key in `config.toml`
(`$APCLOUD_CONFIG`, `/data/config.toml` or `./config.toml`); environment wins. Main settings:

| Setting | Default | |
| --- | --- | --- |
| `base_url` | `http://localhost:8000` | public URL (set it!) |
| `data_dir` | `./data` (`/data` in Docker) | files, SQLite, user processors |
| `database_url` | SQLite in `data_dir` | any SQLAlchemy URL, e.g. `postgresql+psycopg://…` (install the driver) |
| `secret_key` | generated in `data_dir/secret_key` | signs sessions and links |
| `storage_backend` | `local` | `local` or `s3` |
| `s3_endpoint`, `s3_bucket`, `s3_access_key`, `s3_secret_key`, `s3_region`, `s3_prefix` | | S3 storage |
| `oidc_issuer`, `oidc_client_id`, `oidc_client_secret`, `oidc_scopes` | Google | sign-in (also settable on the Admin page; those values win) |
| `signup_policy` | `invite` | `invite` or `viewer` |
| `cors_origins` | | extra allowed origins for downloads |
| `max_upload_size` | 50 GiB | bytes |
| `upload_expiry_hours` | 24 | |
| `light_concurrency`, `heavy_enabled`, `max_chain_depth` | 2, false, 3 | processors |
| `retention_video_days` | **180** | raw video; 0 = forever |
| `retention_log_days`, `retention_photo_days`, `retention_artifact_days` | **0 (forever)** | |

Defaults chosen where the design left a choice: video is the bulk of the storage and the
recordings are normally copied elsewhere, so it expires after 180 days; logs, photos and derived
artifacts (small, and costly to recreate) are kept forever. Retention deletes a file and
everything derived from it (hourly, in the worker). Subfolders are allowed up to 4 levels in total.
Maximum upload size is configurable, default 50 GiB.

## Using S3 / Google Cloud Storage

```
APCLOUD_STORAGE_BACKEND=s3
APCLOUD_S3_BUCKET=my-bucket
APCLOUD_S3_ACCESS_KEY=…  APCLOUD_S3_SECRET_KEY=…
APCLOUD_S3_ENDPOINT=…      # AWS: leave empty. GCS: https://storage.googleapis.com (HMAC keys).
                        # Garage / SeaweedFS: your endpoint.
APCLOUD_ACCEL_REDIRECT=false
```

Uploads are staged on local disk (`/data/.uploads`) and copied to the bucket when complete.
Downloads redirect (302) to short-lived signed bucket URLs, so for browser viewers the **bucket
needs a CORS rule** allowing GET/HEAD with the `Range` header from your instance's origin (and
`https://plot.ardupilot.org` if you use it). Processors work on a temporary local copy. The
database (SQLite or Postgres) always stays local to the server. The S3 backend is tested against a
stub only, not yet against a live service. MinIO is not supported (archived project).

## Backups

* systemd install: stop the services (`sudo systemctl stop ap-cloud ap-cloud-worker`) and
  copy `/var/lib/ap-cloud`; also keep a copy of `/etc/ap-cloud/env`.
* Docker, local storage: stop the stack (`docker compose stop`) and copy the `apcloud-data` volume
  (`/data`: database, `objects/`, `processors/`, `secret_key`), or use `sqlite3 …  ".backup"` for
  the database while running plus a copy of `objects/` (copy objects first, database last).
* S3 storage: back up the SQLite file (or `pg_dump`) **and** the bucket (enable versioning).
* Keep `secret_key` private; restoring it keeps existing share links valid.

## Security notes

* Upload tokens: random 256-bit, stored as SHA-256, upload-only, revocable. Normally bound to one
  vehicle; an admin can issue tokens that may upload for any folder name (see above).
  Failed token attempts are rate-limited per IP; login and setup endpoints too.
* Sessions: signed cookie, `HttpOnly`, `SameSite=Lax`, `Secure` when `base_url` is https; CSRF
  tokens on all state-changing forms and on session-authenticated API calls. Behind Caddy the app
  trusts `X-Forwarded-*` from any peer, so **do not expose the app container's port 8000** directly.
* Secrets are never logged. Uploaded files are never executed or rendered inline (except
  images/audio/video), and are served with `nosniff`.

## Not yet implemented

Per-vehicle ACLs, the AP_CameraGimbal C++ backend (separate PR there), WebSplat "save to server",
GPU splat processor, Parquet conversion, STAC endpoint, device-code pairing, live video,
embedded-telemetry extraction in `video_telemetry`, share-link revocation, a Postgres driver in the
default image.
