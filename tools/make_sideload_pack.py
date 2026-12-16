"""Package the checked source tree without firmware, ROM or local build inputs."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=ROOT.parent / 'Argus-v2.2-source.zip')
    parser.add_argument('--no-host-fw', action='store_true', help='compatibility flag, always enabled')
    args = parser.parse_args()
    if args.out.suffix.lower() != '.zip':
        parser.error('choose a new .zip destination')

    manifest = json.loads((ROOT / 'artifacts/Z6_2_0170_sdhost.manifest.json').read_text('utf8'))
    evidence = json.loads((ROOT / 'tests/reports/qemu-strict.json').read_text('utf8'))
    if (manifest['mas_sha256'] != evidence['input_sha256'] or
            manifest['package_sha256'] != evidence['package_sha256'] or not evidence['model_pass']):
        raise SystemExit('Host differs from strict test record')

    checks = (ROOT / 'CHECKSUMS.txt').read_bytes()
    files = {}
    for row in checks.decode('utf8').splitlines():
        expected, name = row.split('  ', 1)
        path = ROOT / name
        if (not path.resolve().is_relative_to(ROOT) or path.is_symlink() or
                path.relative_to(ROOT).as_posix() != name or name in files or
                name.lower().endswith('.bin') and name not in ('artifacts/Z62APP.BIN', 'src/plugin/af28_weights.bin')):
            raise SystemExit(f'Unexpected source path {name}')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise SystemExit(f'Checksum mismatch for {name}')
        files[name] = data
    if hashlib.sha256(files['artifacts/Z62APP.BIN']).hexdigest() != evidence['module_sha256']:
        raise SystemExit('Card module differs from regression evidence')
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.out, 'x', ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr('CHECKSUMS.txt', checks)
    print(f'Packed {len(files)} verified files and CHECKSUMS.txt')


if __name__ == '__main__':
    main()
