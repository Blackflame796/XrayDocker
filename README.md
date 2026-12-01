# XrayManager

A small, interactive manager for a hardened **VLESS + WebSocket + TLS** Xray
server that lives behind an existing **EdgeProxy** nginx on port 443.

The public endpoint looks like an ordinary HTTPS website. Xray has no published
ports, so the only externally reachable service is EdgeProxy on 443.

## Why this design

- **443 only.** The port is shared with a real website and the Telegram proxy.
  TSPU routinely burns non-standard ports; 443 is not blocked without breaking
  the legitimate site.
- **No published Xray ports.** The `xray-server` container is attached only to
  the internal `proxy_net` Docker network. EdgeProxy reaches it as
  `xray-server:8443`.
- **Random secret path.** The WebSocket path contains no words such as `xray`,
  `vpn` or `proxy`. Plain HTTP probes get a generic `404`, not Xray's `400`.
- **Pinned core.** `teddysun/xray:26.3.27` is compatible with the Xray core
  bundled in Happ 4.13; newer server builds broke data transfer for that client.
- **Mux enabled on the client.** Eight concurrent streams improve single-stream
  throughput on high-RTT links.

## Quick start

1. Install Docker and Python 3 on the server, and make sure EdgeProxy is running.
2. Clone this repository.
3. Create the local settings file and fill in your real values:

   ```bash
   cp settings.example.json settings.json
   $EDITOR settings.json
   ```

4. Run the manager, add users and apply the config:

   ```bash
   python3 setup_xray.py
   # 2 -> add users
   # 4 -> validate and restart the container
   ```

5. Add the nginx location from the deployment guide and reload EdgeProxy.
6. Import the generated `vless://` link into Happ, v2rayNG, NekoBox or another
   VLESS-compatible client.

**Full deployment guide: [docs/EDGEPROXY_DEPLOYMENT.md](docs/EDGEPROXY_DEPLOYMENT.md)**

## Menu

The interactive menu is in Russian:

```text
1. Show all client links
2. Add a user
3. Remove a user
4. Apply config and restart the container
5. Rebuild from scratch (new UUIDs, wipes users)
6. Remove the container
0. Exit
```

Option `1` prints the primary WS/TLS links. Option `4` regenerates
`xray_config/config.json`, runs `xray -test`, then recreates `xray-server` on
`proxy_net` without publishing ports. Option `5` asks for a comma-separated
list of usernames and generates fresh UUIDs.

## Files

- `setup_xray.py` — interactive manager.
- `settings.example.json` — template; copy it to `settings.json`.
- `xray_config/config.json` — live server config (created on the server).
- `xray_config/data.json` — users and UUIDs (created on the server).

`settings.json` and `xray_config/` are intentionally gitignored: they contain
the real hostname, the secret WebSocket path, UUIDs and server state. Never
commit them.

## Security notes

- Keep only `22/tcp`, `80/tcp` and `443/tcp` open in the host firewall.
- Do not publish the Xray port with `docker run -p`; use `--network proxy_net`.
- Keep Postgres, Databasus and other admin services bound to `127.0.0.1`.
- Do not expose an MTProxy or a second VPN port publicly if it is not needed.
- Rotate the WebSocket path and UUIDs immediately if they leak.

## License

See [LICENSE](LICENSE).
