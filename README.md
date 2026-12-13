# nodeOS: Codename rAi7

**rAi7-OS** is a small Linux test server with its own native workstation console.
The **rAi7-Workstation** is the computer that boots it; the first target is the
existing i7-4770K system. The repository remains `resonarch-nodeos`; historical
`nodeos-*` paths and contracts retain their names.

The new workstation uses **Debian 13 (trixie), amd64** with ordinary `apt`,
systemd, native C/C++ and Python tools, Ethernet and Wi-Fi. Its Tk/Openbox
interface needs no browser engine or 3D compositor. A small browser console
reaches the same backend over an authenticated SSH tunnel.

## The rAi7 workstation

| Area | Behavior |
| --- | --- |
| Overview | Real CPU, RAM, workspace capacity, interfaces, boot mode and passive PCI display inventory. Missing data stays unavailable. |
| Test workshop | Explicit system check, Python tests, CMake configuration/build and CTest; real output, cancellation, timeout and retained results. |
| Workspace | Files, bounded text preview, terminal, an editable native C/Python example and normal Linux development tools. |
| Services and logs | NetworkManager, SSH, time synchronization, confirmed service actions, journal and JSON report export. |
| Wi-Fi | NetworkManager, nmtui, nmcli, WPA supplicant, rfkill and common Intel/Realtek/Atheros/Broadcom/MediaTek firmware families. |
| Remote control | Key-only SSH over Wi-Fi or Ethernet, full shell and file transfer, plus browser management through an SSH tunnel. |
| Headless role | A separate `server` image excludes Xorg/Tk/Openbox; CLI, networking and the remote console remain available. |
| GPU | Passive inventory only; no automatic CUDA test. Server and desktop work without a CUDA payload. |

[Architecture decision](docs/ADR-0002-rai7-workstation.md) ·
[Build/boot guide](workstation/README.md) · [Operations](docs/RAI7-OPERATIONS.md)

### Try the application on Linux

Python 3.11+ is required. Install your distribution's `python3-tk`, `xterm`,
`cmake`, `ninja-build` and ordinary compiler tools for a source checkout:

```bash
python3 -m rai7.gui --workspace "$PWD/examples/hello-rai7"
python3 -m rai7.cli --workspace "$PWD/examples/hello-rai7" status
python3 -m rai7.cli --workspace "$PWD/examples/hello-rai7" run python-tests --wait
```

The boot image supplies the installed launchers `rai7` and `rai7-desktop`.
Tests execute trusted project code as the logged-in user; this runner is not a
sandbox for malicious repositories. One job runs at a time in the user's shared
default job directory, with a 1–3600 second deadline, 8 MiB output limit and two
configured CMake/CTest workers. Empty test suites fail instead of appearing green.

### Build rAi7-OS

Review/stage inputs without root or network access:

```bash
./scripts/build-rai7.sh --profile=workstation --configure-only
./scripts/build-rai7.sh --profile=server --configure-only
```

Build an actual hybrid BIOS/UEFI live ISO on a Debian Linux build host:

```bash
sudo ./scripts/build-rai7.sh --profile=workstation
# Optional individual remote access: public key only, never the private key.
sudo ./scripts/build-rai7.sh --profile=workstation --ssh-pubkey=/path/to/id_ed25519.pub
```

Without a key, SSH remains masked. There is no shared/default remote password.
You can enroll a public key later from the live workstation after local password
setup with `sudo rai7-enable-ssh /path/to/id_ed25519.pub`; no ISO rebuild is needed.
See the build guide for host dependencies and local first-start account setup.
Artifacts are placed under `out/rai7/<profile>/artifacts/`: ISO, SHA256 sums,
package versions, input hashes and a build manifest. Configuration success,
ISO creation, virtual boot and physical hardware acceptance are separate gates.
The `rAi7 Workstation` GitHub workflow builds the ISO and runs actual BIOS/UEFI
QEMU probes; consult the specific run and its artifacts for observed results.

This live image has no disk installer and no default persistence. Changes in a
normal live session disappear after reboot. Persistent storage is a separate,
explicit deployment decision. No script here chooses or flashes the Dell USB
stick. Secure Boot and real Wi-Fi/GPU hardware need their own acceptance tests.

### Wi-Fi and control from the Dell

On rAi7, open **Netzwerk → Netzwerk konfigurieren**, or run `nmtui` locally.
Saved connections reconnect while their configuration is retained; persistence
is needed to retain it across live reboots. Exact chipset support still needs
a physical adapter test.

Once an individual SSH key is configured and the workstation has an address:

