from .i18n import tr, mode_label, set_language, translate_tree, native_help
import os
import sys
from pathlib import Path
from PySide6.QtCore import Qt, QRect, QTimer, QSize, QUrl, QEvent
from PySide6.QtGui import QIcon, QKeySequence, QActionGroup, QAction, QColor, QImage, QPixmap, QFont, QFontDatabase, QCursor, QDesktopServices
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QFileDialog, QMessageBox, QSystemTrayIcon, QMenu, QSpinBox, QSlider, QToolBar, QDockWidget, QColorDialog, QSizePolicy, QToolButton, QWidgetAction, QFontComboBox, QFormLayout, QCheckBox
from .appearance import STYLE, dark_palette, icon as toolbar_icon
from .editor import Canvas
from .documents import CaptureTabs
from .presentation import ContextBar
from .theme import TOKENS
from .annotations import ARROW_STYLES, BUBBLE_STYLES
from .markers import MARKER_STYLES
from .settings import Settings, SettingsDialog, normalize_behavior
from .startup import configure_startup
from .hotkeys import Hotkeys
from .platform_support import capture_desktop, crop_desktop, global_hotkeys_available
from .capture_ui import Selector, WindowPicker
from .update_panel import UpdatePanel
from .recorder import ScreenRecorder, capturable_window, microphone_permission, request_microphone_permission
from .recording_ui import Countdown, RecordingBar, RegionFrame
from .workspace import WorkspaceStore as History, WorkspaceView, read_image, is_video

def windows():
    if sys.platform == 'darwin':
        from .macos_backend import windows as list_windows
        return list_windows()
    if sys.platform == 'win32':
        from .windows_backend import windows as list_windows
        return list_windows(with_ids=True)
    from Xlib import X, display
    connection = display.Display()
    try:
        root = connection.screen().root
        prop = root.get_full_property(connection.intern_atom('_NET_CLIENT_LIST'), X.AnyPropertyType)
        result = []
        for wid in prop.value if prop is not None else []:
            try:
                window = connection.create_resource_object('window', int(wid))
                title = window.get_wm_name() or ''
                pid = window.get_full_property(connection.intern_atom('_NET_WM_PID'), X.AnyPropertyType)
                if pid is not None and len(pid.value) and int(pid.value[0]) == os.getpid():
                    continue
                if window.get_attributes().map_state != X.IsViewable:
                    continue
                utf8 = window.get_full_property(connection.intern_atom('_NET_WM_NAME'), X.AnyPropertyType)
                if utf8 is not None:
                    title = bytes(utf8.value).decode('utf-8', errors='replace')
                elif isinstance(title, bytes):
                    title = title.decode(errors='replace')
                if title and title != 'ScreenDepresso':
                    geometry = window.get_geometry()
                    position = root.translate_coords(window, 0, 0)
                    result.append((title, QRect(position.x, position.y, geometry.width, geometry.height), int(wid)))
            except Exception:
                continue
        return result
    finally:
        connection.close()

def activate_window(wid):
    if sys.platform == 'darwin':
        from .macos_backend import activate_window as activate
        return activate(wid)
    if sys.platform == 'win32':
        from .windows_backend import activate_window as activate
        return activate(wid)
    from Xlib import X, display, protocol
    connection = display.Display()
    try:
        root = connection.screen().root
        window = connection.create_resource_object('window', wid)
        event = protocol.event.ClientMessage(window=window, client_type=connection.intern_atom('_NET_ACTIVE_WINDOW'),
                                             data=(32, [2, X.CurrentTime, 0, 0, 0]))
        root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        window.configure(stack_mode=X.Above)
        connection.sync()
    finally:
        connection.close()

