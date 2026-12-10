import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from screendepresso import startup


def test_source_and_frozen_startup_commands_survive_other_working_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(startup.sys, 'frozen', False, raising=False)
    command = startup.startup_command()
    assert command[-1] == '--autostart' and Path(command[1]).is_absolute()
    result = subprocess.run(command[:-1]+['--version'], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    from screendepresso import __version__
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == __version__
    monkeypatch.setattr(startup.sys, 'frozen', True, raising=False)
    assert startup.startup_command() == [str(Path(sys.executable).absolute()), '--autostart']


def test_linux_login_entry_is_per_user_idempotent_and_removable(tmp_path, monkeypatch):
    monkeypatch.setattr(startup.sys, 'platform', 'linux')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path/'config'))
    startup.configure_startup(True)
    path = tmp_path/'config/autostart/screendepresso.desktop'
    original = path.read_bytes()
    stamp = path.stat().st_mtime_ns
    assert b'--autostart' in original and b'Type=Application' in original
    startup.configure_startup(True)
    assert path.read_bytes() == original and path.stat().st_mtime_ns == stamp
    other = path.with_name('another-app.desktop')
    other.write_text('leave this application alone')
    startup.configure_startup(False)
    startup.configure_startup(False)
    assert not path.exists() and other.exists()


@pytest.mark.skipif(sys.platform != 'linux' or not shutil.which('gio') or not shutil.which('desktop-file-validate'),
                    reason='Requires the Linux desktop entry parser')
def test_linux_desktop_entry_launches_exact_arguments_without_shell_interpretation(tmp_path, monkeypatch):
    directory = tmp_path/'spaces % dollar$ quote" slash\\ accent é'
    directory.mkdir()
    script, output = directory/'probe.py', tmp_path/'argv.json'
    script.write_text('import sys,json\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))\n')
    arguments = ['literal $HOME `whoami` %f %u', 'double "quote" and \\ slash', 'ação']
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path/'config'))
    monkeypatch.setattr(startup, 'startup_command', lambda: [sys.executable, str(script), str(output), *arguments])
    startup.configure_startup(True)
    entry = tmp_path/'config/autostart/screendepresso.desktop'
    subprocess.run(['desktop-file-validate', str(entry)], check=True, capture_output=True, text=True)
    launched = subprocess.run(['gio', 'launch', str(entry)], capture_output=True, text=True, timeout=5)
    assert launched.returncode == 0, launched.stderr
    deadline = time.monotonic()+5
    while not output.exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert output.exists(), launched.stderr
    assert json.loads(output.read_text()) == arguments


def test_macos_launch_agent_keeps_arguments_and_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(startup.sys, 'platform', 'darwin')
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    command = ['/Applications/Screen Depresso.app/Contents/MacOS/ScreenDepresso', '--autostart']
    monkeypatch.setattr(startup, 'startup_command', lambda: command)
    startup.configure_startup(True)
    path = tmp_path/'Library/LaunchAgents/com.screendepresso.startup.plist'
    data = plistlib.loads(path.read_bytes())
    assert data['ProgramArguments'] == command and data['RunAtLoad']
    assert data['LimitLoadToSessionType'] == 'Aqua' and 'KeepAlive' not in data
    startup.configure_startup(False)
    startup.configure_startup(False)
    assert not path.exists()


def test_windows_uses_only_own_current_user_run_value(tmp_path, monkeypatch):
    values = {'OtherApp': 'keep'}
    accesses = []
    class Key:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    def open_key(hive, path, reserved, access):
        accesses.append((hive, path, access))
        return Key()
    def delete_value(key, name):
        if name not in values:
            raise FileNotFoundError(name)
        del values[name]
    registry = SimpleNamespace(HKEY_CURRENT_USER='HKCU', KEY_SET_VALUE=2, REG_SZ=1,
        CreateKeyEx=open_key, OpenKey=open_key,
        SetValueEx=lambda key, name, reserved, kind, value: values.update({name: (kind, value)}),
        DeleteValue=delete_value)
    monkeypatch.setitem(sys.modules, 'winreg', registry)
    monkeypatch.setattr(startup.sys, 'platform', 'win32')
    command = [r'C:\Users\User Name\ScreenDepresso\screendepresso.exe', '--autostart']
    monkeypatch.setattr(startup, 'startup_command', lambda: command)
    startup.configure_startup(True)
    assert values['ScreenDepresso'] == (1, subprocess.list2cmdline(command))
    assert all(hive == 'HKCU' and path == startup.RUN_KEY and access == 2 for hive, path, access in accesses)
    startup.configure_startup(False)
    startup.configure_startup(False)
    assert values == {'OtherApp': 'keep'}


def test_failed_atomic_registration_preserves_existing_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(startup.sys, 'platform', 'linux')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    path = tmp_path/'autostart/screendepresso.desktop'
    path.parent.mkdir()
    path.write_text('existing entry')
    def fail(*args):
        raise OSError('disk error')
    monkeypatch.setattr(startup.os, 'replace', fail)
    with pytest.raises(OSError, match='disk error'):
        startup.configure_startup(True)
    assert path.read_text() == 'existing entry'
    assert list(path.parent.iterdir()) == [path]


def test_disabled_login_launch_exits_before_constructing_gui(tmp_path):
    from screendepresso.settings import Settings
    config = tmp_path/'config'
    settings = Settings(config/'screendepresso/settings.json')
    settings.save(str(tmp_path/'captures'), settings.hotkeys,
                  behavior={'start_with_system': False, 'open_editor_after_capture': False})
    script = '''
import sys
from screendepresso import app
app.configure_startup = lambda enabled: print('startup', enabled)
app.QApplication = lambda *args: (_ for _ in ()).throw(RuntimeError('GUI must stay closed'))
sys.argv = ['screendepresso', '--autostart']
app.main()
'''
    env = dict(os.environ, XDG_CONFIG_HOME=str(config))
    result = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'startup False'
