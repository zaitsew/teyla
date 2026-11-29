# The shared server

One box, one proxy, one directory per product. Set up once; every product after the first
is two commands and a DNS record.

```
1. brew install doctl                                     # once per laptop
2. token   → DIGITALOCEAN_ACCESS_TOKEN= in ~/.config/teyla/platform.env  (chmod 600)
3. bash provision-droplet.sh --yes                        # creates the droplet, prints its IP
4. host = "<ip>" in ~/.teyla/platform.toml                # so `teyla platform` stops asking
5. DNS: A record *.<your domain> → <ip>                   # Caddy gets the certificate itself
6. scp setup-server.sh Caddyfile expire-logs.sh root@<ip>:/root/
7. ssh root@<ip> 'bash /root/setup-server.sh'             # docker, ufw, deploy user, proxy
8. ssh deploy@<ip>                                        # root is done; never needed again
9. bash add-product.sh <name> <port> --domain <domain>    # from the product's checkout
10. teyla platform                                        # confirms the box answers
```

Each product repo ships three fragments in `deploy/droplet/`, which step 9 renders into
`/srv/<name>/`:

| fragment | becomes | holds |
|---|---|---|
| `docker-compose.fragment.yml` | `/srv/<name>/docker-compose.yml` | the service, on the shared `apps` network, no published ports |
| `Caddyfile.fragment` | `/srv/<name>/Caddyfile` | one site block: `<name>.<domain> { reverse_proxy <name>:<port> }` |
| `.env.example` | `/srv/<name>/.env` (mode 600) | the names the service reads; values filled in on the server |

`{{name}}`, `{{port}}` and `{{domain}}` are substituted; nothing else is touched, and a
file that already exists is kept, so hand-edits on the server survive a re-run.

## Logs

The proxy keeps no client address, no full request address and no key, and no line longer
than 90 days.

| log | file in the `caddy` container | holds |
|---|---|---|
| runtime | `/data/logs/caddy/runtime.log` | Caddy's own messages; requests to a hostname no site claims |
| errors | `/data/logs/caddy/error.log` | handler errors, 4xx and 5xx: status, source line, filtered request, no message text |
| one site | `/data/logs/<name>/access.log` | only if the site block has a `log` directive; copy the filter and rolling settings from the `Caddyfile` here |

- `docker logs caddy` shows start-up lines only.
- Read errors: `docker exec caddy tail -n 50 /data/logs/caddy/error.log`.
- Find server errors: `docker exec caddy grep -E '"status":5' /data/logs/caddy/error.log`. Keep the log at
  `level DEBUG`: with `handle_errors` on any site, Caddy logs every handled error at that level.
- A `log` block that writes to `stdout`, or one with no filter, breaks both limits.
- `expire-logs.sh` runs daily from the deploy user's crontab and covers a log nobody writes to. It
  starts its own short-lived container, so it also works while the proxy is stopped.
- These logs keep a first path segment only if the `Caddyfile` rule lists it (`/api`, `/assets`, `/mcp`, `/oauth`,
  `/healthz`, `/_next`, `/.well-known`). Add a route name there, never a pattern: a segment may be a token.

**Changing the root config on a running box.** `/srv/Caddyfile` is mounted as a single file:
write into it (`cp new /srv/Caddyfile`), never `mv` over it, or the container keeps the old
one. Keep a copy, then `docker exec caddy caddy validate --config /etc/caddy/Caddyfile
--adapter caddyfile`, then `docker exec caddy caddy reload --config /etc/caddy/Caddyfile`.
If either fails, `cp` the copy back and reload.

**Why one box.** Long-running work — a poller, a queue worker, a scheduler — cannot live
in a serverless function and must not live on your laptop, which sleeps and travels. It
does not need one box per product: at this size the second product costs nothing but a
directory. Split when per-product metering says to, not before.

**What it does not host.** Accounts, per-user data and short server-side functions belong
with the identity provider in `platform.toml`, not here. A static site belongs on Pages.
This box is for the processes that must keep running.
