import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tarfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('manifest', ROOT / 'remote/deploy-manifest.py')
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)
integrity_spec = importlib.util.spec_from_file_location('integrity', ROOT / 'remote/verify-downloads.py')
integrity = importlib.util.module_from_spec(integrity_spec)
integrity_spec.loader.exec_module(integrity)


class RemoteTests(unittest.TestCase):
    def create_repo(self, directory):
        repo = Path(directory)
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        for name in manifest.BASE | manifest.LAZYVIM | {'nvim/lua/config/options.lua'}:
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('runtime\n')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        return repo

    def test_allowlist_excludes_local_and_tracked_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.create_repo(directory)
            secrets = ['opencode/.env', 'opencode/opencode.jsonc', '.claude/settings.local.json',
                       'logs/setup.log', 'nvim/db_ui/connections.lua', 'nvim/lua/db_ui/connections.lua']
            for name in secrets:
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fake-secret\n')
            subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
            files = manifest.manifest(repo)
            self.assertTrue((manifest.BASE | manifest.LAZYVIM).issubset(files))
            self.assertFalse(set(secrets) & set(files))
            self.assertNotIn('linux/optimize.sh', files)

    def test_server_manifest_ships_the_same_editor(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.create_repo(directory)
            files = set(manifest.manifest(repo, 'server'))
            self.assertTrue(manifest.BASE.issubset(files))
            self.assertTrue(manifest.LAZYVIM.issubset(files),
                            'the server runtime must carry the same LazyVim tree')
            self.assertIn('nvim/lua/config/options.lua', files)
            self.assertEqual(files, set(manifest.manifest(repo, 'workstation')))
            self.assertEqual(manifest.manifest(repo, 'workstation'), manifest.manifest(repo))
            with self.assertRaises(ValueError):
                manifest.manifest(repo, 'bogus')

    def test_refuses_symlinked_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = self.create_repo(directory)
            path = repo / 'nvim/init.lua'
            path.unlink()
            path.symlink_to(repo / 'nvim/lazyvim.json')
            with self.assertRaises(ValueError):
                manifest.manifest(repo)

    def test_remote_platform_drives_cache_and_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            script = '''
                source "$1/remote.sh"
                ssh_cmd() { case "$*" in 'uname -s') echo Linux ;; 'uname -m') echo aarch64 ;; *) cat >/dev/null ;; esac; }
                download_binaries_locally() { printf 'arch=%s cache=%s\\n' "$REMOTE_ARCH" "$1"; }
                python3() { return 0; }
                rsync_cmd() { return 0; }
                deploy_binaries
            '''
            result = subprocess.run(['bash', '-euc', script, '_', str(ROOT)],
                                    env={**os.environ, 'HOME': directory, 'XDG_CACHE_HOME': directory + '/cache'},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('arch=aarch64', result.stdout)
            self.assertIn('/linux-aarch64', result.stdout)

    def test_path_menu_returns_only_the_selected_path(self):
        script = '''source "$1/remote.sh";
            load_host_config() { printf 'host|/path one|local\\nhost|/path two|local\\n'; }
            get_host_path host'''
        result = subprocess.run(['bash', '-euc', script, '_', str(ROOT)], input='2\n', capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '/path two\n')

    def test_deploy_and_connect_abort_before_opening_a_session(self):
        script = '''
            source "$1/remote.sh"
            NO_CD=1
            init_ssh_socket() { :; }
            lock_runtime() { RUNTIME_USE=idle; }
            check_prerequisites() { :; }
            ssh_cmd() { :; }
            prepare_remote_base() { echo prepare; }
            deploy_configs() { echo configs; return 1; }
            deploy_binaries() { echo unexpected; }
            abort_remote_deploy() { echo rollback; }
            ssh_interactive() { echo unexpected; }
            "$2"
        '''
        for command in ('cmd_deploy', 'cmd_connect'):
            with self.subTest(command=command):
                result = subprocess.run(['bash', '-uc', script, '_', str(ROOT), command],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('prepare\nconfigs\nrollback\n', result.stdout)
                self.assertNotIn('unexpected', result.stdout)

    def test_neovim_preserves_runtime_and_skips_reextracting(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            downloads = home / '.portillo-remote/downloads'
            downloads.mkdir(parents=True)
            with tarfile.open(downloads / 'nvim.tar.gz', 'w:gz') as archive:
                for name, body, mode in [('bin/nvim', b'#!/bin/sh\necho NVIM-v0.11.0\n', 0o755),
                                         ('share/nvim/runtime/filetype.lua', b'-- keep runtime\n', 0o644)]:
                    member = tarfile.TarInfo('nvim-linux-arm64/' + name)
                    member.size, member.mode = len(body), mode
                    archive.addfile(member, io.BytesIO(body))
            script = '''
                export PORTILLO_INSTALLER_LIBRARY=1
                source "$1/remote/install-binaries.sh"
                mkdir -p "$REMOTE_BIN"
                install_neovim
                install_neovim
            '''
            result = subprocess.run(['bash', '-euc', script, '_', str(ROOT)],
                                    env={**os.environ, 'HOME': directory}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((home / '.portillo-remote/nvim-runtime/share/nvim/runtime/filetype.lua').exists())
            self.assertIn('extraction skipped', result.stdout)

    def test_cached_integrity_detects_corruption_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            pins = {}
            for name in integrity.FILES:
                path = cache / name
                path.write_bytes(b'cached bytes')
                pins[name] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'version': 'test'}
            (cache / '.integrity.json').write_text(json.dumps(pins))
            with patch.object(integrity, 'fetch', side_effect=AssertionError('No network expected')):
                with patch('builtins.print'):
                    integrity.verify(cache, 'aarch64')
                    (cache / 'node.tar.xz').write_bytes(b'corrupt')
                    with self.assertRaises(ValueError):
                        integrity.verify(cache, 'aarch64')

    def test_rejects_archive_traversal_and_escape_links(self):
        with self.assertRaises(ValueError):
            integrity.safe_member('../outside')
        with self.assertRaises(ValueError):
            integrity.safe_member('package/bin/tool', '../../../outside')
        integrity.safe_member('package/bin/npm', '../lib/node_modules/npm/bin/npm-cli.js')

    def test_path_deletion_is_literal_and_preserves_other_hosts(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'hosts.local.conf'
            remaining = '# keep this comment\nhostX2=/path[one]\n host.2 = /another  \n'
            config.write_text(' host.2 = /path[one]  \n' + remaining)
            script = '''source "$1/remote.sh"; HOSTS_LOCAL_CONF="$2"; FORCE=1;
                load_host_config host.2;
                delete_host_path host.2 '/path[one]'; save_host_path host.2 /another'''
            result = subprocess.run(['bash', '-euc', script, '_', str(ROOT), str(config)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('host.2|/path[one]|local\n', result.stdout)
            self.assertEqual(config.read_text(), remaining)


class RuntimeToolsetTests(unittest.TestCase):
    def test_runtime_toolset_comes_from_the_catalog(self):
        script = ('source "$1/installer/components.sh"; '
                  'remote_runtime_components workstation; printf "\\n--server--\\n"; '
                  'remote_runtime_components server')
        result = subprocess.run(['bash', '-euc', script, '_', str(ROOT)],
                                capture_output=True, text=True, check=True)
        workstation, server = result.stdout.split('\n--server--\n')
        required = [line.split()[1] for line in workstation.splitlines()
                    if line.startswith('required ')]
        self.assertEqual(required, ['nvim', 'rg', 'fd', 'fzf', 'lazygit', 'node', 'npm', 'stylua'])
        server_names = [line.split()[1] for line in server.splitlines() if line.strip()]
        self.assertEqual(server_names, ['nvim', 'rg', 'fd', 'fzf', 'lazygit', 'node', 'npm', 'stylua', 'tmux'])
        for path in (ROOT / 'remote.sh', ROOT / 'remote/install-binaries.sh'):
            text = path.read_text()
            self.assertNotIn('for bin in nvim rg', text)
            self.assertNotIn('for binary in nvim rg', text)
            self.assertIn('PORTILLO_RUNTIME_BINS', text,
                          f'{path.name} must take the toolset from the catalog')

    def test_like_flag_validates_the_runtime_profile(self):
        for value, expected in [('bogus', 2), ('', 2)]:
            with self.subTest(value=value):
                script = 'source "$1/remote.sh"; parse_args deploy fakehost --like "$2"'
                result = subprocess.run(['bash', '-euc', script, '_', str(ROOT), value],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, expected)

    def test_server_nvim_config_points_at_the_same_editor(self):
        with tempfile.TemporaryDirectory() as directory:
            script = '''
                export PORTILLO_INSTALLER_LIBRARY=1
                source "$1/remote/install-binaries.sh"
                setup_server_nvim_config
                setup_server_nvim_config
            '''
            result = subprocess.run(['bash', '-euc', script, '_', str(ROOT)],
                                    env={**os.environ, 'HOME': directory},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            link = Path(directory) / '.config/portillo-remote/nvim'
            self.assertTrue(link.is_symlink())
            self.assertTrue(str(link.readlink()).endswith('/.portillo-remote/nvim'),
                            'the server runtime must load the complete shared editor')

    def test_remote_connect_prefers_complete_installed_zsh_identity(self):
        text = (ROOT / 'remote/connect.sh').read_text()
        self.assertIn('command -v zsh', text)
        for requirement in ('$HOME/.zshrc', '$HOME/.p10k.zsh',
                            '$HOME/.oh-my-zsh/oh-my-zsh.sh'):
            self.assertIn(requirement, text)
        self.assertIn('remote_shell_kind=zsh', text)
        self.assertIn('exec "$remote_shell" -i', text)
        self.assertIn('exec "$remote_shell" --rcfile "$STATE_DIR/bashrc" -i', text)

    def test_remote_zsh_tmux_helper_keeps_the_dedicated_socket(self):
        text = (ROOT / 'zsh/.zshrc').read_text()
        branch = text.split('if [[ "${PORTILLO_REMOTE_TMUX:-0}" == 1 ]]; then', 1)[1]
        branch = branch.split('\n  fi', 1)[0]
        self.assertIn('tmux -L portillo-dots', branch)


if __name__ == '__main__':
    unittest.main()
