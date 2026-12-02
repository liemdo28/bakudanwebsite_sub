"""Execute the bounded dual-tag migration on the host using existing local SSH keys."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import paramiko

ROOT = Path(__file__).resolve().parents[1]
RETIRED = {'blog-cms/index.html', 'blog-cms/post.html', 'ramen-near-la-cantera.html'}

def main():
    files = subprocess.check_output(['git', 'ls-files', '*.html'], cwd=ROOT).decode().splitlines()
    files = [p for p in files if p not in RETIRED and not p.startswith(('.', 'evidence/', 'qa/', 'integrations/', 'deploy-backups/', 'work/'))]
    assert len(files) == 100
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()
    run = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S')
    target = os.environ['BAKUDAN_REMOTE_WR']
    code = (ROOT / 'scripts/ga4_dual.py').read_text() + '\ndeploy(' + ','.join(repr(x) for x in [target, files, run, commit]) + ')\n'
    ssh = paramiko.SSHClient()
    ssh.load_host_keys(str(Path.home() / '.ssh/known_hosts'))
    ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
    ssh.connect(os.environ['BAKUDAN_SFTP_HOST'], port=int(os.environ['BAKUDAN_SFTP_PORT']),
                username=os.environ['BAKUDAN_SFTP_USER'], key_filename=os.environ['BAKUDAN_DEPLOY_KEY_FILES'].split(os.pathsep),
                allow_agent=False, look_for_keys=False, timeout=30)
    try:
        stdin, stdout, stderr = ssh.exec_command('python3 -', timeout=180)
        stdin.write(code)
        stdin.channel.shutdown_write()
        result, errors = stdout.read(), stderr.read()
        status = stdout.channel.recv_exit_status()
        out = ROOT / 'evidence/ga4-dual-20261202'
        out.mkdir(parents=True, exist_ok=True)
        (out / 'deployment-stderr.txt').write_bytes(errors)
        if status:
            raise RuntimeError('Server deployment failed; inspect deployment-stderr.txt. Exit ' + str(status))
        manifest = json.loads(result)
        (out / 'deployment.json').write_text(json.dumps(manifest, indent=2))
        print(json.dumps({k: manifest[k] for k in ['status', 'source_commit', 'backup_id', 'measurement_ids', 'changed_pages']}))
        print('HTTP verified pages:', len(manifest['http_checks']))
    finally:
        ssh.close()

if __name__ == '__main__':
    main()
