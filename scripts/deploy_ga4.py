"""Approved GA4-only migration: preserve live content, backup, verify, rollback on failure."""
import concurrent.futures
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/campaign'))
from scheduler import connect_ssh, get_sftp_config

OLD = b'G-3GZ2RYDR6M'
NEW = b'G-HRY9QS9CDN'
RETIRED = {'blog-cms/index.html', 'blog-cms/post.html', 'ramen-near-la-cantera.html'}
SNIPPET = b'''\n    <!-- Google tag (gtag.js) -->\n    <script async src="https://www.googletagmanager.com/gtag/js?id=G-HRY9QS9CDN"></script>\n    <script>\n      window.dataLayer = window.dataLayer || [];\n      function gtag(){dataLayer.push(arguments);}\n      gtag('js', new Date());\n      gtag('config', 'G-HRY9QS9CDN');\n    </script>'''

def validate(data):
    assert OLD not in data, 'Old ID remains'
    assert len(re.findall(rb'<script[^>]+src=[\"\'][^\"\']*googletagmanager.com/', data)) == 1, 'Loader count'
    assert re.findall(rb"gtag\(\s*['\"]config['\"]\s*,\s*['\"]([^'\"]+)", data) == [NEW], 'Config count/destination'
    assert not re.search(rb'GTM-[A-Z0-9]+|UA-\d+-\d+', data), 'Unexpected other analytics'

def migrate(data):
    if OLD in data:
        result = data.replace(OLD, NEW)
    elif NEW in data:
        result = data
    else:
        assert not re.search(rb'googletagmanager|google-analytics|gtag\(', data), 'Unknown tracking setup'
        assert data.count(b'<head>') == 1, 'Missing/ambiguous head'
        nl = b'\r\n' if b'\r\n' in data else b'\n'
        result = data.replace(b'<head>', b'<head>' + SNIPPET.replace(b'\n', nl), 1)
    validate(result)
    return result

def digest(data):
    return hashlib.sha256(data).hexdigest()

def main():
    local_keys = os.environ.get('BAKUDAN_DEPLOY_KEY_FILES')
    if local_keys:
        import paramiko
        config = {'host': os.environ['BAKUDAN_SFTP_HOST'], 'port': int(os.environ['BAKUDAN_SFTP_PORT']),
                  'user': os.environ['BAKUDAN_SFTP_USER'], 'remote_wr': os.environ['BAKUDAN_REMOTE_WR']}
    else:
        config = get_sftp_config()
    target = posixpath.normpath(config['remote_wr'])
    assert target.startswith('/home/') and posixpath.basename(target) == 'bakudanramen.com', 'Unexpected production target'
    run = os.environ.get('GA4_DEPLOY_RUN_ID') or os.environ['GITHUB_RUN_ID'] + '-' + os.environ['GITHUB_RUN_ATTEMPT']
    assert re.fullmatch(r'\d+-\d+', run)
    backup = posixpath.join(posixpath.dirname(target), '_deploy_backups', 'ga4-' + run)
    output = ROOT / 'ga4-deployment-evidence'
    output.mkdir(exist_ok=True)
    files = subprocess.check_output(['git', 'ls-files', '*.html'], cwd=ROOT).decode().splitlines()
    files = [p for p in files if p not in RETIRED and not p.startswith(('.', 'evidence/', 'qa/', 'integrations/', 'deploy-backups/', 'work/'))]
    assert len(files) == 100, 'Unexpected deployment scope'
    if local_keys:
        ssh = paramiko.SSHClient()
        ssh.load_host_keys(str(Path.home() / '.ssh/known_hosts'))
        ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        ssh.connect(config['host'], port=config['port'], username=config['user'],
                    key_filename=local_keys.split(os.pathsep), look_for_keys=False, allow_agent=False, timeout=30)
    else:
        ssh = connect_ssh(config)
    sftp = ssh.open_sftp()
    originals, migrated, modes = {}, {}, {}
    commit = os.environ.get('GITHUB_SHA') or subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()
    manifest = {'run_id': run, 'source_commit': commit, 'authentication': 'existing_local_ssh_key' if local_keys else 'github_environment_secret', 'backup_id': 'ga4-' + run, 'status': 'preflight', 'pages': []}
    def save_manifest():
        data = json.dumps(manifest, indent=2).encode()
        (output / 'deployment.json').write_bytes(data)
        sftp.putfo(io.BytesIO(data), backup + '/manifest.json')
    try:
        # Complete every read and validation before changing any production file.
        for rel in files:
            remote = target + '/' + rel
            assert sftp.lstat(remote).st_mode & 0o170000 == 0o100000, 'Refusing non-regular file'
            originals[rel] = sftp.open(remote, 'rb').read()
            migrated[rel] = migrate(originals[rel])
            modes[rel] = sftp.stat(remote).st_mode & 0o777
            manifest['pages'].append({'path': rel, 'before_sha256': digest(originals[rel]), 'after_sha256': digest(migrated[rel]), 'changed': originals[rel] != migrated[rel]})
        try:
            sftp.mkdir(posixpath.dirname(backup))
        except OSError:
            sftp.stat(posixpath.dirname(backup))
        sftp.mkdir(backup)
        for n, rel in enumerate(files):
            name = f'{n:03}.html'
            sftp.putfo(io.BytesIO(originals[rel]), backup + '/' + name)
            assert digest(sftp.open(backup + '/' + name, 'rb').read()) == digest(originals[rel]), 'Backup verification failed'
            manifest['pages'][n]['backup_file'] = name
        manifest['status'] = 'backed_up'
        save_manifest()
        attempted = []
        try:
            for n, rel in enumerate(files):
                # Refuse concurrent edits between preflight and replace.
                assert sftp.open(target + '/' + rel, 'rb').read() == originals[rel], 'Concurrent live edit'
                if originals[rel] == migrated[rel]:
                    continue
                staged = backup + '/staged.html'
                sftp.putfo(io.BytesIO(migrated[rel]), staged)
                sftp.chmod(staged, modes[rel])
                attempted.append(rel)
                sftp.posix_rename(staged, target + '/' + rel)
                assert sftp.open(target + '/' + rel, 'rb').read() == migrated[rel], 'Upload verification failed'
            def verify_http(rel):
                url = 'https://www.bakudanramen.com/' + rel + '?ga4_verify=' + run
                with urllib.request.urlopen(url, timeout=45) as response:
                    body = response.read()
                    validate(body)
                    assert body == migrated[rel], 'HTTP content differs from deployed bytes'
                    return {'path': rel, 'status': response.status, 'sha256': digest(body), 'loader_count': 1, 'config_count': 1, 'measurement_id': NEW.decode()}
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                manifest['http_checks'] = list(pool.map(verify_http, files))
            manifest['status'] = 'deployed_and_http_verified'
            save_manifest()
            print(json.dumps({'status': manifest['status'], 'verified_pages': len(files), 'changed_pages': len(attempted), 'backup_id': manifest['backup_id']}))
        except Exception:
            restored = []
            for rel in reversed(attempted):
                staged = backup + '/restore.html'
                sftp.putfo(io.BytesIO(originals[rel]), staged)
                sftp.chmod(staged, modes[rel])
                sftp.posix_rename(staged, target + '/' + rel)
                assert sftp.open(target + '/' + rel, 'rb').read() == originals[rel], 'Rollback verification failed'
                restored.append(rel)
            manifest['status'] = 'failed_rolled_back'
            manifest['restored_pages'] = restored
            save_manifest()
            raise
    finally:
        sftp.close()
        ssh.close()

if __name__ == '__main__':
    main()
