#!/usr/bin/env bash
# Build against the pinned OpenWrt musl sysroot, then build its application package.
set -Eeuo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
workspace="$(realpath "${1:-$project_root/work/n1}")"
# Resolve the board from the prepared workspace before changing any build input.
mapfile -t board_settings < <(python3 - "$project_root" "$workspace" "${ONE_KVM_BOARD:-}" <<'PYBOARD'
import json, sys
from pathlib import Path
project, workspace = map(Path, sys.argv[1:3])
sys.path.insert(0, str(project / 'make-openwrt/scripts'))
from board_profiles import load_board
record = json.loads((workspace / 'prepare.json').read_text())
board = load_board(sys.argv[3] or record['board'])
if record.get('board') != board['id'] or record.get('workspace') != str(workspace):
    raise SystemExit('Build workspace identity does not match selected board')
print('\n'.join([board['id'], board['architecture'], board['openwrt_package_arch'],
                 board['rust_target'], board['openwrt_target'],
                 board.get('openwrt_build_arch', board['openwrt_package_arch']),
                 '1' if board.get('rkmpp') else '0']))
PYBOARD
)
[[ "${#board_settings[@]}" == 7 ]] || { echo 'Cannot resolve board build settings' >&2; exit 1; }
board_id="${board_settings[0]}"
board_arch="${board_settings[1]}"
package_arch="${board_settings[2]}"
rust_target="${board_settings[3]}"
openwrt_target="${board_settings[4]}"
build_arch="${board_settings[5]}"
rkmpp="${board_settings[6]}"
rust_env="${rust_target//-/_}"
rust_env_upper="${rust_env^^}"
app_input="${2:-}"
app="$workspace/build/one-kvm-source"
openwrt="$workspace/build/openwrt"
jobs="${JOBS:-4}"
make_jobs="${MAKE_JOBS:-$jobs}"
ffmpeg_lto_jobs="${FFMPEG_LTO_JOBS:-4}"
package_release="$(sed -n 's/^PKG_RELEASE:=//p' "$project_root/package/one-kvm/Makefile")"
[[ "$ffmpeg_lto_jobs" =~ ^[1-9][0-9]*$ ]] || { echo 'Invalid FFMPEG_LTO_JOBS' >&2; exit 1; }
logs="$workspace/logs"
mkdir -p "$logs"
exec 9>"$workspace/.application-build.lock"
flock -n 9 || { echo 'Application build already running' >&2; exit 1; }
status="$workspace/application-build.status"
trap 'printf "failed: line %s, exit %s\n" "$LINENO" "$?" > "$status"' ERR
trap 'one_kvm_build_result=$?; if ((one_kvm_build_result)) && [[ "$(cat "$status")" != failed:* ]]; then printf "failed: exit %s\n" "$one_kvm_build_result" > "$status"; fi' EXIT
printf 'preparing-application-source\n' > "$status"
grep -qx "CONFIG_TARGET_ARCH_PACKAGES=\"$package_arch\"" "$openwrt/.config" || {
    echo 'Configured package ABI differs from the board profile; regenerate target metadata and run configure' >&2
    exit 1
}
source_args=(--output "$app" --refresh)
if [[ -n "${ONE_KVM_SOURCE_URL:-}" ]]; then
    source_args+=(--source-url "$ONE_KVM_SOURCE_URL" --ref "${ONE_KVM_SOURCE_REF:-HEAD}")
elif [[ -n "$app_input" ]]; then
    source_args+=(--source-repo "$app_input")
elif [[ -n "${ONE_KVM_SOURCE_REF:-}" ]]; then
    source_args+=(--ref "$ONE_KVM_SOURCE_REF")
fi
python3 "$project_root/package/one-kvm/prepare-source.py" "${source_args[@]}" >"$logs/application-source.log" 2>&1
application_version="$(python3 - "$app/Cargo.toml" <<'PYVERSION'
import re, sys, tomllib
with open(sys.argv[1], 'rb') as stream:
    version = tomllib.load(stream)['package']['version']
if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?', version):
    raise SystemExit('Invalid application package version')
