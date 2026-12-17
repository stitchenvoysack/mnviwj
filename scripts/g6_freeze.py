# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Build two local, isolated G6-5A comparison environments from fixed Git trees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import version

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = {'before': '322e75c7e77ef57b055d9e94b6584adb9dad4dce',
            'candidate': '46c7dfdee335e8885a9351bbc187d72b1e1f1046'}
FILES = ['finance_lab', 'frontend', 'samples/c15_2021_2024', 'samples/annual_reports',
         'tests/fixtures/demo.csv', 'tests/fixtures/demo.json', 'tests/test_g5_4_update.py',
         'requirements.lock.txt']


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(directory, *args):
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'TMPDIR', 'LANG', 'SYSTEMROOT') if k in os.environ}
    env.update(PYTHONPATH=str(directory), PYTHONNOUSERSITE='1', FINANCE_LAB_DIAG='0')
    subprocess.run(args, cwd=directory, env=env, check=True)


def check_packages(target):
    for line in (target/'requirements.lock.txt').read_text().splitlines():
        if '==' in line:
            package, pinned = line.strip().split('==')
            if version(package) != pinned:
                raise ValueError(f'Python 依赖不匹配 {package}')


def fingerprint(target):
    return {str(p.relative_to(target)): digest(p)
            for folder in ('finance_lab', 'data', 'samples', 'frontend/dist', 'tests')
            for p in sorted((target/folder).rglob('*'))
            if p.is_file() and '__pycache__' not in p.parts}


def build(out, name, commit):
    target = out / name
    target.mkdir()
    archive = out / (name + '.tar')
    subprocess.run(['git', 'archive', '-o', str(archive), commit, *FILES], cwd=ROOT, check=True)
    shutil.unpack_archive(archive, target)
    archive.unlink()
    (target / 'tests/__init__.py').touch()
    shutil.copyfile(ROOT / 'scripts/g6_seed.py', target / 'g6_seed.py')
    check_packages(target)
    frontend = target / 'frontend'
    run(frontend, 'npm', 'ci', '--offline', '--no-audit', '--no-fund')
    run(frontend, 'npm', 'run', 'build')
    shutil.rmtree(frontend/'node_modules')
    run(target, sys.executable, 'g6_seed.py', 'seed')
    run(target, sys.executable, 'g6_seed.py', 'check')
    return {'commit': commit, 'inputs': {k: digest(target / k) for k in [
        'requirements.lock.txt', 'frontend/package-lock.json', 'samples/c15_2021_2024/panel.csv',
        'samples/c15_2021_2024/panel.json', 'tests/test_g5_4_update.py', 'g6_seed.py']},
        'frozen_files': fingerprint(target),
        'scenario': json.loads((target/'scenario.json').read_text())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'check', 'before', 'candidate'])
    parser.add_argument('directory', type=Path)
    parser.add_argument('--candidate', default=VERSIONS['candidate'],
                        help='候选提交，默认 RC1；检查和启动其他候选时须传入同一个提交')
    args = parser.parse_args()
    commit = subprocess.check_output(['git', 'rev-parse', '--verify', '--end-of-options', args.candidate + '^{commit}'],
                                     cwd=ROOT, text=True).strip()
    versions = {**VERSIONS, 'candidate': commit}
    out = args.directory.resolve()
    if out.is_relative_to(ROOT) and not any(part.startswith('.') for part in out.relative_to(ROOT).parts):
        parser.error('仓库内请使用隐藏目录，例如 reports/.g65_rc1，避免 pytest 重复收集历史样例')
    if args.action != 'prepare':
        manifest = json.loads((out/'manifest.json').read_text())
        if manifest['mode'] != 'rule' or manifest['before']['scenario'] != manifest['candidate']['scenario']:
            raise ValueError('对照场景或离线配置已改变')
        for name, commit in versions.items():
            item = manifest[name]
            if item['commit'] != commit or item['scenario'] != json.loads((out/name/'scenario.json').read_text()):
                raise ValueError(f'{name} 基线不一致')
            check_packages(out/name)
            if fingerprint(out/name) != item['frozen_files']:
                raise ValueError(f'{name} 冻结文件变化')
            for path, expected in item['inputs'].items():
                if digest(out/name/path) != expected:
                    raise ValueError(f'{name} 文件变化 {path}')
            if args.action == 'check':
                run(out/name, sys.executable, 'g6_seed.py', 'check')
        for name in (versions if args.action == 'check' else [args.action]):
            with tempfile.TemporaryDirectory(prefix='g65-') as tmp:
                copy = Path(tmp)/name
                shutil.copytree(out/name, copy, ignore=shutil.ignore_patterns('__pycache__'))
                shutil.copyfile(ROOT/'scripts/g6_preview.py', copy/'g6_preview.py')
                action = 'smoke' if args.action == 'check' else 'serve'
                run(copy, sys.executable, 'g6_preview.py', action)
        return
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {name: build(out, name, commit) for name, commit in versions.items()}
    for key in ('inputs', 'scenario'):
        if manifest['before'][key] != manifest['candidate'][key]:
            raise ValueError(f'新旧版本 {key} 不一致')
    manifest.update(python=sys.version, node=subprocess.check_output(['node','-v'], text=True).strip(),
                    npm=subprocess.check_output(['npm','-v'], text=True).strip(), mode='rule')
    (out/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print('双版本冻结完成', out)


if __name__ == '__main__':
    main()
