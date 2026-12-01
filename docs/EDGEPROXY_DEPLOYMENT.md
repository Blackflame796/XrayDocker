# Deploying XrayManager behind EdgeProxy

This guide describes a production setup where **Xray speaks VLESS + WebSocket
on an internal Docker port**, and the existing **EdgeProxy nginx** terminates
TLS and publishes it on **443**. The same 443 listener continues to serve the
website and the Telegram proxy.

The result is deliberately boring from the outside: a valid HTTPS certificate
for a real domain, a normal website on `/`, and a generic `404` for everything
else. Xray has no public port of its own.

## Architecture

```text
client
  │  TLS 1.2/1.3, SNI = <public_host>
  ▼
EdgeProxy nginx :443
  ├── /                     -> website / Telegram upstream
  └── /<WS_PATH>            -> xray-server:8443  (proxy_net, plain WS)
                                │
                                └── VLESS users -> freedom -> Internet
```

Key properties:

- Only EdgeProxy listens on the public interface.
- `xray-server` is attached to `proxy_net` and has **no published ports**.
- TLS is terminated by nginx; Xray receives plain WebSocket traffic.
- The WebSocket path is a random secret and is never sent in clear text.
- Non-WebSocket requests to the path return `404`, not Xray's `400`.

## Prerequisites

