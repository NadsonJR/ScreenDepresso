"""Per-user login startup, without elevated privileges or a persistent service."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_VALUE = 'ScreenDepresso'
LAUNCH_AGENT = 'com.screendepresso.startup'


def startup_command():
    executable = str(Path(sys.executable).absolute())
    if getattr(sys, 'frozen', False):
        return [executable, '--autostart']
    # An absolute launcher also works when the source checkout is not installed
    # and the login manager starts us from a different working directory.
    return [executable, str(Path(__file__).with_name('__main__.py').resolve()), '--autostart']


def desktop_exec(command):
    """Quote argv for both Desktop Entry string escaping and Exec parsing.

    This is not a shell command. Percent signs must survive field-code parsing.
    """
    result = []
    for argument in command:
        if any(c in argument for c in ('\n', '\r', '\0')):
            raise OSError('Invalid startup command.')
        argument = argument.replace('%', '%%')
        for character in ('\\', '"', '`', '$'):
            argument = argument.replace(character, '\\'+character)
        result.append('"'+argument.replace('\\', '\\\\')+'"')
    return ' '.join(result)


def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == payload:
        return
    fd, temporary = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure_startup(enabled):
    """Register/remove this application for the next login of the current user."""
    if sys.platform == 'win32':
        import winreg
        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, subprocess.list2cmdline(startup_command()))
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass
        return
    if sys.platform == 'darwin':
        path = Path.home()/'Library/LaunchAgents'/f'{LAUNCH_AGENT}.plist'
        if enabled:
            _write(path, plistlib.dumps({'Label': LAUNCH_AGENT, 'ProgramArguments': startup_command(),
                                        'RunAtLoad': True, 'LimitLoadToSessionType': 'Aqua'}))
        else:
            path.unlink(missing_ok=True)
        return
    if sys.platform.startswith('linux'):
        config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')
        path = config/'autostart/screendepresso.desktop'
        if enabled:
            content = ('[Desktop Entry]\nType=Application\nName=ScreenDepresso\n'
                       f'Exec={desktop_exec(startup_command())}\nTerminal=false\n'
                       'X-GNOME-Autostart-enabled=true\n')
            _write(path, content.encode('utf-8'))
        else:
            path.unlink(missing_ok=True)
        return
    raise OSError('System startup is not supported on this platform.')
