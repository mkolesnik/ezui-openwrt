#!/bin/sh
# Offline live installer for the pre-baked EZUI OpenWrt images.
# Runs from a live Linux system (SystemRescue 13+ recommended) as root.
set -eu
export LC_ALL=C
if ! (set -o pipefail) 2>/dev/null; then
    printf 'error: shell does not support pipefail; use bash or dash on SystemRescue 13+\n' >&2
    exit 1
fi
set -o pipefail

usage() {
    printf '%s\n' \
        'Usage: sh install_live.sh [--bios | --uefi] [--disk /dev/sdX]' \
        '' \
        'Flash a pre-baked EZUI OpenWrt x86_64 image onto a whole disk.' \
        '' \
        'Options:' \
        '  --bios         Use the BIOS image (default when /sys/firmware/efi is absent)' \
        '  --uefi         Use the UEFI image (default when /sys/firmware/efi exists)' \
        '  --disk DEVICE  Select a target disk directly instead of prompting' \
        '  -h, --help     Show this help' \
        '' \
        'The installer verifies sha256sums and gzip integrity, lists available physical' \
        'disks, refuses mounted, swap, held, or read-only targets, requires explicit' \
        'confirmation, grows the root partition and filesystem to the end of the disk,' \
        'and prompts to reboot.'
}

fail() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

MODE=
TARGET_ARG=
TARGET_SET=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --bios)
            if [ -n "$MODE" ] && [ "$MODE" != "bios" ]; then
                fail "--bios and --uefi cannot be used together"
            fi
            MODE=bios
            ;;
        --uefi)
            if [ -n "$MODE" ] && [ "$MODE" != "uefi" ]; then
                fail "--bios and --uefi cannot be used together"
            fi
            MODE=uefi
            ;;
        --disk)
            [ "$#" -ge 2 ] || fail "--disk requires a device path"
            TARGET_ARG=$2
            TARGET_SET=1
            shift
            ;;
        --disk=*)
            TARGET_ARG=${1#--disk=}
            TARGET_SET=1
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            printf 'error: unknown option: %s\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

case "$0" in
    */*)
        script_dir=${0%/*}
        [ -n "$script_dir" ] || script_dir=/
        ;;
    *) script_dir=. ;;
esac
SCRIPT_DIR=$(CDPATH= cd "$script_dir" && pwd -P) || fail "cannot locate installer directory"
LIVE_SCRIPT_DIR=$SCRIPT_DIR
export LIVE_SCRIPT_DIR

for tool in awk dd e2fsck gzip id lsblk partprobe resize2fs sfdisk sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || fail "missing required tool: $tool"
done
SETTLE=
if command -v udevadm >/dev/null 2>&1; then
    SETTLE=udevadm
elif command -v mdev >/dev/null 2>&1; then
    SETTLE=mdev
else
    fail "missing required tool: udevadm (or mdev)"
fi
DD_PROGRESS=
case "$(dd --help 2>&1)" in
    *progress*) DD_PROGRESS=status=progress ;;
esac
[ "$(id -u)" -eq 0 ] || fail "run as root (the live installer needs raw disk access)"

if [ -z "$MODE" ]; then
    if [ -d /sys/firmware/efi ]; then
        MODE=uefi
        MODE_SOURCE="auto-detected"
    else
        MODE=bios
        MODE_SOURCE="auto-detected"
    fi
else
    MODE_SOURCE="selected"
fi
if [ "$MODE" = "uefi" ]; then
    MODE_LABEL="UEFI"
else
    MODE_LABEL="BIOS"
fi

SUMS="$SCRIPT_DIR/sha256sums"
[ -f "$SUMS" ] || fail "missing sha256sums next to installer"
if ! manifest_entry=$(awk -v mode="$MODE" '
    BEGIN { bad = 0; count = 0 }
    {
        if (NF != 2 || length($1) != 64 || $1 !~ /^[0-9a-f]+$/) {
            bad = 1
            next
        }
        name = $2
        if (name !~ /^\*[A-Za-z0-9._-]+$/) {
            bad = 1
            next
        }
        sub(/^\*/, "", name)
        if (name ~ /\.\./ || name == "") {
            bad = 1
            next
        }
        if (name ~ ("-" mode "\\.img\\.gz$")) {
            count++
            chosen = name
            hash = $1
        }
    }
    END {
        if (bad || count != 1) {
            exit 1
        }
        print hash " " chosen
    }