print(version)
PYVERSION
)"
package_apk="one-kvm-${application_version}-r${package_release}.apk"
feature_args=()
if [[ "$rkmpp" == 1 ]]; then feature_args+=(--rkmpp); fi
cargo_features="$(python3 "$project_root/make-openwrt/scripts/application_features.py" "$app/Cargo.toml" "${feature_args[@]}")"
export FORCE_UNSAFE_CONFIGURE=1
printf 'staging-locked-native-dependencies\n' > "$status"
python3 "$project_root/make-openwrt/scripts/native_dependencies.py" \
    --workspace "$workspace" --application-source "$app" >"$logs/native-dependencies.json"
native_fingerprint="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["fingerprint"])' "$workspace/native-dependencies.json")"
printf 'building-web-assets\n' > "$status"
export VITE_OPENWRT_SYSTEM=1
web_fingerprint() {
    { find "$app/web/src" "$app/web/public" -type f -print0;
      printf '%s\0' "$app/web/package.json" "$app/web/package-lock.json" \
          "$app/web/vite.config.ts" "$app/web/tsconfig.json" \
          "$app/web/tsconfig.app.json" "$app/web/tsconfig.node.json"; } |
        LC_ALL=C sort -z | xargs -0 sha256sum | { cat; printf 'VITE_OPENWRT_SYSTEM=%s\n' "$VITE_OPENWRT_SYSTEM"; } | sha256sum | cut -d' ' -f1
}
web_hash="$(web_fingerprint)"
if [[ ! -f "$app/web/dist/index.html" || ! -f "$workspace/web-build.sha256" ]] || \
    [[ "$(cat "$workspace/web-build.sha256")" != "$web_hash" ]]; then
    npm ci --no-audit --no-fund --prefix "$app/web" >"$logs/one-kvm-web.log" 2>&1
    npm run build --prefix "$app/web" >>"$logs/one-kvm-web.log" 2>&1
    printf '%s\n' "$web_hash" > "$workspace/web-build.sha256"
fi
cd "$openwrt"
python3 "$project_root/make-openwrt/scripts/prepare-wifi-runtime.py" \
    --root "$openwrt/package/network/config/wifi-scripts/files" >"$logs/wifi-runtime-adaptation.json"

printf 'building-toolchain\n' > "$status"
make -j"$make_jobs" toolchain/install V=s >"$logs/application-toolchain.log" 2>&1
if [[ "$board_id" == vm ]]; then
    export ONE_KVM_OS_VERSION="${ONE_KVM_OS_VERSION:-testing-$(date +%Y.%m.%d)}"
fi
printf 'configuring-native-dependencies\n' > "$status"
./scripts/feeds install alsa-lib opus libdrm libsodium libudev-zero dosfstools bash ttyd parted htop usbutils kmod net-tools-netstat net-tools-route mii-tool btrfs-progs >"$logs/native-feeds.log" 2>&1
./scripts/feeds install luci luci-ssl luci-compat luci-i18n-base-zh-cn python3-light python3-openssl python3-sqlite3 curl >>"$logs/native-feeds.log" 2>&1
python3 "$project_root/make-openwrt/scripts/prepare-luci.py" --workspace "$workspace" >"$logs/luci-preparation.json"
cp -a "$project_root/package/one-kvm/"{Makefile,Config.in,files,stage-ventoy.py,validate-prebuilt.py} \
    package/one-kvm-os/one-kvm/
