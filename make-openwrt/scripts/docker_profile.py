"""Separate optional Docker userland from the base image's kernel support."""
from pathlib import Path

DOCKER_PACKAGES = (
    'docker', 'dockerd', 'containerd', 'runc', 'docker-compose',
    'luci-app-dockerman', 'luci-i18n-dockerman-zh-cn',
)
KERNEL_PACKAGES = (
    'kmod-br-netfilter', 'kmod-ipt-nat', 'kmod-ipt-nat6',
    'kmod-ipt-physdev', 'kmod-nf-ipvs', 'kmod-veth', 'kmod-ikconfig',
)


def configure(path, *, packages=False, compose=False, dockerman=False):
    path = Path(path)
    options = {'CONFIG_PACKAGE_' + name: 'n' for name in DOCKER_PACKAGES}
    # Keep the web terminal preinstalled independently of optional Docker tools.
    options.update({'CONFIG_PACKAGE_tini': 'n', 'CONFIG_PACKAGE_ttyd': 'y'})
    options.update({'CONFIG_PACKAGE_' + name: 'y' for name in KERNEL_PACKAGES})
    options['CONFIG_DOCKER_CHECK_CONFIG'] = 'y' if packages else 'n'
    if packages:
        selected = ['docker', 'dockerd', 'containerd', 'runc', 'tini']
        if compose or dockerman:
            selected.append('docker-compose')
        if dockerman:
            selected += ['luci-app-dockerman', 'luci-i18n-dockerman-zh-cn']
        options.update({'CONFIG_PACKAGE_' + name: 'm' for name in selected})
    lines = [line for line in path.read_text().splitlines()
             if not any(line.startswith(key + '=') or line == '# ' + key + ' is not set'
                        for key in options)]
    lines += [key + '=' + value for key, value in options.items()]
    path.write_text('\n'.join(lines) + '\n')


def verify_base(path):
    lines = set(Path(path).read_text().splitlines())
    enabled = [name for name in DOCKER_PACKAGES if 'CONFIG_PACKAGE_' + name + '=y' in lines]
    missing = [name for name in KERNEL_PACKAGES if 'CONFIG_PACKAGE_' + name + '=y' not in lines]
    if enabled or missing:
        raise ValueError(f'Invalid base Docker profile: preinstalled={enabled}, missing kernel support={missing}')
    if 'CONFIG_PACKAGE_ttyd=y' not in lines:
        raise ValueError('Required ttyd package was dropped by defconfig; install its feed recipe')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    verify_base(args.config) if args.verify else configure(args.config)