' "$SUMS"); then
    fail "sha256sums does not contain exactly one $MODE_LABEL image"
fi
set -- $manifest_entry
EXPECTED_HASH=$1
IMAGE_NAME=$2
IMAGE="$SCRIPT_DIR/$IMAGE_NAME"
[ -f "$IMAGE" ] || fail "missing image next to installer: $IMAGE_NAME"

printf 'Verifying %s (%s firmware, %s)...\n' "$IMAGE_NAME" "$MODE_LABEL" "$MODE_SOURCE"
if ! image_hash_line=$(sha256sum "$IMAGE"); then
    fail "cannot read image: $IMAGE_NAME"
fi
ACTUAL_HASH=${image_hash_line%% *}
[ "$ACTUAL_HASH" = "$EXPECTED_HASH" ] || fail "checksum mismatch for $IMAGE_NAME"
if ! gzip -t "$IMAGE"; then
    fail "gzip integrity check failed for $IMAGE_NAME"
fi
IMAGE_BYTES=
if gzip_listing=$(gzip -l "$IMAGE" 2>/dev/null); then
    IMAGE_BYTES=$(printf '%s\n' "$gzip_listing" | awk 'NR == 2 { print $2 }')
fi
case "$IMAGE_BYTES" in
    '' | *[!0-9]*)
        if ! IMAGE_BYTES=$(tail -c 4 "$IMAGE" | od -An -tu4 | awk '{ print $1 }'); then
            if ! IMAGE_BYTES=$(gzip -dc "$IMAGE" | wc -c | awk '{ print $1 }'); then
                fail "cannot determine uncompressed image size"
            fi
        fi
        ;;
esac
case "$IMAGE_BYTES" in
    '' | *[!0-9]*) fail "cannot determine uncompressed image size" ;;
esac
[ "$IMAGE_BYTES" -gt 0 ] || fail "image is empty: $IMAGE_NAME"