cp .config "$workspace/config-before-native-build"
python3 - "$board_id" <<'PY'
import sys
from pathlib import Path
p = Path('.config')
options = {
    'CONFIG_USE_APK': 'y',
    'CONFIG_BUSYBOX_CUSTOM': 'y', 'CONFIG_BUSYBOX_CONFIG_ARP': 'y',
    'CONFIG_TARGET_ROOTFS_TARGZ': 'y',
    'CONFIG_TARGET_ROOTFS_INITRAMFS': 'n', 'CONFIG_TARGET_ROOTFS_CPIOGZ': 'n',
    'CONFIG_TARGET_ROOTFS_EXT4FS': 'n', 'CONFIG_TARGET_ROOTFS_SQUASHFS': 'n',
    'CONFIG_GRUB_EFI_IMAGES': 'n',
    'CONFIG_PACKAGE_grub2-efi-arm': 'n', 'CONFIG_PACKAGE_u-boot-qemu_armv8': 'n',
    'CONFIG_PACKAGE_u-boot-qemu_armv7': 'n',
    'CONFIG_BUILD_PATENTED': 'y',
    'CONFIG_PACKAGE_audio-support': 'y',
    'CONFIG_PACKAGE_ca-bundle': 'y',
    'CONFIG_PACKAGE_input-support': 'y',
    'CONFIG_PACKAGE_libffmpeg': 'y', 'CONFIG_PACKAGE_libyuv': 'y',
    'CONFIG_PACKAGE_libx264': 'y', 'CONFIG_PACKAGE_libx265': 'y',
    'CONFIG_PACKAGE_libvpx': 'y', 'CONFIG_PACKAGE_rockchip-mpp': 'y',
    'CONFIG_PACKAGE_librga': 'y',
    'CONFIG_PACKAGE_alsa-lib': 'y', 'CONFIG_PACKAGE_libopus': 'y',
    'CONFIG_PACKAGE_libjpeg-turbo': 'y', 'CONFIG_PACKAGE_libdrm': 'y',
    'CONFIG_PACKAGE_libsodium': 'y', 'CONFIG_PACKAGE_libudev-zero': 'y',
    'CONFIG_PACKAGE_libopenssl': 'y', 'CONFIG_PACKAGE_libstdcpp': 'y',
    'CONFIG_PACKAGE_block-mount': 'y',
    'CONFIG_PACKAGE_htop': 'y',
    'CONFIG_PACKAGE_usbutils': 'y',
    'CONFIG_PACKAGE_kmod': 'y',
    'CONFIG_PACKAGE_net-tools-netstat': 'y',
    'CONFIG_PACKAGE_net-tools-route': 'y',
    'CONFIG_PACKAGE_mii-tool': 'y',
    'CONFIG_PACKAGE_ip-full': 'y',
    'CONFIG_PACKAGE_iw': 'y', 'CONFIG_PACKAGE_iwinfo': 'y',
    'CONFIG_PACKAGE_wifi-scripts': 'y', 'CONFIG_PACKAGE_wpad-basic-mbedtls': 'y',
    'CONFIG_PACKAGE_rpcd': 'y', 'CONFIG_PACKAGE_rpcd-mod-file': 'y',
    'CONFIG_PACKAGE_rpcd-mod-iwinfo': 'y',
    'CONFIG_PACKAGE_uhttpd': 'y', 'CONFIG_PACKAGE_uhttpd-mod-ubus': 'y',
    'CONFIG_PACKAGE_uhttpd-mod-ucode': 'y',
    'CONFIG_PACKAGE_px5g-mbedtls': 'y',
    'CONFIG_PACKAGE_luci': 'y', 'CONFIG_PACKAGE_luci-light': 'y',
    'CONFIG_PACKAGE_luci-ssl': 'y', 'CONFIG_PACKAGE_luci-base': 'y',
    'CONFIG_PACKAGE_luci-compat': 'y', 'CONFIG_PACKAGE_luci-i18n-base-zh-cn': 'y',
    'CONFIG_LUCI_LANG_zh_Hans': 'y',
    'CONFIG_PACKAGE_luci-mod-admin-full': 'y', 'CONFIG_PACKAGE_luci-mod-network': 'y',
    'CONFIG_PACKAGE_luci-mod-system': 'y', 'CONFIG_PACKAGE_luci-mod-status': 'y',
    'CONFIG_PACKAGE_luci-app-firewall': 'y', 'CONFIG_PACKAGE_luci-app-package-manager': 'y',
    'CONFIG_PACKAGE_luci-theme-argon': 'y',
    'CONFIG_PACKAGE_luci-theme-bootstrap': 'n',
    'CONFIG_PACKAGE_luci-proto-ipv6': 'y', 'CONFIG_PACKAGE_luci-proto-ppp': 'y',
    'CONFIG_PACKAGE_python3-light': 'y', 'CONFIG_PACKAGE_python3-openssl': 'y',
    'CONFIG_PACKAGE_python3-sqlite3': 'y',
    'CONFIG_PACKAGE_losetup': 'y',
    'CONFIG_PACKAGE_bash': 'y', 'CONFIG_PACKAGE_lsblk': 'y',
    'CONFIG_PACKAGE_parted': 'y', 'CONFIG_PACKAGE_fdisk': 'y',
    'CONFIG_PACKAGE_e2fsprogs': 'y', 'CONFIG_PACKAGE_resize2fs': 'y',
    'CONFIG_PACKAGE_btrfs-progs': 'y',
    'CONFIG_PACKAGE_uuidgen': 'y', 'CONFIG_PACKAGE_blkid': 'y',
    'CONFIG_PACKAGE_blockdev': 'y',
    'CONFIG_PACKAGE_dosfstools': 'y',
}
if sys.argv[1] == 'vm':
    options.update({
        'CONFIG_TARGET_ROOTFS_EXT4FS': 'y', 'CONFIG_GRUB_IMAGES': 'y',
        'CONFIG_GRUB_EFI_IMAGES': 'y', 'CONFIG_PACKAGE_rockchip-mpp': 'n',
        'CONFIG_PACKAGE_librga': 'n',
        'CONFIG_PACKAGE_kmod-video-core': 'y', 'CONFIG_PACKAGE_kmod-video-uvc': 'y',
        'CONFIG_PACKAGE_kmod-sound-core': 'y', 'CONFIG_PACKAGE_kmod-usb-audio': 'y',
    })
