#!/usr/bin/env bash
# Build the real server for Linux and test it over HTTP.
# It runs inside bubblewrap, where /data, /user, /mnt and the network are
# private and empty, so nothing on this computer is read or changed.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
flags=(-std=gnu11 -g -O1 -D_GNU_SOURCE -fno-omit-frame-pointer -I"$root/tests/backend/include" -I"$root/src" -I"$out")

sed 's/__VERSION__/vtest/g' "$root/src/ui.html" > "$out/src_ui_html"
(cd "$out" && xxd -i src_ui_html > ui.h)
for source in "$root"/src/main.c "$root"/src/CMP/*.c "$root"/src/sqlite3.c "$root"/src/miniz_tinfl.c "$root"/tests/backend/stubs.c; do
    gcc "${flags[@]}" -DPM_VERSION='"test"' -DPM_RETRY_DELAY=1 -DPM_PENDING_DELAY=4 -DPM_POWER_WAIT=2 -DPM_TEST_FAULTS -w -c "$source" -o "$out/$(basename "${source%.c}").o"
done
gcc -o "$out/pmanager" "$out"/*.o -lpthread -ldl -lm

# The older C tests of single modules.
for test in "$root"/tests/*_test.c; do
    objects=()
    for object in "$out"/*.o; do
        case "$(basename "$object")" in main.o|stubs.o) ;; *) objects+=("$object") ;; esac
    done
    name=$(basename "${test%.c}")
    gcc "${flags[@]}" -w "$test" "$out/stubs.o" "${objects[@]}" -o "$out/$name" -Wl,--unresolved-symbols=ignore-all -lpthread -ldl -lm
    "$out/$name" > "$out/$name.log" 2>&1 || { cat "$out/$name.log"; echo "FAILED: $name"; exit 1; }
    echo "ok: $name"
done

export PM_SANDBOX=1 PM_BINARY="$out/pmanager" PM_LOG="${PM_LOG:-}"
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    # A GitHub runner is thrown away afterwards and has sudo but no bubblewrap.
    sudo --preserve-env=PM_SANDBOX,PM_BINARY,PM_LOG unshare --net --mount --pid --fork --mount-proc bash -euc '
        ip link set lo up
        for dir in /data /user /mnt /system_data; do mkdir -p "$dir"; mount -t tmpfs none "$dir"; done
        python3 -B "$@"' run "$root/tests/backend/test_backend.py" "$@"
else
    bwrap --die-with-parent --unshare-net --unshare-pid --ro-bind /usr /usr --ro-bind /etc /etc \
        --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
        --proc /proc --dev /dev --tmpfs /tmp --tmpfs /data --tmpfs /user --tmpfs /mnt --tmpfs /system_data \
        --ro-bind "$out" "$out" --ro-bind "$root/tests/backend" /tests \
        python3 -B /tests/test_backend.py "$@"
fi