discover_disks() {
    if ! raw=$(lsblk -P -b -o NAME,KNAME,PATH,TYPE,SIZE,TRAN,MODEL,MOUNTPOINTS,RO,PKNAME,LABEL,UUID,LOG-SEC,MAJ:MIN); then
        fail "lsblk failed"
    fi
    if ! table=$(printf '%s\n' "$raw" | awk '
        function trim(s) {
            sub(/^[ \t]+/, "", s)
            sub(/[ \t]+$/, "", s)
            return s
        }
        function mount_under(path, prefix) {
            if (prefix == "") {
                return 0
            }
            if (prefix == "/") {
                return 1
            }
            if (path == prefix) {
                return 1
            }
            return length(path) > length(prefix) && substr(path, 1, length(prefix)) == prefix && substr(path, length(prefix) + 1, 1) == "/"
        }
        function hex_value(h,   i, c, v, digits) {
            digits = "0123456789abcdef"
            v = 0
            for (i = 1; i <= 2; i++) {
                c = tolower(substr(h, i, 1))
                v = v * 16 + index(digits, c) - 1
            }
            return v
        }
        function unescape(s,   out, code) {
            out = ""
            while (match(s, /\\x[0-9a-fA-F][0-9a-fA-F]/)) {
                code = hex_value(substr(s, RSTART + 2, 2))
                out = out substr(s, 1, RSTART - 1)
                if (code >= 32 && code != 127) {
                    out = out sprintf("%c", code)
                } else {
                    out = out "?"
                }
                s = substr(s, RSTART + 4)
            }
            return out s
        }
        function split_mps(s, out,   raw, n, i) {
            if (s == "") {
                return 0
            }
            n = split(s, raw, /\\x0[aA]/)
            for (i = 1; i <= n; i++) {
                out[i] = unescape(raw[i])
            }
            return n
        }
        function parse_cmdline(line,   n, parts, i, token, eq, key, value) {
            n = split(line, parts, /[ \t]+/)
            for (i = 1; i <= n; i++) {
                token = parts[i]
                eq = index(token, "=")
                if (eq <= 0) {
                    continue
                }
                key = substr(token, 1, eq - 1)
                value = substr(token, eq + 1)
                if (value == "") {
                    continue
                }
                if (key == "archisolabel" || key == "img_label") {
                    live_labels[value] = 1
                } else if (key == "archisodevice" || key == "img_dev") {
                    if (value ~ /^\/dev\/disk\/by-label\//) {
                        live_labels[substr(value, length("/dev/disk/by-label/") + 1)] = 1
                    } else if (value ~ /^\/dev\/disk\/by-uuid\//) {
                        live_uuids[substr(value, length("/dev/disk/by-uuid/") + 1)] = 1
                    } else if (value ~ /^LABEL=/) {
                        live_labels[substr(value, 7)] = 1
                    } else if (value ~ /^UUID=/) {
                        live_uuids[substr(value, 6)] = 1
                    } else if (value ~ /^\/dev\//) {
                        live_paths[value] = 1
                    }
                }
            }
        }
        function top_disk(x,   cur, p, steps) {
            cur = x
            steps = 0
            while (steps++ < 64) {
                p = parent[cur]
                if (p == "" || !(p in typ)) {
                    return cur
                }
                cur = p
            }
            return cur
        }
        function is_descendant(x, disk,   p, steps) {
            p = x
            steps = 0
            while (p != "" && steps++ < 64) {
                if (p == disk) {
                    return 1
                }
                p = parent[p]
            }
            return 0
        }
        function human_size(n,   v, u) {
            if (n >= 1099511627776) {
                v = n / 1099511627776
                u = "TiB"
            } else if (n >= 1073741824) {
                v = n / 1073741824
                u = "GiB"
            } else if (n >= 1048576) {
                v = n / 1048576
                u = "MiB"
            } else {
                v = n / 1024
                u = "KiB"
            }
            return sprintf("%.1f %s", v, u)
        }
        BEGIN {
            count = 0
            script_dir = ENVIRON["LIVE_SCRIPT_DIR"]
            if ((getline cmdline < "/proc/cmdline") > 0) {
                parse_cmdline(cmdline)
                close("/proc/cmdline")
            }
        }
        {
            for (i in val) {
                delete val[i]
            }
            n = split($0, parts, "\"")
            for (i = 2; i <= n; i += 2) {
                k = parts[i - 1]
                sub(/^[ \t]+/, "", k)
                sub(/=$/, "", k)
                val[k] = parts[i]
            }
            key = val["KNAME"]
            if (key == "") {
                key = val["NAME"]
            }
            if (key == "") {
                next
            }
            order[++count] = key
            typ[key] = val["TYPE"]
            path[key] = unescape(val["PATH"])
            size_str[key] = val["SIZE"]
            size_num[key] = val["SIZE"] + 0
            tran[key] = unescape(val["TRAN"])
            model[key] = unescape(val["MODEL"])
            mps_raw[key] = val["MOUNTPOINTS"]
            ro[key] = tolower(val["RO"])
            logsec[key] = val["LOG-SEC"]
            label[key] = unescape(val["LABEL"])
            uuid[key] = unescape(val["UUID"])
            majmin[key] = val["MAJ:MIN"]
            if (val["PKNAME"] != "") {
                parent[key] = val["PKNAME"]
            }
        }
        END {
            for (i = 1; i <= count; i++) {
                key = order[i]
                if ((label[key] != "" && (label[key] in live_labels)) || (uuid[key] != "" && (uuid[key] in live_uuids)) || (path[key] in live_paths) || (("/dev/" key) in live_paths)) {
                    live[top_disk(key)] = 1
                }
                if (mps_raw[key] == "") {
                    continue
                }
                mn = split_mps(mps_raw[key], mounts)
                for (j = 1; j <= mn; j++) {
                    mp = mounts[j]
                    if (mp == "") {
                        continue
                    }
                    live_hit = (mp == "/" || mount_under(script_dir, mp))
                    if (!live_hit && (mount_under(mp, "/run/initramfs/live") || mount_under(mp, "/run/live/medium") || mount_under(mp, "/lib/live/mount/medium") || mount_under(mp, "/run/archiso/bootmnt") || mount_under(mp, "/cdrom") || mount_under(mp, "/run/casper/cdrom") || mount_under(mp, "/mnt/live"))) {
                        live_hit = 1
                    }
                    if (live_hit) {
                        live[top_disk(key)] = 1
                    }
                }
            }
            for (i = 1; i <= count; i++) {
                key = order[i]
                if (typ[key] != "disk") {
                    continue
                }
                if (key ~ /^(loop|ram|sr|zram|fd)[0-9]/) {
                    continue
                }
                if (key in live) {
                    continue
                }
                reason = ""
                if (ro[key] == "1" || ro[key] == "true") {
                    reason = "read-only"
                }
                if (reason == "" && logsec[key] != "" && logsec[key] != "512") {
                    reason = "unsupported logical sector size " logsec[key]
                }
                children = ""
                for (j = 1; j <= count; j++) {
                    c = order[j]
                    if (!is_descendant(c, key)) {
                        continue
                    }
                    if (children == "") {
                        children = c
                    } else {
                        children = children " " c
                    }
                    if (reason == "" && c != key && typ[c] != "part") {
                        reason = "held by " typ[c]
                    }
                    if (reason == "" && mps_raw[c] != "") {
                        cm = split_mps(mps_raw[c], cmounts)
                        swap = 0
                        first = ""
                        for (k = 1; k <= cm; k++) {
                            if (cmounts[k] == "[SWAP]") {
                                swap = 1
                            } else if (first == "" && cmounts[k] != "") {
                                first = cmounts[k]
                            }
                        }
                        if (swap) {
                            reason = "active swap"
                        } else if (first != "") {
                            reason = "mounted at " first
                        }
                    }
                }
                p = path[key]
                if (p == "") {
                    p = "/dev/" key
                }
                tr = trim(tran[key])
                if (tr == "") {
                    tr = "-"
                }
                mo = trim(model[key])
                if (mo == "") {
                    mo = "-"
                }
                if (size_str[key] == "") {
                    size_str[key] = "0"
                }
                if (reason == "") {
                    reason = "-"
                }
                mm = majmin[key]
                if (mm == "") {
                    mm = "-"
                }
                print key "\t" p "\t" mm "\t" size_str[key] "\t" human_size(size_num[key]) "\t" tr "\t" mo "\t" reason "\t" children
            }
        }
    '); then
        fail "cannot parse disk inventory"
    fi
    result=""
    while IFS='	' read -r key path majmin bytes human transport model reason children; do
        [ -n "$path" ] || continue
        if [ -z "$majmin" ] || [ "$majmin" = "-" ]; then
            majmin="-"
            reason="missing device identity"
        elif [ -z "$reason" ]; then
            reason="unknown target state"
        elif [ "$reason" = "-" ]; then
            if held=$(holder_of $children); then
                reason="held by $held"
            fi
        fi
        result="${result}${key}	${path}	${majmin}	${bytes}	${human}	${transport}	${model}	${reason}	${children}
"
    done <<EOF
$table
EOF
    DISK_TABLE=$result
}

holder_of() {
    for name in "$@"; do
        case "$name" in
            *[!A-Za-z0-9_-]*) continue ;;
        esac
        dir="/sys/class/block/$name/holders"
        [ -d "$dir" ] || continue
        for entry in "$dir"/*; do
            if [ -e "$entry" ] || [ -L "$entry" ]; then
                printf '%s\n' "${entry##*/}"
                return 0
            fi
        done
    done
    return 1
}

