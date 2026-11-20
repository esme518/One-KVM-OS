#!/usr/bin/env bash

# Generic, multi-target Linux kernel builder for the One-KVM image pipeline.
#
# It produces a reusable linux-image Debian package (bindeb-pkg), exported to
# ophub boot/DTB/modules archives by export-kernel.py. Board differences live in
# small declarative
# profile files under config/kernel/profiles/, so adding a new board never requires
# changing this script.
#
# Kernel sources are cached locally and reused across builds:
#   * release tarballs  -> ${KERNEL_CACHE}/tarballs/linux-<ver>.tar.xz
#   * optional git repo -> ${KERNEL_CACHE}/linux-stable.git (local bare mirror)
# Only a missing input is downloaded; network proxy settings are honored.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

PROFILE_DIR_DEFAULT="$REPO_ROOT/config/kernel/profiles"
KERNEL_CACHE_DEFAULT="$REPO_ROOT/work/kernel"
OUTPUT_DEFAULT="$REPO_ROOT/output/kernel"

usage() {
    cat <<EOF
Usage:
  $(basename "$0") [options] [PROFILE]

Build a kernel Debian package from a named profile (see config/kernel/profiles/).

Options:
  --profile NAME          profile name without .conf (same as positional arg)
  --list                  list available profiles and exit
  --version VER           override kernel version from the profile (e.g. 6.12.111)
  --patch-dir DIR         override profile patch directory (series applied sorted)
  --extra-patch-dir DIR   append another patch directory after the profile's one
  --config FILE           override profile kernel config file
  --arch ARCH             override ARCH (arm | arm64)
  --cross-prefix PREFIX   override CROSS_COMPILE (auto-detected when empty)
  --defconfig NAME        run $ make <defconfig> before applying CONFIG (optional)
  --localversion STR      override CONFIG_LOCALVERSION
  --deb-version STR       override KDEB_PKGVERSION
  --output-dir DIR        output directory (default: $OUTPUT_DEFAULT)
  --export-dir DIR        export the current kernel build for OpenWrt assembly
  --reference-dir DIR     board boot reference input for the export
  --cache-dir DIR         local source cache (default: $KERNEL_CACHE_DEFAULT)
  --work-dir DIR          working directory (default: cache/work/PROFILE)
  --no-config-update      skip olddefconfig after merging the configuration
  --clean                 run "make mrproper" style clean tree before configuring
  -h, --help              show this help

Environment:
  JOBS=N                 parallel make jobs (default: nproc)
  KERNEL_CACHE=DIR       alias for --cache-dir
  KERNEL_SOURCE_CACHE=DIR
  KERNEL_GIT_URL=URL     git mirror for stable/linux (only cloned when needed)
  KERNEL_TARBALL_URL=URL override download URL template (%s placeholders or -)
  http_proxy/https_proxy/all_proxy are passed through to curl/git unchanged
EOF
}

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

PROFILE=""
O_VERSION="" O_PATCH_DIR="" O_EXTRA_PATCH_DIRS=() O_CONFIG="" O_ARCH=""
O_CROSS="" O_DEFCONFIG="" O_LOCALVERSION="" O_DEB_VERSION=""
O_OUTPUT="" O_CACHE="" O_WORK="" O_EXPORT="" O_REFERENCE=""
UPDATE_CONFIG=1 WANT_CLEAN=0 REUSE_WORK=0

while (($#)); do
    case "$1" in
        --profile) PROFILE="$2"; shift 2;;
        --list) list_profiles=1; shift;;
        --version) O_VERSION="$2"; shift 2;;
        --patch-dir) O_PATCH_DIR="$2"; shift 2;;
        --extra-patch-dir) O_EXTRA_PATCH_DIRS+=("$2"); shift 2;;
        --config) O_CONFIG="$2"; shift 2;;
        --arch) O_ARCH="$2"; shift 2;;
        --cross-prefix) O_CROSS="$2"; shift 2;;
        --defconfig) O_DEFCONFIG="$2"; shift 2;;
        --localversion) O_LOCALVERSION="$2"; shift 2;;
        --deb-version) O_DEB_VERSION="$2"; shift 2;;
        --output-dir) O_OUTPUT="$2"; shift 2;;
        --export-dir) O_EXPORT="$2"; shift 2;;
        --reference-dir) O_REFERENCE="$2"; shift 2;;
        --cache-dir) O_CACHE="$2"; shift 2;;
        --work-dir) O_WORK="$2"; shift 2;;
        --no-config-update) UPDATE_CONFIG=0; shift;;
        --clean) WANT_CLEAN=1; shift;;
        -h|--help) usage; exit 0;;
        -*) echo "unknown option: $1" >&2; usage >&2; exit 2;;
        *)
            [[ -z "$PROFILE" ]] || { echo "unexpected argument: $1" >&2; exit 2; }
            PROFILE="$1"; shift;;
    esac
