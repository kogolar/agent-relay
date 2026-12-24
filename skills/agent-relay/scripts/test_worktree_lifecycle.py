"""Cleanup exercises real Git worktrees in an isolated cache."""
from job_state import Job
from runtime_state import prepare_tree
from test_execution import ExecutionFixture


class WorktreeLifecycleTests(ExecutionFixture):
    def tree(self, status='completed'):
        tree = prepare_tree(self.repo, 'test', False)
        job = Job(cwd=str(tree), origin_cwd=str(self.repo))
        job.update(status)
        return tree, job

    def test_list_and_remove_selected_clean_tree(self):
        tree, job = self.tree()
        other, _ = self.tree()
        orphan = prepare_tree(self.repo, 'orphan', False)
        rows = {r['path']: r for r in self.cli('worktrees', 'list')['worktrees']}
        self.assertEqual(rows[str(tree)]['job_id'], job.key)
        self.assertEqual(rows[str(tree)]['status'], 'completed')
        self.assertIsNone(rows[str(orphan)]['job_id'])
        self.cli('worktrees', 'remove', tree.name)
        self.assertFalse(tree.exists())
        self.assertTrue(other.exists())
        self.assertTrue(orphan.exists())
        self.cli('worktrees', 'remove', str(orphan), '--force-dirty', expected=2)

    def test_dirty_and_pending_and_active_refused(self):
        tree, _ = self.tree()
        (tree / 'app.py').write_text('changed')
        self.cli('worktrees', 'remove', str(tree), expected=2)
        self.assertTrue(tree.exists())
        self.cli('worktrees', 'remove', str(tree), '--force-dirty')
        self.assertFalse(tree.exists())
        for status in ('running', 'awaiting_acceptance'):
            candidate, _ = self.tree(status)
            self.cli('worktrees', 'remove', str(candidate), '--force-dirty', expected=2)
            self.assertTrue(candidate.exists())

    def test_locked_tree_and_external_path_refused(self):
        tree, _ = self.tree()
        owner = Job()
        with owner.stack:
            owner.claim(tree)
            self.cli('worktrees', 'remove', str(tree), '--force-dirty', expected=2)
        self.assertTrue(tree.exists())
        external = self.repo.parent / 'external-0123456789ab'
        self.git('worktree', 'add', '--detach', str(external), 'HEAD')
        self.cli('worktrees', 'remove', str(external), '--force-dirty', expected=2)
        alias = tree.parent / 'alias-0123456789ab'
        alias.symlink_to(external, target_is_directory=True)
        self.cli('worktrees', 'remove', str(alias), '--force-dirty', expected=2)
        self.assertTrue(external.exists())

    def test_ignored_changes_are_dirty_and_selection_is_preflighted(self):
        (self.repo / '.gitignore').write_text('build/\n')
        self.git('add', '.gitignore')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-m', 'ignore')
        clean, _ = self.tree()
        dirty, _ = self.tree()
        (dirty / 'build').mkdir()
        (dirty / 'build' / 'output').write_text('local')
        self.cli('worktrees', 'remove', str(clean), str(dirty), expected=2)
        self.assertTrue(clean.exists())
        self.assertTrue(dirty.exists())
        self.cli('worktrees', 'remove', str(clean), str(dirty), '--force-dirty')
        self.assertFalse(clean.exists())
        self.assertFalse(dirty.exists())

    def test_background_association_and_job_lock_refuse_removal(self):
        from worktree_lifecycle import protect_background
        tree, _ = self.tree()
        protect_background(tree)
        self.cli('worktrees', 'remove', str(tree), '--force-dirty', expected=2)
        self.assertTrue(tree.exists())
        other, job = self.tree()
        with job.track():
            job.update('completed')
            self.cli('worktrees', 'remove', str(other), '--force-dirty', expected=2)
        self.assertTrue(other.exists())

    def test_malformed_record_refuses_cleanup(self):
        tree, _ = self.tree()
        (self.cache / 'jobs' / ('a' * 32 + '.json')).write_text('{')
        self.assertEqual(len(self.cli('worktrees', 'list')['worktrees']), 1)
        self.cli('worktrees', 'remove', str(tree), '--force-dirty', expected=2)
        self.assertTrue(tree.exists())

    def test_job_record_symlink_refuses_cleanup(self):
        tree, _ = self.tree()
        (self.cache / 'jobs' / ('a' * 32 + '.json')).symlink_to(self.repo / 'app.py')
        self.cli('worktrees', 'remove', str(tree), '--force-dirty', expected=2)
        self.assertTrue(tree.exists())

    def test_foreground_worktree_allocation_is_recorded(self):
        result = self.cli('run', '--provider', 'claude', '--cwd', str(self.repo), '--prompt', 'edit',
                          '--worktree', 'worker', '--wrap-json')
        tree = result['cwd']
        self.cli('accept', result['job_id'])
        row = next(item for item in self.cli('worktrees', 'list')['worktrees'] if item['path'] == tree)
        self.assertEqual(row['job_id'], result['job_id'])
        self.assertEqual(row['status'], 'completed')
        self.cli('worktrees', 'remove', tree, '--force-dirty')

    def test_retry_check_worktrees_keep_their_owner(self):
        import json
        import sys
        marker = self.repo.parent / 'check-marker'
        check = [sys.executable, '-c',
                 f'from pathlib import Path; p=Path({str(marker)!r}); passed=p.exists(); p.touch(); exit(0 if passed else 1)']
        jobs = {'max_attempts': {'A': 2}, 'jobs': [
            {'id': 'A', 'prompt': 'edit', 'worktree': 'a', 'verify': check},
            {'id': 'B', 'prompt': 'edit', 'worktree': 'b', 'depends_on': ['A'], 'base_from': 'A'},
        ]}
        report = self.cli('parallel', '--default-cwd', str(self.repo), '--jobs-json', json.dumps(jobs))
        record = report['jobs'][0]
        self.assertEqual(len(record['attempts']), 2)
        rows = self.cli('worktrees', 'list')['worktrees']
        checks = [row for row in rows if row['path'].split('/')[-1].startswith('check-')]
        self.assertEqual(len(checks), 2)
        self.assertTrue(all(row['job_id'] == record['job_id'] for row in checks))
        self.cli('accept', record['job_id'])
        self.cli('worktrees', 'remove', *(row['path'] for row in checks))

    def test_remove_multiple_trees_when_one_was_created_from_the_other(self):
        parent, _ = self.tree()
        child = prepare_tree(parent, 'child', False)
        Job(cwd=str(child), origin_cwd=str(parent)).update('completed')
        self.cli('worktrees', 'remove', str(parent), str(child))
        self.assertFalse(parent.exists())
        self.assertFalse(child.exists())

    def test_hidden_tracked_changes_require_confirmation(self):
        for flag in ('--assume-unchanged', '--skip-worktree'):
            with self.subTest(flag=flag):
                tree, _ = self.tree()
                self.git('-C', str(tree), 'update-index', flag, 'app.py')
                (tree / 'app.py').write_text('hidden local change')
                self.cli('worktrees', 'remove', str(tree), expected=2)
                self.assertEqual((tree / 'app.py').read_text(), 'hidden local change')
                self.cli('worktrees', 'remove', str(tree), '--force-dirty')
                self.assertFalse(tree.exists())