- A Linux server with Docker.
- EdgeProxy already running, with:
  - an nginx container (for example `edge_proxy_nginx`);
  - a Docker network named `proxy_net`;
  - a valid certificate for `<public_host>` (Let's Encrypt is fine);
  - ports `80/tcp` and `443/tcp` reachable from the Internet.
- Python 3 on the host.
- Root (or equivalent) access to edit the EdgeProxy nginx configuration.
- A DNS `A`/`AAAA` record for `<public_host>` pointing to the server.

The examples below use:

| Placeholder | Meaning |
| --- | --- |
| `<public_host>` | Public website/VPN hostname, e.g. `vpn.example.com` |
| `<WS_PATH>` | Random secret path, e.g. `/a1b2c3d4e5f6` |
| `<server-ip>` | Public IPv4 address of the server |

## 1. Prepare the repository and settings

```bash
git clone https://github.com/<owner>/XrayManager.git
cd XrayManager
cp settings.example.json settings.json
chmod 600 settings.json
```

Edit `settings.json`:

```json
{
  "public_host": "vpn.example.com",
  "ws_path": "/replace-with-random-hex",
  "ws_port": 8443,
  "image": "teddysun/xray:26.3.27"
}
```

Rules:

- `public_host` is the domain already served by EdgeProxy. Do not include
  `https://` or a trailing slash.
- `ws_path` must start with `/` and should be **random**. Generate one with:

  ```bash
  python3 -c 'import secrets; print("/" + secrets.token_hex(6))'
  ```

  Do not use words such as `xray`, `vpn`, `proxy`, `vless` or `reality`.
- `ws_port` is internal only. `8443` is a good default; it is never published.
- `image` is pinned to `teddysun/xray:26.3.27` for Happ 4.13 compatibility.
  Change it only after testing your client.

`settings.json` contains the secret path and must stay out of git. It is already
listed in `.gitignore`.

## 2. Generate the server config and users

Run the manager:

```bash
python3 setup_xray.py
```

Add users:

```text
2  # add a user
   # enter a name, repeat for each user
4  # apply: write config.json, run xray -test, recreate xray-server
```

What option `4` does:

1. Backs up `xray_config/config.json` and `data.json`.
2. Writes a clean WS-only config (no REALITY, no extra ports).
3. Runs `xray -test` inside the pinned image.
4. Recreates `xray-server` on `proxy_net` **without `-p`**.

Confirm that no ports are published:

```bash
docker ps --filter name=xray-server --format '{{.Status}} ports=[{{.Ports}}]'
# Up ... ports=[]
```

If you need to rebuild from scratch (new UUIDs, wipes users), use option `5`.
It asks for a comma-separated list of usernames and generates fresh UUIDs
before touching the existing data.

## 3. Put EdgeProxy in front

The EdgeProxy nginx configuration is usually at:

```text
/opt/EdgeProxy/nginx/conf.d/<public_host>.conf
```

It is often mounted read-only into the nginx container, so edit the file on the
host as root. Back it up first:

```bash
cp -a /opt/EdgeProxy/nginx/conf.d/<public_host>.conf \
      /opt/EdgeProxy/nginx/conf.d/<public_host>.conf.bak-$(date +%Y%m%d-%H%M%S)
```

### 3.1. Add the WebSocket maps

`conf.d/*.conf` is included inside the `http` block, so the maps can live at the
top of the site file. If your file already defines maps with these names, use
unique names.

```nginx
map $http_upgrade $edge_ws_upgrade_ok {
    default 0;
    "~*websocket" 1;
}

map $http_sec_websocket_key $edge_ws_key_ok {
    default 0;
    "~." 1;
}

map $http_sec_websocket_version $edge_ws_ver_ok {
    default 0;
    "13" 1;
}

map $http_upgrade $edge_connection_upgrade {
    default upgrade;
    ''      close;
}
```

### 3.2. Add the exact location

Add this inside the existing `server { listen 443 ssl; ... }` block. Replace
`<WS_PATH>` with the value from `settings.json`.

```nginx
location = <WS_PATH> {
    # A browser or port scanner must not see Xray's 400 response.
    if ($request_method != GET) { return 404; }
    if ($edge_ws_upgrade_ok = 0) { return 404; }
    if ($edge_ws_key_ok = 0) { return 404; }
    if ($edge_ws_ver_ok = 0) { return 404; }

    proxy_pass http://xray-server:8443;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $edge_connection_upgrade;
    proxy_set_header Host              $host;
    proxy_set_header X-Real-IP         $remote_addr;
    proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;

    proxy_socket_keepalive on;
    proxy_connect_timeout 5s;
    proxy_send_timeout    3600s;
    proxy_read_timeout    3600s;
    proxy_buffering         off;
    proxy_request_buffering off;

    # Hide upstream 400/5xx details from active probes.
    proxy_intercept_errors on;
    error_page 400 403 404 500 502 503 504 =404 @edge_not_found;
}

location @edge_not_found {
    return 404;
}
```

Notes:

- The location is **exact** (`=`) so path variants do not reach Xray.
- Only `GET` with a WebSocket upgrade and a non-empty key/version is proxied.
- `proxy_read_timeout 3600s` keeps idle tunnels alive.
- `proxy_buffering off` avoids buffering long-lived WebSocket traffic.
- `reuseport` on the `listen 443 ssl` lines is optional and can improve
  multi-core handshake distribution on nginx 1.9+.
- The example uses the default internal port `8443`. If you change `ws_port`
  in `settings.json`, change `proxy_pass` to
  `http://xray-server:<ws_port>` as well.

### 3.3. Validate and reload

```bash
docker exec edge_proxy_nginx nginx -t
docker exec edge_proxy_nginx nginx -s reload
```

If `nginx -t` fails, restore the backup and reload again.

## 4. TLS

EdgeProxy already terminates TLS. Make sure the `server` block uses the
existing certificate:

```nginx
ssl_certificate     /etc/letsencrypt/live/<public_host>/fullchain.pem;
ssl_certificate_key /etc/letsencrypt/live/<public_host>/privkey.pem;
ssl_protocols TLSv1.2 TLSv1.3;
ssl_session_cache shared:SSL:50m;
ssl_session_timeout 1d;
ssl_session_tickets off;
ssl_prefer_server_ciphers off;
server_tokens off;
```

Renew the certificate with the existing certbot container. Xray does not need
its own certificate: it only sees plain WebSocket traffic on `proxy_net`.

## 5. Firewall

A minimal host firewall:

```bash
ufw default deny incoming
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw enable
```

Important:

- Do **not** publish the Xray port with `docker run -p`.
- Docker-published ports can bypass UFW; the `--network proxy_net` design avoids
  that problem entirely.
- Keep Postgres, Databasus and other admin services bound to `127.0.0.1`.
- If MTProxy or a second VPN is installed, keep it internal or blocked by the
  firewall. Every extra public port is another fingerprint.

## 6. Verification

### 6.1. The site is still healthy

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://<public_host>/
# 200
```

### 6.2. Plain probes return 404

```bash
curl -sS -D- https://<public_host>/<WS_PATH>
# HTTP/2 404
# server: nginx
# no Sec-WebSocket-Version header
```

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -X POST https://<public_host>/<WS_PATH>
# 404
```

### 6.3. A valid WebSocket handshake returns 101

Use HTTP/1.1: WebSocket upgrade is an HTTP/1.1 mechanism.

```bash
curl --http1.1 -sS -D- -o /dev/null --max-time 5 \
  -H 'Connection: Upgrade' \
  -H 'Upgrade: websocket' \
  -H 'Sec-WebSocket-Version: 13' \
  -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
  https://<public_host>/<WS_PATH>
```

Expected:

```text
HTTP/1.1 101 Switching Protocols
Server: nginx
Connection: upgrade
Upgrade: websocket
Sec-WebSocket-Accept: ...
```

`curl` then waits because it does not speak the WebSocket protocol; the timeout
is expected.

### 6.4. Xray has no public ports

```bash
docker ps --filter name=xray-server --format '{{.Status}} ports=[{{.Ports}}]'
# Up ... ports=[]
```

```bash
ss -lntp
# expect only 22, 80, 443 (and internal Docker/loopback listeners)
```

### 6.5. External surface

From an external vantage point, only 443 should answer. A useful independent
check is Shodan's free InternetDB:

```bash
curl -sS https://internetdb.shodan.io/<server-ip>
```

Do not trust `nc -vz` from the same ISP: some Russian providers complete the
TCP handshake in a middlebox even when the port is filtered. Verify with real
application data and with the host firewall.

### 6.6. Client test

Import the generated link (see below), connect, and check:

```bash
curl -sS https://api.ipify.org
# must return <server-ip>, not the home ISP address

curl -sS -o /dev/null -w '%{http_code}\n' https://www.youtube.com/
# 200
```

## 7. Client links

Option `1` in the manager prints a link of this form:

```text
vless://<UUID>@<public_host>:443?encryption=none&security=tls&sni=<public_host>&fp=chrome&type=ws&host=<public_host>&path=%2F<WS_PATH>#<name>
```

Notes for Happ 4.13:

- Import the **deep link** (`happ://add/...` or clipboard). Subscription imports
  may only create `metaParams.json` and no usable config.
- Keep the bundled Xray core at `26.3.27`; the server image is pinned to match.
- Use WebSocket + TLS. Do not add `flow=xtls-rprx-vision`; it is a TCP/REALITY
  feature and does not work with this transport.
- Enable **Mux** (8 concurrent streams) in the client. It improves single-stream
  throughput noticeably on high-RTT links.
- If the client offers a DNS setting, use `1.1.1.1` and `8.8.8.8` to avoid
  leaking DNS queries to the local router.

For v2rayNG, NekoBox, Shadowrocket and similar clients, import the same
`vless://` link and select WebSocket transport.

## 8. Operations

### Add or remove a user

```bash
python3 setup_xray.py
# 2 or 3, then 4
```

Option `4` recreates the container. Existing connections are closed; clients
reconnect automatically.

### Backups

Before every apply/rebuild the manager writes timestamped backups:

```text
xray_config/config.json.bak-YYYYmmdd-HHMMSS
xray_config/data.json.bak-YYYYmmdd-HHMMSS
```

Keep them outside the repository or in a private backup. They contain UUIDs and
the WebSocket path.

### Rotate the WebSocket path

1. Change `ws_path` in `settings.json`.
2. Run option `4`.
3. Update the nginx `location = <WS_PATH>` and the maps if needed.
4. `nginx -t` and `nginx -s reload`.
5. Re-import the new links into clients.

The old path stops working immediately. Rotate it if it was ever committed,
pasted into a public issue or observed in logs.

### Logs

```bash
docker logs -f xray-server
docker logs -f edge_proxy_nginx
```

A healthy client produces `101` entries for `GET <WS_PATH>`. Plain probes
produce `404`; they never reach Xray.

### Updating the image

The image is pinned for a reason. If you upgrade Happ or switch clients:

1. Test the new image with a temporary container and a test user.
2. Confirm data transfer, YouTube and DNS.
3. Only then change `image` in `settings.json` and run option `4`.

## 9. Performance

This setup uses:

- **Kernel:** BBR congestion control, `fq` qdisc, 16 MB TCP buffers,
  `tcp_slow_start_after_idle=0`, `tcp_fastopen=3`, `tcp_mtu_probing=1`,
  large `somaxconn`/SYN backlog.
- **nginx:** `worker_processes auto`, `worker_rlimit_nofile 65535`,
  `worker_connections 16384`, `multi_accept`, `epoll`, `tcp_nopush`,
  `tcp_nodelay`, TLS session cache, keepalive to upstream.
- **Xray:** `sockopt` with TCP Fast Open, keepalive and a 10 s user timeout.
- **Client:** Mux with 8 concurrent streams.

A reference measurement on a 260 Mbps 802.11ac Wi-Fi link (80 MHz, 5 GHz):
one stream reached about **9–10 MB/s (~75–80 Mbps)**, and YouTube loaded in
under a second. The client's Wi-Fi link and ISP plan are usually the limiting
factors, not the server. For higher throughput, use wired Ethernet or a faster
Wi-Fi link and compare direct vs tunneled speed with:

```bash
curl -sS -o /dev/null -w '%{speed_download} B/s\n' \
  'https://speed.cloudflare.com/__down?bytes=20000000'
```

If the tunnel is much slower than the direct connection:

- confirm Mux is enabled in the client;
- check the Wi-Fi link rate (`system_profiler SPAirPortDataType` on macOS);
- check server CPU and `docker stats`;
- test a second parallel stream; if it scales, the client is per-stream limited.

## 10. Stealth checklist

What an outside observer sees:

- a TLS connection to `<public_host>` on 443;
- a valid certificate for that domain;
- a normal website on `/`;
- a generic `404` for random paths and for plain requests to `<WS_PATH>`;
- no Xray-specific headers on probes.

What it does not see:

- the WebSocket path (it is inside TLS);
- UUIDs or VLESS metadata;
- Xray's `400 Bad Request` / `Sec-WebSocket-Version` fingerprint;
- an open Xray port.

Operational rules:

- Keep only 443 (plus 80 for redirects and 22 for administration) exposed.
- Do not add a REALITY fallback on a non-443 port; TSPU burns such ports.
- Keep MTProxy, AmneziaWG, Postgres and Databasus off the public interface.
- Do not commit `settings.json`, `xray_config/` or client links.
- Drop ICMP echo if it is not needed (optional):

  ```bash
  iptables -A INPUT -p icmp --icmp-type 8 -j DROP
  ```

Residual risks:

- The server's hosting IP and traffic volume can still be profiled.
- SNI reveals `<public_host>`; that is why it should be a real site with a
  valid certificate, not a freshly registered "vpn" domain.
- DNS may still leak to the local router unless the client or OS uses
  `1.1.1.1`/`8.8.8.8`.
- A compromised client or server reveals the path and UUIDs.

## 11. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Browser shows `404` on `<WS_PATH>` | Expected: browser is not a WebSocket client | Use a VLESS/WS client |
| `curl` gets `101` then hangs | Expected: `curl` does not speak WebSocket | Ignore; test with a real client |
| `502`/`504` | `xray-server` is down or not on `proxy_net` | `docker ps`, `docker network inspect proxy_net` |
| `400` from the path | Old nginx config or path mismatch | Check `settings.json`, config and nginx location; reload |
| Client connects but no data | Core/image mismatch, wrong transport, Vision flow | Pin 26.3.27, use WS+TLS, remove Vision |
| Happ subscription imports nothing | Happ 4.13 subscription limitation | Import the `vless://` deep link |
| Slow throughput | Wi-Fi/ISP limit, Mux off, high RTT | Enable Mux, test wired, compare direct |
| DNS failures | Client uses a blocked resolver | Set `1.1.1.1`/`8.8.8.8` in the client/OS |
| Non-443 port stopped working | TSPU burned the port | Use 443/EdgeProxy only |
| `nginx -t` fails after edit | Syntax error or duplicate map | Restore the `.bak-*` file and reapply |

Useful commands:

```bash
docker ps --filter name=xray-server
docker logs --tail 100 xray-server
docker logs --tail 100 edge_proxy_nginx
docker exec edge_proxy_nginx nginx -t
docker exec edge_proxy_nginx nginx -s reload
```

## 12. Security

- `settings.json`, `xray_config/` and all `.bak-*` files contain secrets. Keep
  them at mode `600` and out of git.
- Rotate UUIDs with option `5` and the WebSocket path in `settings.json` if a
  link leaks.
- Use a dedicated unprivileged user for the repository; use root only for the
  nginx reload.
- Keep the host and the `teddysun/xray` image updated, but test new server
  versions against the client before changing the pin.
- Do not expose the Docker socket to containers that do not need it.
- Review `docker ps` after every change: no unexpected published ports.
