# ADR-0002 — nodeOS: Codename rAi7

Status: accepted for implementation; boot and hardware acceptance are separate
measured gates. Decision date: 2026-12-13.

## Outcome and naming

Evolve the existing repository into a small general-purpose Linux test server
for the i7 workstation, with a native interface inspired by the engineering PC
in rA.SPS. Wi-Fi must carry normal connectivity and the complete remote-control
path. **rAi7-OS** names the booted system; **rAi7-Workstation** names its computer.
Repository names, old `nodeos-*` paths and evidence schema IDs retain context.
USB identification and subsequent media operations remain outside this change.

## Debian workstation, existing appliance retained

Buildroot is appropriate for the old fixed-function compute appliance. That
profile deliberately omits an on-target package manager, compiler workflow and
desktop. The requested workstation changes those assumptions.

Debian 13 trixie with a minbase bootstrap, explicit package lists and apt
recommendations disabled supplies glibc, apt updates, systemd, NetworkManager,
Python and native build tools. Both image roles share this base. Workstation
adds Xorg, Openbox and Tk; server excludes them. Neither requires Electron, a
browser engine, CUDA or a 3D compositor. This is a different footprint from the
old 512 MiB Buildroot root filesystem; actual image sizes and package sizes are
measured during the build rather than estimated as results.

The Debian suite and project source revision are fixed inputs. Security packages
can change, so the output records exact versions, hashes and input provenance.
This is traceability, not a promise of bit-identical rebuilds against a moving
mirror. Snapshot pinning can be added to a later release explicitly.

## Components and trust boundaries

| Component | Role |
| --- | --- |
| Debian | Hardware, ordinary processes/files, networking and package management. |
| `rai7.system` | Passive proc/sys telemetry, bounded file access, service status, reports. |
| `rai7.jobs` | One explicit test per user's default state directory; detached supervisor, deadlines, output limit and cancellation/process-group cleanup. |
| `rai7.gui` | Unprivileged native Tk console; slow operations run outside its UI thread. |
| `rai7.web` | Unprivileged loopback-only browser console using the same backend and history. |
| SSH | Individual key, encrypted WLAN/LAN shell, files and console tunnel. |
| `rai7-admin` | Root-owned isolated Python helper with exactly three service names and start/stop/restart; sudo matches exact combinations. |
| First-start helpers | Local workspace initialization and physical-console password setup for normal sudo, without shared remote credentials. |
| Old node agent | Retained for appliance profiles; not started here because it may automatically execute CUDA probes. |

There is no arbitrary HTTP shell endpoint. Test recipes still execute trusted
project code: CMake and test frameworks can run commands. This is not a sandbox
for malicious repositories. Worker counts are bounded for the chosen tools,
but no claim is made that arbitrary project code cannot consume more resources.
GPU visibility variables are conservative defaults, not device isolation.

The installed launchers use a fixed application import path and Python safe-path
mode. A repository's working directory cannot replace the passive systemcheck
module. The privileged helper uses isolated Python and an absolute script path.

## UX and network behavior

Six views share one model: overview, test workshop, network, files, services and
logs. Unknown metrics stay unknown. Tests show project, recipe and deadline,
then real output and final status; empty suites fail. JSON exports preserve
system measurements and job results.

NetworkManager manages LAN and WLAN. The native UI opens nmtui for credential
entry; passwords never enter rAi7's arguments, reports or browser API. SSH carries
the full remote shell. The browser console runs through an SSH tunnel and also
requires a private token kept only in session storage. Network service actions
explicitly warn that the current wireless connection can be interrupted.

## Boot and persistence

live-build produces a hybrid BIOS/UEFI amd64 ISO with no disk installer. Local
physical and serial consoles autolog in as unprivileged `rai7`; passwords start
locked. SSH is masked without an individually supplied key. Workstation tty1
starts the GUI; tty2 provides recovery. Neither profile initiates GPU work.

Default live writes are transient. Preserving Wi-Fi profiles, apt additions,
password setup, SSH host identity and work across reboots requires an explicitly
configured persistent deployment. No disk-formatting automation is supplied.
Secure Boot is only certified after its own firmware test. Common firmware
families do not guarantee that an unknown adapter will work; the board may need
a supported external adapter.

## Acceptance sequence

1. Existing contract regressions plus filesystem/admin boundaries.
2. Concurrent job exclusion, deadline/cancellation, empty-suite and output-limit behavior.
3. Authenticated real HTTP and native Tk on a software display, actual screenshot.
4. Complete ISO with hashes, package inventory and source provenance.
5. Real BIOS/UEFI QEMU boot, unprivileged user, services, keyless SSH closure,
   native GUI, HTTP authentication and native/Python test jobs inside the guest.
6. Later confirmed hardware/media identification, separate authorization for
   writing media, physical boot, Wi-Fi/persistence and any GPU workload.

## Primary references

- [Debian 13](https://www.debian.org/releases/trixie/)
- [live-build options](https://manpages.debian.org/trixie/live-build/lb_config.1.en.html)
- [NetworkManager nmcli](https://networkmanager.dev/docs/api/latest/nmcli.html)
- [Python Tk](https://docs.python.org/3/library/tkinter.html)
- [OpenSSH](https://man.openbsd.org/ssh)

The references justify the interfaces. Repository tests and boot reports
establish what this implementation actually verified.
