# rAi7-OS image and workstation integration

**nodeOS: Codename rAi7** uses Debian 13 `trixie` for its general-purpose
workstation/test-server path. The earlier Buildroot appliance remains available
through `scripts/build-nodeos.sh`. These are separate image profiles, not an
in-place upgrade of a running machine.

## Profiles

| Profile | Included | Resident GUI |
| --- | --- | --- |
| `server` | Debian kernel/glibc/APT, systemd, LAN/WLAN, key-only SSH capability, native build/debug tools, Python/venv/pytest, rAi7 CLI and local web control service | None |
| `workstation` | Everything in `server`, plus Xorg, Openbox, xterm and the native rAi7 Tk interface | Ordinary user session on tty1 |

Both profiles include a real `hello-rai7` CMake/CTest/Python sample workspace.
They boot from a read-only hybrid ISO with a writable live overlay. No installer,
partitioner workflow, USB writer, CUDA runtime, or automatic GPU test is started.
Xorg uses kernel modesetting with 3D acceleration disabled; Tk/Openbox do not
require a browser or a compositor. Display scanout still uses the display hardware.

## Stage and build

Inspect the complete build inputs without root or network access:

```bash
./scripts/build-rai7.sh --profile=workstation --configure-only
./scripts/build-rai7.sh --profile=server --configure-only
```

Inputs are written under `out/rai7/PROFILE/live-build/`. This command copies the
application and example, validates an optional public key, separates package
profiles, and hashes the resulting inputs. **It does not build or boot an ISO.**

For a real build use an isolated amd64 Linux builder, preferably Debian 13:

```bash
sudo apt-get update
sudo apt-get install --no-install-recommends \
  live-build debootstrap squashfs-tools xorriso isolinux syslinux-common \
  grub-pc-bin grub-efi-amd64-bin mtools dosfstools ca-certificates git python3
sudo ./scripts/build-rai7.sh --profile=workstation
```

To admit one personal SSH public key into an image, add
`--ssh-pubkey=/absolute/path/id_ed25519.pub`. Only a raw Ed25519 or RSA key of at
least 3072 bits is accepted; private keys and lists of keys are rejected. The
public key is image configuration, and its fingerprint is recorded in provenance.
Do not pass a private key or a password. Without this option, `ssh.service` and
`ssh.socket` are masked and no SSH listener starts.

`--output=DIR` selects a build output directory. A stage refuses unrelated files
or an existing live-build chroot. After an attempted build, use live-build's
`sudo lb clean --purge` **inside that build directory**, or select a fresh output
directory. It never cleans a target disk.

Successful image output is:

```text
out/rai7/workstation/artifacts/
  rai7-workstation-0.2.0-amd64.iso
  packages.tsv
  build-inputs.json
  build-manifest.json
  SHA256SUMS
```

`packages.tsv` records the installed package versions and sizes. The build pins
the Debian release and hashes source inputs; it intentionally follows signed
`trixie`, updates and security repositories. It does **not** claim byte-for-byte
reproducibility across repository updates. Measure final ISO size and idle RAM
from an actual build/boot rather than estimating them from top-level packages.

## First local session

The live image opens an ordinary `rai7` account on tty1, tty2 and the serial
console. Root and the account's password start locked. tty1 starts the native GUI
only in the workstation profile. `Ctrl+Alt+F2` opens the text console; the boot
argument `rai7.headless=1` also suppresses automatic GUI launch. Closing the GUI
returns to the text shell without restarting the computer.

For the first local administrator password, run on tty1/tty2:

```bash
sudo rai7-set-password
```

This fixed helper can set only `rai7`'s password, only from a Linux virtual
console, and only before the root-owned first-setup marker exists. It accepts no
arguments. Afterwards, normal `sudo` needs that password. The root account stays
locked and SSH remains key-only. The rAi7 GUI and web service run unprivileged.
Their narrowly permitted service actions use a root-owned, allowlisted helper;
there is no passwordless general-purpose shell.

The bootstrap checks the process's controlling Linux virtual terminal and
requires interactive input. Its one command-specific sudo setting preserves
that terminal instead of replacing it with sudo's proxy PTY; other sudo
commands retain the normal PTY setting. Redirecting SSH stdin to a virtual
console therefore does not turn an SSH session into a local setup session.

Application files live at `/opt/rai7/rai7`, the writable workspace is
`/home/rai7/workspace`, and the sample is `/home/rai7/workspace/hello-rai7`.
`rai7`, `rai7-desktop` and `rai7-web` use Python's safe path mode so an unrelated
`rai7` directory in the current working directory cannot replace the installed
application. The privileged helper uses isolated Python.

## LAN, WLAN and remote control

NetworkManager is the sole network manager. Ethernet uses its normal automatic
DHCP connection. WPA/WPA2/WPA3 support comes from NetworkManager, wpa_supplicant
and the drivers available in the Debian kernel; firmware for Intel, Realtek,
Qualcomm/Atheros, Broadcom/Cypress and MediaTek is included. This is a coverage
set, not a claim that every adapter works: the actual Wi-Fi chipset must be
identified and exercised during hardware acceptance. No Wi-Fi credentials are
baked into the image.