lines = [line for line in p.read_text().splitlines()
         if not line.startswith(('CONFIG_FFMPEG_', '# CONFIG_FFMPEG_'))
         if not any(line.startswith(key + '=') or line == '# ' + key + ' is not set'
                    for key in options)]
lines.extend(key + '=' + value for key, value in options.items())
p.write_text('\n'.join(lines) + '\n')
PY
python3 "$project_root/make-openwrt/scripts/docker_profile.py" .config
make defconfig >"$logs/native-defconfig.log" 2>&1
python3 "$project_root/make-openwrt/scripts/docker_profile.py" .config --verify
for storage_package in libffmpeg libx264 libx265 libvpx rockchip-mpp librga libjpeg-turbo libyuv libopus bash parted lsblk fdisk e2fsprogs resize2fs btrfs-progs uuidgen blkid blockdev dosfstools htop usbutils kmod net-tools-netstat net-tools-route mii-tool iw iwinfo wifi-scripts wpad-basic-mbedtls rpcd-mod-file rpcd-mod-iwinfo uhttpd-mod-ubus uhttpd-mod-ucode luci-base luci-mod-network luci-mod-system luci-theme-argon luci-compat luci-i18n-base-zh-cn curl python3-light python3-openssl python3-sqlite3 losetup; do
    if [[ "$board_id" == vm && "$storage_package" =~ ^(rockchip-mpp|librga)$ ]]; then continue; fi
    grep -qx "CONFIG_PACKAGE_${storage_package}=y" .config || {
        echo "Required package was dropped by defconfig: $storage_package" >&2
        exit 1
    }
done
if [[ "$board_id" == vm ]]; then
    for vm_driver in video-core video-uvc sound-core usb-audio; do
        grep -qx "CONFIG_PACKAGE_kmod-${vm_driver}=y" .config || {
            echo "Required VM driver was dropped by defconfig: $vm_driver" >&2
            exit 1
        }
    done
fi
printf 'building-openwrt-target-kernel\n' > "$status"
make -j"$make_jobs" target/linux/compile V=s >"$logs/openwrt-target-kernel.log" 2>&1
printf 'building-native-dependencies\n' > "$status"
# The configure target alone does not build package dependencies. Stage the
# libraries checked by FFmpeg before configuring its generated LTO flags.
platform_targets=()
if [[ "$board_id" != vm ]]; then
    platform_targets=(package/one-kvm-os/rockchip-mpp/compile package/one-kvm-os/librga/compile)
fi
make -j"$make_jobs" V=s \
    package/feeds/packages/libdrm/compile "${platform_targets[@]}" \
    package/one-kvm-os/libx264/compile package/one-kvm-os/libx265/compile \
    package/one-kvm-os/libvpx/compile >"$logs/ffmpeg-dependencies-build.log" 2>&1
# Keep link-time optimization parallel as well as ordinary object compilation.
# Only adjust generated linker flags; native source and object code are retained.
make -j"$make_jobs" package/one-kvm-os/ffmpeg/configure V=s >"$logs/ffmpeg-configure.log" 2>&1
python3 - "$ffmpeg_lto_jobs" "$workspace/native-dependencies.json" "$build_arch" <<'PY'
import json
import re, sys
from pathlib import Path
directory = json.loads(Path(sys.argv[2]).read_text())['sources']['ffmpeg']['source_directory']
matches = list(Path('build_dir').glob('target-' + sys.argv[3] + '_musl*/' + directory + '/ffbuild/config.mak'))
if len(matches) != 1:
    raise SystemExit('Expected one configured FFmpeg build tree')
