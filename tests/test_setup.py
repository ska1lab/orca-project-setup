import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import setup
import protect


class Project(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'project with spaces'
        self.root.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'test@example.org')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'core.autocrlf', 'false')
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def git(self, *args):
        return setup.git(self.root, *args)

    def put(self, name, content=''):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(content, encoding='utf-8')
        return path

    def render(self):
        return setup.render(self.root, 'main')

    def test_preview_install_and_rerun(self):
        agents = self.put('AGENTS.md', 'Existing rules')
        files = self.render()
        setup.install(self.root, files, False)
        self.assertFalse((self.root / '.orca').exists())
        self.assertEqual(agents.read_bytes(), b'Existing rules')
        self.assertIn('exit 1', files[setup.WORKFLOW])
        setup.install(self.root, files, True)
        before = {p: (self.root / p).read_bytes() for p in files}
        setup.install(self.root, self.render(), True)
        self.assertEqual(before, {p: (self.root / p).read_bytes() for p in files})
        self.assertTrue(before['AGENTS.md'].startswith(b'Existing rules'))
        self.assertIn('.claude/skills/orca-implement/SKILL.md', files)
        self.assertNotIn('@BRANCH@', ''.join(files.values()))

    def test_conflict_aborts_before_writing(self):
        existing = self.put('.orca/delivery.md', 'local changes')
        with self.assertRaises(ValueError):
            setup.install(self.root, self.render(), True)
        self.assertEqual(existing.read_bytes(), b'local changes')
        self.assertFalse((self.root / setup.WORKFLOW).exists())

    def test_other_gate_name_collision(self):
        self.put('.github/workflows/ci.yaml', 'jobs:\n  gate:\n    name: "PR Gate"\n')
        with self.assertRaisesRegex(ValueError, 'PR Gate'):
            self.render()

    def test_mixed_projects(self):
        self.put('ui/package.json', json.dumps({'scripts': {'test': 'do not copy me', 'build': 'x'},
                                                'engines': {'node': '>=20'}}))
        self.put('ui/pnpm-lock.yaml')
        self.put('web/package.json', '{"scripts":{"lint":"ok"}}')
        self.put('web/package-lock.json')
        self.put('api/pom.xml')
        self.put('api/mvnw')
        self.put('java/build.gradle.kts')
        self.put('java/gradlew')
        self.put('some dir/go.mod')
        self.put('cli/Cargo.toml')
        self.put('py/requirements.txt')
        self.put('node_modules/dep/package.json', 'broken')
        workflow = self.render()[setup.WORKFLOW]
        for term in ('pnpm install --frozen-lockfile', 'npm ci', 'npm run lint', 'pnpm run test',
                     'sh ./mvnw -B verify', 'sh ./gradlew build', 'go test ./...', 'some dir/go.mod',
                     'cargo test', 'python -m pytest', 'if: always()', 'all(.[]; .result == "success")'):
            self.assertIn(term, workflow)
        self.assertNotIn('do not copy me', workflow)
        self.assertEqual(workflow.count('name: PR Gate'), 1)
        self.assertNotIn('exit 1', workflow)

    def test_unsafe_version_and_branch(self):
        self.put('package.json', '{"engines":{"node":"$' + '{{ secrets.X }}"}}')
        with self.assertRaises(ValueError):
            self.render()
        with self.assertRaises(ValueError):
            setup.project(self.root, 'a:b')

    def test_worktree_with_real_remote(self):
        setup.install(self.root, self.render(), True)
        self.git('add', '--', *self.render().keys())
        self.git('commit', '-qm', 'seed')
        head = self.git('rev-parse', 'HEAD')
        remote = self.root.parent / 'origin.git'
        self.git('clone', '-q', '--bare', '.', str(remote))
        self.git('remote', 'add', 'origin', str(remote))
        self.git('fetch', '-q', 'origin')

        def run(directory, *args, ok=True):
            result = subprocess.run([sys.executable, '-B', '.orca/worktree.py', *args], cwd=directory,
                                    capture_output=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)

        run(self.root, 'check')
        run(self.root, 'create', '42')
        run(self.root, 'create', '42', ok=False)
        tree = self.root.with_name(self.root.name + '-orca-42')
        run(tree, 'verify', '42', '--head', head)
        run(tree, 'verify', '42', '--head', 'deadbeef', ok=False)
        (tree / 'dirty').touch()
        run(tree, 'verify', '42', '--head', head, ok=False)
        (tree / 'dirty').unlink()
        self.git('commit', '--allow-empty', '-qm', 'advance')
        self.git('push', '-q', 'origin', 'main')
        run(tree, 'verify', '42', '--head', head, ok=False)
        self.git('worktree', 'remove', str(tree))

    def test_protect_preview_apply_and_repeat(self):
        self.git('remote', 'add', 'origin', 'git@github.com:owner/example.git')
        rules = []
        writes = []
        gate = {'name': 'PR Gate', 'check_run_url': 'url', 'conclusion': 'success'}

        def github(path, body=None):
            if body is not None:
                self.assertEqual(path, 'repos/owner/example/rulesets')
                writes.append(body)
                rules.append(dict(body, id=7))
                return rules[0]
            if '/rules/branches/' in path:
                return [dict(rule, ruleset_id=7) for rule in rules[0]['rules']]
            if '/branches/' in path:
                return {'commit': {'sha': 'abc'}}
            if '/rulesets?' in path:
                return rules
            if path.endswith('/rulesets/7'):
                return rules[0]
            if '/workflows/' in path:
                return {'workflow_runs': [{'path': setup.WORKFLOW, 'id': 99, 'conclusion': 'success'}]}
            if '/jobs?' in path:
                return {'total_count': 1, 'jobs': [gate]}
            if '/check-runs?' in path:
                return {'total_count': 1, 'check_runs': [{'url': 'url', 'app': {'id': protect.ACTIONS},
                                                          'conclusion': 'success'}]}
            self.assertEqual(path, 'repos/owner/example')
            return {'full_name': 'owner/example', 'allow_merge_commit': False,
                    'allow_squash_merge': True, 'allow_rebase_merge': False}

        with patch.object(protect, 'api', github):
            with self.assertRaises(ValueError):
                protect.protect(self.root, 'other/example', 'main', True)
            protect.protect(self.root, 'owner/example', 'main', False)
            gate['conclusion'] = 'skipped'
            with self.assertRaises(ValueError):
                protect.protect(self.root, 'owner/example', 'main', True)
            self.assertFalse(writes)
            gate['conclusion'] = 'success'
            for _ in range(2):
                protect.protect(self.root, 'owner/example', 'main', True)
            self.assertEqual(len(writes), 1)
            self.assertEqual(writes[0]['bypass_actors'], [])
            self.assertTrue(writes[0]['rules'][-1]['parameters']['strict_required_status_checks_policy'])