Use the GUI's network terminal or `nmtui` at the local console to select a Wi-Fi
network and enter its password interactively. Active local `rai7` sessions have
an explicit polkit permission for NetworkManager connection management. The
alternative command below also prompts interactively, keeping the password out
of command arguments and shell history:

```bash
nmcli --ask device wifi connect "YOUR-SSID"
nmcli connection show --active
nmcli -g IP4.ADDRESS device show
```

NetworkManager saves the connection, including its autoconnect setting, in the
current live overlay. Saved settings survive a reboot only with deliberately
configured persistence. The host advertises `rai7.local` through Avahi when the
LAN permits mDNS; use the displayed IP address if name discovery is unavailable.
Changing a Wi-Fi connection remotely can interrupt that same connection.

If the image contains your public SSH key, access works over either LAN or WLAN:

```bash
ssh rai7@rai7.local
ssh -N -L 8787:127.0.0.1:8787 rai7@rai7.local
```

The web control service binds only to `127.0.0.1:8787`. With the tunnel running,
open `http://127.0.0.1:8787` on the controlling workstation and obtain the local
access token using `ssh rai7@rai7.local rai7 access-token`. The token lives in
`~/.local/state/rai7/web-token` with owner-only permissions. It is not a default
password. For full remote Linux/network administration after local password
setup, use `ssh -t rai7@rai7.local sudo nmtui` or a normal SSH shell with `sudo`.
The web interface does not receive Wi-Fi passwords.

SSH reads the root-owned `/etc/rai7/authorized_keys` (0644: public key readable
by the authenticating account, writable only by root), allows only the `rai7`
account, rejects remote passwords and root logins, and generates unique host
keys at boot instead of distributing build-host keys. Local SSH port forwarding
is enabled; remote listeners are not exposed by the rAi7 service itself.

A generic image without an embedded key can be enrolled after boot without a
rebuild. First set the local administrator password on tty1/tty2. Then place only
your **public** key in a regular local file and enroll it deliberately:

```bash
sudo rai7-set-password
sudo rai7-enable-ssh /path/to/id_ed25519.pub
```

`rai7-enable-ssh` requires normal password-authenticated sudo. It validates the
public key, writes the root-owned canonical authorized-key file, creates
`/etc/rai7/ssh-enabled`, generates host keys, and enables the key-only SSH service.
The GUI's service button cannot enroll a key or bypass this step. Enrollment is
part of the live overlay and survives reboot only if persistence is configured.

## Live data and later persistence

The initial image is deliberately a live system. Files, installed packages,
the first-setup password, Wi-Fi settings and server configuration are temporary
unless persistence has been explicitly set up. The image does not automatically
discover or repurpose internal disks. Debian live-boot can use an explicitly
prepared persistence volume and the `persistence` boot option; preparing that
volume is a separate, named-device operation after the user's approval. This
repository change does not perform it.

## Boot validation and VM use

The image recipe includes BIOS ISOLINUX and UEFI GRUB. Both menus start the live
system after a visible five-second selection window. Secure Boot selection is
left to Debian live-build's `auto` mode with the distribution's signed packages.
Neither the recipe nor a successful build proves a Secure Boot or hardware boot.
The build manifest explicitly starts all boot checks as `not-run`.

```bash
./scripts/run-rai7-vm.sh out/rai7/workstation/artifacts/rai7-workstation-0.2.0-amd64.iso --firmware=bios
./scripts/run-rai7-vm.sh out/rai7/workstation/artifacts/rai7-workstation-0.2.0-amd64.iso --firmware=uefi
```

The VM launcher uses QEMU TCG, two virtual CPUs, 2 GiB RAM, an emulated display,
and the ISO as read-only media. It attaches no host block device, USB device or
GPU. Its default network has no inbound port forwards. Optional
`--ssh-port=2222` forwards only the host's loopback interface to guest SSH; a
public key is still required. UEFI uses a temporary copy of OVMF variables.
`--headless` enables the serial terminal, and `--dry-run` prints the launch command.

The useful gates are: stage validation; completed image and checksums; real BIOS
and UEFI boot; non-root desktop/session; CLI/HTTP readiness; sample native and
Python tests; SSH refusal without a key and successful key authentication with
a separately supplied test key; and finally the actual mainboard's network,
display and reboot/persistence checks. Physical USB identification/writing is
outside these scripts and remains a separate user-directed step.

## Primary references

- [Debian release information](https://www.debian.org/releases/trixie/)
- [Debian live-build configuration, including multiple BIOS/EFI bootloaders](https://manpages.debian.org/trixie/live-build/lb_config.1.en.html)
- [Debian Live Manual: package lists, overlays, hooks, persistence](https://live-team.pages.debian.net/live-manual/html/live-manual.en.html)
- [live-config components and account/autologin behavior](https://manpages.debian.org/trixie/live-config-doc/live-config.7.en.html)
- [NetworkManager nmcli reference](https://networkmanager.dev/docs/api/latest/nmcli.html)
- [Debian firmware packages](https://packages.debian.org/source/trixie/firmware-nonfree)
- [systemd execution environments](https://manpages.debian.org/trixie/systemd/systemd.exec.5.en.html)
- [QEMU system emulation and TCG](https://www.qemu.org/docs/master/system/introduction.html)
- [OpenSSH manual pages](https://www.openssh.org/manual.html)
