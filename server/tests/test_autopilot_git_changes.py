"""Real local Git commits; fixture source mapping/dependency knowledge, no LLM."""
import json
import shutil
import subprocess

import pytest

from app.domains.project.sources import _ensure_codekit

_ensure_codekit()
from codekit import autopilot as engine  # noqa: E402
from codekit.autopilot import sources  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which('git') is None, reason='Local Git executable required')


class LocalGit:
    def __init__(self, directory):
        self.directory = directory
        directory.mkdir()
        self.run('init', '--initial-branch=main')
        self.run('config', 'core.autocrlf', 'false')
        hook_dir = directory / '.git/disabled-fixture-hooks'
        hook_dir.mkdir()
        self.run('config', 'core.hooksPath', str(hook_dir))
        (directory / 'src').mkdir()
        for name, value in {'lib.py': 'VALUE = 1\n', 'consumer.py': 'from lib import VALUE\n',
            'independent.py': 'INDEPENDENT = True\n', 'old_name.py': 'RENAME_ME = True\n',
            'obsolete.py': 'OBSOLETE = True\n'}.items():
            (directory / 'src' / name).write_text(value, encoding='utf-8')
        self.commits = []
        self.commit('fixture baseline')

    def run(self, *args):
        import os
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
        result = subprocess.run(['git', *args], cwd=self.directory, env=env,
            capture_output=True, timeout=15)
        assert result.returncode == 0, 'Controlled local Git command failed'
        return result.stdout.decode('utf-8').strip()

    def commit(self, message):
        self.run('add', '--all')
        self.run('-c', 'user.name=InterviewBuddy Fixture', '-c', 'user.email=fixture@local.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '-m', message)
        revision = self.run('rev-parse', 'HEAD')
        self.commits.append(revision)
        return revision

    def change_lib(self, number):
        (self.directory / 'src/lib.py').write_text(f'VALUE = {number}\n', encoding='utf-8')
        return self.commit(f'fixture dependency revision {number}')

    def manifest(self, revision):
        entries = []
        for item in self.run('ls-tree', '-r', '-z', revision).split('\0'):
            if not item:
                continue
            identity, path = item.split('\t', 1)
            mode, kind, oid = identity.split(' ', 2)
            entries.append({'path': path, 'blob_oid': oid, 'type': kind, 'mode': mode,
                'included': True, 'category': 'source', 'size': int(self.run('cat-file', '-s', oid))})
        return {'entries': entries, 'complete': True, 'target_sha': revision, 'branch': 'main',
            'repository_id': 'local-controlled-fixture', 'tree_sha': self.run('rev-parse', revision + '^{tree}')}


@pytest.fixture
def local_git(tmp_path):
    return LocalGit(tmp_path / 'controlled-git-repo')


def write_evidence(tmp_path, name, value):
    (tmp_path / 'git-change-evidence.json').write_text(json.dumps({
        'test': name, 'verification': 'actual_local_git_objects_fixture_adapters_no_remote_git_or_model',
        **value}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def test_real_git_dependency_changes_invalidate_dependents_and_rename_delete_are_not_hidden(local_git, tmp_path):
    repo = local_git
    first = repo.commits[0]
    base = repo.manifest(first)
    context = {'workspace_id': 1, 'project_id': 1, 'mode': 'incremental',
        'model_config_fingerprint': 'explicit-dependency-map-fixture', 'project': {'id': 1}}
    modules = []
    for key, path, dependencies in [('lib', 'src/lib.py', []), ('consumer', 'src/consumer.py', ['src/lib.py']),
        ('independent', 'src/independent.py', []), ('rename', 'src/old_name.py', []), ('delete', 'src/obsolete.py', [])]:
        module = {'key': key, 'paths': [path], 'dependencies': dependencies, 'dependency_scope_complete': True,
            'coverage_status': 'COMPLETE', 'provenance': engine._provenance(context), 'fixture_semantics': True}
        module['fingerprint'] = engine._module_fingerprint(context, base, module, dependencies)
        modules.append(module)
    context['baseline'] = {'snapshot': {'manifest': base, 'modules': modules}}
    second = repo.change_lib(2)
    target = repo.manifest(second)
    target['diff'] = sources.diff_manifests(base, target)
    # This is a real ancestral relation and unchanged consumers have real blob IDs.
    repo.run('merge-base', '--is-ancestor', first, second)
    before_map = {e['path']: e['blob_oid'] for e in base['entries']}
    after_map = {e['path']: e['blob_oid'] for e in target['entries']}
    assert before_map['src/consumer.py'] == after_map['src/consumer.py']
    assert before_map['src/lib.py'] != after_map['src/lib.py']
    reusable = {m['key']: engine._reusable_module(context, target, m) is not None for m in modules}
    assert reusable == {'lib': False, 'consumer': False, 'independent': True, 'rename': True, 'delete': True}
    assert repo.run('diff', '--name-status', first, second).splitlines() == ['M\tsrc/lib.py']
    for relative in ('src/old_name.py', 'src/new_name.py', 'src/obsolete.py'):
        (repo.directory / relative).resolve().relative_to(repo.directory.resolve())
    (repo.directory / 'src/old_name.py').rename(repo.directory / 'src/new_name.py')
    (repo.directory / 'src/obsolete.py').unlink()
    third = repo.commit('fixture rename and delete')
    moved = repo.manifest(third)
    moved['diff'] = sources.diff_manifests(target, moved)
    changes = moved['diff']['changes']
    assert any(c['status'] == 'renamed' and c['previous_path'] == 'src/old_name.py' and c['path'] == 'src/new_name.py' for c in changes)
    assert any(c['status'] == 'deleted' and c['path'] == 'src/obsolete.py' for c in changes)
    # The production policy conservatively invalidates semantic reuse for a
    # topology change; it never silently treats an absent old path as unchanged.
    assert all(engine._reusable_module(context, moved, m) is None for m in modules)
    write_evidence(tmp_path, 'dependency_invalidation_and_rename_delete', {
        'commit_ids': repo.commits, 'base_tree': base['tree_sha'], 'changed_tree': target['tree_sha'],
        'real_blobs_before': before_map, 'real_blobs_after': after_map,
        'dependency_change_cache_reuse': reusable, 'rename_delete_changes': changes,
        'rename_delete_conservative_invalidation': True,
        'semantic_dependency_map_is_fixture': True, 'model_calls': 0})
