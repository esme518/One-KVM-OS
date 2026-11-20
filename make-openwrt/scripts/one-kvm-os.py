#!/usr/bin/env python3
"""Prepare locked OpenWrt sources and build One-KVM firmware."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from board_profiles import config_seed, load_board
from stage_files import stage
from native_dependencies import stage as stage_native_dependencies
from docker_profile import configure as configure_docker, verify_base as verify_docker_base
from original_resources import COVERED_SOURCES, validate_source

ROOT = Path(__file__).resolve().parents[2]


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def stage_openwrt_patches(source):
    patches = ROOT / 'make-openwrt/patches/openwrt/procd'
    shutil.copytree(patches, source / 'package/system/procd/patches',
                    dirs_exist_ok=True)


def prepare(workspace, board, lock, source_cache=None):
    """Create a new isolated workspace; never mutate an existing checkout."""
    workspace = workspace.absolute()
    workspace.mkdir(parents=True, exist_ok=False)
    try:
        return prepare_workspace(workspace, board, lock, source_cache)
    except BaseException:
        shutil.rmtree(workspace)
        raise


def prepare_workspace(workspace, board, lock, source_cache):
    selected = lock["sources"]
    (workspace / "sources").mkdir()
    for key, spec in selected.items():
        if key in COVERED_SOURCES:
            validate_source(key, lock)
            continue
        path = workspace / "sources" / key
        cached = source_cache / key if source_cache else None
        if cached and cached.is_dir():
            actual = subprocess.check_output(["git", "-C", str(cached), "rev-parse", "HEAD"], text=True).strip()
            dirty = subprocess.check_output(["git", "-C", str(cached), "status", "--porcelain"], text=True).strip()
            if actual != spec["commit"] or dirty:
                raise ValueError(f"{key}: source cache must match locked commit and be clean")
            subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", str(cached), str(path)], check=True)
            subprocess.run(["git", "-C", str(path), "remote", "set-url", "origin", spec["url"]], check=True)
            continue
        subprocess.run(["git", "init", "--quiet", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", spec["url"]], check=True)
        subprocess.run(["git", "-C", str(path), "fetch", "--depth=1", "origin", spec["commit"]], check=True)
        subprocess.run(["git", "-C", str(path), "checkout", "--quiet", "--detach", "FETCH_HEAD"], check=True)
        actual = subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
        if actual != spec["commit"]:
            raise ValueError(f"{key}: fetched commit differs from lock")
    (workspace / "build").mkdir()
    source = workspace / "build" / "openwrt"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(workspace / "sources" / "openwrt"), str(source)], check=True)
    stage_openwrt_patches(source)
    package_dest = source / "package" / "one-kvm-os"
    shutil.copytree(ROOT / "package", package_dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    stage_native_dependencies(workspace)
    stage(source / "files", board)
    config_dir = ROOT / "config/openwrt_main"
    feeds = (config_dir / "feeds.conf.default").read_text(encoding="utf-8")
    expected_feeds = "".join(f"src-git {name} {spec['url']}^{spec['commit']}\n" for name, spec in lock["feeds"].items())
    if feeds != expected_feeds:
        raise ValueError("feeds.conf.default does not match upstream lock")
    (source / "feeds.conf.default").write_text(feeds, encoding="utf-8")
    seed = config_seed(board)
    if board.get("openwrt_cpu"):
        target = source / "target/linux" / board["openwrt_target"] / "target.mk"
        text = target.read_text()
        text = re.sub(r"(?m)^CPU_TYPE:=.*$", "CPU_TYPE:=" + board["openwrt_cpu"], text)
        text = re.sub(r"(?m)^CPU_SUBTYPE:=.*$", "CPU_SUBTYPE:=" + board["openwrt_cpu_subtype"], text)
        text += (f"\nCPU_CFLAGS_{board['openwrt_cpu']} = -mcpu={board['openwrt_cpu']}\n"
                 f"CPU_CFLAGS_{board['openwrt_cpu_subtype']} = -mfpu={board['openwrt_cpu_subtype']}\n")
        target.write_text(text)
    (source / ".config").write_text(seed, encoding="utf-8")
    (source / "one-kvm-os.config").write_text(seed, encoding="utf-8")
    record = {
        "board": board["id"], "workspace": str(workspace),
        "sources": selected, "feeds": lock["feeds"],
        "build_directory": str(source),
        "bundled_sources": sorted(COVERED_SOURCES),
    }
    (workspace / "prepare.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def prepared_source(workspace, board, lock):
    record = read_json(workspace / "prepare.json")
    source = workspace / "build/openwrt"
    if record.get("workspace") != str(workspace) or record.get("board") != board["id"]:
        raise ValueError("workspace identity does not match prepare record")
    if record.get("sources", {}).get("openwrt") != lock["sources"]["openwrt"]:
        raise ValueError("workspace OpenWrt source lock differs")
    if record.get('feeds') != lock['feeds']:
        raise ValueError('workspace OpenWrt feeds lock differs')
    if record.get("build_directory") != str(source) or source.is_symlink():
        raise ValueError("refusing unexpected or symlinked build directory")
    return source, record


def configure(workspace, board, lock):
    """Expand configuration only in a workspace created by this project's prepare."""
    workspace = workspace.absolute()
    source, record = prepared_source(workspace, board, lock)
    for key in ("openwrt", "ophub_openwrt"):
        if key in record.get('bundled_sources', []):
            validate_source(key, lock)
            continue
        path = workspace / "sources" / key
        actual = subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
        dirty = subprocess.check_output(["git", "-C", str(path), "status", "--porcelain"], text=True).strip()
        if actual != lock["sources"][key]["commit"] or dirty:
            raise ValueError(f"{key}: pristine checkout proof mismatch")
    configuration_check = workspace / 'configuration-check.json'
    configuration_check.unlink(missing_ok=True)
    stage_openwrt_patches(source)
    stage_native_dependencies(workspace)
    shutil.copytree(ROOT / 'package/one-kvm', source / 'package/one-kvm-os/one-kvm',
                    dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    # Reconfiguration must use today's defaults, not the seed saved by prepare.
    (source / 'one-kvm-os.config').write_text(config_seed(board), encoding='utf-8')
    logs = workspace / "logs"
    logs.mkdir(exist_ok=True)
    commands = [
        ("feeds-update", ["./scripts/feeds", "update", "-a"]),
        ("feeds-install", ["./scripts/feeds", "install", "python3", "openssh-sftp-server", "ttyd", "luci", "luci-ssl", "rust", "libev", "libtirpc", "libnetsnmp", "libdrm", "bash", "parted", "htop", "usbutils", "kmod", "net-tools-netstat", "net-tools-route", "mii-tool", "dosfstools", "btrfs-progs"]),
        ("defconfig", ["make", "defconfig"]),
    ]
    for label, command in commands:
        if label == "defconfig":
            shutil.copyfile(source / "one-kvm-os.config", source / ".config")
            configure_docker(source / '.config')
        log = logs / (label + ".log")
        print(f"Running {label}; log: {log}", file=sys.stderr, flush=True)
        with log.open("w", encoding="utf-8") as stream:
            result = subprocess.run(command, cwd=source, stdout=stream, stderr=subprocess.STDOUT, timeout=300)
        output = log.read_text(encoding="utf-8", errors="replace")
        problems = r"(?im)(?:error:|prerequisite check failed|asort never defined)"
        if result.returncode or re.search(problems, output):
            raise ValueError(f"{label} failed or emitted errors; inspect {log}")
    generated = (source / ".config").read_text(encoding="utf-8")
    verify_docker_base(source / '.config')
    target, subtarget = board["openwrt_target"].split("/")
    checks = [f"CONFIG_TARGET_{target}=y", f"CONFIG_TARGET_{target}_{subtarget}=y",
              f'CONFIG_TARGET_ARCH_PACKAGES="{board["openwrt_package_arch"]}"',
              'CONFIG_LIBC="musl"', "CONFIG_USE_APK=y", "CONFIG_TARGET_ROOTFS_TARGZ=y", "CONFIG_PACKAGE_one-kvm=y",
              "CONFIG_PACKAGE_luci=y", "CONFIG_PACKAGE_luci-ssl=y", "CONFIG_PACKAGE_uhttpd-mod-ucode=y",
              "CONFIG_PACKAGE_openssh-sftp-server=y", "CONFIG_PACKAGE_bash=y",
              "CONFIG_PACKAGE_parted=y", "CONFIG_PACKAGE_btrfs-progs=y",
              "CONFIG_PACKAGE_e2fsprogs=y", "CONFIG_PACKAGE_losetup=y",
              "CONFIG_PACKAGE_dosfstools=y", "CONFIG_PACKAGE_htop=y",
              "CONFIG_PACKAGE_usbutils=y",
              "CONFIG_PACKAGE_kmod=y",
              "CONFIG_PACKAGE_net-tools-netstat=y", "CONFIG_PACKAGE_net-tools-route=y", "CONFIG_PACKAGE_mii-tool=y",
              "CONFIG_PACKAGE_python3-sqlite3=y"]
    missing = [line for line in checks if line not in generated.splitlines()]
    if missing:
        raise ValueError(f"generated configuration missing required selections: {missing}")
    result = {"board": board["id"], "workspace": str(workspace),
              "build_directory": str(source),
              "config_sha256": hashlib.sha256(generated.encode()).hexdigest()}
    configuration_check.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def ensure_kernel(workspace, board, kernel_dir, reference_dir, env, *, use_existing):
    manifest = kernel_dir / 'export.json'
    if manifest.is_file():
        record = read_json(manifest)
        if (record.get('board') != board['id'] or record.get('kernel_name') !=
                board['kernel_version'] + board['kernel_localversion']):
            raise ValueError(f'kernel export does not match board {board["id"]}: {manifest}')
        return
    if use_existing:
        raise ValueError(f'kernel export is missing: {manifest}')
    if not board.get('kernel_profile'):
        raise ValueError(f'{board["id"]} requires a kernel export from import-oect-kernel.py: {manifest}')
    if board['id'] == 'seeve-rk3399' and reference_dir is None:
        raise ValueError('Seeve requires --kernel-reference-dir or an existing kernel export')
    if kernel_dir.exists() and any(kernel_dir.iterdir()):
        raise ValueError(f'kernel export directory contains files without export.json: {kernel_dir}')
    with tempfile.TemporaryDirectory(prefix='.' + kernel_dir.name + '-', dir=kernel_dir.parent) as temporary:
        export = Path(temporary) / 'export'
        command = [str(ROOT / 'make-openwrt/scripts/build-kernel.sh'),
                   Path(board['kernel_profile']).stem, '--output-dir', str(workspace / 'kernel-packages'),
                   '--export-dir', str(export)]
        if reference_dir is not None:
            command += ['--reference-dir', str(reference_dir.resolve())]
        subprocess.run(command, env=env, check=True)
        export.rename(kernel_dir)


def build(args, board, lock):
    workspace = args.workspace
    env = {**os.environ, 'JOBS': str(args.jobs), 'ONE_KVM_BOARD': board['id']}
    # CLI source selection takes precedence over ambient build settings.
    env.pop('ONE_KVM_SOURCE_URL', None)
    env.pop('ONE_KVM_SOURCE_REF', None)
    if args.application_url:
        env['ONE_KVM_SOURCE_URL'] = args.application_url
        env['ONE_KVM_SOURCE_REF'] = args.application_ref or 'HEAD'
    if args.output:
        env['IMAGE_OUTPUT_DIR'] = str(args.output.resolve())
    if args.os_version:
        env['ONE_KVM_OS_VERSION'] = args.os_version
    if not workspace.exists():
        prepare(workspace, board, lock, args.source_cache)
    source, _ = prepared_source(workspace, board, lock)
    if (not (workspace / 'configuration-check.json').is_file() or not (source / '.config').is_file()
            or not (source / 'one-kvm-os.config').is_file()
            or (source / 'one-kvm-os.config').read_text(encoding='utf-8') != config_seed(board)):
        configure(workspace, board, lock)
    if board.get('image_builder') != 'openwrt-x86' and env.get('ROOTFS_ONLY') != '1':
        selected_kernel = args.kernel_dir or env.get('KERNEL_EXPORT_DIR')
        kernel_dir = (Path(selected_kernel) if selected_kernel else ROOT / 'output/kernel' / board['id']).resolve()
        if selected_kernel or (kernel_dir / 'export.json').is_file():
            ensure_kernel(workspace, board, kernel_dir, args.kernel_reference_dir, env, use_existing=True)
        else:
            kernel_dir.parent.mkdir(parents=True, exist_ok=True)
            with (kernel_dir.parent / ('.' + kernel_dir.name + '.export.lock')).open('a') as guard:
                fcntl.flock(guard, fcntl.LOCK_EX)
                ensure_kernel(workspace, board, kernel_dir, args.kernel_reference_dir, env, use_existing=False)
        env['KERNEL_EXPORT_DIR'] = str(kernel_dir)
    local_source = args.application_source or ROOT.parent / 'One-KVM'
    return subprocess.run([
        str(ROOT / 'package/one-kvm/build-openwrt.sh'), str(workspace), str(local_source.resolve()),
    ], env=env).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["list-boards", "prepare", "configure", "build", "pack", "pack-burn"])
    parser.add_argument("--board", default="n1")
    parser.add_argument("--workspace", type=Path, help="new isolated workspace for prepare; owned prepared workspace for configure")
    parser.add_argument("--source-cache", type=Path, help="optional directory of clean locked git checkouts; cloned independently")
    application = parser.add_mutually_exclusive_group()
    application.add_argument("--application-source", type=Path, help="local One-KVM working tree to copy (default: ../One-KVM), including uncommitted edits")
    application.add_argument("--application-url", help="Git remote URL to fetch instead of copying local One-KVM")
    parser.add_argument("--application-ref", help="remote branch, tag, or commit (default: remote HEAD)")
    parser.add_argument("--jobs", type=int, default=6, help="parallel jobs for native build")
    parser.add_argument("--rootfs", type=Path, help="existing OpenWrt rootfs tar.gz for pack")
    parser.add_argument("--kernel-dir", type=Path, help="reuse an exported board kernel for build or pack")
    parser.add_argument("--kernel-reference-dir", type=Path, help="board boot reference for automatic kernel export")
    parser.add_argument("--output", type=Path, help="image output directory")
    parser.add_argument("--os-version", help="firmware version")
    parser.add_argument("--filename", help="custom image filename or stem for pack")
    parser.add_argument("--disable-luci", action="store_true", help="disable LuCI in the packed image")
    parser.add_argument("--no-compress", action="store_true", help="skip XZ compression for a disk image")
    parser.add_argument("--image-manifest", type=Path, help="verified OneCloud disk-image manifest for pack-burn")
    parser.add_argument("--burn-template", type=Path, help="pinned S805 Amlogic reference image")
    parser.add_argument("--burn-assets", type=Path, help="pinned extracted OneCloud burn boot assets")
    parser.add_argument("--aml-tool", type=Path, help="pinned AmlImg executable")
    args = parser.parse_args()
    if args.kernel_reference_dir and args.command != 'build':
        parser.error('--kernel-reference-dir requires build')
    if args.command == "pack-burn":
        if args.image_manifest is None or (args.burn_template and args.burn_assets):
            parser.error("pack-burn requires --image-manifest; choose at most one of --burn-template / --burn-assets")
        if args.no_compress:
            parser.error("--no-compress requires pack")
        command = [sys.executable, str(ROOT / 'make-openwrt/scripts/assemble-burn.py'),
                   '--image-manifest', str(args.image_manifest.resolve()),
                   '--output', str((args.output or ROOT / 'output/images/onecloud-burn').resolve())]
        for key in ('burn_template', 'burn_assets', 'aml_tool', 'filename'):
            value = getattr(args, key)
            if value:
                command += ['--' + key.replace('_', '-'), str(value)]
        if args.disable_luci:
            command += ['--disable-luci']
        return subprocess.run(command).returncode
    if args.command != "pack" and (args.no_compress or args.filename or args.disable_luci):
        parser.error("image options require pack or pack-burn")
    if args.command == "list-boards":
        print(json.dumps([read_json(path) for path in sorted((ROOT / "config/boards").glob("*.json"))], indent=2))
        return 0
    if not re.fullmatch(r"[a-z0-9-]+", args.board):
        parser.error("invalid board identifier")
    board = load_board(args.board)
    args.workspace = (args.workspace or ROOT / "work" / board["id"]).resolve()
    if args.command == "pack":
        if board.get('image_builder') == 'openwrt-x86':
            if args.rootfs or args.kernel_dir or args.no_compress or args.filename or args.disable_luci:
                parser.error('VM pack exports the built x86 disk image; ARM pack options are unsupported')
            return subprocess.run([
                sys.executable, str(ROOT / 'make-openwrt/scripts/assemble-vm.py'),
                '--workspace', str(args.workspace.resolve()),
                '--output', str((args.output or ROOT / 'output/images/vm').resolve()),
                '--os-version', args.os_version or os.environ.get('ONE_KVM_OS_VERSION', 'testing-vm'),
            ]).returncode
        if args.rootfs is None:
            parser.error("pack requires --rootfs")
        command = [sys.executable, str(ROOT / "make-openwrt/scripts/assemble-n1.py"),
                   "--board", board["id"], "--rootfs", str(args.rootfs.resolve()),
                   "--workspace", str(args.workspace.resolve()),
                   "--kernel-dir", str((args.kernel_dir or ROOT / "output/kernel" / board["id"]).resolve()),
                   "--output", str((args.output or ROOT / "output/images" / (board["id"] + "-ophub")).resolve())]
        if args.os_version:
            command += ["--os-version", args.os_version]
        if release_source := os.environ.get('ONE_KVM_RELEASE_SOURCE_CONFIG'):
            command += ['--release-source-config', release_source]
        if args.filename:
            command += ["--filename", args.filename]
        if args.disable_luci:
            command += ["--disable-luci"]
        if args.no_compress:
            command += ["--no-compress"]
        return subprocess.run(command).returncode
    if args.command == "build":
        if args.jobs < 1:
            parser.error("--jobs must be positive")
        if args.application_ref and not args.application_url:
            parser.error("--application-ref requires --application-url")
        if board.get('image_builder') == 'openwrt-x86' and (args.kernel_dir or args.kernel_reference_dir):
            parser.error('VM build uses the OpenWrt x86 kernel')
    lock = read_json(ROOT / 'config/upstreams.lock.json')
    workspace = args.workspace
    workspace.parent.mkdir(parents=True, exist_ok=True)
    with (workspace.parent / ('.' + workspace.name + '.build.lock')).open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == 'build':
            return build(args, board, lock)
        if args.command == 'prepare':
            record = prepare(workspace, board, lock, args.source_cache)
        else:
            record = configure(workspace, board, lock)
        print(json.dumps(record, indent=2))
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)