```bash
ssh rai7@rai7.local
scp ./example.txt rai7@rai7.local:workspace/
# Keep this tunnel running; use a second terminal for the next command.
ssh -N -L 8787:127.0.0.1:8787 rai7@rai7.local
ssh rai7@rai7.local rai7 access-token
```

Open **http://127.0.0.1:8787** on the Dell and enter that token. Use the actual IP
shown on rAi7 if `.local` discovery is unavailable. The browser manages system
data, tests, files, service actions and logs. SSH provides the full Linux shell;
remote Wi-Fi configuration uses `ssh -t rai7@<IP> sudo nmtui` after local password
setup. Changing the active network may disconnect that session.

The HTTP service binds only to loopback; SSH encrypts the WLAN/LAN connection.
The API also checks Host, Origin and a private per-user token. Wi-Fi passwords
do not enter its API, command arguments or logs.

### Validation

```bash
python3 scripts/verify-layout.py
python3 -m unittest discover -s tests -p 'test_rai7*.py' -v
xvfb-run -a python3 -m rai7.gui --smoke-test --workspace examples/hello-rai7
python3 scripts/smoke-rai7-vm.py --firmware bios
python3 scripts/smoke-rai7-vm.py --firmware uefi
```

The final two commands require the actual ISO and QEMU/OVMF and never attach a
host disk. A virtual pass does not certify physical Wi-Fi or Secure Boot.

---

## Historical Buildroot compute-appliance profiles

The following describes the retained NODEOS-001 compatibility implementation.
Its agent can run CUDA probes automatically when a payload is present, so it is
**not started in the new rAi7 workstation or server images**.

### NODEOS-001 target

First physical target: Intel Core i7-4770K + NVIDIA GeForce GTX 1070 Ti, dual-booting beside Windows and exposing CPU, RAM, storage, NIC and CUDA capability to the main workstation.

NodeOS is **not** a second tensor runtime. llama.cpp / GGML remains compute authority.

## Pinned substrate

- Buildroot **2026.08**
- verified upstream release commit `d5180309b1b66ef3b8eaccca70ad69be8e0729a1`
- Linux **6.12.47** baseline from Buildroot's x86_64 EFI profile
- x86_64 UEFI / GRUB2 / GPT `disk.img`
- glibc + BusyBox/SysV
- direct LAN default: NodeOS `192.168.77.2/30`, workstation `192.168.77.1/30`

Build on Linux/WSL2:

```bash
./scripts/build-nodeos.sh
```

Fast configuration gate:

```bash
./scripts/build-nodeos.sh --configure-only
```

Artifacts are emitted to `out/artifacts/` with SHA-256 build evidence.

### Host Prerequisites for Evidence Verification
The `verify-evidence.py` script runs on the workstation and requires:
- **Python 3.12+** (required for `tarfile.extractall(filter="data")` extraction safety)
- **jsonschema** (required for strict structural validation: `pip install jsonschema`)

## CUDA boundary

The public repo does not redistribute NVIDIA proprietary binaries. The base image boots without them but remains fail-closed in `DISCOVERED` state. A verified vendor payload plus a successful physical `sm_61` CUDA probe transitions the node to `READY`.

Compile the probe using CUDA 12.x:

```bash
./scripts/build-cuda-probe.sh
```

See `vendor/nvidia/README.md` and `docs/NODEOS-001-bringup.md`.

## Milestones

- **NODEOS-001** — boot image, direct LAN, inventory, GTX 1070 Ti discovery and CUDA readiness gate.
- **NODEOS-002** — authenticated node identity, discovery and health telemetry.
- **NODEOS-003** — FiberFEC object plane and RAM↔GPU residency.
- **NODEOS-004** — CPU == RTX 4060 == GTX 1070 Ti cross-generation gate.
- **NODEOS-005** — llama.cpp/GGML remote consumer.
- **NODEOS-006** — immutable 24/7 appliance, watchdog and recovery.

## Dell G15 5530 USB/headless pilot (experimental)

`--profile=dell-g15-5530` is an isolated Buildroot configuration for the RTX 4060 Laptop GPU (`sm_89`), wired DHCP with direct-LAN fallback, and a **key-only** SSH listener that remains closed unless an individual `NODEOS_SSH_PUBKEY` is supplied at build time. The existing GTX 1070 Ti profile remains the default. Detailed safety, firmware and step-by-step build/boot gates: [DELL-G15-USB-001](docs/DELL-G15-USB-001.md).

**Not yet a flashable Dell release:** the current EFI image is unsigned and Secure Boot is enabled on the test laptop; no compatible `sm_89` Linux NVIDIA payload has been admitted. The read-only Windows USB check `tools/dell-usb-preflight.ps1` identifies disks but never flashes them or changes UEFI settings. A second, independent console is necessary while the Dell itself boots NodeOS.
