# n8n → Hermes bridge: network setup (manual, operator-run)

Nothing here is applied automatically, and the repo never changes the live n8n instance or the firewall.

## Why this is needed

The n8n container (`hydrameda-n8n`) sits on the compose network `hydrameda_default`: 172.18.0.0/16, gateway 172.18.0.1, bridge interface `br-aefe3157c044` (values checked on 2026-12-26). Inside the container, `127.0.0.1` is the container itself. The host is reachable as `host.docker.internal`, which `docker-compose.yml` `extra_hosts: host-gateway` maps to the docker0 gateway `172.17.0.1`.

The bridge listens on `127.0.0.1` by default, so n8n cannot reach it. `HYDRAMEDA_BRIDGE_BIND` lets it bind exactly one private address instead.

## Safety rules enforced by the bridge (`langgraph_engine/hermes_bridge.py`)

* **Bind address:** `0.0.0.0`, `::`, hostnames, public, link-local and multicast addresses are refused at startup.
* **Token:** a non-loopback bind refuses to start without `HYDRAMEDA_BRIDGE_TOKEN` of at least 32 characters.
* **Every request**, `/health` included, must have:
  * a Host header from the allowed set. For a gateway bind that is the bind IP and `host.docker.internal`, plus `HYDRAMEDA_BRIDGE_ALLOWED_HOSTS`. A wrong Host gets 421.
  * a client IP that is loopback or inside `HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS` (default `172.16.0.0/12`). Anything else gets 403.
* The unchanged checks still apply: token header, `application/json` only, a 64 KiB body limit, and `repo_path` within `HYDRAMEDA_ALLOWED_REPOS`.

## Steps

1. **Generate secrets** (two, kept out of git):
   ```bash
   openssl rand -hex 32
   ```
   Use one as the bridge token and one for the n8n webhook credential.

2. **Start the bridge on the docker0 gateway**, narrowing clients to the compose network:
   ```bash
   HYDRAMEDA_BRIDGE_BIND=172.17.0.1 HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS=172.18.0.0/16 HYDRAMEDA_BRIDGE_TOKEN='<bridge secret>' .venv/bin/python langgraph_engine/hermes_bridge.py
   ```
   It prints `hermes_bridge listening on 172.17.0.1:5679 (...)`. If it prints `refusing to start`, fix the setting it names.

3. **Firewall (ufw is active on this host).**
   * Check the default policy first:
     ```bash
     sudo ufw status verbose
     ```
     `Default: deny (incoming)` is expected.
   * Then allow only the compose network to reach the bridge port on the gateway address:
     ```bash
     sudo ufw allow in on br-aefe3157c044 proto tcp from 172.18.0.0/16 to 172.17.0.1 port 5679 comment 'n8n -> hydrameda bridge'
     ```
   * If the compose network is recreated, its `br-…` name and possibly its subnet change. Re-check them with:
     ```bash
     docker inspect hydrameda-n8n --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{$v.Gateway}}{{end}}'
     ```
     Then update the rule and `HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS`.
   * Do **not** add a rule for `0.0.0.0/0` or for the LAN interface.

4. **n8n credentials and workflow.** These are the same steps as in the webhook-auth commit `b4748d5`:
   1. Credentials → New → **Header Auth**, named `Hydrameda Webhook Header Auth`, with name `X-Hydrameda-Token` and the webhook secret as the value.
   2. Credentials → New → **Header Auth**, named `Hydrameda Bridge Token`, with name `X-Hydrameda-Token` and the bridge secret as the value.
   3. Re-import `n8n_hydrameda_workflow.json`. Its bridge URL is now `http://host.docker.internal:5679/webhook/hydrameda-trigger`.
   4. Select the two credentials on the two nodes, save, and activate.

5. **Verify:**
   * From the container, this should return `{"status": "ok", ...}`:
     ```bash
     docker exec hydrameda-n8n wget -qO- http://host.docker.internal:5679/health
     ```
   * From the host, `curl -s http://127.0.0.1:5679/health` should fail to connect (the bridge is no longer on loopback).
   * From another machine on the LAN, port 5679 on the host's LAN IP should be closed.
   * An unauthenticated POST through n8n should be refused by n8n's header auth before the bridge sees it.

6. **Harmless end-to-end check (no build, no model call).** Send the *right* webhook token with an
   empty `prompt`. n8n accepts it and forwards it to the bridge; the bridge checks network, Host and
   token first, then refuses the empty prompt with `400` before any job starts
   (`langgraph_engine/hermes_bridge.py`, `do_POST`). The n8n execution then fails at
   "Dispatch to Hydrameda Bridge" with a 400 from the bridge, which proves the token was accepted.
   A `401` there means the bridge token is wrong; `ETIMEDOUT` means the firewall still drops it.
   ```bash
   set -a; . ~/.config/hydrameda/secrets.env; set +a
   printf 'header = "X-Hydrameda-Token: %s"\n' "$HYDRAMEDA_TRIGGER_TOKEN" | curl -s -K - -X POST -H 'Content-Type: application/json' -d '{"sender":"auth-test","prompt":""}' http://127.0.0.1:5678/webhook/hydrameda-trigger
   ```
   Never test with a non-empty prompt: that starts a real build with model calls.

## Run as a service (systemd user unit)

`deploy/systemd/hydrameda-bridge.service` runs the bridge with the settings from step 2.
* It reads `HYDRAMEDA_BRIDGE_TOKEN` from `~/.config/hydrameda/secrets.env` and drops the n8n
  webhook token from its environment.
* A user unit cannot wait on the system `docker.service`, so `ExecStartPre` runs
  `deploy/systemd/wait-for-docker-gateway.sh`, which waits up to 120 s for `172.17.0.1` to exist.
  If Docker is later than that, the unit fails and `Restart=on-failure` retries it every 10 s.
* Exit code 2 (the bridge refused its configuration) is not retried.

Install it (this does not enable it):
```bash
mkdir -p ~/.config/systemd/user
```
```bash
ln -sf ~/hydrameda/deploy/systemd/hydrameda-bridge.service ~/.config/systemd/user/hydrameda-bridge.service
```
```bash
systemctl --user daemon-reload
```
Stop any manually started bridge first, then start and check it:
```bash
systemctl --user start hydrameda-bridge.service
```
```bash
systemctl --user status hydrameda-bridge.service
```
To start it at login, and also at boot without logging in:
```bash
systemctl --user enable hydrameda-bridge.service
```
```bash
sudo loginctl enable-linger "$USER"
```

## Rollback

Stop the bridge (`systemctl --user disable --now hydrameda-bridge.service` if installed) and start it without `HYDRAMEDA_BRIDGE_BIND` (back to 127.0.0.1), then remove the rule:
```bash
sudo ufw delete allow in on br-aefe3157c044 proto tcp from 172.18.0.0/16 to 172.17.0.1 port 5679
```
