import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import json
from types import SimpleNamespace
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from screendepresso import app as application
from screendepresso.app import MainWindow
from screendepresso.i18n import set_language
from screendepresso.settings import Settings, SettingsDialog, DEFAULT_HOTKEYS

app = QApplication.instance() or QApplication([])


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path/'config'))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path/'data'))
    window = MainWindow()
    window.show()
    app.processEvents()
    yield window
    window.request_quit()
    set_language('en')


def test_behavior_migration_validation_and_preservation(tmp_path):
    path = tmp_path/'settings.json'
    data = {'directory': str(tmp_path/'captures'), 'hotkeys': DEFAULT_HOTKEYS}
    path.write_text(json.dumps(data))
    settings = Settings(path)
    assert settings.behavior == {'start_with_system': True, 'open_editor_after_capture': True}
    data['behavior'] = {'start_with_system': False, 'open_editor_after_capture': 0}
    path.write_text(json.dumps(data))
    settings = Settings(path)
    assert settings.behavior == {'start_with_system': False, 'open_editor_after_capture': True}
    settings.save(settings.directory, settings.hotkeys, 'pt_BR', recording={'fps': 60})
    assert Settings(path).behavior == settings.behavior
    assert Settings(path).recording['fps'] == 60
    # A bad shortcut must not re-enable a startup preference that was disabled.
    data['hotkeys'] = {}
    path.write_text(json.dumps(data))
    assert Settings(path).behavior['start_with_system'] is False


def test_behavior_dialog_saves_both_options_and_cancel_does_not_change_them(window, monkeypatch):
    calls = []
    monkeypatch.setattr(application, 'configure_startup', calls.append)
    dialog = SettingsDialog(window)
    dialog.start_with_system.setChecked(False)
    dialog.open_editor_after_capture.setChecked(False)
    dialog.reject()
    assert calls == [] and window.settings.behavior['start_with_system']
    dialog = SettingsDialog(window)
    dialog.start_with_system.setChecked(False)
    dialog.open_editor_after_capture.setChecked(False)
    dialog.save()
    assert calls == [False]
    assert Settings().behavior == {'start_with_system': False, 'open_editor_after_capture': False}
    window.apply_settings(window.settings.directory, window.settings.hotkeys, 'pt_BR')
    assert calls == [False]  # Unrelated preferences preserve startup and capture behavior.
    assert Settings().behavior == window.settings.behavior
    restored = SettingsDialog(window)
    assert not restored.start_with_system.isChecked()
    assert not restored.open_editor_after_capture.isChecked()
    restored.reject()


