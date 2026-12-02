"""Dual GA4 destinations with one bootstrap and one configuration per destination."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import urllib.request

ADMIN_ID = 'G-3GZ2RYDR6M'
MARKETING_ID = 'G-HRY9QS9CDN'
IDS = [MARKETING_ID, ADMIN_ID]
CONFIG = re.compile(rb"gtag\(\s*['\"]config['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\);")

def validate(data):
    loaders = re.findall(rb'<script[^>]+src=[\"\']([^\"\']*googletagmanager.com/[^\"\']*)', data)
    assert len(loaders) == 1 and b'/gtag/js?id=G-HRY9QS9CDN' in loaders[0], 'Unexpected bootstrap'
    assert sorted(x.decode() for x in CONFIG.findall(data)) == sorted(IDS), 'Duplicate or missing destination'
    assert not re.search(rb'GTM-[A-Z0-9]+|UA-\d+-\d+', data), 'Unexpected separate analytics installation'
    assert not re.search(rb"gtag\(\s*['\"]event['\"]\s*,\s*['\"]page_view", data), 'Unexpected manual page view'

def migrate(data):
    configs = [x.decode() for x in CONFIG.findall(data)]
    if configs == [MARKETING_ID]:
        nl = b'\r\n' if b'\r\n' in data else b'\n'
        match = CONFIG.search(data)
        addition = nl + b"      gtag('config', 'G-3GZ2RYDR6M');"
        data = data[:match.end()] + addition + data[match.end():]
    validate(data)
    return data

def sha(data):
    return hashlib.sha256(data).hexdigest()

def deploy(target, files, run_id, commit):
    root = Path(target)
    assert root.is_absolute() and str(root).startswith('/home/') and root.name == 'bakudanramen.com'
    assert re.fullmatch(r'[0-9-]+', run_id)
    assert len(files) == 100 and len(set(files)) == 100
    backup = root.parent / '_deploy_backups' / ('ga4-dual-' + run_id)
    originals, changed, modes = {}, {}, {}
    manifest = {'source_commit': commit, 'backup_id': backup.name, 'measurement_ids': IDS,
                'status': 'preflight', 'pages': []}
    def save():
        (backup / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    for rel in files:
        assert not Path(rel).is_absolute() and '..' not in Path(rel).parts
        path = root / rel
        metadata = path.lstat()
        assert stat.S_ISREG(metadata.st_mode), 'Non-regular file: ' + rel
        originals[rel] = path.read_bytes()
        changed[rel] = migrate(originals[rel])
        modes[rel] = stat.S_IMODE(metadata.st_mode)
        manifest['pages'].append({'path': rel, 'before_sha256': sha(originals[rel]),
                                 'after_sha256': sha(changed[rel]), 'mode': modes[rel]})
    backup.mkdir(parents=True, exist_ok=False)
    for n, rel in enumerate(files):
        name = f'{n:03}.html'
        shutil.copy2(root / rel, backup / name)
        assert (backup / name).read_bytes() == originals[rel], 'Backup differs: ' + rel
        manifest['pages'][n]['backup_file'] = name
    manifest['status'] = 'backed_up'
    save()
    attempted = []
    try:
        for n, rel in enumerate(files):
            path = root / rel
            assert path.read_bytes() == originals[rel], 'Concurrent edit: ' + rel
            if changed[rel] == originals[rel]:
                continue
            staged = backup / 'staged.html'
            staged.write_bytes(changed[rel])
            staged.chmod(modes[rel])
            attempted.append(rel)
            os.replace(staged, path)
            assert path.read_bytes() == changed[rel], 'Upload differs: ' + rel
        def check(rel):
            with urllib.request.urlopen('https://www.bakudanramen.com/' + rel + '?ga4_dual_verify=' + run_id, timeout=40) as response:
                data = response.read()
                validate(data)
                assert data == changed[rel], 'HTTP differs: ' + rel
                return {'path': rel, 'status': response.status, 'loader_count': 1,
                        'config_count_per_destination': 1, 'measurement_ids': IDS, 'sha256': sha(data)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            manifest['http_checks'] = list(pool.map(check, files))
        manifest['status'] = 'deployed_and_http_verified'
        manifest['changed_pages'] = len(attempted)
        save()
    except BaseException:
        for rel in reversed(attempted):
            path = root / rel
            assert path.read_bytes() == changed[rel], 'Concurrent edit prevents safe rollback: ' + rel
            staged = backup / 'restore.html'
            staged.write_bytes(originals[rel])
            staged.chmod(modes[rel])
            os.replace(staged, path)
            assert path.read_bytes() == originals[rel]
        manifest['status'] = 'failed_rolled_back'
        save()
        raise
    print(json.dumps(manifest))
