#!/usr/bin/env bash
# Use RAM storage for the default test venv directory. Forcing PIPENV_VENV_IN_RAM
# on pytest's subprocesses would override .venv and redirect tests.
set -euo pipefail

if [[ ${RUNNER_OS:-} == macOS ]]; then
    # hdiutil counts 512-byte sectors. Format only the newly attached RAM device.
    label="pipenv-$RANDOM-$RANDOM"
    volume="/Volumes/$label"
    if device=$(hdiutil attach -nomount ram://4194304) &&
        [[ $device =~ ^(/dev/disk[0-9]+)[[:space:]]*$ ]]; then
        device=${BASH_REMATCH[1]}
        if [[ ! -e $volume ]] && diskutil eraseVolume HFS+ "$label" "$device" &&
            home=$(mktemp -d "$volume/pipenv-ci.XXXXXXXX"); then
            echo "WORKON_HOME=$home" >> "$GITHUB_ENV"
            echo "Using $home on a private 2 GiB RAM disk for test virtualenvs"
            exit 0
        fi
        hdiutil detach "$device" || true
    fi
    echo "::notice::No usable RAM disk. Using the default virtualenv directory."
    exit 0
fi

# Prefer existing executable tmpfs mounts with room for parallel workers.
for base in /tmp /dev/shm; do
    if [[ $(findmnt -n -o FSTYPE -T "$base") == tmpfs ]] &&
        [[ ,$(findmnt -n -o OPTIONS -T "$base"), != *,noexec,* ]] &&
        (( $(df -Pk "$base" | awk 'END {print $4}') >= 2097152 )) &&
        home=$(mktemp -d "$base/pipenv-ci.XXXXXXXX"); then
        echo "WORKON_HOME=$home" >> "$GITHUB_ENV"
        echo "Using $home on tmpfs for test virtualenvs"
        exit 0
    fi
done

# Hosted Linux runners may have disk-backed /tmp and noexec /dev/shm.
# Mount only a fresh, job-private directory on the disposable VM.
home=$(mktemp -d "$RUNNER_TEMP/pipenv-ci.XXXXXXXX")
if sudo -n mount -t tmpfs -o "size=2G,nodev,nosuid,mode=0700,uid=$(id -u)" tmpfs "$home"; then
    echo "WORKON_HOME=$home" >> "$GITHUB_ENV"
    echo "Using $home on a private 2 GiB tmpfs for test virtualenvs"
else
    rmdir "$home"
    echo "::notice::No executable tmpfs available. Using the default virtualenv directory."
fi
