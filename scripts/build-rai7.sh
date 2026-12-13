#!/usr/bin/env bash
# Builds files only. This script never selects, partitions or writes a block device.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE=workstation
CONFIG_ONLY=0
OUTPUT=
PUBKEY=
while [[ $# -gt 0 ]]; do
    case "$1" in
        --profile=*) PROFILE="${1#*=}" ;;
        --profile) shift; PROFILE="${1:?missing profile}" ;;
        --configure-only) CONFIG_ONLY=1 ;;
        --output=*) OUTPUT="${1#*=}" ;;
        --output) shift; OUTPUT="${1:?missing output directory}" ;;
        --ssh-pubkey=*) PUBKEY="${1#*=}" ;;
        --ssh-pubkey) shift; PUBKEY="${1:?missing public-key file}" ;;
        --help|-h)
            cat <<'HELP'
rAi7 image builder (Debian 13, amd64, BIOS + UEFI)

  scripts/build-rai7.sh [--profile=workstation|server] [--configure-only]
                       [--ssh-pubkey=PATH.pub] [--output=BUILD-DIRECTORY]

--configure-only stages and validates local inputs without root or downloads.
An actual ISO build needs root and Debian live-build host dependencies.
Without an individual public key SSH is masked. No disk installer is included.
The output contains an ISO, SHA256SUMS, package inventory and build manifest.
An ISO build is not a successful boot test. See workstation/README.md.
HELP
            exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
case "$PROFILE" in workstation|server) ;; *) echo 'Unknown profile' >&2; exit 2 ;; esac
OUTPUT="${OUTPUT:-$ROOT/out/rai7/$PROFILE}"
command -v python3 >/dev/null || { echo 'Missing host dependency: python3' >&2; exit 1; }
if [[ "$CONFIG_ONLY" -eq 0 ]]; then
    [[ "$(uname -s)" == Linux ]] || { echo 'The image must be built on Linux.' >&2; exit 1; }
    [[ "$(id -u)" -eq 0 ]] || { echo 'Use sudo for the image build, or --configure-only for a local preview.' >&2; exit 1; }
    [[ "$(uname -m)" == x86_64 ]] || { echo 'The image builder currently supports an amd64 host only.' >&2; exit 1; }
    for cmd in lb debootstrap xorriso mksquashfs; do
        command -v "$cmd" >/dev/null || { echo "Missing host dependency: $cmd (see workstation/README.md)" >&2; exit 1; }
    done
fi
stage_args=(--profile "$PROFILE" --output "$OUTPUT/live-build")
if [[ -n "$PUBKEY" ]]; then stage_args+=(--ssh-pubkey "$PUBKEY"); fi
python3 "$ROOT/workstation/stage.py" "${stage_args[@]}"
if [[ "$CONFIG_ONLY" -eq 1 ]]; then
    echo "rAi7 inputs staged; no ISO built and no hardware accessed: $OUTPUT/live-build"
    exit 0
fi
OUTPUT="$(cd "$OUTPUT" && pwd)"
cd "$OUTPUT/live-build"
lb config
lb build
python3 "$ROOT/workstation/finalize.py" "$OUTPUT/live-build" "$OUTPUT/artifacts"