class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.settings = Settings()
        set_language(self.settings.language)
        self.setWindowTitle('ScreenDepresso')
        self._quitting = False
        self._capture_pending = False
        self._capture_restore_state = None
        self._pending_capture_path = None
        self.setPalette(dark_palette())
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
        font.setPixelSize(13)
        self.setFont(font)
        self.setStyleSheet(STYLE)
        self.resize(1280, 840)
        self.history = History(self.settings.directory, self.settings.workspace_limit)
        self.tabs = CaptureTabs(self)
        self._active_canvas = None
        self.tool_actions = {}
        self.tool_group = QActionGroup(self)
        self.tool_group.setExclusive(True)
        ribbon = QToolBar(tr('Actions'), self)
        ribbon.setObjectName('ribbon')
        ribbon.setMovable(False)
        ribbon.setFont(self.font())
        self.ribbon = ribbon
        ribbon.setIconSize(QSize(36, 36))
        ribbon.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, ribbon)

        def add_action(bar, title, symbol, callback, color=TOKENS['accent'], shortcut=None):
            action = QAction(toolbar_icon(symbol, color, plate=bar is ribbon), title, self)
            action.triggered.connect(callback)
            action.setProperty('hoverShortcut', shortcut or '')
            action.setToolTip(title + (f' ({QKeySequence(shortcut).toString(QKeySequence.SequenceFormat.NativeText)})' if shortcut else ''))
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
            bar.addAction(action)
            return action
        add_action(ribbon, tr('Save'), 'save', self.save, TOKENS['success_surface'], 'Ctrl+S')
        add_action(ribbon, tr('Copy image'), 'copy', self.copy, TOKENS['success_surface'], 'Ctrl+C')
        add_action(ribbon, tr('Paste image'), 'paste', self.paste, TOKENS['success_surface'], 'Ctrl+V')
        ribbon.addSeparator()
        add_action(ribbon, tr('Undo'), 'undo', lambda: self.canvas.undo(), TOKENS['warning_surface'], 'Ctrl+Z')
        add_action(ribbon, tr('Redo'), 'redo', lambda: self.canvas.redo(), TOKENS['warning_surface'], 'Ctrl+Y')
        add_action(ribbon, tr('Crop'), 'crop', lambda: self.choose_tool('recorte'))
        ribbon.addSeparator()
        full_screen_action = add_action(ribbon, tr('Full screen'), 'monitor', lambda: self.capture('tela'))
        self.monitor_menu = QMenu(ribbon)
        self.monitor_menu.aboutToShow.connect(self.refresh_monitor_menu)
        full_screen_button = ribbon.widgetForAction(full_screen_action)
        full_screen_button.setMenu(self.monitor_menu)
        full_screen_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        add_action(ribbon, tr('Window'), 'window', lambda: self.capture('janela'))
        add_action(ribbon, tr('Region'), 'region', lambda: self.capture('região'))
        ribbon.addSeparator()
        self.record_action = add_action(ribbon, tr('Record'), 'record', self.record_clicked, TOKENS['danger'])
        self.record_action.setToolTip(tr('Record the screen'))
        self.record_menu = QMenu(ribbon)
        self.record_menu.setToolTipsVisible(True)
        self.record_menu.aboutToShow.connect(self.refresh_record_menu)
        self.record_button = ribbon.widgetForAction(self.record_action)
        self.record_button.setMenu(self.record_menu)
        self.record_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        ribbon.addSeparator()
        add_action(ribbon, tr('Settings'), 'settings', self.open_settings)
        tools = QToolBar(tr('Tools'), self)
        tools.setObjectName('tools')
        tools.setMovable(False)
        tools.setFont(self.font())
        self.tools = tools
        tools.setIconSize(QSize(32, 32))
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(Qt.ToolBarArea.LeftToolBarArea, tools)
        for name, label, symbol in [('selecionar', tr('Select / move'), 'hand'), ('seta', tr('Arrow'), 'arrow'), ('retângulo', tr('Rectangle'), 'rectangle'), ('texto', tr('Text — drag and type'), 'A'), ('balao', tr('Speech balloon'), 'bubble:oval'), ('numero', tr('Numbered markers'), '1'), ('desfoque', tr('Blur outside selection'), 'blur')]:
            action = add_action(tools, label, symbol, lambda checked=False, t=name: self.choose_tool(t),
                                TOKENS['danger'] if name in ('seta','retângulo','numero','texto') else TOKENS['secondary'])
            short = {'selecionar':'Select / move', 'seta':'Arrow', 'retângulo':'Rectangle', 'texto':'Text',
                     'balao':'Balloon', 'numero':'Numbers', 'desfoque':'Blur'}[name]
            action.setProperty('toolLabel', short)
            action.setIconText(tr(short))
            action.setCheckable(True)
            self.tool_group.addAction(action)
            self.tool_actions[name] = action
        self.color_actions = {}
        for name, label, callback in [('numero', 'Marker color…', self.choose_marker_color), ('retângulo', 'Rectangle color…', self.choose_rectangle_color), ('seta', 'Arrow color…', self.choose_arrow_color)]:
            button = tools.widgetForAction(self.tool_actions[name])
            menu = QMenu(button)
            menu.setToolTipsVisible(True)
            color_action = menu.addAction(tr(label), callback)
            color_action.setToolTip(tr(label))
            self.color_actions[name] = color_action
            button.setMenu(menu)
            button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.setup_bubble_menu(tools)
        self.setup_text_menu(tools)
        self.setup_arrow_menu(tools)
        self.setup_rectangle_menu(tools)
        self.setup_marker_menu(tools)
        self.display_marker_color(self.canvas.marker_color)
        self.display_rectangle_color(self.canvas.rectangle_color)
        self.display_arrow_color(self.canvas.arrow_color)
        self.tool_actions[self.canvas.tool].setChecked(True)
        delete_action = QAction(tr('Delete object (Delete)'), self)
        delete_action.setShortcut(QKeySequence('Delete'))
        delete_action.triggered.connect(lambda: self.canvas.delete_selected())
        self.addAction(delete_action)
        container = QWidget()
        container.setObjectName('editorShell')
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.tool_hint = QLabel(tr('Arrow • Drag on the image to draw'))
        self.tool_hint.setWordWrap(True)
        self.tool_hint.setMinimumWidth(0)
        self.tool_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.blur_menu = QMenu(tools)
        self.blur_menu.setObjectName('blurMenu')
        blur_panel = QWidget()
        blur_layout = QVBoxLayout(blur_panel)
        blur_label = QLabel(tr('Blur strength:'))
        blur_label.setToolTip(tr('Select a blur effect to change its strength.'))
        blur_layout.addWidget(blur_label)
        self.blur_slider = QSlider(Qt.Orientation.Horizontal)
        self.blur_slider.setRange(1, 100)
        self.blur_slider.setValue(14)
        self.blur_slider.setFixedWidth(150)
        self.blur_slider.setToolTip(tr('Select a blur effect to change its strength.'))
        blur_layout.addWidget(self.blur_slider)
        self.blur_strength = QSpinBox()
        self.blur_strength.setToolTip(tr('Blur strength (1–100)'))
        self.blur_strength.setRange(1, 100)
        self.blur_strength.setValue(14)
        self.blur_strength.valueChanged.connect(lambda value: self.canvas.set_blur_radius(value))
        self.blur_slider.valueChanged.connect(self.blur_strength.setValue)
        self.blur_strength.valueChanged.connect(self.blur_slider.setValue)
        blur_layout.addWidget(self.blur_strength)
        blur_action = QWidgetAction(self.blur_menu)
        blur_action.setDefaultWidget(blur_panel)
        self.blur_menu.addAction(blur_action)
        self.blur_menu.addSeparator()
        self.blur_areas = {}
        self.blur_menu.aboutToShow.connect(self.display_blur_options)
        blur_areas_group = QActionGroup(self.blur_menu)
        blur_areas_group.setExclusive(True)
        for inside, label in [(False, 'Blur outside selection'), (True, 'Blur inside selection')]:
            action = self.blur_menu.addAction(tr(label))
            action.setCheckable(True)
            action.setToolTip(tr('Changes the selected blur effect and the next areas you draw.'))
            action.triggered.connect(lambda checked=False, value=inside: self.canvas.set_blur_inside(value))
            blur_areas_group.addAction(action)
            self.blur_areas[inside] = action
        self.blur_menu.addSeparator()
        self.blur_modes = {}
        blur_modes_group = QActionGroup(self.blur_menu)
        blur_modes_group.setExclusive(True)
        for mode, label in [('shared', 'Shared blur layer'), ('sequential', 'Sequential blur (legacy)')]:
            action = self.blur_menu.addAction(tr(label))
            action.setCheckable(True)
            action.setToolTip(tr(label))
            action.triggered.connect(lambda checked=False, m=mode: self.canvas.set_blur_mode(m))
            blur_modes_group.addAction(action)
            self.blur_modes[mode] = action
        blur_button = tools.widgetForAction(self.tool_actions['desfoque'])
        blur_button.setMenu(self.blur_menu)
        blur_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.context_bar = ContextBar(self)
        layout.addWidget(self.context_bar)
        layout.addWidget(self.tabs, 1)
        self.setCentralWidget(container)
        self.workspace = WorkspaceView(self.history, self)
        self.list = self.workspace.grid
        self.list.itemDoubleClicked.connect(self.open_history)
        self.workspace.open_requested.connect(self.play_video)
        self.history_dock = QDockWidget(tr('Workspace'), self)
        self.history_dock.setObjectName('workspace')
        self.history_dock.setWidget(self.workspace)
        self.history_dock.setMinimumWidth(320)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.history_dock)
        history_action = self.history_dock.toggleViewAction()
        history_action.setIcon(toolbar_icon('workspace'))
        history_action.setText(tr('Workspace'))
        history_action.setToolTip(tr('Workspace'))
        ribbon.addAction(history_action)
        for bar in (ribbon, tools):
            for action in bar.actions():
                button = bar.widgetForAction(action)
                if isinstance(button, QToolButton):
                    button.setFont(self.font())
                    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    if bar is ribbon and button.menu() is not None:
                        button.setProperty('ribbonMenu', True)
                        button.installEventFilter(self)
        self.dimensions = QLabel(tr('No image • Capture a screen to get started'))
        zoom_panel = QWidget()
        zoom_layout = QHBoxLayout(zoom_panel)
        zoom_layout.setContentsMargins(0, 0, 8, 0)
        zoom_layout.addWidget(QLabel(tr('Zoom')))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(10, 400)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(150)
        self.zoom_slider.setToolTip(tr('Zoom the active capture (10–400%)'))
        self.zoom_slider.valueChanged.connect(self.change_zoom)
        zoom_layout.addWidget(self.zoom_slider)
        self.zoom_label = QLabel('100%')
        self.zoom_label.setMinimumWidth(45)
        zoom_layout.addWidget(self.zoom_label)
        zoom_layout.addStretch()
        self.statusBar().addPermanentWidget(zoom_panel, 0)
        self.tool_hint.setWordWrap(False)
        self.statusBar().addPermanentWidget(self.tool_hint, 1)
        self.statusBar().messageChanged.connect(self.status_message_changed)
        self.statusBar().addPermanentWidget(self.dimensions)
        from . import __version__
        self.version_label = QLabel(f'v{__version__}')
        self.version_label.setToolTip(tr('Application version'))
        self.statusBar().addPermanentWidget(self.version_label)
        self.tabs.currentChanged.connect(self.tab_changed)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.close_requested.connect(self.close_tabs)
        for label, shortcut, callback in [
            ('Close tab', 'Ctrl+W', lambda: self.close_tab(self.tabs.currentIndex())),
            ('Next tab', 'Ctrl+Tab', lambda: self.tabs.cycle(1)),
            ('Previous tab', 'Ctrl+Shift+Tab', lambda: self.tabs.cycle(-1)),
        ]:
            action = QAction(tr(label), self)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(callback)
            self.addAction(action)
        self.tab_changed(self.tabs.currentIndex())
        self.refresh()
        self._settings_dialog = None
        self.update_panel = UpdatePanel(self)
        self.update_panel.hide()
        self.update_panel.quit_requested.connect(self.request_quit)
        QApplication.instance().aboutToQuit.connect(self.update_panel.shutdown)
        self.recorder = ScreenRecorder(self)
        self.recorder.state_changed.connect(self.recording_state_changed)
        self.recorder.saved.connect(self.recording_saved)
        self.recorder.failed.connect(self.recording_failed)
        self.recorder.discarded.connect(self.recording_finished)
        self.recording_bar = None
        self.region_frame = None
        self.countdown = None
        self.last_recording = None
        self._restore_after_recording = False
        self.hotkeys = Hotkeys()
        self.hotkeys.capture.connect(self.capture)
        self.hotkeys.failed.connect(lambda message: self.statusBar().showMessage(message))
        QApplication.instance().aboutToQuit.connect(self.hotkeys.stop)
        self.show_shortcuts()
        if global_hotkeys_available() and '--smoke-test' not in sys.argv:
            try:
                self.hotkeys.configure(self.settings.hotkeys)
            except Exception as exc:
                self.statusBar().showMessage(f"{tr('Hotkeys unavailable: ')}{exc}")
        icon = toolbar_icon('camera', TOKENS['danger'])
        self.setWindowIcon(icon)
        self.tray = QSystemTrayIcon(icon, self)
        menu = QMenu(self)
        menu.addAction(tr('Open'), self.open_editor)
        for mode in ['tela', 'janela', 'região']:
            menu.addAction(tr({'tela': 'Capture full screen', 'janela': 'Capture window', 'região': 'Capture region'}[mode]), lambda m=mode: self.capture(m))
        menu.addSeparator()
        self.tray_record_menu = menu.addMenu(toolbar_icon('record', TOKENS['danger'], plate=False), tr('Record screen'))
        self.tray_record_menu.aboutToShow.connect(lambda: self.refresh_record_menu(self.tray_record_menu))
        self.tray_stop_action = menu.addAction(toolbar_icon('stop', TOKENS['danger'], plate=False), tr('Stop recording'), lambda: self.recorder.stop())
        self.tray_stop_action.setVisible(False)
        menu.addSeparator()
        menu.addAction(tr('Settings'), self.open_settings)
        menu.addAction(tr('Check for updates'), self.check_updates)
        menu.addAction(tr('About'), self.show_about)
        menu.addSeparator()
        menu.addAction(tr('Quit'), self.request_quit)
        menu.setToolTipsVisible(True)
        for action in menu.actions():
            action.setToolTip(action.text())
        self.tray.setToolTip('ScreenDepresso')
        self.tray.activated.connect(self.tray_activated)
        self.tray.messageClicked.connect(self.open_last_recording)
        self.tray.setContextMenu(menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def open_editor(self):
        if self._quitting:
            return
        if self._pending_capture_path is not None:
            path, self._pending_capture_path = self._pending_capture_path, None
            image = read_image(path)
            if not image.isNull():
                self.tabs.open_image(image, path, capture=True)
                self.update_dimensions()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    @property
    def canvas(self):
        return self.tabs.canvas

    @property
    def scroll(self):
        return self.tabs.currentWidget()

    def tab_changed(self, index):
        if index < 0:
            return
        if self._active_canvas is not None and self._active_canvas is not self.canvas:
            self._active_canvas.finish_text()
        canvas = self.canvas
        if not canvas.property('windowSignalsConnected'):
            for signal, callback in [
                (canvas.changed, self.update_dimensions),
                (canvas.tool_changed, self.sync_tool),
                (canvas.marker_color_changed, self.display_marker_color),
                (canvas.rectangle_color_changed, self.display_rectangle_color),
                (canvas.arrow_color_changed, self.display_arrow_color),
                (canvas.blur_selected, self.display_blur_radius),
                (canvas.bubble_changed, self.display_bubble_format),
                (canvas.text_format_changed, self.display_text_format),
                (canvas.zoom_changed, self.display_zoom),
                (canvas.arrow_style_changed, self.display_arrow_style),
                (canvas.blur_settings_changed, self.display_blur_options),
                (canvas.rectangle_format_changed, self.display_rectangle_format),
                (canvas.marker_style_changed, self.display_marker_style),
                (canvas.drop_failed, lambda message: self.statusBar().showMessage(message, 4000)),
                (canvas.blur_rendering, self.blur_preview_status),
            ]:
                signal.connect(lambda *args, c=canvas, f=callback: self.update_editor_controls(f, *args) if self.tabs.currentIndex() >= 0 and self.canvas is c else None)
            canvas.setProperty('windowSignalsConnected', True)
        self._active_canvas = canvas
        self.sync_tool(canvas.tool)
        self.display_marker_color(canvas.marker_color)
        self.display_rectangle_color(canvas.rectangle_color)
        self.display_arrow_color(canvas.arrow_color)
        selected = canvas.objects[canvas.selected] if canvas.selected is not None else None
        self.display_blur_radius(selected['radius'] if selected is not None and selected['kind'] == 'desfoque' else canvas.blur_radius)
        self.display_bubble_format()
        self.display_text_format()
        self.display_zoom(round(canvas.zoom*100))
        self.display_arrow_style()
        self.display_blur_options()
        self.display_rectangle_format()
        self.display_marker_style()
        self.update_dimensions()
        self.tabs.retranslate()
        self.context_bar.refresh()
        self.blur_preview_status(canvas.blur_preview.busy)

    def blur_preview_status(self, busy):
        engine = self.canvas.blur_preview
        busy = busy and engine.busy and not (engine.future is not None and engine.future.done())
        message = tr('Preparing full-resolution blur…')
        if busy:
            self.statusBar().showMessage(message)
        elif self.statusBar().currentMessage() == message:
            self.statusBar().clearMessage()

    def update_editor_controls(self, callback, *args):
        callback(*args)
        self.context_bar.refresh()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched.property('ribbonMenu'):
            # Qt style sheets treat percentage widths as fixed pixel values.
            # Use the real logical width, including after locale/style changes.
            style = f'QToolButton::menu-button {{ width: {event.size().width()}px; }}'
            if watched.styleSheet() != style:
                watched.setStyleSheet(style)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow_toolbars()

    def reflow_toolbars(self):
        if hasattr(self, 'tools'):
            compact = self.width() < 1120
            self.ribbon.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if compact else Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            self.tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if self.width() < 900 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            width = max([176] + [self.tools.widgetForAction(action).fontMetrics().horizontalAdvance(action.iconText())+64
                                 for action in self.tool_actions.values()])
            for action in self.tool_actions.values():
                self.tools.widgetForAction(action).setFixedWidth(56 if self.width() < 900 else width)

    def open_image_file(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('Open image'), str(self.history.directory),
            tr('Images')+' (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff)', '', QFileDialog.Option.DontUseNativeDialog)
        if not path:
            return
        image = read_image(path)
        if image.isNull():
            self.statusBar().showMessage(tr('Could not open this image.'), 4000)
            return
        self.tabs.open_image(image, path)
        self.update_dimensions()

    def close_tab(self, index):
        if index < 0 or index >= self.tabs.count():
            return False
        self.tabs.setCurrentIndex(index)
        self.canvas.finish_text()
        if self.tabs.is_dirty(self.tabs.currentWidget()):
            answer = QMessageBox.question(
                self, tr('Close tab'), tr('Save changes before closing this tab?'),
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save)
            if answer == QMessageBox.StandardButton.Cancel:
                return False
            if answer == QMessageBox.StandardButton.Save and not self.save():
                return False
        # Clear the reference before Qt destroys the closed canvas.
        self._active_canvas = None
        self.tabs.remove_document(index)
        return True

    def close_tabs(self, operation, page):
        if self.tabs.indexOf(page) < 0 or operation not in ('all', 'this', 'others'):
            return
        pages = [self.tabs.widget(i) for i in range(self.tabs.count())]
        if operation == 'this':
            pages = [page]
        elif operation == 'others':
            pages.remove(page)
        for target in pages:
            if not self.close_tab(self.tabs.indexOf(target)):
                break
        else:
            if operation == 'others':
                self.tabs.setCurrentWidget(page)

    def activate_existing_instance(self):
        self.open_editor()
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            dialog.showNormal()
            dialog.raise_()
            dialog.activateWindow()

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_editor()

    def open_settings(self, updates=False):
        dialog = self._settings_dialog
        if dialog is None:
            dialog = SettingsDialog(self)
            self._settings_dialog = dialog
            dialog.finished.connect(lambda result, d=dialog: self.settings_closed(d))
        if updates:
            dialog.show_updates()
        dialog.showNormal()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def settings_closed(self, dialog):
        if self._settings_dialog is dialog:
            self._settings_dialog = None
        dialog.deleteLater()

    def check_updates(self):
        self.open_settings(updates=True)
        self.update_panel.check_for_updates()

    def show_about(self):
        from . import __version__
        QMessageBox.information(self, 'ScreenDepresso', f'ScreenDepresso {__version__}\nWindows / Linux X11 / macOS')

    def ask_close_action(self):
        from .close_dialog import CloseDialog
        dialog = CloseDialog(self, QSystemTrayIcon.isSystemTrayAvailable())
        dialog.exec()
        return dialog.choice

    def minimize_to_background(self):
        self.canvas.finish_text()
        if self._settings_dialog is not None:
            self._settings_dialog.hide()
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
            self.hide()
        else:
            self.showMinimized()

    def stop_background_services(self):
        if self.countdown is not None:
            self.countdown.cancel()
        if self.recorder.active:
            self.recorder.wait_stopped()
        self.close_recording_overlays()
        self.hotkeys.stop()
        self.workspace.stop()
        self.tray.hide()
        if hasattr(self, 'selector'):
            self.selector.close()

    def _quit_application(self):
        QApplication.instance().quit()

    def request_quit(self):
        self._quitting = True
        self.canvas.finish_text()
        if self._settings_dialog is not None:
            self._settings_dialog.reject()
        self.stop_background_services()
        self.hide()
        self._quit_application()

    def closeEvent(self, event):
        if self._quitting:
            event.accept()
            return
        choice = self.ask_close_action()
        if choice == 'minimize':
            event.ignore()
            self.minimize_to_background()
        elif choice == 'quit':
            self.request_quit()
            event.accept()
        else:
            event.ignore()

    def choose_tool(self, name):
        self.statusBar().clearMessage()
        self.canvas.tool = name

    def setup_bubble_menu(self, tools):
        button = tools.widgetForAction(self.tool_actions['balao'])
        self.bubble_menu = QMenu(button)
        self.bubble_menu.setToolTipsVisible(True)
        self.bubble_styles = {}
        group = QActionGroup(self.bubble_menu)
        group.setExclusive(True)
        for style, label in BUBBLE_STYLES.items():
            action = self.bubble_menu.addAction(toolbar_icon('bubble:'+style), tr(label))
            action.setCheckable(True)
            action.setToolTip(tr(label))
            action.triggered.connect(lambda checked=False, s=style: self.choose_bubble_style(s))
            group.addAction(action)
            self.bubble_styles[style] = action
        self.bubble_menu.addSeparator()
        for key, label in [('fill', 'Balloon fill color…'), ('outline', 'Balloon outline color…')]:
            action = self.bubble_menu.addAction(tr(label), lambda k=key: self.choose_bubble_color(k))
            action.setToolTip(tr(label))
        button.setMenu(self.bubble_menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)

    def setup_rectangle_menu(self, tools):
        menu = tools.widgetForAction(self.tool_actions['retângulo']).menu()
        menu.addSeparator()
        panel = QWidget()
        form = QFormLayout(panel)
        self.rectangle_width = QSpinBox()
        self.rectangle_width.setRange(1, 40)
        self.rectangle_width.setSuffix(' px')
        self.rectangle_width.setMinimumWidth(110)
        self.rectangle_width.setKeyboardTracking(False)
        self.rectangle_width.setToolTip(tr('Border thickness'))
        self.rectangle_width.valueChanged.connect(lambda width: self.canvas.set_rectangle_format(width=width))
        form.addRow(tr('Border thickness'), self.rectangle_width)
        self.rectangle_rounded = QCheckBox(tr('Rounded corners'))
        self.rectangle_rounded.setToolTip(tr('Rounded corners'))
        self.rectangle_rounded.toggled.connect(lambda rounded: self.canvas.set_rectangle_format(rounded=rounded))
        form.addRow(self.rectangle_rounded)
        self.rectangle_radius = QSpinBox()
        self.rectangle_radius.setRange(1, 100)
        self.rectangle_radius.setSuffix(' px')
        self.rectangle_radius.setKeyboardTracking(False)
        self.rectangle_radius.setToolTip(tr('Corner radius'))
        self.rectangle_radius.valueChanged.connect(lambda radius: self.canvas.set_rectangle_format(radius=radius))
        form.addRow(tr('Corner radius'), self.rectangle_radius)
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)

    def display_rectangle_format(self):
        canvas = self.canvas
        obj = canvas.objects[canvas.selected] if canvas.selected is not None else None
        values = obj if obj is not None and obj['kind'] == 'retângulo' else canvas.rectangle_format
        for widget, value in [(self.rectangle_width, values.get('width', 4)),
                              (self.rectangle_rounded, values.get('rounded', False)),
                              (self.rectangle_radius, values.get('radius', 12))]:
            widget.blockSignals(True)
            if widget is self.rectangle_rounded:
                widget.setChecked(value)
            else:
                widget.setValue(value)
            widget.blockSignals(False)
        self.rectangle_radius.setEnabled(values.get('rounded', False))
        self.display_rectangle_color(values.get('color', canvas.rectangle_color))

    def setup_marker_menu(self, tools):
        menu = tools.widgetForAction(self.tool_actions['numero']).menu()
        menu.addSeparator()
        self.marker_styles = {}
        group = QActionGroup(menu)
        group.setExclusive(True)
        for style, label in MARKER_STYLES.items():
            action = menu.addAction(toolbar_icon('marker:'+style), tr(label))
            action.setCheckable(True)
            action.setToolTip(tr(label))
            action.triggered.connect(lambda checked=False, s=style: self.choose_marker_style(s))
            group.addAction(action)
            self.marker_styles[style] = action

    def choose_marker_style(self, style):
        self.canvas.set_marker_style(style)
        if self.canvas.selected is None or self.canvas.objects[self.canvas.selected]['kind'] != 'numero':
            self.choose_tool('numero')

    def current_marker_style(self):
        canvas = self.canvas
        obj = canvas.objects[canvas.selected] if canvas.selected is not None else None
        return obj.get('style', 'circle') if obj is not None and obj['kind'] == 'numero' else canvas.marker_style

    def display_marker_style(self):
        self.marker_styles[self.current_marker_style()].setChecked(True)
        self.display_marker_color(self.canvas.marker_color)

    def current_bubble_format(self):
        canvas = self.canvas
        if canvas.selected is not None and canvas.objects[canvas.selected]['kind'] == 'balao':
            return canvas.objects[canvas.selected]
        return canvas.bubble_format

    def choose_bubble_style(self, style):
        self.canvas.set_bubble_format(style=style)
        if self.canvas.selected is None or self.canvas.objects[self.canvas.selected]['kind'] != 'balao':
            self.choose_tool('balao')

    def choose_bubble_color(self, key):
        color = QColorDialog.getColor(QColor(self.current_bubble_format()[key]), self,
                                      tr('Balloon fill color…' if key == 'fill' else 'Balloon outline color…'),
                                      QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.canvas.set_bubble_format(**{key: color})

    def display_bubble_format(self):
        values = self.current_bubble_format()
        self.bubble_styles[values['style']].setChecked(True)
        self.tool_actions['balao'].setIcon(toolbar_icon('bubble:'+values['style'], TOKENS['accent'], plate=False))

    def setup_text_menu(self, tools):
        button = tools.widgetForAction(self.tool_actions['texto'])
        self.text_menu = QMenu(button)
        self.text_menu.setToolTipsVisible(True)
        panel = QWidget()
        form = QFormLayout(panel)
        self.text_font = QFontComboBox()
        self.text_font.setToolTip(tr('Font family'))
        self.text_font.setCurrentFont(QFont(self.canvas.text_format['font_family']))
        self.text_font.currentFontChanged.connect(lambda font: self.canvas.set_text_format(font_family=font.family()))
        form.addRow(tr('Font family'), self.text_font)
        self.text_size = QSpinBox()
        self.text_size.setRange(6, 200)
        self.text_size.setValue(24)
        self.text_size.setSuffix(' px')
        self.text_size.setMinimumWidth(115)
        self.text_size.setToolTip(tr('Font size'))
        self.text_size.valueChanged.connect(lambda size: self.canvas.set_text_format(font_size=size))
        form.addRow(tr('Font size'), self.text_size)
        action = QWidgetAction(self.text_menu)
        action.setDefaultWidget(panel)
        self.text_menu.addAction(action)
        self.text_color_action = self.text_menu.addAction(tr('Text color…'), self.choose_text_color)
        self.text_color_action.setToolTip(tr('Text color…'))
        button.setMenu(self.text_menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)

    def choose_text_color(self):
        color = QColorDialog.getColor(QColor(self.canvas.current_text_format().get('color', '#ef233c')), self,
                                      tr('Text color…'), QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.canvas.set_text_format(color=color)

    def display_text_format(self):
        values = self.canvas.current_text_format()
        self.text_font.blockSignals(True)
        self.text_font.setCurrentFont(QFont(values.get('font_family', QFont().family())))
        self.text_font.blockSignals(False)
        self.text_size.blockSignals(True)
        self.text_size.setValue(values.get('font_size', 24))
        self.text_size.blockSignals(False)
        self.tool_actions['texto'].setIcon(toolbar_icon('A', values.get('color', '#ef233c'), plate=False))
        self.text_color_action.setIcon(toolbar_icon('A', values.get('color', '#ef233c')))

    def change_zoom(self, percent):
        self.scroll.set_zoom(percent)

    def setup_arrow_menu(self, tools):
        menu = tools.widgetForAction(self.tool_actions['seta']).menu()
        menu.addSeparator()
        self.arrow_styles = {}
        group = QActionGroup(menu)
        group.setExclusive(True)
        for style, label in ARROW_STYLES.items():
            action = menu.addAction(toolbar_icon('arrow:'+style), tr(label))
            action.setCheckable(True)
            action.setToolTip(tr(label))
            action.triggered.connect(lambda checked=False, s=style: self.choose_arrow_style(s))
            group.addAction(action)
            self.arrow_styles[style] = action

    def choose_arrow_style(self, style):
        self.canvas.set_arrow_style(style)
        if self.canvas.selected is None or self.canvas.objects[self.canvas.selected]['kind'] != 'seta':
            self.choose_tool('seta')

    def display_arrow_style(self):
        obj = self.canvas.objects[self.canvas.selected] if self.canvas.selected is not None else None
        style = obj.get('style', 'classic') if obj is not None and obj['kind'] == 'seta' else self.canvas.arrow_style
        self.arrow_styles[style].setChecked(True)
        self.display_arrow_color(obj.get('color', '#ef233c') if obj is not None and obj['kind'] == 'seta' else self.canvas.arrow_color)

    def display_blur_options(self):
        self.blur_modes[self.canvas.blur_mode].setChecked(True)
        selected = self.canvas.objects[self.canvas.selected] if self.canvas.selected is not None else None
        inside = selected.get('inside', False) if selected is not None and selected['kind'] == 'desfoque' else self.canvas.blur_inside
        self.blur_areas[inside].setChecked(True)
        label = tr('Blur inside selection') if inside else tr('Blur outside selection')
        self.tool_actions['desfoque'].setText(label)
        self.tool_actions['desfoque'].setToolTip(label)
        self.display_blur_radius(selected['radius'] if selected is not None and selected['kind'] == 'desfoque' else self.canvas.blur_radius)
        self.sync_tool(self.canvas.tool)

    def display_zoom(self, percent):
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(percent)
        self.zoom_slider.blockSignals(False)
        self.zoom_label.setText(f'{percent}%')

    def sync_tool(self, name):
        if name in self.tool_actions:
            self.tool_actions[name].setChecked(True)
        else:
            self.tool_group.setExclusive(False)
            for action in self.tool_actions.values():
                action.setChecked(False)
            self.tool_group.setExclusive(True)
        hints = {'selecionar': tr('Select • Drag to move; use handles to resize'), 'texto': tr('Text • Drag a box and type; Ctrl+Enter confirms; Esc cancels'), 'seta': tr('Arrow • Drag on the image to draw'), 'retângulo': tr('Rectangle • Drag on the image to draw'), 'recorte': tr('Crop • Drag the area you want to keep'), 'desfoque': tr('Blur • Drag the area you want to keep sharp'), 'numero': tr('Numbers • Click for the next number; drag from the marker to its target'), 'balao': tr('Balloon • Drag to draw; move the tail handle to point at an object')}
        if name == 'desfoque' and self.canvas.blur_inside:
            hints[name] = tr('Blur • Drag the area you want to blur')
        from .i18n import REVERSE
        source = REVERSE.get(hints[name], hints[name])
        self.tool_hint.setProperty('helpSource', source)
        self.status_message_changed(self.statusBar().currentMessage())

    def status_message_changed(self, message):
        # Permanent zoom/dimension widgets leave little room for Qt's temporary
        # message paint area. Reuse the contextual label so feedback is visible.
        self.tool_hint.setProperty('statusMessage', message)
        text = tr(message) if message else native_help(self.tool_hint.property('helpSource') or '')
        self.tool_hint.setText(text)
        self.tool_hint.setToolTip(text)

    def choose_arrow_color(self):
        obj = self.canvas.objects[self.canvas.selected] if self.canvas.selected is not None else None
        current = obj.get('color', '#ef233c') if obj is not None and obj['kind'] == 'seta' else self.canvas.arrow_color
        color = QColorDialog.getColor(QColor(current), self, tr('Arrow color'), QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.canvas.set_arrow_color(color)

    def display_arrow_color(self, color):
        obj = self.canvas.objects[self.canvas.selected] if self.canvas.selected is not None else None
        style = obj.get('style', 'classic') if obj is not None and obj['kind'] == 'seta' else self.canvas.arrow_style
        icon = toolbar_icon('arrow:'+style, color, plate=False)
        self.tool_actions['seta'].setIcon(icon)
        self.color_actions['seta'].setIcon(icon)

    def choose_rectangle_color(self):
        obj = self.canvas.objects[self.canvas.selected] if self.canvas.selected is not None else None
        current = obj.get('color', '#ef233c') if obj is not None and obj['kind'] == 'retângulo' else self.canvas.rectangle_color
        color = QColorDialog.getColor(QColor(current), self, tr('Rectangle color'), QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.canvas.set_rectangle_color(color)

    def display_rectangle_color(self, color):
        canvas = self.canvas
        obj = canvas.objects[canvas.selected] if canvas.selected is not None else None
        values = obj if obj is not None and obj['kind'] == 'retângulo' else canvas.rectangle_format
        icon = toolbar_icon('rectangle:rounded' if values.get('rounded', False) else 'rectangle', color, plate=False)
        self.tool_actions['retângulo'].setIcon(icon)
        self.color_actions['retângulo'].setIcon(icon)

    def choose_marker_color(self):
        color = QColorDialog.getColor(QColor(self.canvas.marker_color), self, tr('Marker color'), QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.canvas.set_marker_color(color)

    def display_marker_color(self, color):
        icon = toolbar_icon('marker:'+self.current_marker_style(), color, plate=False)
        self.tool_actions['numero'].setIcon(icon)
        self.color_actions['numero'].setIcon(icon)

    def update_dimensions(self):
        if self.canvas.base.isNull():
            self.dimensions.setText(tr('No image • Capture a screen to get started'))
        else:
            self.dimensions.setText(f'{self.canvas.base.width()} × {self.canvas.base.height()} px')
        self.zoom_slider.setEnabled(not self.canvas.base.isNull())

    def display_blur_radius(self, radius):
        self.blur_strength.blockSignals(True)
        self.blur_strength.setValue(radius)
        self.blur_strength.blockSignals(False)
        self.blur_slider.blockSignals(True)
        self.blur_slider.setValue(radius)
        self.blur_slider.blockSignals(False)

    def show_shortcuts(self):
        self.statusBar().setToolTip(' • '.join((f'{value}: {mode_label(mode)}' for mode, value in self.settings.hotkeys.items())))

    def apply_settings(self, directory, hotkeys, language=None, workspace_limit=None, recording=None, behavior=None):
        behavior = normalize_behavior(self.settings.behavior if behavior is None else behavior)
        startup_changed = behavior['start_with_system'] != self.settings.behavior['start_with_system']
        startup_applied = False
        workspace_limit = self.settings.workspace_limit if workspace_limit is None else workspace_limit
        apply_limit = directory != self.settings.directory or workspace_limit != self.settings.workspace_limit
        old = self.settings.hotkeys.copy()
        changed = hotkeys != old
        if changed and global_hotkeys_available():
            self.hotkeys.configure(hotkeys)
        try:
            if startup_changed:
                configure_startup(behavior['start_with_system'])
                startup_applied = True
            self.settings.save(directory, hotkeys, language, workspace_limit, recording, behavior)
        except (OSError, ValueError, RuntimeError):
            if changed and global_hotkeys_available():
                self.hotkeys.configure(old)
            if startup_applied:
                configure_startup(self.settings.behavior['start_with_system'])
            raise
        set_language(self.settings.language)
        self.update_panel.render()
        self.workspace.retranslate()
        self.sync_tool(self.canvas.tool)
        self.tabs.retranslate()
        self.history = History(directory, self.settings.workspace_limit)
        if apply_limit:
            self.history.enforce_limit()
        self.workspace.set_store(self.history)
        self.show_shortcuts()

    def refresh(self):
        self.workspace.refresh()

    def open_history(self, item):
        path = self.history.directory / item.text()
        if is_video(path):
            self.play_video(path)
            return
        image = read_image(path)
        if image.isNull():
            QMessageBox.warning(self, tr('Workspace'), tr('Could not open this image.'))
            return
        self.tabs.open_image(image, path)
        self.update_dimensions()

    def refresh_monitor_menu(self):
        self.monitor_menu.clear()
        action = self.monitor_menu.addAction(tr('All monitors'), lambda: self.capture('tela'))
        action.setToolTip(tr('Capture the complete virtual desktop.'))
        self.monitor_menu.addSeparator()
        for index, screen in enumerate(QApplication.screens()):
            rect, ratio = screen.geometry(), screen.devicePixelRatio()
            label = tr('Monitor {number}').format(number=index+1)+' • '+screen.name()+f' • {round(rect.width()*ratio)} × {round(rect.height()*ratio)}'
            if screen is QApplication.primaryScreen():
                label += ' • '+tr('Primary')
            action = self.monitor_menu.addAction(label, lambda checked=False, name=screen.name(): self.capture('tela', name))
            action.setToolTip(label)
        self.monitor_menu.setToolTipsVisible(True)

    def cancel_capture(self):
        if hasattr(self, 'selector'):
            self.selector.close()
        self._capture_pending = False
        state, self._capture_restore_state = self._capture_restore_state, None
        if state == 'visible' or (state is None and self.settings.behavior['open_editor_after_capture']):
            self.open_editor()
        elif state == 'minimized':
            self.showMinimized()
        else:
            self.hide()

    def capture(self, mode, screen_name=None):
        if mode == 'gravação':
            self.toggle_recording()
            return
        if self._quitting or self._capture_pending or self.recorder.active:
            return
        if sys.platform == 'darwin':
            from .macos_backend import ensure_screen_permission
            try:
                ensure_screen_permission()
            except RuntimeError as exc:
                QMessageBox.warning(self, tr('Capture error'), str(exc))
                return
        self.canvas.finish_text()
        self._capture_restore_state = 'minimized' if self.isMinimized() else 'visible' if self.isVisible() else 'hidden'
        self._capture_pending = True
        if self._settings_dialog is not None:
            self._settings_dialog.hide()
        self.hide()
        QTimer.singleShot(350, lambda: self.prepare_capture(mode, screen_name))

    def prepare_capture(self, mode, screen_name=None):
        if self._quitting:
            return
        if mode != 'janela':
            self.take_capture(mode, None, screen_name)
            return
        try:
            desktop, geometry = capture_desktop()
            choices = [choice for choice in windows() if choice[1].intersects(geometry)]
            if not choices:
                raise RuntimeError(tr('No windows available.'))
            picker = WindowPicker(choices, desktop, geometry, self)
            try:
                target = picker.selected_window() if picker.exec() == picker.DialogCode.Accepted else None
            finally:
                picker.deleteLater()
            if target is None:
                self.cancel_capture()
                return
            self.hide()
            activate_window(target[2])
            QTimer.singleShot(450, lambda: self.take_capture(mode, target))
        except Exception as exc:
            self.cancel_capture()
            QMessageBox.warning(self, tr('Window capture'), str(exc))

    def take_capture(self, mode, target, screen_name=None):
        if self._quitting:
            return
        try:
            if target is not None:
                target = next((choice for choice in windows() if choice[2] == target[2]), None)
                if target is None:
                    raise RuntimeError(tr('The selected window is no longer available.'))
            pixmap, geometry = capture_desktop(screen_name)
            if pixmap.isNull():
                raise RuntimeError(tr('Capture unavailable. Run in an X11 session.'))
            if mode == 'região':
                self.selector = Selector(pixmap, geometry, self)
                self.selector.selected.connect(lambda rect: self.finish_capture(crop_desktop(pixmap, geometry, rect).toImage()))
                self.selector.cancelled.connect(self.cancel_capture)
                self.selector.show()
                return
            if target is not None:
                if sys.platform == 'darwin':
                    from .macos_backend import capture_window
                    self.finish_capture(capture_window(target[2]))
                    return
                pixmap = crop_desktop(pixmap, geometry, target[1])
            self.finish_capture(pixmap.toImage())
        except Exception as exc:
            self.cancel_capture()
            QMessageBox.warning(self, tr('Capture error'), str(exc))

    def finish_capture(self, image):
        self._capture_pending = False
        self._capture_restore_state = None
        show_editor = self.settings.behavior['open_editor_after_capture']
        if not show_editor:
            self.hide()
        try:
            path = self.history.save(image)
            if show_editor:
                self._pending_capture_path = None
                self.tabs.open_image(image, path, capture=True)
                self.update_dimensions()
            else:
                # Save every capture, but only load the latest into a document
                # when the user explicitly opens the editor. Hidden captures
                # must not accumulate full-size canvases and undo stacks.
                self._pending_capture_path = path
            QApplication.clipboard().setImage(image)
            self.refresh()
            self.statusBar().showMessage(tr('Image copied. Keep the application open to provide clipboard data.'), 4000)
            if show_editor:
                self.open_editor()
        except OSError as exc:
            if show_editor:
                self.open_editor()
            QMessageBox.warning(self, tr('Workspace'), str(exc))

    def record_clicked(self):
        if self.recorder.active:
            self.recorder.stop()
            return
        self.record_menu.popup(self.record_button.mapToGlobal(self.record_button.rect().bottomLeft()))

    def refresh_record_menu(self, menu=None):
        menu = menu if isinstance(menu, QMenu) else self.record_menu
        menu.clear()
        menu.setToolTipsVisible(True)
        if self.recorder.active:
            menu.addAction(toolbar_icon('stop', TOKENS['danger'], plate=False), tr('Stop recording'), lambda: self.recorder.stop())
            return
        screens = QApplication.screens()
        action = menu.addAction(toolbar_icon('monitor', plate=False), tr('Record full screen'), lambda: self.record('tela'))
        action.setToolTip(tr('Records the monitor under the mouse pointer.'))
        if len(screens) > 1:
            for index, screen in enumerate(screens):
                label = '    '+tr('Monitor {number}').format(number=index+1)+' • '+screen.name()
                menu.addAction(label, lambda checked=False, name=screen.name(): self.record('tela', name))
        menu.addAction(toolbar_icon('window', plate=False), tr('Record window…'), lambda: self.record('janela'))
        menu.addAction(toolbar_icon('region', plate=False), tr('Record region…'), lambda: self.record('região'))
        menu.addSeparator()
        microphone = menu.addAction(tr('Record microphone audio'))
        microphone.setCheckable(True)
        microphone.setChecked(self.settings.recording['microphone'])
        microphone.toggled.connect(self.set_recording_microphone)
        menu.addSeparator()
        last = menu.addAction(tr('Open last recording'), self.open_last_recording)
        last.setEnabled(self.last_recording is not None and Path(self.last_recording).exists())
        shortcut = self.settings.hotkeys.get('gravação')
        if shortcut:
            hint = menu.addAction(tr('Start / stop with {shortcut}').format(shortcut=shortcut))
            hint.setEnabled(False)

    def set_recording_microphone(self, enabled):
        try:
            self.settings.save(self.settings.directory, self.settings.hotkeys,
                               recording=dict(self.settings.recording, microphone=enabled))
        except OSError as exc:
            self.statusBar().showMessage(str(exc), 4000)

    def open_last_recording(self):
        if self.last_recording and Path(self.last_recording).exists():
            self.play_video(self.last_recording)

    def play_video(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.statusBar().showMessage(tr('Could not open this recording.'), 4000)

    def toggle_recording(self):
        if self.countdown is not None:
            self.countdown.cancel()
        elif self.recorder.active:
            self.recorder.stop()
        else:
            self.record('tela')

    def record(self, mode, screen_name=None, microphone_checked=False):
        if self._quitting or self._capture_pending or self.recorder.active:
            return
        if sys.platform == 'darwin':
            from .macos_backend import ensure_screen_permission
            try:
                ensure_screen_permission()
            except RuntimeError as exc:
                QMessageBox.warning(self, tr('Recording'), str(exc))
                return
        if not microphone_checked and not self.microphone_ready(lambda: self.record(mode, screen_name, True)):
            return
        self.canvas.finish_text()
        self._capture_pending = True
        self._restore_after_recording = self.isVisible() and not self.isMinimized()
        if self._settings_dialog is not None:
            self._settings_dialog.hide()
        self.hide()
        QTimer.singleShot(350, lambda: self.prepare_recording(mode, screen_name))

    def microphone_ready(self, retry):
        """Settle macOS microphone consent before the screen is hidden.

        An undetermined permission shows the system prompt and calls retry
        once answered; a denied one records video without audio."""
        if not self.settings.recording['microphone']:
            return True
        status = microphone_permission()
        if status == 'undetermined':
            self._capture_pending = True

            def answered(status):
                self._capture_pending = False
                self.warn_microphone(status)
                retry()
            request_microphone_permission(self, answered)
            return False
        self.warn_microphone(status)
        return True

    def warn_microphone(self, status):
        if status != 'granted':
            QMessageBox.warning(self, tr('Recording'), tr('Microphone access is not allowed. Allow ScreenDepresso in System Settings → Privacy & Security → Microphone. This recording will not include audio.'))

    def prepare_recording(self, mode, screen_name=None):
        if self._quitting:
            return
        try:
            if mode == 'tela':
                screens = QApplication.screens()
                screen = next((s for s in screens if s.name() == screen_name), None) if screen_name else None
                screen = screen or QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
                self.start_recording(('screen', screen), screen.geometry(), screen)
            elif mode == 'região':
                pixmap, geometry = capture_desktop()
                self.selector = Selector(pixmap, geometry, self)
                self.selector.selected.connect(self.record_region)
                self.selector.cancelled.connect(self.cancel_recording)
                self.selector.show()
            else:
                desktop, geometry = capture_desktop()
                choices = [choice for choice in windows() if choice[1].intersects(geometry)]
                if not choices:
                    raise RuntimeError(tr('No windows available.'))
                picker = WindowPicker(choices, desktop, geometry, self)
                picker.setWindowTitle(tr('Record window'))
                try:
                    target = picker.selected_window() if picker.exec() == picker.DialogCode.Accepted else None
                finally:
                    picker.deleteLater()
                if target is None:
                    self.cancel_recording()
                    return
                self.hide()
                activate_window(target[2])
                QTimer.singleShot(450, lambda: self.record_window(target))
        except Exception as exc:
            self.cancel_recording()
            QMessageBox.warning(self, tr('Recording'), str(exc))

    def screen_for(self, rect):
        return QApplication.screenAt(rect.center()) or max(
            QApplication.screens(), key=lambda s: s.geometry().intersected(rect).width()*s.geometry().intersected(rect).height())

    def record_region(self, rect):
        if hasattr(self, 'selector'):
            self.selector.close()
        screen = self.screen_for(rect)
        # Each recording follows one monitor; keep the part on that monitor.
        rect = rect.intersected(screen.geometry())
        if rect.width() < 16 or rect.height() < 16:
            self.cancel_recording()
            self.statusBar().showMessage(tr('Select a larger area to record.'), 4000)
            return
        self.start_recording(('region', screen, rect), rect, screen, region=rect)

    def record_window(self, target):
        try:
            source = capturable_window(target[0])
            if source is not None:
                screen = self.screen_for(target[1])
                self.start_recording(('window', source), target[1], screen)
            else:
                # No native window source (e.g. macOS titles differ): record its area.
                self.record_region(target[1])
        except Exception as exc:
            self.cancel_recording()
            QMessageBox.warning(self, tr('Recording'), str(exc))

    def start_recording(self, target, bounds, screen, region=None):
        seconds = self.settings.recording['countdown']
        if seconds:
            if region is not None:
                self.region_frame = RegionFrame(region)
                self.region_frame.show_frame()
            area = bounds.intersected(screen.geometry())
            self.countdown = Countdown(seconds, screen.geometry() if area.isEmpty() else area)
            self.countdown.finished.connect(lambda: self.begin_recording(target, screen, bounds, region))
            self.countdown.cancelled.connect(self.cancel_recording)
            self.countdown.start()
        else:
            self.begin_recording(target, screen, bounds, region)

    def recording_poster(self, screen, bounds):
        """One small frame for the workspace thumbnail, taken as recording starts."""
        area = bounds.intersected(screen.geometry())
        if area.isEmpty():
            return None
        origin = screen.geometry().topLeft()
        pixmap = screen.grabWindow(0, area.x()-origin.x(), area.y()-origin.y(), area.width(), area.height())
        if pixmap.isNull():
            return None
        return pixmap.toImage().scaled(240, 180, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def begin_recording(self, target, screen, bounds, region=None):
        if self.countdown is not None:
            self.countdown.deleteLater()
            self.countdown = None
        if self._quitting:
            return
        try:
            temporary, final = self.history.recording_target()
            self._recording_target = (self.history, final, self.recording_poster(screen, bounds))
            self.recorder.start(target, self.settings.recording, temporary)
        except Exception as exc:
            self.cancel_recording()
            QMessageBox.warning(self, tr('Recording'), str(exc))
            return
        self._capture_pending = False
        if region is not None and self.region_frame is None:
            self.region_frame = RegionFrame(region)
            self.region_frame.show_frame()
        bar = RecordingBar()
        bar.stop_requested.connect(lambda: self.recorder.stop())
        bar.discard_requested.connect(self.discard_recording)
        bar.pause_requested.connect(self.recorder.toggle_pause)
        bar.mute_toggled.connect(self.recorder.set_microphone_muted)
        self.recorder.duration_changed.connect(bar.set_duration)
        bar.set_microphone(self.recorder.has_microphone)
        bar.set_state(self.recorder.state)
        bar.place(screen.geometry(), region)
        bar.show_bar()
        self.recording_bar = bar

    def discard_recording(self):
        answer = QMessageBox.question(self.recording_bar, tr('Discard recording'), tr('Discard this recording? The video will not be saved.'),
                                      QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Discard:
            self.recorder.stop(discard=True)

    def cancel_recording(self):
        if hasattr(self, 'selector'):
            self.selector.close()
        if self.countdown is not None:
            self.countdown.deleteLater()
            self.countdown = None
        self.close_recording_overlays()
        self._capture_pending = False
        if self._restore_after_recording:
            self.open_editor()

    def close_recording_overlays(self):
        for name in ('recording_bar', 'region_frame'):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.close()
                widget.deleteLater()
                setattr(self, name, None)

    def recording_state_changed(self, state):
        recording = self.recorder.active
        self.record_action.setText(tr('Stop') if recording else tr('Record'))
        self.record_action.setIconText(tr('Stop') if recording else tr('Record'))
        self.record_action.setIcon(toolbar_icon('stop' if recording else 'record', TOKENS['danger']))
        self.record_action.setToolTip(tr('Stop recording') if recording else tr('Record the screen'))
        self.tray_record_menu.menuAction().setVisible(not recording)
        self.tray_stop_action.setVisible(recording)
        self.tray.setToolTip(tr('ScreenDepresso • Recording') if recording else 'ScreenDepresso')
        if self.recording_bar is not None:
            self.recording_bar.set_state(state)
        if state == 'idle':
            self.close_recording_overlays()

    def recording_finished(self):
        self._capture_pending = False
        if self._restore_after_recording:
            self.open_editor()

    def recording_saved(self, path):
        store, final, poster = self._recording_target
        try:
            path = str(store.add_video(path, final, poster))
        except OSError as exc:
            # Keep the finished video where it is rather than losing it.
            self.recording_finished()
            QMessageBox.warning(self, tr('Recording'), f'{exc}\n{path}')
            return
        self.last_recording = path
        self.recording_finished()
        self.workspace.refresh(select=path)
        message = tr('Recording saved in the workspace: ')+Path(path).name
        self.statusBar().showMessage(message, 8000)
        if self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
            self.tray.showMessage(tr('Recording saved'), tr('Click to open the video.')+'\n'+Path(path).name,
                                  QSystemTrayIcon.MessageIcon.Information, 6000)

    def recording_failed(self, message):
        self.recording_finished()
        QMessageBox.warning(self, tr('Recording'), tr('Could not record the screen: ')+message)

    def paste(self):
        if not self.canvas.paste_image():
            self.statusBar().showMessage(tr('Clipboard does not contain an image.'), 4000)
        self.update_dimensions()

    def copy(self):
        self.canvas.finish_text()
        if not self.canvas.base.isNull():
            image = self.canvas.image
            QApplication.clipboard().setImage(image)
            self.statusBar().showMessage(tr('Image copied. Keep the application open to provide clipboard data.'), 4000)

    def save(self):
        self.canvas.finish_text()
        if self.canvas.base.isNull():
            return False
        path, _ = QFileDialog.getSaveFileName(self, tr('Save image'), str(self.history.directory / tr('capture.png')), 'PNG (*.png);;JPEG (*.jpg *.jpeg)', '', QFileDialog.Option.DontUseNativeDialog)
        if path:
            if not Path(path).suffix:
                path += '.png'
            image = self.canvas.image
            if not image.save(path):
                QMessageBox.warning(self, tr('Save'), tr('Could not save to this path or format.'))
                return False
            else:
                self.tabs.mark_saved(path)
                try:
                    self.history.save(image)
                    self.refresh()
                except OSError as exc:
                    QMessageBox.warning(self, tr('Workspace'), str(exc))
                return True
        return False

def main():
    if '--version' in sys.argv:
        from . import __version__
        print(__version__)
        return
    if '--autostart' in sys.argv and '--smoke-test' not in sys.argv and not Settings().behavior['start_with_system']:
        try:
            configure_startup(False)
        except OSError as exc:
            print(str(exc), file=sys.stderr)
        return
    if '--smoke-test' in sys.argv:
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    if sys.platform != 'win32' and '--smoke-test' not in sys.argv and os.environ.get('XDG_SESSION_TYPE') == 'wayland':
        sys.exit(tr('This MVP requires an X11 session. Select Ubuntu on Xorg at login.'))
    app = QApplication(sys.argv)
    app.setApplicationName('screendepresso')
    app.setApplicationDisplayName('ScreenDepresso')
    app.setDesktopFileName('screendepresso')
    app.setQuitOnLastWindowClosed(False)
    set_language(Settings().language)
    from .single_instance import SingleInstance
    try:
        instance = SingleInstance(parent=app)
        primary = instance.acquire()
        if not primary and '--restart-after-update' in sys.argv:
            import time
            deadline = time.monotonic()+15
            while not primary and time.monotonic() < deadline:
                time.sleep(.05)
                primary = instance.acquire()
    except (OSError, RuntimeError) as exc:
        QMessageBox.critical(None, 'ScreenDepresso', str(exc))
        sys.exit(1)
    if not primary:
        if '--autostart' in sys.argv:
            return
        if not instance.notify_existing():
            QMessageBox.information(None, 'ScreenDepresso', tr('ScreenDepresso is already running. Open it from the tray or taskbar.'))
        return
    try:
        run_application(app, instance)
    finally:
        instance.release()


def run_application(app, instance):
    window = MainWindow()
    instance.set_activation_handler(window.activate_existing_instance)
    app.aboutToQuit.connect(instance.release)
    if '--smoke-test' not in sys.argv:
        try:
            configure_startup(window.settings.behavior['start_with_system'])
        except OSError as exc:
            message = tr('Could not update system startup: ')+str(exc)
            window.statusBar().showMessage(message, 15000)
            if window.tray.isVisible() and QSystemTrayIcon.supportsMessages():
                window.tray.showMessage(tr('Settings'), message, QSystemTrayIcon.MessageIcon.Warning)
    if '--autostart' in sys.argv and '--smoke-test' not in sys.argv:
        window.minimize_to_background()
    else:
        window.showNormal()
    if '--smoke-test' in sys.argv:
        if not window.scroll.empty_state.isVisible() or window.context_bar.title.text() != tr('Arrow'):
            raise RuntimeError('Visual identity and empty editor smoke test failed')
        settings = window.open_settings(updates=True)
        window.update_panel.on_completed('check', None)
        QApplication.processEvents()
        if settings.tabs.currentWidget() is not window.update_panel or not window.update_panel.button.isVisible():
            raise RuntimeError('Inline updates panel smoke test failed')
        window.update_panel.notes_button.click()
        from . import __version__
        if not window.update_panel.notes_view.isVisible() or __version__ not in window.update_panel.notes_view.toPlainText():
            raise RuntimeError('Installed release notes smoke test failed')
        window.update_panel.notes_button.click()
        from . import i18n
        set_language('pt_BR')
        if i18n._translator.native.isEmpty() or settings.workspace_limit.itemText(4) != 'Sem limite':
            raise RuntimeError('Portuguese Qt translation catalog smoke test failed')
        set_language('en')
        settings.reject()
        if window.update_panel.parentWidget() is not window:
            raise RuntimeError('Updates panel was not preserved after closing Settings')
        image = QImage(100, 100, QImage.Format.Format_ARGB32)
        image.fill(QColor('red'))
        window.finish_capture(image)
        if QApplication.clipboard().image() != image or window.list.count() < 1:
            raise RuntimeError('Smoke test failed')
        second = QImage(120, 80, QImage.Format.Format_ARGB32)
        second.fill(QColor('blue'))
        window.finish_capture(second)
        if window.tabs.count() != 2 or QApplication.clipboard().image() != second:
            raise RuntimeError('Capture tabs smoke test failed')
        canvas = window.canvas
        canvas.objects.append({'kind': 'balao', 'a': [5, 5], 'b': [110, 55], 'tail': [15, 75], **canvas.bubble_format})
        canvas.objects.extend([{'kind': 'desfoque', 'a': [x, 1], 'b': [x+20, 20], 'radius': 14} for x in (1, 80)])
        canvas.objects.append({'kind': 'seta', 'a': [20, 70], 'b': [110, 70], 'color': '#ef233c', 'style': 'line'})
        canvas.objects.append({'kind': 'retângulo', 'a': [2, 2], 'b': [118, 78], 'color': '#2563eb', 'width': 6, 'rounded': True, 'radius': 12})
        canvas.objects.append({'kind': 'numero', 'a': [95, 65], 'b': [110, 75], 'number': 1, 'style': 'hexagon'})
        canvas.start_text({'kind': 'texto', 'a': [15, 10], 'b': [105, 50], 'text': 'Smoke', **canvas.text_format})
        canvas.finish_text()
        rendered = canvas.image
        if rendered == second or len(canvas.objects) != 7 or rendered.pixelColor(60, 70) != QColor('#ef233c'):
            raise RuntimeError('Balloon and text smoke test failed')
        window.zoom_slider.setValue(150)
        if canvas.zoom != 1.5 or canvas.image != rendered:
            raise RuntimeError('Zoom changed the exported image')
        window.tabs.setCurrentIndex(0)
        if window.canvas.image != image:
            raise RuntimeError('First capture was lost after opening another tab')
        import tempfile
        with tempfile.TemporaryDirectory(prefix='.workspace-smoke-', dir=window.history.directory) as temporary:
            store = History(temporary, 0)
            original = store.save(image)
            duplicate = store.duplicate(original)
            if duplicate.read_bytes() != original.read_bytes():
                raise RuntimeError('Workspace duplicate smoke test failed')
            store.trash(duplicate)
            if duplicate.exists() or not original.exists():
                raise RuntimeError('Workspace trash smoke test failed')
        # Exercise the packaged Pillow/Qt buffer conversion and worker thread,
        # not just the small, synchronous blur used by the annotations above.
        from PySide6.QtGui import QPainter
        probe = Canvas()
        large = QImage(2304, 1296, QImage.Format.Format_ARGB32)
        large.fill(QColor('white'))
        painter = QPainter(large)
        painter.fillRect(285, 100, 100, 200, QColor('black'))
        painter.end()
        probe.load(large)
        probe.objects = [{'kind':'desfoque', 'a':[100,100], 'b':[300,300], 'radius':14}]
        viewport = QImage(640, 480, QImage.Format.Format_ARGB32)
        painter = QPainter(viewport)
        probe.paint_document(painter)
        painter.end()
        future = probe.blur_preview.future
        if future is None:
            raise RuntimeError('Background blur worker was not started')
        future.result(timeout=15)
        import time
        deadline = time.monotonic()+5
        while probe.blur_preview.busy and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(.005)
        if probe.blur_preview.busy or probe.image.size() != large.size():
            raise RuntimeError('Full-resolution background blur smoke test failed')
        probe.objects[0]['inside'] = True
        local = probe.image
        if local.pixel(302, 200) != large.pixel(302, 200) or local.pixel(285, 200) == large.pixel(285, 200):
            raise RuntimeError('Inside blur changed pixels outside its area or did not blur inside')
        probe.deleteLater()
        from .smoke import verify_video_bundle
        with tempfile.TemporaryDirectory(prefix='.video-smoke-', dir=window.history.directory) as temporary:
            print(verify_video_bundle(temporary), flush=True)
        print('Interface, tabs, balloons, text, zoom, workspace and clipboard: OK (offscreen)', flush=True)
        QTimer.singleShot(100, window.request_quit)
    sys.exit(app.exec())
if __name__ == '__main__':
    main()
