"""Board selection shared by source preparation, kernel export and packaging."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_board(name):
    if not re.fullmatch(r'[a-z0-9-]+', name):
        raise ValueError('invalid board identifier')
    path = ROOT / 'config/boards' / (name + '.json')
    if not path.is_file():
        raise ValueError('unknown board: ' + name)
    return json.loads(path.read_text())


def kernel_source(board):
    if name := board.get('kernel_source'):
        return json.loads((ROOT / 'config/kernel/sources.lock.json').read_text())[name]
    return None


def config_seed(board):
    text = (ROOT / 'config/openwrt_main/config').read_text()
    if board.get('image_builder') == 'openwrt-x86':
        return (ROOT / 'config/openwrt_main/config-vm').read_text()
    _, subtarget = board['openwrt_target'].split('/')
    return text.replace('armsr_armv8', 'armsr_' + subtarget).replace(
        'u-boot-qemu_armv8', 'u-boot-qemu_' + subtarget)
