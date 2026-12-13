#!/usr/bin/env bash
# Software-emulated VM with a read-only ISO. No host disks or GPU passthrough.
set -euo pipefail
ISO=
FIRMWARE=bios
HEADLESS=0
DRY_RUN=0
SSH_PORT=
while [[ $# -gt 0 ]]; do
    case "$1" in
        --firmware=bios|--firmware=uefi) FIRMWARE="${1#*=}" ;;
        --headless) HEADLESS=1 ;;
        --dry-run) DRY_RUN=1 ;;
        --ssh-port=*) SSH_PORT="${1#*=}" ;;
        --help|-h)
            cat <<'HELP'
scripts/run-rai7-vm.sh IMAGE.iso [--firmware=bios|uefi] [--headless]
                              [--ssh-port=2222] [--dry-run]

Boots a read-only ISO using QEMU TCG, 2 virtual CPUs, 2 GiB RAM and an emulated
display. No installation disk, GPU passthrough or host USB device is attached.
UEFI needs a matching OVMF CODE/VARS pair; override RAI7_OVMF_CODE/RAI7_OVMF_VARS
if your distribution installs them elsewhere. The VARS template is copied.
--ssh-port optionally forwards localhost:PORT to guest:22 (the image still needs
your public key). --headless sends the guest console to this terminal.
HELP
            exit 0 ;;
        --*) echo "Unknown option: $1" >&2; exit 2 ;;
        *) [[ -z "$ISO" ]] || { echo 'Supply one ISO file.' >&2; exit 2; }; ISO="$1" ;;
    esac
    shift
done
[[ -n "$ISO" && -f "$ISO" && ! -b "$ISO" && "$ISO" == *.iso ]] || {
    echo 'Supply an existing regular .iso file; block devices are not accepted.' >&2; exit 2;
}
ISO="$(realpath "$ISO")"
network='user,model=e1000'
if [[ -n "$SSH_PORT" ]]; then
    [[ "$SSH_PORT" =~ ^[0-9]{4,5}$ ]] && (( 10#$SSH_PORT >= 1024 && 10#$SSH_PORT <= 65535 )) || {
        echo 'SSH forward port must be an integer between 1024 and 65535.' >&2; exit 2;
    }
    network+=",hostfwd=tcp:127.0.0.1:$SSH_PORT-:22"
fi
args=(-name rAi7-test -machine q35 -accel tcg -m 2048 -smp 2
      -vga std -nic "$network" -cdrom "$ISO" -boot d -no-reboot)
if [[ "$HEADLESS" -eq 1 ]]; then args+=(-display none -serial mon:stdio); fi
vm_tmp=
trap 'if [[ -n "$vm_tmp" ]]; then rm -rf -- "$vm_tmp"; fi' EXIT
if [[ "$FIRMWARE" == uefi ]]; then
    code="${RAI7_OVMF_CODE:-/usr/share/OVMF/OVMF_CODE_4M.fd}"
    vars="${RAI7_OVMF_VARS:-/usr/share/OVMF/OVMF_VARS_4M.fd}"
    [[ -f "$code" && -f "$vars" ]] || { echo 'A matching OVMF CODE/VARS pair is required.' >&2; exit 2; }
    vm_tmp="$(mktemp -d "${TMPDIR:-/tmp}/rai7-vm.XXXXXXXX")"
    cp -- "$vars" "$vm_tmp/OVMF_VARS.fd"
    args+=(-drive "if=pflash,format=raw,readonly=on,file=$code"
           -drive "if=pflash,format=raw,file=$vm_tmp/OVMF_VARS.fd")
fi
if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '%q ' qemu-system-x86_64 "${args[@]}"
    printf '\n'
    exit 0
fi
command -v qemu-system-x86_64 >/dev/null || { echo 'Install qemu-system-x86 (and ovmf for UEFI).' >&2; exit 1; }
qemu-system-x86_64 "${args[@]}"