p = matches[0]
text = p.read_text()
lines = text.splitlines()
for i, line in enumerate(lines):
    if line.startswith('LDFLAGS='):
        if not re.search(r'(?<!\S)-flto(?:=\S+)?(?=\s|$)', line):
            raise SystemExit('Expected FFmpeg LTO linker flags')
        lines[i] = re.sub(r'(?<!\S)-flto(?:=\S+)?(?=\s|$)', '-flto=' + sys.argv[1], line)
updated = '\n'.join(lines) + '\n'
if updated != text:
    p.write_text(updated)
PY
make -j"$make_jobs" V=s \
    package/one-kvm-os/ffmpeg/compile package/feeds/packages/alsa-lib/compile \
    package/feeds/packages/opus/compile package/one-kvm-os/libjpeg-turbo/compile \
    package/feeds/packages/libdrm/compile package/feeds/packages/libsodium/compile \
    package/feeds/packages/libudev-zero/compile package/libs/openssl/compile \
    package/one-kvm-os/libyuv/compile >"$logs/native-libraries-build.log" 2>&1

toolchains=("$openwrt/staging_dir/toolchain-${build_arch}_gcc-"*_musl*)
[[ "${#toolchains[@]}" == 1 && -d "${toolchains[0]}" ]] || { echo 'Expected one matching musl toolchain' >&2; exit 1; }
toolchain="${toolchains[0]}"
target_stages=("$openwrt/staging_dir/target-${build_arch}_musl"*)
[[ "${#target_stages[@]}" == 1 && -d "${target_stages[0]}" ]] || { echo 'Expected one matching target sysroot' >&2; exit 1; }
target_stage="${target_stages[0]}"
cross_gcc=("$toolchain/bin/${board_arch}-openwrt-linux-musl"*gcc)
[[ "${#cross_gcc[@]}" == 1 && -x "${cross_gcc[0]}" ]] || { echo 'Expected one matching cross compiler' >&2; exit 1; }
cross="${cross_gcc[0]%gcc}"
runtime_root="$openwrt/build_dir/${target_stage##*/}/root-${openwrt_target%%/*}"
export STAGING_DIR="$target_stage"
cross_tools="$workspace/build/cross-tools"
base_path="$PATH"
mkdir -p "$cross_tools"
# Cargo and hwcodec's direct pkg-config calls need the real program, with the
# explicit musl sysroot below, rather than OpenWrt's make-environment wrapper.
ln -sfn "$openwrt/staging_dir/host/bin/pkg-config.real" "$cross_tools/pkg-config"
export PKG_CONFIG="$openwrt/staging_dir/host/bin/pkg-config.real"
export PATH="$cross_tools:$toolchain/bin:$openwrt/staging_dir/host/bin:$PATH"
export "CC_$rust_env=${cross}gcc"
export "CXX_$rust_env=${cross}g++"
export "AR_$rust_env=${cross}ar"
export "CARGO_TARGET_${rust_env_upper}_LINKER=${cross}gcc"
rust_flags="-C target-feature=-crt-static -L native=$target_stage/usr/lib -C link-arg=-Wl,-rpath-link,$target_stage/usr/lib"
if [[ "$board_arch" == arm ]]; then
    # OpenWrt musl 1.2 uses time64 on ARM32. Match Rust libc to the C
    # headers used by bindgen, including the time64 symbol redirects.
    rust_flags+=' --cfg=libc_unstable_musl_v1_2_3'
