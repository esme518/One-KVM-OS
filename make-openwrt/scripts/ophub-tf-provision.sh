# Replacement for ophub's create_new_partition(), embedded by prepare-ophub-storage.py.
create_new_partition() {
    local state="/root/.one-kvm-tf-provision"
    local rootfs="/dev/${PT_PRE}3" shared="/dev/${PT_PRE}4"
    local identity saved_identity rootfs_uuid shared_uuid filesystem uuid device label
    local root_uuid

    [[ "$(lsblk -dn -o PTTYPE "/dev/${DISK_NAME}")" == dos ]] || error_msg "Expected a DOS partition table"
    ROOTFS_MB=1024
    DISK_SECTORS="$(blockdev --getsz "/dev/${DISK_NAME}")"

    # The pinned vendor bootloader is flashed byte-for-byte, so its table still
    # declares ROOTFS1 as spanning the whole eMMC.  Rewrite only the sector count
    # of that entry: sectors 0-439 (vendor boot stub), the disk ID, the entry
    # start/type/flags and every other entry stay intact.
    if [[ "$(blockdev --getsz "/dev/${PT_PRE}2")" -gt "$((ROOTFS_MB * 2048))" ]]; then
        [[ ! -e "${state}" && ! -b "${rootfs}" && ! -b "${shared}" ]] || error_msg "Existing provisioning state or partitions; refusing to shrink"
        echo -e "${INFO} Shrinking ROOTFS1 partition entry to ${ROOTFS_MB} MB ..."
        python3 /usr/libexec/one-kvm-burn-layout "/dev/${DISK_NAME}" "/dev/${PT_PRE}2" "${ROOTFS_MB}" || error_msg "ROOTFS1 partition shrink failed"
        sync
        partprobe "/dev/${DISK_NAME}" || error_msg "ROOTFS1 partition refresh failed"
        [[ "$(blockdev --getsz "/dev/${PT_PRE}2")" -eq "$((ROOTFS_MB * 2048))" ]] || error_msg "ROOTFS1 partition size was not refreshed"
    fi

    # Read the geometry from sysfs/blockdev: the factory table marks both partitions
    # active, so the leading '*' shifts the columns of `fdisk -l` output.
    local p2_start
    p2_start="$(cat "/sys/class/block/${PT_PRE}2/start" 2>/dev/null)" || error_msg "Cannot read ROOTFS1 start sector"
    [[ "${p2_start}" =~ ^[0-9]+$ ]] || error_msg "Cannot determine ROOTFS1 start sector"
    END_P2="$((p2_start + $(blockdev --getsz "/dev/${PT_PRE}2") - 1))"
    START_P3="$(((END_P2 + 1) / 2048 + 1))"
    [[ "${DISK_SECTORS}" -ge "$(((START_P3 + ROOTFS_MB + 128) * 2048))" ]] || error_msg "Device too small for ROOTFS2 and SHARED"
    root_uuid="$(blkid -s UUID -o value "/dev/${PT_PRE}2")"
    [[ -n "${root_uuid}" ]] || error_msg "ROOTFS1 UUID is missing"
    identity="${root_uuid}:${DISK_SECTORS}:${START_P3}"

    if [[ -f "${state}" ]]; then
        read -r saved_identity rootfs_uuid shared_uuid < "${state}"
        [[ "${saved_identity}" == "${identity}" ]] || error_msg "Provisioning state belongs to a different disk or layout"
        [[ "${rootfs_uuid}" =~ ^[0-9a-f-]{36}$ && "${shared_uuid}" =~ ^[0-9a-f-]{36}$ ]] || error_msg "Invalid provisioning UUIDs"
        echo -e "${INFO} Resuming ROOTFS2/SHARED initialization."
    elif [[ -b "${rootfs}" || -b "${shared}" ]]; then
        # Existing filesystems without our transaction must never be formatted.
        [[ "$(blkid -p -s TYPE -o value "${rootfs}")" == btrfs && "$(blkid -p -s TYPE -o value "${shared}")" == ext4 ]] || error_msg "Existing ROOTFS2/SHARED filesystems do not match; refusing to format untracked partitions"
        rm -f "${todo_rootfs_resize}"
        echo -e "${TIPS} ROOTFS2 and SHARED already initialized."
        return 0
    else
        rootfs_uuid="$(cat /proc/sys/kernel/random/uuid)"
        shared_uuid="$(cat /proc/sys/kernel/random/uuid)"
        rm -f "${state}."*-ready
        # Persist ownership before creating either partition. Never source this file.
        (umask 077; printf '%s %s %s\n' "${identity}" "${rootfs_uuid}" "${shared_uuid}" > "${state}.tmp") || error_msg "Cannot record provisioning state"
        mv -f "${state}.tmp" "${state}" || error_msg "Cannot persist provisioning state"
        sync
    fi

    # libparted may replace the DOS disk ID; keep it so systems still booting
    # with a legacy root=PARTUUID reference are unaffected by provisioning.
    DISK_ID_BACKUP="$(mktemp)" || error_msg "Cannot save disk ID"
    dd if="/dev/${DISK_NAME}" of="${DISK_ID_BACKUP}" bs=1 skip=440 count=4 2>/dev/null || error_msg "Cannot read disk ID"
    [[ "$(wc -c < "${DISK_ID_BACKUP}")" -eq 4 ]] || error_msg "Incomplete disk ID backup"
    restore_disk_id() {
        dd if="${DISK_ID_BACKUP}" of="/dev/${DISK_NAME}" bs=1 seek=440 count=4 conv=notrunc 2>/dev/null || error_msg "Cannot restore disk ID"
        sync
    }
    trap 'restore_disk_id; rm -f "${DISK_ID_BACKUP}"' EXIT

    if [[ ! -b "${rootfs}" ]]; then
        parted -s "/dev/${DISK_NAME}" mkpart primary btrfs "${START_P3}MiB" "$((START_P3 + ROOTFS_MB))MiB" || error_msg "ROOTFS2 partition creation failed"
    fi
    [[ "$(lsblk -dn -o START "${rootfs}")" -eq "$((START_P3 * 2048))" && "$(blockdev --getsz "${rootfs}")" -eq "$((ROOTFS_MB * 2048))" ]] || error_msg "ROOTFS2 geometry differs from provisioning state"
    if [[ ! -b "${shared}" ]]; then
        parted -s "/dev/${DISK_NAME}" mkpart primary ext4 "$((START_P3 + ROOTFS_MB))MiB" 100% || error_msg "SHARED partition creation failed"
    fi
    [[ "$(lsblk -dn -o START "${shared}")" -eq "$(((START_P3 + ROOTFS_MB) * 2048))" ]] || error_msg "SHARED geometry differs from provisioning state"
    restore_disk_id

    for device in "${rootfs}" "${shared}"; do
        filesystem=btrfs; uuid="${rootfs_uuid}"; label="${LB_PRE}ROOTFS2"
        [[ "${device}" != "${shared}" ]] || { filesystem=ext4; uuid="${shared_uuid}"; label="${LB_PRE}SHARED"; }
        local ready="${state}.${device##*/}-ready"
        local mountpoint="/mnt/${device##*/}"
        mkdir -p "${mountpoint}"
        if [[ "$(blkid -p -s TYPE -o value "${device}")" == "${filesystem}" && "$(blkid -p -s UUID -o value "${device}")" == "${uuid}" ]]; then
            # A completed filesystem may have survived a power loss before its checkpoint.
            if awk -v device="${device}" -v path="${mountpoint}" '$1 == device && $2 == path { found=1 } END { exit !found }' /proc/mounts ||
                mount -t "${filesystem}" -o noatime "${device}" "${mountpoint}"; then
                touch "${ready}" || error_msg "Cannot checkpoint ${device} initialization"
                sync
                continue
            fi
        fi
        [[ ! -f "${ready}" ]] || error_msg "Previously initialized filesystem on ${device} has changed; refusing to format"
        # These partitions did not exist when we recorded ownership. Their sectors
        # may still contain old signatures left behind by reflashing a shorter image.
        grep -q "^${device} " /proc/mounts && error_msg "${device} is mounted; refusing to format"
        echo -e "${INFO} Formatting ${device} as ${filesystem}..."
        if [[ "${filesystem}" == btrfs ]]; then
            mkfs.btrfs -f -U "${uuid}" -L "${label}" -m single "${device}" || error_msg "ROOTFS2 formatting failed"
        else
            # Avoid zeroing all inode tables and journal blocks on slow TF cards.
            mkfs.ext4 -F -q -m 0 -E lazy_itable_init=1,lazy_journal_init=1 -U "${uuid}" -L "${label}" "${device}" || error_msg "SHARED formatting failed"
        fi
        if ! awk -v device="${device}" -v path="${mountpoint}" '$1 == device && $2 == path { found=1 } END { exit !found }' /proc/mounts; then
            if [[ "${filesystem}" == btrfs ]]; then
                mount -t btrfs -o compress=zstd:6 "${device}" "${mountpoint}" || error_msg "ROOTFS2 mount failed"
            else
                mount -t ext4 -o noatime "${device}" "${mountpoint}" || error_msg "SHARED mount failed"
            fi
        fi
        touch "${ready}" || error_msg "Cannot checkpoint ${device} initialization"
        sync
    done

    sync
    rm -f "${todo_rootfs_resize}" "${state}" "${state}."*-ready
    sync
    echo -e "${SUCCESS} ROOTFS2 and SHARED initialized successfully."
}
