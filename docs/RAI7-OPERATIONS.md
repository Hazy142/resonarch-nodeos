# rAi7 operating guide

## First local boot

`workstation` provides the native console; `server` excludes its graphical
packages. Both have normal Linux tools, Wi-Fi/Ethernet, SSH support and the
browser console. Neither starts a GPU test.

The `rai7` account has a locked password and no shared secret. Workstation tty1
starts the desktop; `Ctrl+Alt+F2` opens recovery. Run the local-only password
setup described in [the build guide](../workstation/README.md), then use normal
password-authenticated sudo for package installation and administration. The
setup helper accepts only a local Linux virtual console, not an SSH pseudo-TTY.

Ordinary live boots use transient writes. Files, network credentials, new
packages, host keys and password setup otherwise reset on reboot. Persistence
is an explicit later deployment decision; no user disk is auto-partitioned,
installed or erased. Save work appropriately before shutdown.

## Wi-Fi, Ethernet and discovery

Open **Netzwerk → Netzwerk konfigurieren**, or run `nmtui` locally. Select the
interface/access point and enter the credential there. `nmcli device status`,
`nmcli radio wifi`, `rfkill list` and `ip address` help diagnose interfaces and
blocked radios. Common vendor firmware is included; an actual adapter still
needs its own test.

NetworkManager provides DHCP, fixed addresses, DNS, auto-connect and route
settings. Saved profiles reconnect while retained; persistence keeps them after
live reboots. Do not mix in the appliance profile's fixed 192.168.77.2/30 setup.
The network page shows current addresses. mDNS provides `rai7.local` where the
client/router permits it; use the actual IP if discovery fails. Guest Wi-Fi or
client isolation may prevent direct peer communication.

## Full remote control from the Dell

Supply the public SSH key when building (`--ssh-pubkey=/path/key.pub`); keep the
private key on the Dell. Without a key, SSH is masked. From PowerShell:

Alternatively, after local password setup on the running workstation, enroll
one public-key file with `sudo rai7-enable-ssh /path/to/id_ed25519.pub`. The helper
checks its structure, configures the root-owned public-key file, generates this
machine's host keys and enables key-only SSH. It replaces the existing enrolled
key. This action needs ordinary password-authenticated sudo, not a blanket
passwordless rule. It avoids rebuilding the ISO; keeping the configuration
through a live reboot still needs persistence.

From PowerShell:

```powershell
ssh rai7@rai7.local
scp .\project.zip rai7@rai7.local:workspace/
ssh -N -L 8787:127.0.0.1:8787 rai7@rai7.local
```

Keep the tunnel running and use another terminal:

```powershell
ssh rai7@rai7.local rai7 access-token
```

Open `http://127.0.0.1:8787` and enter the token. It is an individual secret in
`~/.local/state/rai7/web-token` (0600), not a repository setting. The browser
keeps it in session storage and the service never logs it. Do not paste it in
URLs or reports. Logout clears the browser copy.

The browser covers status, test runs, workspace previews, JSON exports, services
and logs. SSH supplies the full shell; there is no fake browser terminal. After
local account setup, `ssh -t rai7@<IP> sudo nmtui` changes wireless settings
remotely. Altering the active link may disconnect the session; reconnect to its
new address or recover at local tty2. Wi-Fi passwords never enter the HTTP API.

HTTP binds only to 127.0.0.1. SSH provides encryption over wireless and wired
links, and permits local TCP forwarding. The API also validates Host/Origin and
its token. It rejects a public bind address. Root and password SSH logins are
disabled; the configured key is the authentication path.

## Test workshop

`~/workspace/hello-rai7` is an editable example. Select it, then run Systemcheck,
CMake vorbereiten, C/C++ bauen, CTest ausführen and Python-Tests. To see a real
failure, change the example Python test's expected result from 4 to 5. No
measurements or pass/fail results are simulated; no discovered tests is an error.

```bash
rai7 --workspace "$HOME/workspace" run cmake-configure --project hello-rai7 --wait
rai7 --workspace "$HOME/workspace" run cmake-build --project hello-rai7 --wait
rai7 --workspace "$HOME/workspace" run ctest --project hello-rai7 --wait
rai7 jobs --json
rai7 job-log <job-id>
rai7 cancel <job-id>
```

Without `--wait`, a separate supervisor continues the bounded job. GUI close
asks before cancelling active work. A cross-process flock prevents overlap
through the shared default state directory. Cancellation is a marker read by
the supervisor, not a PID blindly loaded and killed from editable JSON. Normal
cancellation/deadline cleanup stops the process group. A lost supervisor appears
as interrupted; escaped process sessions and machine shutdown are not a complete
sandbox or cgroup cleanup guarantee.

Each job has a 1–3600 second deadline and at most 8 MiB captured output; 100
records are retained (about 800 MiB of logs in the worst case). CMake/CTest and
OpenMP default to two workers; user-written code can do more. Use trusted code,
and a separate disposable VM for untrusted projects. GPU visibility defaults
are conservative settings, not hardware access controls.

## Files, services and recovery

Workspace listings/previews reject resolved paths outside the workspace,
including `..` and escaping symlinks. Previews are bounded, regular-file-only
and never execute content. The terminal provides editing (`nano`), Git, apt and
other tools.

The root-owned administrative helper only accepts start/stop/restart for SSH,
NetworkManager and time synchronization. The GUI/browser remains unprivileged.
The SSH action also requires configured public-key state. Restarting or stopping
NetworkManager can interrupt the control link.

Use `rai7-desktop` within an X session or `startx /usr/local/bin/rai7-session`
from a local console to restart the interface. `systemctl status rai7-web` and
`journalctl -u rai7-web -b` diagnose its remote service. `rai7 status`,
`rai7 doctor`, `rai7 logs` and `rai7 report report.json` work headlessly.

## Media and hardware gates

Building this repository does not authorize USB enumeration or writing. Identify
the requested device only at the separately agreed step, show its identity and
wait for the user's confirmation before any next operation. Physical wireless,
persistence, Secure Boot and GPU workloads need observed evidence of their own;
the VM report certifies only its stated virtual environment.