@pytest.mark.parametrize('mode,screen_name', [('tela', None), ('tela', 'monitor'), ('janela', None), ('região', None)])
def test_quiet_capture_keeps_image_in_clipboard_workspace_and_editor_without_opening(window, monkeypatch, mode, screen_name):
    window.settings.behavior['open_editor_after_capture'] = False
    image = QImage(200, 120, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    image.setPixelColor(40, 30, Qt.GlobalColor.blue)
    rect = QRect(20, 10, 80, 60)
    target = ('window', rect, 42)
    monkeypatch.setattr(application, 'capture_desktop', lambda name=None: (QPixmap.fromImage(image), QRect(0, 0, 200, 120)))
    monkeypatch.setattr(application, 'windows', lambda: [target])
    expected = image.copy(rect) if mode in ('janela', 'região') else image
    monkeypatch.setattr('screendepresso.macos_backend.capture_window', lambda wid: expected)
    monkeypatch.setattr(window, 'open_editor', lambda: pytest.fail('Quiet capture must not activate the editor'))
    window.hide()
    window.take_capture(mode, target if mode == 'janela' else None, screen_name)
    if mode == 'região':
        window.selector.selected.emit(rect)
        window.selector.close()
    assert not window.isVisible()
    assert app.clipboard().image().convertToFormat(QImage.Format.Format_ARGB32) == expected
    assert window.canvas.base.isNull()  # No hidden document allocated for this capture.
    assert window._pending_capture_path == window.history.entries()[0]
    assert QImage(str(window.history.entries()[0])).convertToFormat(QImage.Format.Format_ARGB32) == expected
    assert window.list.count() == 1


def test_quiet_captures_preserve_edits_and_can_be_opened_later(window):
    image = QImage(100, 100, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    window.finish_capture(image)
    first = window.canvas
    first.objects.append({'kind': 'retângulo', 'a': [5, 5], 'b': [60, 60], 'color': '#0000ff', 'width': 3})
    edited = first.image
    window.settings.behavior['open_editor_after_capture'] = False
    image.fill(Qt.GlobalColor.green)
    window.finish_capture(image)
    image.fill(Qt.GlobalColor.blue)
    window.finish_capture(image)
    assert not window.isVisible() and window.tabs.count() == 1 and window.list.count() == 3
    assert first.image == edited
    assert app.clipboard().image() == image
    window.activate_existing_instance()
    assert window.isVisible() and window.canvas.image == image
    assert window.tabs.count() == 2 and window._pending_capture_path is None
    window.open_editor()
    assert window.tabs.count() == 2  # Reopening must not duplicate the pending image.
    window.tabs.setCurrentIndex(0)
    assert window.canvas.image == edited


def test_missing_pending_file_does_not_replace_previous_edits(window):
    image = QImage(100, 100, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    window.finish_capture(image)
    previous = window.canvas
    window.settings.behavior['open_editor_after_capture'] = False
    image.fill(Qt.GlobalColor.green)
    window.finish_capture(image)
    window._pending_capture_path.unlink()
    window.open_editor()
    assert window.isVisible() and window.canvas is previous
    assert window._pending_capture_path is None


def test_reenabling_editor_opens_current_capture_instead_of_older_pending_one(window):
    image = QImage(100, 100, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    window.settings.behavior['open_editor_after_capture'] = False
    window.finish_capture(image)
    pending = window._pending_capture_path
    image.fill(Qt.GlobalColor.blue)
    window.settings.behavior['open_editor_after_capture'] = True
    window.finish_capture(image)
    assert window.isVisible() and window.canvas.image == image
    assert window._pending_capture_path is None and window.tabs.count() == 1
    assert pending.exists() and window.list.count() == 2


@pytest.mark.parametrize('state', ['hidden', 'minimized', 'visible'])
def test_cancel_capture_restores_previous_visibility_without_changing_clipboard(window, monkeypatch, state):
    window.settings.behavior['open_editor_after_capture'] = False
    monkeypatch.setattr(application.QTimer, 'singleShot', lambda *args: None)
    if state == 'hidden':
        window.hide()
    elif state == 'minimized':
        window.showMinimized()
    app.clipboard().setText('keep clipboard')
    window.capture('região')
    window.cancel_capture()
    assert window.isVisible() == (state != 'hidden')
    assert window.isMinimized() == (state == 'minimized')
    assert not window._capture_pending and not window.history.entries()
    assert app.clipboard().text() == 'keep clipboard'


def test_failed_capture_in_background_does_not_open_workspace(window, monkeypatch):
    window.settings.behavior['open_editor_after_capture'] = False
    window.hide()
    warnings = []
    monkeypatch.setattr(application.QTimer, 'singleShot', lambda delay, callback: callback())
    monkeypatch.setattr(application, 'capture_desktop', lambda name=None: (_ for _ in ()).throw(RuntimeError('capture failed')))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    window.capture('tela')
    assert warnings == ['capture failed']
    assert not window.isVisible() and not window._capture_pending and not window.history.entries()


@pytest.mark.parametrize('failure', ['startup', 'settings'])
def test_startup_or_settings_write_failure_keeps_previous_preferences(window, monkeypatch, failure):
    window.settings.save(window.settings.directory, window.settings.hotkeys)
    original = window.settings.path.read_bytes()
    calls = []
    def configure(enabled):
        calls.append(enabled)
        if failure == 'startup':
            raise OSError('startup denied')
    monkeypatch.setattr(application, 'configure_startup', configure)
    if failure == 'settings':
        monkeypatch.setattr(window.settings, 'save', lambda *args: (_ for _ in ()).throw(OSError('settings denied')))
    with pytest.raises(OSError):
        window.apply_settings(window.settings.directory, window.settings.hotkeys,
                              behavior={'start_with_system': False, 'open_editor_after_capture': False})
    assert window.settings.behavior == {'start_with_system': True, 'open_editor_after_capture': True}
    assert window.settings.path.read_bytes() == original
    assert calls == ([False] if failure == 'startup' else [False, True])


@pytest.mark.parametrize('tray', [True, False])
def test_login_launch_stays_in_background_and_normal_launch_opens_editor(window, monkeypatch, tray):
    calls = []
    monkeypatch.setattr(application, 'MainWindow', lambda: window)
    monkeypatch.setattr(application, 'configure_startup', calls.append)
    monkeypatch.setattr(QSystemTrayIcon, 'isSystemTrayAvailable', lambda: tray)
    monkeypatch.setattr(window.tray, 'show', lambda: None)
    instance = SimpleNamespace(set_activation_handler=lambda cb: None, release=lambda: None)
    runtime = SimpleNamespace(aboutToQuit=SimpleNamespace(connect=lambda cb: None), exec=lambda: 0)
    window.hide()
    monkeypatch.setattr(application.sys, 'argv', ['screendepresso', '--autostart'])
    with pytest.raises(SystemExit):
        application.run_application(runtime, instance)
    assert not window.isVisible() if tray else window.isMinimized()
    assert calls == [True]
    monkeypatch.setattr(application.sys, 'argv', ['screendepresso'])
    with pytest.raises(SystemExit):
        application.run_application(runtime, instance)
    assert window.isVisible() and not window.isMinimized()
