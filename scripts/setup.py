"""Preview or add project-local Orca files. No project code is executed."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib

ASSETS = Path(__file__).resolve().parents[1] / 'assets'
WORKFLOW = '.github/workflows/orca-pr-gate.yml'
BRANCH = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]*')
SKIP = {'.git', '.venv', 'venv', 'node_modules', 'target', 'dist', 'vendor', 'build', '.gradle', '__pycache__'}


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, encoding='utf-8').rstrip('\r\n')


def project(path, branch=None):
    root = Path(path).resolve(strict=True)
    if Path(git(root, 'rev-parse', '--show-toplevel')).resolve() != root:
        raise ValueError('Specify the Git worktree root')
    if not branch:
        default = git(root, 'for-each-ref', '--format=%(symref)', 'refs/remotes/origin/HEAD')
        branch = default.removeprefix('refs/remotes/origin/') or 'main'
    if not BRANCH.fullmatch(branch):
        raise ValueError('Unsupported branch name')
    git(root, 'check-ref-format', '--branch', branch)
    return root, branch


def node(directory, names):
    pkg = json.loads((directory / 'package.json').read_text(encoding='utf-8-sig'))
    managers = {manager for lock, manager in [('pnpm-lock.yaml', 'pnpm'), ('yarn.lock', 'yarn'),
                ('package-lock.json', 'npm'), ('npm-shrinkwrap.json', 'npm')] if lock in names}
    manager = pkg.get('packageManager', '').split('@')[0]
    if manager:
        managers.add(manager)
    if len(managers) > 1 or managers - {'npm', 'pnpm', 'yarn'}:
        return [], ['echo "Resolve package manager conflict or unsupported manager"; exit 1']
    manager = next(iter(managers), 'npm')
    version = pkg.get('engines', {}).get('node', '22')
    if '.nvmrc' in names:
        version = (directory / '.nvmrc').read_text(encoding='utf-8').strip()
    if not isinstance(version, str) or not re.fullmatch(r'[a-zA-Z0-9.*|~^<>= /+-]{1,64}', version):
        raise ValueError(f'Check Node version in {directory}')
    setup = [('actions/setup-node@v4', {'node-version': version})]
    if manager == 'npm':
        commands = ['npm ci' if names & {'package-lock.json', 'npm-shrinkwrap.json'} else 'npm install']
    else:
        commands = ['corepack enable', f'{manager} install --frozen-lockfile']
    checks = [f'{manager} run {s}' for s in ('lint', 'typecheck', 'type-check', 'test', 'build')
              if pkg.get('scripts', {}).get(s)]
    return setup, commands + (checks or ['echo "Define project checks"; exit 1'])


def detect(root):
    paths = git(root, 'ls-files', '--cached', '--others', '--exclude-standard', '-z')
    folders = {}
    for item in paths.split('\0'):
        if not item:
            continue
        path = Path(item)
        if SKIP.intersection(path.parts) or not (root / path).is_file():
            continue
        folders.setdefault(path.parent, set()).add(path.name)
    for folder, files in sorted(folders.items()):
        directory = root / folder
        rel = folder.as_posix()
        markers = files & {'package.json', 'pyproject.toml', 'requirements.txt', 'pom.xml',
                           'build.gradle', 'build.gradle.kts', 'go.mod', 'Cargo.toml'}
        if not markers:
            continue
        if not re.fullmatch(r'[\w./ -]+', rel) or directory.resolve() != directory:
            raise ValueError(f'Check module path: {rel!r}')
        for name in markers | (files & {'.nvmrc'}):
            if (directory / name).is_symlink():
                raise ValueError(f'Check linked manifest: {rel}/{name}')
        if 'package.json' in files:
            yield 'node', rel, *node(directory, files)
        if files & {'pyproject.toml', 'requirements.txt'}:
            commands = []
            if 'requirements.txt' in files:
                commands.append('python -m pip install -r requirements.txt')
            if 'pyproject.toml' in files:
                data = tomllib.loads((directory / 'pyproject.toml').read_text(encoding='utf-8'))
                if data.get('project') or data.get('build-system'):
                    commands.append('python -m pip install .')
            yield 'python', rel, [('actions/setup-python@v5', {'python-version': '3.12'})], [
                *commands, 'python -m pip install pytest', 'python -m pytest']
        if 'go.mod' in files:
            yield 'go', rel, [('actions/setup-go@v5', {'go-version-file': f'{rel}/go.mod'})], ['go test ./...']
        if 'Cargo.toml' in files:
            yield 'rust', rel, [], ['cargo test --workspace --all-targets']
        java = [('actions/setup-java@v4', {'java-version': '21', 'distribution': 'temurin'})]
        if 'pom.xml' in files:
            mvn = 'sh ./mvnw' if 'mvnw' in files else 'mvn'
            yield 'maven', rel, java, [f'{mvn} -B verify']
        if files & {'build.gradle', 'build.gradle.kts'}:
            gradle = 'sh ./gradlew' if 'gradlew' in files else 'gradle'
            yield 'gradle', rel, java, [f'{gradle} build']


def workflow(branch, modules):
    # Run every module even for shared files and gate changes. No skipped jobs.
    lines = ['name: Orca CI', 'on:', '  pull_request:', '    branches: ' + json.dumps([branch]),
             '  push:', '    branches: ' + json.dumps([branch]), '  workflow_dispatch:',
             'permissions:', '  contents: read', 'jobs:']
    jobs = []
    for index, (stack, path, setup, commands) in enumerate(modules, 1):
        job = f'{stack}_{index}'
        jobs.append(job)
        lines.extend([f'  {job}:', '    runs-on: ubuntu-latest', '    timeout-minutes: 30',
                      '    steps:', '      - uses: actions/checkout@v4', '        with:',
                      '          persist-credentials: false'])
        for action, args in setup:
            lines.extend([f'      - uses: {action}', '        with: ' + json.dumps(args)])
        lines.extend(['      - working-directory: ' + json.dumps(path, ensure_ascii=False),
                      '        run: |', *['          ' + cmd for cmd in commands]])
    if not jobs:
        raise ValueError('No checks defined')
    lines.extend(['  gate:', '    name: PR Gate', '    runs-on: ubuntu-latest',
                  '    if: always()', '    needs: ' + json.dumps(jobs), '    steps:',
                  '      - name: Require every job to succeed',
                  '        env:', '          RESULTS: ${{ toJSON(needs) }}',
                  '        run: |', '''          jq -e 'length > 0 and all(.[]; .result == "success")' <<< "$RESULTS"'''])
    return '\n'.join(lines) + '\n'


def render(root, branch):
    workflows = root / '.github/workflows'
    if workflows.resolve() != workflows:
        raise ValueError('Refuse linked workflows directory')
    for item in workflows.glob('*.y*ml'):
        if item == root / WORKFLOW or item.is_symlink():
            continue
        if re.search(r'''(?m)^\s*name:\s*['"]?PR Gate['"]?\s*(?:#.*)?$''', item.read_text(encoding='utf-8-sig')):
            raise ValueError(f'Existing PR Gate in {item.name}; integrate it manually')
    modules = list(detect(root))
    if not modules and any((root / 'tests').glob('test*.py')):
        modules = [('python', '.', [('actions/setup-python@v5', {'python-version': '3.12'})],
                    ['python -m pip install pytest', 'python -m pytest tests'])]
    if not modules:
        modules = [('configure', '.', [], ['echo "No supported manifest. Configure CI before merging."; exit 1'])]
    for stack, path, _, commands in modules:
        print(f'{stack} [{path}] ' + ' && '.join(commands))
    files = {WORKFLOW: workflow(branch, modules)}
    for path in sorted(ASSETS.rglob('*.in')):
        name = path.relative_to(ASSETS).with_suffix('').as_posix()
        files[name] = path.read_text(encoding='utf-8').replace('@BRANCH@', branch)
    return files


def install(root, files, apply):
    changes, conflicts = {}, []
    for name, content in files.items():
        path = root / name
        if path.resolve() != path or path.is_symlink():
            raise ValueError(f'Refuse linked destination: {name}')
        if not path.exists():
            changes[path] = ('create', content)
            continue
        old = path.read_text(encoding='utf-8-sig')
        if name in ('AGENTS.md', 'CLAUDE.md'):
            if content.strip() not in old:
                changes[path] = ('append', '\n\n' + content)
        elif old != content:
            conflicts.append(name)
    for path, (mode, _) in changes.items():
        print(mode, path.relative_to(root))
    if conflicts:
        raise ValueError('Review existing files; no writes: ' + ', '.join(conflicts))
    if not changes:
        print('Up to date')
    if apply:
        for path, (mode, content) in changes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x' if mode == 'create' else 'a', encoding='utf-8', newline='\n') as stream:
                stream.write(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root')
    parser.add_argument('--branch')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root, branch = project(args.root, args.branch)
    print('Apply' if args.apply else 'Preview', root, 'base:', branch)
    install(root, render(root, branch), args.apply)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
