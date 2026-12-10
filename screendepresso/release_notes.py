"""Offline, translated notes shipped with the installed application."""
from . import __version__
from .i18n import tr


def installed_release_notes():
    return tr('What’s new in version {version}').format(version=__version__) + '\n\n' + '\n\n'.join(
        '• ' + text for text in (
            tr('ScreenDepresso starts in the background when you sign in. Disable this in Settings → Behavior.'),
            tr('Settings → Behavior lets you capture without opening the editor. Screenshots still save to the workspace and copy to the clipboard.'),
            tr('Open ScreenDepresso from the tray or its shortcut whenever you want to edit your captures.'),
        )
    )