SELECTED_PATH=
SELECTED_MAJMIN=
SELECTED_BYTES=
SELECTED_HUMAN=
SELECTED_TRANSPORT=
SELECTED_MODEL=
SELECTED_REASON=

check_target_size() {
    case "$SELECTED_BYTES" in
        '' | *[!0-9]*) fail "cannot determine size of $SELECTED_PATH" ;;
    esac
    if ! awk -v have="$SELECTED_BYTES" -v need="$IMAGE_BYTES" 'BEGIN { exit !(have >= need) }'; then
        fail "target $SELECTED_PATH is too small for image ($SELECTED_HUMAN; needs $IMAGE_BYTES bytes)"
    fi
}

choose_available() {
    wanted=$1
    idx=0
    while IFS='	' read -r r_key r_path r_majmin r_bytes r_human r_transport r_model r_reason r_children; do
        [ -n "$r_path" ] || continue
        [ "$r_reason" = "-" ] || continue
        idx=$((idx + 1))
        if [ "$idx" -eq "$wanted" ]; then
            SELECTED_PATH=$r_path
            SELECTED_MAJMIN=$r_majmin
            if [ "$r_majmin" = "-" ]; then
                SELECTED_MAJMIN=
            fi
            SELECTED_BYTES=$r_bytes
            SELECTED_HUMAN=$r_human
            SELECTED_TRANSPORT=$r_transport
            SELECTED_MODEL=$r_model
            SELECTED_REASON=
            return 0
        fi
    done <<EOF
$DISK_TABLE
EOF
    return 1
}

