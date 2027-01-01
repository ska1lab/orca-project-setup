"""Add a GitHub ruleset only after the target branch has a proven PR Gate."""
import argparse
import json
import re
import subprocess
import sys
from urllib.parse import quote

from setup import WORKFLOW, git, project

ACTIONS = 15368  # github-actions on github.com


def api(path, body=None):
    cmd = ['gh', 'api', '--hostname', 'github.com', path]
    data = None
    if body is not None:
        cmd.extend(['--method', 'POST', '--input', '-'])
        data = json.dumps(body)
    return json.loads(subprocess.check_output(cmd, input=data, encoding='utf-8'))


def ruleset(branch, methods):
    if not methods:
        raise ValueError('No supported merge method')
    return {
        'name': f'orca-pr-gate-{branch}', 'target': 'branch', 'enforcement': 'active',
        'bypass_actors': [],
        'conditions': {'ref_name': {'include': [f'refs/heads/{branch}'], 'exclude': []}},
        'rules': [
            {'type': 'deletion'}, {'type': 'non_fast_forward'},
            {'type': 'pull_request', 'parameters': {
                'required_approving_review_count': 0, 'dismiss_stale_reviews_on_push': False,
                'require_code_owner_review': False, 'require_last_push_approval': False,
                'required_review_thread_resolution': True, 'allowed_merge_methods': methods,
            }},
            {'type': 'required_status_checks', 'parameters': {
                'strict_required_status_checks_policy': True,
                'required_status_checks': [{'context': 'PR Gate', 'integration_id': ACTIONS}],
            }},
        ],
    }


def verify_gate(base, branch, sha):
    runs = api(f'{base}/actions/workflows/{WORKFLOW.split("/")[-1]}/runs?branch={quote(branch, safe="")}'
               f'&head_sha={sha}&event=push&per_page=1')['workflow_runs']
    if not runs or runs[0]['conclusion'] != 'success' or runs[0]['path'] != WORKFLOW:
        raise ValueError(f'Missing successful {WORKFLOW} push run at {sha}')
    jobs = api(f'{base}/actions/runs/{runs[0]["id"]}/jobs?per_page=100')
    gates = [j for j in jobs['jobs'] if j['name'] == 'PR Gate']
    if len(gates) != 1 or jobs['total_count'] != len(jobs['jobs']) or any(
            j['conclusion'] != 'success' for j in jobs['jobs']):
        raise ValueError('Missing or unsuccessful gate jobs')
    checks = api(f'{base}/commits/{sha}/check-runs?check_name=PR%20Gate&per_page=100')
    if checks['total_count'] != 1:
        raise ValueError('Missing or ambiguous PR Gate check')
    check = checks['check_runs'][0]
    if (check['app']['id'] != ACTIONS or check['conclusion'] != 'success'
            or check['url'] != gates[0]['check_run_url']):
        raise ValueError('Gate source mismatch')


def effective(base, encoded, rule_id, wanted):
    rules = api(f'{base}/rules/branches/{encoded}')
    actual = {r['type']: r.get('parameters', {}) for r in rules if r.get('ruleset_id') == rule_id}
    for rule in wanted['rules']:
        values = actual.get(rule['type'])
        if values is None or any(values.get(k) != v for k, v in rule.get('parameters', {}).items()
                                 if k != 'allowed_merge_methods'):
            raise ValueError('Rules not effective or different; inspect GitHub settings')


def protect(root, repo, branch, apply):
    if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', repo) or repo.split('/')[1] in ('.', '..'):
        raise ValueError('Use OWNER/REPO')
    origin = git(root, 'remote', 'get-url', 'origin').removesuffix('.git').lower()
    if origin not in [prefix + repo.lower() for prefix in (
            'https://github.com/', 'git@github.com:', 'ssh://git@github.com/')]:
        raise ValueError('origin does not match the requested github.com repository')
    base = 'repos/' + repo
    info = api(base)
    if info['full_name'].lower() != repo.lower():
        raise ValueError('Repository identity changed')
    methods = [method for method, key in [('merge', 'merge_commit'), ('squash', 'squash_merge'),
                                         ('rebase', 'rebase_merge')] if info['allow_' + key]]
    desired = ruleset(branch, methods)
    encoded = quote(branch, safe='')
    ref = f'{base}/branches/{encoded}'
    sha = api(ref)['commit']['sha']
    print(repo, branch, sha, json.dumps(desired, indent=2))
    existing = api(f'{base}/rulesets?per_page=100')
    if len(existing) >= 100:
        raise ValueError('Check paginated repository rules manually')
    print('Existing rules:', [r['name'] for r in existing])
    matches = [r for r in existing if r['name'] == desired['name']]
    if matches:
        if len(matches) != 1:
            raise ValueError('Ambiguous ruleset')
        current = api(f'{base}/rulesets/{matches[0]["id"]}')
        if current.get('bypass_actors') != [] or current['conditions'] != desired['conditions']:
            raise ValueError('Existing ruleset differs; not replacing it')
        effective(base, encoded, current['id'], desired)
        print('Already protected')
        return
    verify_gate(base, branch, sha)
    if not apply:
        print('Preview only; pass --apply to add this ruleset')
        return
    if api(ref)['commit']['sha'] != sha:
        raise ValueError('Branch moved; recheck CI')
    created = api(f'{base}/rulesets', desired)
    print('Created ruleset', created['id'])
    effective(base, encoded, created['id'], desired)
    print('Protection verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root')
    parser.add_argument('--branch')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        root, branch = project(args.root, args.branch)
        protect(root, args.repo, branch, args.apply)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
