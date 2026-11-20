"""Select the application's functional features and the selected board codec."""
import argparse
from pathlib import Path
import tomllib

FUNCTIONAL_FEATURES = (
    'airferry', 'rustdesk', 'easytier', 'vnc', 'rtsp', 'redfish',
    'mcp', 'terminal', 'gostc', 'easyfrp', 'frpc',
)


def select_features(manifest):
    declared = manifest.get('features', {})
    # Older application revisions used umbrella features. Keep those revisions
    # buildable, while refusing partial support in the current feature schema.
    if any(name in declared for name in FUNCTIONAL_FEATURES):
        missing = set(FUNCTIONAL_FEATURES) - declared.keys()
        if missing:
            raise ValueError('Application lacks required features: ' + ', '.join(sorted(missing)))
        return list(FUNCTIONAL_FEATURES)
    legacy = [name for name in ('desktop', 'openwrt-system') if name in declared]
    if not legacy:
        raise ValueError('Unrecognized application feature schema; refusing an empty feature build')
    return legacy


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--rkmpp', action='store_true')
    args = parser.parse_args()
    manifest = tomllib.loads(args.manifest.read_text())
    features = select_features(manifest)
    if args.rkmpp:
        if 'rkmpp' not in manifest['features']:
            parser.error('The selected board requires the application rkmpp feature')
        features.append('rkmpp')
    print(','.join(features))
