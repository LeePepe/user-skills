# Dual-Mac Connectivity and Herdr Recovery

A desensitized, fast recovery reference for two trusted Macs connected through a VPN overlay. Replace every placeholder with a local value at runtime; do not paste credentials, private addresses, or internal hostnames into tickets or logs.

## Symptoms at a glance

| Symptom | Likely layer | First check |
|---|---|---|
| Peer cannot be reached | VPN route or peer session | `ping -c 1 <peer-host>` |
| SSH hangs before authentication | stale multiplexed socket | inspect the `ControlPath` and retry without reuse |
| SSH works but Herdr is absent | socket/daemon state | inspect the configured Herdr endpoint |
| Herdr client times out | daemon or route drift | verify the peer route, then restart only the user daemon |

## Ten-second diagnostic loop

When troubleshooting live network or host connectivity (VPN, SSH, or Herdr reconnect) -> run non-interactive read-only diagnostics and approved reconnect commands directly, answer from live output, and keep `bootstrap_hub.py` scoped to asset mounting.

Run locally on the Mac that cannot reach the peer:

```bash
peer='<peer-host>'
ping -c 1 -W 1000 "$peer"
route -n get "$peer" 2>&1 | sed -n '1,12p'
ssh -o ConnectTimeout=2 -o ControlMaster=no "$peer" true
# Keep the client-side status probe bounded on macOS.
python3 -c 'import subprocess,sys; p=subprocess.run(sys.argv[1:], timeout=2); sys.exit(p.returncode)' herdr status --json
```

Interpretation:

- Ping and route fail: repair the VPN session or route before touching SSH.
- Route works but SSH fails: check the peer name resolution, firewall/profile state, and the intended interface.
- SSH works but `herdr status` fails: treat Herdr as a separate user-space daemon problem.

## VPN route drift and reconnect

1. Confirm the VPN profile is connected on both Macs and that the peer is online.
2. Compare the route for `<peer-host>` with the VPN interface shown by the client; do not assume the default route is correct.
3. Disconnect and reconnect the VPN profile using its normal UI or approved client command.
4. Re-run the route lookup and one bounded SSH probe. Avoid changing global routes while another active session depends on them.
5. If the route keeps reverting, capture only interface names, route metrics, and timestamps; escalate the sanitized evidence to the network owner.

For documentation-only examples, use RFC 5737 addresses such as `192.0.2.10` or `198.51.100.10`; never substitute a real address in this file.

## VPN route bypass and physical-interface recovery

When `route -n get "$peer"` selects a physical interface instead of the VPN interface, do not edit the default route while active sessions depend on it. Capture the current route and interface facts first:

```bash
route -n get "$peer"
scutil --nwi
networksetup -listnetworkserviceorder
```

Use the approved VPN client's reconnect or “route peer traffic through VPN” action, then re-run the three checks and the bounded SSH probe. If the client supports an explicit peer route, add only that host route through the VPN-provided gateway and record the previous route so it can be reverted; never guess a gateway or use a broad default-route replacement. Confirm the selected interface is the VPN interface and that the peer probe succeeds. Restore the prior route through the VPN client before disconnecting.

## SSH ControlMaster deadlock

- Find the configured `ControlPath` from the SSH config; do not guess a socket location.
- Test once with `-o ControlMaster=no` and `-o ControlPath=none`.
- If that succeeds, close the stale multiplexed session with `ssh -O exit <peer-host>` using the same config, or remove only the stale socket after confirming no live session uses it.
- Retry with the normal bounded connection options. Never put passwords, private keys, or tokens in command lines or logs.

## Herdr socket and daemon recovery

1. Confirm SSH reaches the peer with a no-op command.
2. Check the user-scoped Herdr status and configured socket/endpoint without printing secret-bearing environment variables.
3. Restart only the user-level Herdr daemon through the supported client/service command; do not stop unrelated agents or system services.
4. Wait for the daemon to report ready, then run `herdr status --json` and a harmless pane/list operation.
5. Verify the original workflow can resume. If not, preserve the session and escalate with the sanitized symptom, timestamp, route/interface summary, and exit codes.

## Recovery checklist

- [ ] VPN connected on both peers.
- [ ] Peer route resolves through the intended VPN interface.
- [ ] Bounded SSH probe succeeds without ControlMaster reuse.
- [ ] Stale SSH socket is closed only after checking for live use.
- [ ] Herdr user daemon reports ready.
- [ ] Status and harmless read-only operation succeed.
- [ ] No credential, token, private IP, internal hostname, or personal username was recorded.