fi
export "CARGO_TARGET_${rust_env_upper}_RUSTFLAGS=$rust_flags"
export "CFLAGS_$rust_env=-I$target_stage/usr/include"
export "CXXFLAGS_$rust_env=-I$target_stage/usr/include"
export "BINDGEN_EXTRA_CLANG_ARGS_$rust_env=--sysroot=$toolchain -isystem $toolchain/include -I$target_stage/usr/include"
export PKG_CONFIG_ALLOW_CROSS=1
export PKG_CONFIG_SYSROOT_DIR="$target_stage"
export PKG_CONFIG_LIBDIR="$target_stage/usr/lib/pkgconfig:$target_stage/usr/share/pkgconfig"
export PKG_CONFIG_PATH=
export ONE_KVM_LIBS_PATH="$target_stage/usr"
export FFMPEG_STATIC=0 LIBYUV_STATIC=0 OPENSSL_NO_VENDOR=1 SODIUM_SHARED=1
export SODIUM_LIB_DIR="$target_stage/usr/lib"
export OPUS_LIB_DIR="$target_stage/usr/lib"
export CARGO_TARGET_DIR="$workspace/build/one-kvm-target-${native_fingerprint:0:16}"
printf 'building-one-kvm-musl\n' > "$status"
cargo_command=(cargo build)
cargo_link_args=()
recorded_rust_flags="$rust_flags"
if [[ "$rkmpp" == 1 ]]; then
    # hwcodec's DMA bridge calls MPP directly. FFmpeg's dependency alone
    # cannot resolve those references under the OpenWrt linker.
    cargo_command=(cargo rustc --bin one-kvm)
    cargo_link_args=(-- -C link-arg=-lrockchip_mpp)
    recorded_rust_flags+=' -C link-arg=-lrockchip_mpp'
fi
"${cargo_command[@]}" --locked --manifest-path "$app/Cargo.toml" --release \
    --target "$rust_target" --no-default-features --features "$cargo_features" \
    -j"$jobs" "${cargo_link_args[@]}" >"$logs/one-kvm-musl-build.log" 2>&1
# Let OpenWrt establish the pkg-config environment for host and target recipes.
unset PKG_CONFIG PKG_CONFIG_SYSROOT_DIR PKG_CONFIG_LIBDIR PKG_CONFIG_PATH PKG_CONFIG_ALLOW_CROSS
export PATH="$base_path"
printf 'packaging-one-kvm\n' > "$status"
python3 "$project_root/package/one-kvm/prepare-source.py" --output "$app" --verify
binary="$CARGO_TARGET_DIR/$rust_target/release/one-kvm"
manifest="$workspace/one-kvm-musl-manifest.json"
runtime_packages='+libstdcpp +libffmpeg +libyuv +libjpeg-turbo +alsa-lib +libopus +libsodium +libudev-zero +libopenssl +zlib'
if [[ "$rkmpp" == 1 ]]; then
    runtime_packages+=' +rockchip-mpp +librga'
fi
python3 - "$binary" "$manifest" "${cross}readelf" "$app" "$runtime_packages" "$workspace/native-dependencies.json" "$cargo_features" "$board_arch" "$recorded_rust_flags" <<'PY'
import hashlib, json, os, re, subprocess, sys, tomllib
from pathlib import Path
binary, output, readelf, app, packages, native_manifest, features, board_arch, rust_flags = sys.argv[1:]
def elf(flag):
    return subprocess.check_output([readelf, flag, binary], text=True,
                                   env={**os.environ, 'LC_ALL': 'C'})