done

PROFILE_DIR="$PROFILE_DIR_DEFAULT"

if [[ "${list_profiles:-0}" == 1 ]]; then
    echo "Available kernel profiles ($PROFILE_DIR):"
    for f in "$PROFILE_DIR"/*.conf; do
        [[ -e "$f" ]] || continue
        name="$(basename "$f" .conf)"
        ver="$(grep -E '^KERNEL_VERSION=' "$f" | head -1 | cut -d= -f2- || true)"
        printf '  %-28s %s\n' "$name" "${ver:-?}"
    done
    exit 0
fi

# ---------------------------------------------------------------------------
# Resolve profile settings
# ---------------------------------------------------------------------------

[[ -n "$PROFILE" ]] || { usage >&2; echo "error: profile name is required (try --list)" >&2; exit 2; }
profile_file="$PROFILE_DIR/$PROFILE.conf"
[[ -f "$profile_file" ]] || { echo "profile not found: $profile_file" >&2; exit 2; }

# Profile variables (all KEY="value" shell assignments)
KERNEL_VERSION=""; ARCH=""; CROSS_COMPILE=""; DEFCONFIG=""; LOCALVERSION=""
KERNEL_CONFIG=""; PATCH_DIRS=(); KDEB_PKGVERSION=""; SOURCE_MODE=""; BUNDLED_SUNXI_INPUTS=0; KERNEL_SOURCE_TARBALL=""
HID_WAKEUP_FIX="make-openwrt/patches/kernel/pikvm/1003-pikvm-hid-serialize-wakeup-with-unbind.patch"
# shellcheck disable=SC1090
source "$profile_file"

arch="${O_ARCH:-$ARCH}"
cross="${O_CROSS:-$CROSS_COMPILE}"
defconfig="${O_DEFCONFIG:-$DEFCONFIG}"
localversion="${O_LOCALVERSION:-$LOCALVERSION}"
config="${O_CONFIG:-$KERNEL_CONFIG}"
version="${O_VERSION:-$KERNEL_VERSION}"
deb_version="${O_DEB_VERSION:-$KDEB_PKGVERSION}"
source_mode="${SOURCE_MODE:-tarball}"

profile_patch_dirs=("${PATCH_DIRS[@]:-}")
# Remove empty entry produced by unset array
patch_dirs=()
for d in "${profile_patch_dirs[@]}"; do [[ -n "$d" ]] && patch_dirs+=("$d"); done
[[ -z "$O_PATCH_DIR" ]] || patch_dirs=("$O_PATCH_DIR")
for d in "${O_EXTRA_PATCH_DIRS[@]:-}"; do [[ -n "$d" ]] && patch_dirs+=("$d"); done

# Resolve profile paths relative to repository root.
if [[ -n "$config" && "${config:0:1}" != / ]]; then
    config="$REPO_ROOT/$config"
fi
for i in "${!patch_dirs[@]}"; do
    d="${patch_dirs[$i]}"
    [[ "${d:0:1}" == / ]] || d="$REPO_ROOT/$d"
    patch_dirs[$i]="$d"
done

[[ -n "$version" ]] || { echo "KERNEL_VERSION not set in profile" >&2; exit 2; }
[[ -n "$arch" ]] || { echo "ARCH not set in profile" >&2; exit 2; }

output="${O_OUTPUT:-$OUTPUT_DEFAULT}"
cache_dir="${O_CACHE:-${KERNEL_CACHE:-${KERNEL_SOURCE_CACHE:-$KERNEL_CACHE_DEFAULT}}}"
source_ref=""
[[ -n "$O_WORK" ]] || O_WORK="${KERNEL_WORK_ROOT:-$cache_dir/work}/$PROFILE"

[[ -z "$config" || -f "$config" ]] || { echo "kernel config not found: $config" >&2; exit 1; }
for d in "${patch_dirs[@]}"; do
    [[ -d "$d" ]] || { echo "patch directory not found: $d" >&2; exit 1; }
done

mkdir -p "$output"
output="$(realpath "$output")"
JOBS="${JOBS:-$(nproc)}"

# ---------------------------------------------------------------------------
# Auto-detect cross compiler prefix from ARCH when not provided
# ---------------------------------------------------------------------------

if [[ -z "$cross" ]]; then
    case "$arch" in
        arm)   cross="arm-linux-gnueabihf-";;
        arm64) cross="aarch64-linux-gnu-";;
        *)     cross="";;
    esac
fi
if [[ -n "$cross" ]] && ! command -v "${cross}gcc" >/dev/null 2>&1; then
    cat >&2 <<EOF
error: cross compiler not found: ${cross}gcc
       install it, e.g.  apt-get install gcc-${cross%-}
       (for armhf: gcc-arm-linux-gnueabihf; for arm64: gcc-aarch64-linux-gnu)
EOF
    exit 1
fi

# bindeb-pkg can finish compiling before noticing a missing debhelper. Check
# the packaging prerequisite before spending time on the kernel build.
if ! command -v dh_listpackages >/dev/null 2>&1; then
    echo 'error: debhelper is required by bindeb-pkg; install debhelper before building' >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Working directory
# ---------------------------------------------------------------------------

work="$O_WORK"
mkdir -p "$work"
work="$(realpath "$work")"
# Serialize users of the same prepared source tree.
exec {work_lock_fd}>"$work/.build.lock"
flock "$work_lock_fd"

# Log to stderr so functions that echo a return value on stdout stay clean.
log() { printf '\033[1;32m[kernel]\033[0m %s\n' "$*" >&2; }

# ---------------------------------------------------------------------------
# Obtain kernel sources (local cache first, download only when missing)
# ---------------------------------------------------------------------------

major_branch() { # 6.12.111 -> v6.x
    local v="$1" a
    a="${v%%.*}"
    echo "v${a}.x"
}

ensure_tarball() {
    local ver="$1" branch url tarball
    if [[ -n "$KERNEL_SOURCE_TARBALL" ]]; then
        tarball="$KERNEL_SOURCE_TARBALL"
        [[ "$tarball" = /* ]] || tarball="$REPO_ROOT/$tarball"
        [[ -f "$tarball" ]] || { echo "Required profile tarball missing: $tarball" >&2; return 1; }
        realpath "$tarball"
        return
    fi
    branch="$(major_branch "$ver")"
    tarball="$cache_dir/tarballs/linux-$ver.tar.xz"
    if [[ -f "$tarball" ]]; then
        log "using cached tarball: $tarball"
        echo "$tarball"; return 0
    fi
    mkdir -p "$(dirname "$tarball")"
    url="${KERNEL_TARBALL_URL_TEMPLATE:-https://cdn.kernel.org/pub/linux/kernel/$branch/linux-$ver.tar.xz}"
    # Support an explicit override per exact version
    if [[ -n "${KERNEL_TARBALL_URL:-}" && "$KERNEL_TARBALL_URL" != *"%s"* ]]; then
        url="$KERNEL_TARBALL_URL"
    elif [[ -n "${KERNEL_TARBALL_URL:-}" ]]; then
        # shellcheck disable=SC2059
        url="$(printf "$KERNEL_TARBALL_URL" "$ver")"
    fi
    log "downloading $url"
    local tmp="$tarball.part"
    curl -fL --retry 3 --retry-delay 5 -o "$tmp" "$url" || return 1
    mv "$tmp" "$tarball"
    echo "$tarball"
}

ensure_git_mirror() {
    local ver="$1" bare="$cache_dir/linux-stable.git"
    if [[ ! -d "$bare" ]]; then
        mkdir -p "$(dirname "$bare")"
        log "cloning local bare kernel mirror (one time, cached at $bare)"
        local url="${KERNEL_GIT_URL:-https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git}"
        git clone --bare "$url" "$bare"
    fi
    if ! git -C "$bare" rev-parse --verify "refs/tags/v$ver^{commit}" >/dev/null 2>&1; then
        log "fetching missing kernel tag: v$ver"
        git -C "$bare" fetch origin "refs/tags/v$ver:refs/tags/v$ver"
    fi
    source_ref="$(git -C "$bare" rev-parse --verify "refs/tags/v$ver^{commit}")"
}

extract_sources() {
    case "$source_mode" in
        git)
            git -C "$cache_dir/linux-stable.git" worktree prune
            git -C "$cache_dir/linux-stable.git" worktree add --detach "$work/src" "$source_ref"
            ;;
        tarball|"")
            log "extracting cached tarball: $source_ref"
            mkdir -p "$work/src"
            tar -xf "$source_ref" -C "$work/src"
            ;;
        *) echo "unknown SOURCE_MODE: $source_mode" >&2; exit 2;;
    esac
}

# Resolve the immutable source input before deciding whether a tree is reusable.
case "$source_mode" in
    tarball|"") source_ref="$(ensure_tarball "${version:?}")";;
    git) ensure_git_mirror "${version:?}";;
esac

if [[ "$BUNDLED_SUNXI_INPUTS" == 1 ]]; then
    [[ "$source_mode" == tarball ]] || { echo 'Bundled Sunxi inputs require a tarball source' >&2; exit 2; }
    sunxi_patches="$(python3 "$SCRIPT_DIR/prepare-sunxi-kernel.py" \
        --cache "$cache_dir/sunxi" --tarball "$source_ref")"
    patch_dirs=("$sunxi_patches" "${patch_dirs[@]}")
fi

# The Meson integration series must reproduce the maintained driver and binding.
# Otherwise a fix in vendor/kernel can silently be absent from the actual build.
meson_sync_files=()
for d in "${patch_dirs[@]}"; do
    if [[ "$(realpath "$d")" == "$REPO_ROOT/vendor/meson-codec/kernel/patches/linux-6.12" ]]; then
        meson_sync_files=(
            drivers/media/platform/amlogic/meson-venc/meson-venc.c
            drivers/media/platform/amlogic/meson-venc/meson-wave420l.h
            drivers/media/platform/amlogic/meson-venc/meson-wave420l-regs.h
            include/linux/platform_data/media/meson-codec.h
            Documentation/devicetree/bindings/media/amlogic,meson8b-hcodec.yaml
        )
    fi
done

preparation_inputs() {
    local d p
    printf '%s\n' "source=$source_mode:$source_ref" "version=${version:-}" \
        "arch=$arch" "cross=$cross" "defconfig=$defconfig" \
        "localversion=$localversion" "olddefconfig=$UPDATE_CONFIG"
    sha256sum "$SCRIPT_DIR/build-kernel.sh"
    if [[ "$BUNDLED_SUNXI_INPUTS" == 1 ]]; then
        sha256sum "$SCRIPT_DIR/prepare-sunxi-kernel.py" "$sunxi_patches/armbian-source.json"
    fi
    [[ -z "${profile_file:-}" ]] || sha256sum "$profile_file"
    [[ "$source_mode" == git ]] || sha256sum "$source_ref"
    [[ -z "$config" ]] || sha256sum "$config"
    "${cross}gcc" --version
    for d in "${patch_dirs[@]}"; do
        printf 'patch-dir=%s\n' "$d"
        while IFS= read -r -d '' p; do
            sha256sum "$p"
        done < <(find "$d" -maxdepth 1 -type f \
            \( -name '*.patch' -o -name '*.diff' \) -print0 | LC_ALL=C sort -z)
    done
    for p in "${meson_sync_files[@]}"; do
        sha256sum "$REPO_ROOT/vendor/meson-codec/kernel/$p"
    done
}
prepared_fingerprint="$(preparation_inputs | sha256sum | cut -d ' ' -f1)"

if [[ -d "$work/src" && -f "$work/.prepared" && "$WANT_CLEAN" == 0 ]] \
    && [[ "$(cat "$work/.prepared")" == "$prepared_fingerprint" ]]; then
    REUSE_WORK=1
    log "reusing prepared worktree: $work/src"
else
    log "preparation inputs changed or cache missing; rebuilding source tree"
    rm -rf "$work/src" "$work/.prepared"
    extract_sources
fi

# Locate the kernel source root inside the working tree
if [[ -f "$work/src/Makefile" ]]; then
    src="$work/src"
else
    src="$(find "$work/src" -mindepth 2 -maxdepth 2 -type f -name Makefile -printf '%h\n' -quit)"
fi
[[ -n "$src" ]] || { echo "kernel source Makefile not found under $work/src" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Apply patch series (each directory applied in sorted filename order)
# ---------------------------------------------------------------------------

apply_patch_dir() {
    local pd="$1"
    [[ -d "$pd" ]] || { echo "patch directory not found: $pd" >&2; exit 1; }
    local patches=() p
    while IFS= read -r p; do patches+=("$p"); done \
        < <(find "$pd" -maxdepth 1 -type f \( -name '*.patch' -o -name '*.diff' \) | LC_ALL=C sort)
    [[ ${#patches[@]} -gt 0 ]] || { log "patch dir empty, skipped: $pd"; return 0; }
    log "applying ${#patches[@]} patches from $pd"
    for p in "${patches[@]}"; do
        echo "  + $(basename "$p")"
        if patch -d "$src" -p1 --forward --batch < "$p"; then
            continue
        fi
        # Point releases may already contain a small upstream hunk. Treat a
        # clean reverse dry-run as idempotent, but never hide a real conflict.
        if patch -d "$src" -p1 --reverse --dry-run --batch < "$p" >/dev/null 2>&1; then
            log "already applied in source: $(basename "$p")"
            find "$src" -type f -name '*.rej' -delete
            continue
        fi
        echo "patch failed and is not already applied: $p" >&2
        return 1
    done
}
if [[ "$REUSE_WORK" == 0 ]]; then
    for d in "${patch_dirs[@]:-}"; do [[ -n "$d" ]] && apply_patch_dir "$d"; done
fi
if [[ "$BUNDLED_SUNXI_INPUTS" == 1 ]]; then
    cp "$sunxi_patches/armbian-source.json" "$src/armbian-source.json"
fi
for p in "${meson_sync_files[@]}"; do
    if ! cmp -s "$REPO_ROOT/vendor/meson-codec/kernel/$p" "$src/$p"; then
        echo "error: Meson patch series is out of sync with vendor/kernel/$p" >&2
        echo "Add the missing integration patch before building this kernel." >&2
        rm -f "$work/.prepared"
        exit 1
    fi
done
[[ ${#meson_sync_files[@]} -eq 0 ]] || log "Meson driver and DT binding match maintained vendor sources"

# The PiKVM wakeup extension must include the matching unbind lifetime fix,
# including when a cached source tree already contains the extension.
# Verify every fix hunk instead of accepting a version string or field name.
hid_wakeup_source="$src/drivers/usb/gadget/function/f_hid.c"
if grep -q 'wakeup_on_write' "$hid_wakeup_source"; then
    if ! patch -d "$src" -p1 --reverse --force --dry-run --batch \
        < "$REPO_ROOT/$HID_WAKEUP_FIX" \
        >/dev/null 2>&1; then
        echo "error: PiKVM HID remote wakeup is missing the bind/unbind lifetime fix" >&2
        echo "Include make-openwrt/patches/kernel/pikvm in PATCH_DIRS or --extra-patch-dir." >&2
        rm -f "$work/.prepared"
        exit 1
    fi
    log "PiKVM HID remote wakeup bind/unbind lifetime fix verified"
fi

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

make_args=("ARCH=$arch")
[[ -n "$cross" ]] && make_args+=("CROSS_COMPILE=$cross" "LOCALVERSION=")

if [[ "$WANT_CLEAN" == 1 ]]; then
    log "cleaning source tree (mrproper)"
    make -C "$src" "${make_args[@]}" mrproper
fi

if [[ -n "$defconfig" ]]; then
    log "defconfig: $defconfig"
    make -C "$src" "${make_args[@]}" "$defconfig"
fi

if [[ -n "$config" && "$REUSE_WORK" == 0 ]]; then
    [[ -f "$config" ]] || { echo "kernel config not found: $config" >&2; exit 1; }
    log "using config: $config"
    cp "$config" "$src/.config"
fi

if [[ -n "$localversion" ]]; then
    log "forcing CONFIG_LOCALVERSION=\"$localversion\""
    "$src/scripts/config" --file "$src/.config" --set-str LOCALVERSION "$localversion"
fi

if [[ "$UPDATE_CONFIG" == 1 ]]; then
    log "olddefconfig"
    make -C "$src" "${make_args[@]}" olddefconfig
fi
printf '%s\n' "$prepared_fingerprint" > "$work/.prepared.tmp"
mv "$work/.prepared.tmp" "$work/.prepared"

# ---------------------------------------------------------------------------
# Build Debian kernel package
# ---------------------------------------------------------------------------

if [[ -z "$deb_version" ]]; then
    # Derive a stable package version: kernel release + board/profile suffix
    suffix="${PROFILE:-custom}"
    deb_version="${version:-0}$(date +.%y%m%d).${suffix}"
fi
log "KDEB_PKGVERSION=$deb_version  (target: $arch, jobs: $JOBS)"

# When cross building, dpkg-buildpackage runs dpkg-checkbuilddeps for the
# target architecture and would demand e.g. libssl-dev:armhf even though the
# native host build tools are sufficient. Default to "-d" (skip checkbuilddeps);
# override with DPKG_FLAGS="" to restore the strict check.
DPKG_FLAGS="${DPKG_FLAGS:--d}"

touch "$work/.build-started"
if [[ -n "$KERNEL_SOURCE_TARBALL" ]]; then
    log "building Image, modules and dtbs"
    make -C "$src" "${make_args[@]}" -j"$JOBS" Image modules dtbs
fi

# dpkg-deb writes compressed members to temporary files. Keep them on the
# build filesystem unless the caller has selected a temporary directory.
package_temp="${TMPDIR:-$work/tmp}"
mkdir -p "$package_temp"
log "building Debian kernel packages (bindeb-pkg)"
TMPDIR="$package_temp" make -C "$src" "${make_args[@]}" -j"$JOBS" bindeb-pkg \
    KDEB_PKGVERSION="$deb_version" DPKG_FLAGS="$DPKG_FLAGS"

# ---------------------------------------------------------------------------
# Collect artifacts
# ---------------------------------------------------------------------------

# Collect only packages named by this build, never an older/other-board deb
# that happens to sort last in the shared output directory.
kernel_release="$(cat "$src/include/config/kernel.release")"
deb_arch="$(cat "$src/debian/arch")"
package_dir="$(dirname "$src")"
[[ -s "$src/debian/files" ]] || { echo "error: package manifest missing" >&2; exit 1; }
image_deb=""
log "artifacts from this build in $output:"
while read -r filename _; do
    [[ "$filename" == *.deb && "$filename" != */* ]] || continue
    artifact="$package_dir/$filename"
    [[ "$(dpkg-deb -f "$artifact" Version)" == "$deb_version" \
        && "$(dpkg-deb -f "$artifact" Architecture)" == "$deb_arch" ]] \
        || { echo "error: stale or mismatched package: $artifact" >&2; exit 1; }
    [[ "$package_dir" == "$output" ]] || cp "$artifact" "$output/"
    printf '  %s  %s bytes\n' "$filename" "$(stat -c %s "$artifact")" >&2
    if [[ "$(dpkg-deb -f "$artifact" Package)" == "linux-image-$kernel_release" ]]; then
        image_deb="$output/$filename"
    fi
done < "$src/debian/files"
if [[ "$package_dir" != "$output" ]]; then
    find "$package_dir" -maxdepth 1 -type f -newer "$work/.build-started" \
        \( -name '*.buildinfo' -o -name '*.changes' \) -exec cp -t "$output" {} +
fi
[[ -n "$image_deb" ]] || { echo "error: linux-image deb was not produced" >&2; exit 1; }

if [[ -n "$O_EXPORT" ]]; then
    export_args=(--board "$PROFILE" --source "$src" --deb "$image_deb" --output "$O_EXPORT")
    [[ -z "$O_REFERENCE" ]] || export_args+=(--reference-dir "$O_REFERENCE")
    python3 "$SCRIPT_DIR/export-kernel.py" "${export_args[@]}"
fi

# Machine-readable final line for callers
echo "KERNEL_DEB=$image_deb"