find_target() {
    wanted=$1
    found=0
    while IFS='	' read -r r_key r_path r_majmin r_bytes r_human r_transport r_model r_reason r_children; do
        [ -n "$r_path" ] || continue
        if [ "$r_path" = "$wanted" ] || [ "$wanted" = "/dev/$r_key" ]; then
            found=1
            SELECTED_PATH=$r_path
            SELECTED_MAJMIN=$r_majmin
            if [ "$r_majmin" = "-" ]; then
                SELECTED_MAJMIN=
            fi
            SELECTED_BYTES=$r_bytes
            SELECTED_HUMAN=$r_human
            SELECTED_TRANSPORT=$r_transport
            SELECTED_MODEL=$r_model
            case "$r_reason" in
                -) SELECTED_REASON= ;;
                "") SELECTED_REASON="unknown target state" ;;
                *) SELECTED_REASON=$r_reason ;;
            esac
            break
        fi
    done <<EOF
$DISK_TABLE
EOF
    [ "$found" -eq 1 ]
}

discover_disks
if [ "$TARGET_SET" -eq 1 ]; then
    [ -n "$TARGET_ARG" ] || fail "--disk requires a device path"
    case "$TARGET_ARG" in
        /dev/*) ;;
        *) fail "target must be a /dev block device: $TARGET_ARG" ;;
    esac
    find_target "$TARGET_ARG" || fail "target is not an available whole physical disk (live media, loop, RAM, optical, and partitions are excluded): $TARGET_ARG"
    [ -z "$SELECTED_REASON" ] || fail "refusing $SELECTED_PATH: $SELECTED_REASON"
else
    available_count=0
    unavailable_lines=""
    while IFS='	' read -r r_key r_path r_majmin r_bytes r_human r_transport r_model r_reason r_children; do
        [ -n "$r_path" ] || continue
        if [ "$r_reason" = "-" ]; then
            available_count=$((available_count + 1))
        else
            unavailable_lines="${unavailable_lines}  ${r_path} (${r_human} ${r_transport} ${r_model}): ${r_reason}
"
        fi
    done <<EOF
$DISK_TABLE
EOF
    printf '\n'
    if [ "$available_count" -gt 0 ]; then
        printf 'Available target disks:\n'
        idx=0
        while IFS='	' read -r r_key r_path r_majmin r_bytes r_human r_transport r_model r_reason r_children; do
            [ -n "$r_path" ] || continue
            [ "$r_reason" = "-" ] || continue
            idx=$((idx + 1))
            printf '  %d) %-12s %10s  %-5s  %s\n' "$idx" "$r_path" "$r_human" "$r_transport" "$r_model"
        done <<EOF
$DISK_TABLE
EOF
    fi
    if [ -n "$unavailable_lines" ]; then
        printf 'Not available:\n%s' "$unavailable_lines"
    fi
    [ "$available_count" -gt 0 ] || fail "no usable target disks found"
    while :; do
        printf 'Select target disk [1-%d] (q to quit): ' "$available_count"
        if ! IFS= read -r choice; then
            fail "cancelled"
        fi
        case "$choice" in
            q | Q) fail "cancelled" ;;
            '' | *[!0-9]*)
                printf 'Enter a number from 1 to %d.\n' "$available_count" >&2
                ;;
            *)
                if [ "$choice" -ge 1 ] && [ "$choice" -le "$available_count" ]; then
                    break
                fi
                printf 'Enter a number from 1 to %d.\n' "$available_count" >&2
                ;;
        esac
    done
    choose_available "$choice" || fail "invalid selection"
fi

[ -b "$SELECTED_PATH" ] || fail "target is not a block device: $SELECTED_PATH"
[ -n "$SELECTED_MAJMIN" ] || fail "cannot determine target identity: $SELECTED_PATH"
check_target_size

printf '\nTarget: %s (%s, %s, %s)\n' "$SELECTED_PATH" "$SELECTED_HUMAN" "$SELECTED_TRANSPORT" "$SELECTED_MODEL"
printf 'Image:  %s (%s firmware, %s)\n' "$IMAGE_NAME" "$MODE_LABEL" "$MODE_SOURCE"
printf 'All data on %s will be destroyed.\n' "$SELECTED_PATH"
printf 'Type ERASE to continue: '
if ! IFS= read -r confirmation; then
    fail "cancelled"
fi
[ "$confirmation" = "ERASE" ] || fail "aborted; nothing was written"

EXPECTED_MAJMIN=$SELECTED_MAJMIN
EXPECTED_BYTES=$SELECTED_BYTES
EXPECTED_TRANSPORT=$SELECTED_TRANSPORT
EXPECTED_MODEL=$SELECTED_MODEL
discover_disks
find_target "$SELECTED_PATH" || fail "target disappeared before writing: $SELECTED_PATH"
[ -z "$SELECTED_REASON" ] || fail "refusing $SELECTED_PATH: $SELECTED_REASON"
[ "$SELECTED_MAJMIN" = "$EXPECTED_MAJMIN" ] || fail "target identity changed before writing: $SELECTED_PATH"
[ "$SELECTED_BYTES" = "$EXPECTED_BYTES" ] || fail "target size changed before writing: $SELECTED_PATH"
if [ "$SELECTED_TRANSPORT" != "$EXPECTED_TRANSPORT" ] || [ "$SELECTED_MODEL" != "$EXPECTED_MODEL" ]; then
    fail "target identity changed before writing: $SELECTED_PATH"
fi
[ -b "$SELECTED_PATH" ] || fail "target is not a block device: $SELECTED_PATH"
check_target_size

printf 'Writing %s to %s...\n' "$IMAGE_NAME" "$SELECTED_PATH"
if ! gzip -dc "$IMAGE" | dd of="$SELECTED_PATH" bs=4M conv=fsync $DD_PROGRESS; then
    fail "failed to write image to $SELECTED_PATH"
fi

if ! partition_dump=$(sfdisk -d "$SELECTED_PATH"); then
    fail "failed to read partition table on $SELECTED_PATH"
fi
if ! root_info=$(printf '%s\n' "$partition_dump" | awk -v capacity="$SELECTED_BYTES" '
    function trim(s) {
        sub(/^[ \t]+/, "", s)
        sub(/[ \t]+$/, "", s)
        return s
    }
    BEGIN {
        label = ""
        sector_size = ""
        count = 0
        bad = 0
        root_idx = 0
        root_size = -1
        capacity_sectors = int(capacity / 512)
    }
    {
        line = trim($0)
        if (line == "") {
            next
        }
        if (line ~ /^label:/) {
            label = trim(substr(line, index(line, ":") + 1))
            next
        }
        if (line ~ /^sector-size:/) {
            sector_size = trim(substr(line, index(line, ":") + 1))
            next
        }
        if (line !~ /^\//) {
            next
        }
        colon = index(line, ":")
        if (colon <= 0) {
            bad = 1
            next
        }
        node = trim(substr(line, 1, colon - 1))
        if (node !~ /^\/dev\/.+/ || node !~ /[0-9]+$/) {
            bad = 1
            next
        }
        match(node, /[0-9]+$/)
        idx = substr(node, RSTART, RLENGTH) + 0
        if (idx <= 0 || idx in seen_idx) {
            bad = 1
            next
        }
        seen_idx[idx] = 1
        body = substr(line, colon + 1)
        nf = split(body, fields, ",")
        start = ""
        size = ""
        ptype = ""
        for (i = 1; i <= nf; i++) {
            field = trim(fields[i])
            eq = index(field, "=")
            if (eq <= 0) {
                continue
            }
            name = trim(substr(field, 1, eq - 1))
            value = trim(substr(field, eq + 1))
            if (name == "start") {
                start = value
            } else if (name == "size") {
                size = value
            } else if (name == "type" || name == "Id") {
                ptype = value
            }
        }
        gsub(/^"|"$/, "", ptype)
        if (start !~ /^[0-9]+$/ || size !~ /^[0-9]+$/ || start + 0 <= 0 || size + 0 <= 0) {
            bad = 1
            next
        }
        count++
        pidx[count] = idx
        pstart[idx] = start + 0
        psize[idx] = size + 0
        ptype_l = tolower(ptype)
        pnode[idx] = node
        if (ptype_l == "83" || ptype_l == "linux" || ptype_l == "0fc63daf-8483-4772-8e79-3d69d8477de4") {
            if (psize[idx] > root_size || (psize[idx] == root_size && idx > root_idx)) {
                root_idx = idx
                root_size = psize[idx]
            }
        }
    }
    END {
        if (bad || count == 0 || (label != "dos" && label != "gpt")) {
            exit 1
        }
        if (sector_size != "" && sector_size != "512") {
            exit 1
        }
        if (root_idx == 0 || capacity_sectors <= 0) {
            exit 1
        }
        max_end = 0
        max_start = -1
        root_end = 0
        for (i = 1; i <= count; i++) {
            idx = pidx[i]
            s = pstart[idx]
            e = s + psize[idx]
            if (e > max_end) {
                max_end = e
            }
            if (s > max_start) {
                max_start = s
                last_idx = idx
            }
            if (idx == root_idx) {
                root_end = e
            }
        }
        for (i = 1; i <= count; i++) {
            for (j = i + 1; j <= count; j++) {
                ai = pidx[i]
                aj = pidx[j]
                a1 = pstart[ai]
                a2 = a1 + psize[ai]
                b1 = pstart[aj]
                b2 = b1 + psize[aj]
                if (a1 < b2 && b1 < a2) {
                    exit 1
                }
            }
        }
        if (last_idx != root_idx || root_end != max_end || max_end > capacity_sectors) {
            exit 1
        }
        print root_idx " " pnode[root_idx]
    }
'); then
    fail "invalid or unsupported partition table on $SELECTED_PATH"
fi
set -- $root_info
ROOT_INDEX=$1
ROOT_NODE=$2
case "$ROOT_INDEX" in
    '' | *[!0-9]*) fail "invalid root partition index" ;;
esac
[ -n "$ROOT_NODE" ] || fail "invalid root partition device"

printf 'Growing root partition %s (%s)...\n' "$ROOT_INDEX" "$ROOT_NODE"
if ! printf ',+\n' | sfdisk -N "$ROOT_INDEX" "$SELECTED_PATH" >/dev/null; then
    fail "failed to grow root partition on $SELECTED_PATH"
fi
if ! partprobe "$SELECTED_PATH"; then
    fail "failed to refresh partition table on $SELECTED_PATH"
fi
if [ "$SETTLE" = udevadm ]; then
    if ! udevadm settle --timeout=30; then
        fail "failed to wait for refreshed partition devices"
    fi
else
    if ! mdev -s; then
        fail "failed to refresh partition device nodes"
    fi
fi
[ -b "$ROOT_NODE" ] || fail "root partition device did not appear: $ROOT_NODE"

E2FSCK_STATUS=0
e2fsck -fy "$ROOT_NODE" || E2FSCK_STATUS=$?
if [ "$E2FSCK_STATUS" -gt 1 ]; then
    fail "filesystem check failed on $ROOT_NODE (e2fsck exit $E2FSCK_STATUS)"
fi
if ! resize2fs "$ROOT_NODE"; then
    fail "failed to grow root filesystem on $ROOT_NODE"
fi

printf '\nDone: EZUI is installed on %s.\n' "$SELECTED_PATH"
printf 'Reboot now? [y/N]: '
REBOOT_ANSWER=
IFS= read -r REBOOT_ANSWER || REBOOT_ANSWER=
case "$REBOOT_ANSWER" in
    y | Y | yes | YES)
        if command -v sync >/dev/null 2>&1; then
            sync
        fi
        if command -v reboot >/dev/null 2>&1; then
            if ! reboot; then
                fail "reboot failed; reboot the system manually"
            fi
        else
            printf 'Reboot the system now.\n'
        fi
        ;;
    *)
        printf 'Remove the installation media and reboot when ready.\n'
        ;;
esac