machine = re.search(r'^\s*Machine:\s*(.+)$', elf('-h'), re.M).group(1).strip()
interpreter = re.search(r'Requesting program interpreter:\s*([^\]]+)', elf('-lW'))
source = json.loads((Path(app) / '.one-kvm-os-source.json').read_text())
data = {
    'version': tomllib.loads((Path(app) / 'Cargo.toml').read_text())['package']['version'],
    'sha256': hashlib.sha256(Path(binary).read_bytes()).hexdigest(),
    'openwrt_arch': board_arch, 'libc': 'musl', 'elf_machine': machine,
    'interpreter': interpreter.group(1).strip() if interpreter else None,
    'needed': sorted(re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', elf('-dW'))),
    'runtime_packages': packages.split(), 'source_commit': source['source_commit'],
    'source_manifest_sha256': source['source_manifest_sha256'],
    'source_sha256': source['source_sha256'], 'source': source,
    'features': [feature for feature in features.split(',') if feature],
    'feature_profile': 'full' if 'terminal' in features.split(',') else 'legacy',
    'rust_flags': rust_flags,
    'openwrt_system': {'runtime_environment': 'ONE_KVM_OPENWRT=1'},
    'extension_clients': {'gostc': 'gostc', 'easyfrp': 'easyfrpc', 'easytier': 'easytier-core', 'frpc': 'frpc'},
    'native_dependencies': json.loads(Path(native_manifest).read_text()),
}
Path(output).write_text(json.dumps(data, indent=2) + '\n')
p = Path('.config')
options = {'CONFIG_ONE_KVM_PREBUILT_BINARY': binary,
           'CONFIG_ONE_KVM_APPLICATION_VERSION': data['version'],
           'CONFIG_ONE_KVM_PREBUILT_MANIFEST': output,
           'CONFIG_ONE_KVM_VENTOY_RESOURCES': str(Path(app) / 'libs/ventoy-img-rs/resources'),
           'CONFIG_ONE_KVM_RUNTIME_DEPENDS': packages}
lines = [line for line in p.read_text().splitlines()
         if not any(line.startswith(key + '=') for key in options)]
lines.extend(key + '=' + json.dumps(value) for key, value in options.items())
lines = [line for line in lines if not line.startswith('CONFIG_PACKAGE_block-mount=')]
lines.append('CONFIG_PACKAGE_block-mount=y')
p.write_text('\n'.join(lines) + '\n')
PY
make defconfig >>"$logs/native-defconfig.log" 2>&1
make -j"$make_jobs" package/one-kvm-os/one-kvm/compile V=s >"$logs/one-kvm-package-build.log" 2>&1
application_output="$project_root/output/one-kvm"
[[ "$board_id" == n1 ]] || application_output="$application_output/$board_id"
mkdir -p "$application_output"
cp "$binary" "$application_output/one-kvm-${board_arch}-musl"
cp "$manifest" "$application_output/manifest.json"
find "$openwrt/bin" -type f \( -name "$package_apk" -o -name 'libyuv-0.0.0~957f295-r1.apk' \) \
    -exec cp -t "$application_output" {} +
cp "$openwrt/public-key.pem" "$application_output/one-kvm-build-key.pem"
(cd "$application_output" && sha256sum one-kvm-${board_arch}-musl manifest.json \
    "$package_apk" libyuv-0.0.0~957f295-r1.apk one-kvm-build-key.pem > sha256sums)
printf 'building-openwrt-rootfs\n' > "$status"
install -d "$openwrt/package/system/procd/patches"
install -m 0644 "$project_root"/make-openwrt/patches/openwrt/procd/*.patch \
    "$openwrt/package/system/procd/patches/"
if [[ "$board_id" == vm ]]; then
    python3 "$project_root/make-openwrt/scripts/prepare-vm.py" --workspace "$workspace"
fi
make -j"$make_jobs" V=s >"$logs/openwrt-rootfs-build.log" 2>&1
python3 - "$runtime_root" <<'PY'
import sys
from pathlib import Path
root = Path(sys.argv[1])
for name in ('usr/bin/docker', 'usr/bin/dockerd', 'usr/bin/containerd', 'usr/sbin/runc',
             'usr/lib/docker/cli-plugins/docker-compose', 'etc/init.d/dockerd',
             'usr/share/luci/menu.d/luci-app-dockerman.json'):
    if (root / name).exists():
        raise SystemExit('Optional Docker payload was unexpectedly preinstalled: ' + name)
PY
rootfs="$openwrt/bin/targets/$openwrt_target/openwrt-${openwrt_target//\//-}-generic-rootfs.tar.gz"
python3 "$project_root/make-openwrt/scripts/rootfs_checks.py" \
    --rootfs "$rootfs" --application-manifest "$manifest" >"$logs/rootfs-check.json"
printf 'rootfs-built\n' > "$status"
echo "Built One-KVM and OpenWrt rootfs under $openwrt/bin/targets/$openwrt_target/"
if [[ "${ROOTFS_ONLY:-0}" == '1' ]]; then
    exit 0
fi
printf 'assembling-%s-image\n' "$board_id" > "$status"
pack_args=(pack --board "$board_id" --workspace "$workspace")
[[ -z "${IMAGE_OUTPUT_DIR:-}" ]] || pack_args+=(--output "$IMAGE_OUTPUT_DIR")
if [[ "$board_id" == vm ]]; then
    pack_args+=(--os-version "${ONE_KVM_OS_VERSION:-testing-$(date +%Y.%m.%d)}")
else
    pack_args+=(--rootfs "$rootfs")
    [[ -z "${KERNEL_EXPORT_DIR:-}" ]] || pack_args+=(--kernel-dir "$KERNEL_EXPORT_DIR")
    [[ -z "${ONE_KVM_OS_VERSION:-}" ]] || pack_args+=(--os-version "$ONE_KVM_OS_VERSION")
fi
"$project_root/remake" "${pack_args[@]}" >"$logs/$board_id-image-assembly.log" 2>&1
printf 'image-built\n' > "$status"
