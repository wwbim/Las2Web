"""
Main Application Window for Las2Web (Fluent 2 Desktop UI).
Features instant in-place drag-and-drop conversion, explicit task state machine,
zero-restart bilingual & Light/Dark theme toggling, and BIM-Scope integration.
"""

import os
import sys
from pathlib import Path
from PyQt6.QtCore import QPointF, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QIcon, QPainter
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.converter import ConversionTask
from ..core.logging_utils import get_logger
from ..core.server import DEFAULT_BIM_SCOPE_URL, open_in_bim_scope, stop_pointcloud_server
from .drop_zone import DropZoneWidget
from .i18n import i18n
from .icons import cube_icon, draw_chevron_down, folder_icon, globe_icon, moon_icon, sun_icon
from .theme import apply_windows_dwm_theme, theme

logger = get_logger("gui")


class FluentComboBox(QComboBox):
    """QComboBox with crisp theme-aware QPainter downward chevron."""

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        color = theme.tokens["text_disabled"] if not self.isEnabled() else theme.tokens["text_secondary"]
        draw_chevron_down(painter, QPointF(self.width() - 15.0, self.height() / 2.0), color)
        painter.end()


class ConversionWorker(QThread):
    """Background worker thread executing ConversionTask without blocking UI."""

    progress_updated = pyqtSignal(int, str)
    log_emitted = pyqtSignal(str)
    finished_result = pyqtSignal(dict)

    def __init__(self, task: ConversionTask):
        super().__init__()
        self.task = task

    def run(self):
        try:
            result = self.task.run(
                on_progress=lambda pct, msg: self.progress_updated.emit(pct, msg),
                on_log=lambda line: self.log_emitted.emit(line),
            )
        except Exception as e:
            result = {
                "success": False,
                "output_dir": self.task.output_dir,
                "metadata_path": None,
                "elapsed_seconds": 0.0,
                "error": str(e),
            }
        self.finished_result.emit(result)

    def cancel(self):
        self.task.cancel()


class MainWindow(QMainWindow):
    """Las2Web Main Window built on Fluent 2 design tokens."""

    def __init__(self):
        super().__init__()
        self.worker: ConversionWorker | None = None
        self.current_output_dir: Path | None = None
        self._status_state: str = "idle"
        self._last_elapsed: float = 0.0
        self._last_progress: int = 0
        self._cancel_requested: bool = False

        # Resolve app icon
        base_dir = (
            Path(sys._MEIPASS)
            if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")
            else Path(__file__).resolve().parent.parent.parent
        )
        self._icon_path = base_dir / "assets" / "las2web.ico"
        if self._icon_path.exists():
            self.setWindowIcon(QIcon(str(self._icon_path)))

        self.resize(740, 720)
        self.setMinimumSize(650, 680)

        self._init_ui()
        self.retheme_ui()
        self.retranslate_ui()

        i18n.language_changed.connect(self.retranslate_ui)
        theme.theme_changed.connect(self.retheme_ui)

    def _init_ui(self):
        central_widget = QWidget(self)
        central_widget.setObjectName("centralWidget")
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(16, 12, 16, 12)
        main_layout.setSpacing(10)

        # 1. Header Card (App Icon + Title + Theme & Language Pills)
        self.header_card = QFrame()
        self.header_card.setObjectName("headerCard")
        header_layout = QHBoxLayout(self.header_card)
        header_layout.setContentsMargins(14, 12, 14, 12)
        header_layout.setSpacing(12)

        if self._icon_path.exists():
            self.label_app_icon = QLabel()
            self.label_app_icon.setPixmap(QIcon(str(self._icon_path)).pixmap(34, 34))
            self.label_app_icon.setFixedSize(36, 36)
            header_layout.addWidget(self.label_app_icon, alignment=Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.label_app_title = QLabel()
        self.label_app_title.setObjectName("appTitle")
        self.label_app_title.setWordWrap(True)
        self.label_app_subtitle = QLabel()
        self.label_app_subtitle.setObjectName("appSubtitle")
        self.label_app_subtitle.setWordWrap(True)
        self.label_app_subtitle.setTextFormat(Qt.TextFormat.RichText)
        self.label_app_subtitle.setOpenExternalLinks(True)
        self.label_app_subtitle.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        title_col.addWidget(self.label_app_title)
        title_col.addWidget(self.label_app_subtitle)
        header_layout.addLayout(title_col, stretch=1)

        controls_row = QHBoxLayout()
        controls_row.setSpacing(8)

        self.btn_theme = QPushButton()
        self.btn_theme.setObjectName("btnTheme")
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.clicked.connect(self._toggle_theme)
        controls_row.addWidget(self.btn_theme)

        self.btn_lang = QPushButton()
        self.btn_lang.setObjectName("btnLang")
        self.btn_lang.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lang.clicked.connect(self._toggle_language)
        controls_row.addWidget(self.btn_lang)

        header_layout.addLayout(controls_row)
        main_layout.addWidget(self.header_card)

        # 2. Drag & Drop Zone
        self.drop_zone = DropZoneWidget(self)
        self.drop_zone.files_dropped.connect(self.start_conversion)
        main_layout.addWidget(self.drop_zone)

        # 3. Options Card (responsive 2-column grid matching CLI options)
        self.options_group = QFrame()
        self.options_group.setObjectName("optionsCard")
        options_outer = QVBoxLayout(self.options_group)
        options_outer.setContentsMargins(14, 10, 14, 12)
        options_outer.setSpacing(8)

        self.label_options_title = QLabel()
        self.label_options_title.setObjectName("sectionTitle")
        options_outer.addWidget(self.label_options_title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)

        self.label_method = QLabel()
        self.label_method.setObjectName("fieldLabel")
        self.combo_method = FluentComboBox()
        self.combo_method.addItem("Poisson", "poisson")
        self.combo_method.addItem("Poisson Average", "poisson_average")
        self.combo_method.addItem("Random", "random")

        self.label_encoding = QLabel()
        self.label_encoding.setObjectName("fieldLabel")
        self.combo_encoding = FluentComboBox()
        self.combo_encoding.addItem("UNCOMPRESSED", "UNCOMPRESSED")
        self.combo_encoding.addItem("BROTLI", "BROTLI")

        grid.addWidget(self.label_method, 0, 0)
        grid.addWidget(self.label_encoding, 0, 1)
        grid.addWidget(self.combo_method, 1, 0)
        grid.addWidget(self.combo_encoding, 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        options_outer.addLayout(grid)
        main_layout.addWidget(self.options_group)

        # 4. Status, Progress & Completion Actions Card
        self.status_card = QFrame()
        self.status_card.setObjectName("statusCard")
        status_layout = QVBoxLayout(self.status_card)
        status_layout.setContentsMargins(14, 12, 14, 12)
        status_layout.setSpacing(8)

        status_header_row = QHBoxLayout()
        status_header_row.setSpacing(8)

        self.status_dot = QLabel()
        self.status_dot.setObjectName("statusDot")
        status_header_row.addWidget(self.status_dot, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.label_status = QLabel()
        self.label_status.setObjectName("statusLabel")
        self.label_status.setWordWrap(True)
        status_header_row.addWidget(self.label_status, stretch=1)

        self.label_percent = QLabel("0%")
        self.label_percent.setObjectName("progressPercent")
        self.label_percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        status_header_row.addWidget(self.label_percent)

        self.btn_cancel = QPushButton()
        self.btn_cancel.setObjectName("btnCancel")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self._cancel_conversion)
        self.btn_cancel.setVisible(False)
        status_header_row.addWidget(self.btn_cancel)
        status_layout.addLayout(status_header_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        status_layout.addWidget(self.progress_bar)

        self.label_output_dir = QLabel()
        self.label_output_dir.setObjectName("outputDirLabel")
        self.label_output_dir.setWordWrap(True)
        self.label_output_dir.setVisible(False)
        status_layout.addWidget(self.label_output_dir)

        self.actions_row = QHBoxLayout()
        self.actions_row.setSpacing(10)

        self.btn_open_folder = QPushButton()
        self.btn_open_folder.setObjectName("btnOpenFolder")
        self.btn_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_folder.clicked.connect(self._open_output_folder)
        self.btn_open_folder.setVisible(False)
        self.actions_row.addWidget(self.btn_open_folder)

        self.btn_bim_scope = QPushButton()
        self.btn_bim_scope.setObjectName("btnBIMScope")
        self.btn_bim_scope.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bim_scope.clicked.connect(self._open_in_bim_scope)
        self.btn_bim_scope.setVisible(False)
        self.actions_row.addWidget(self.btn_bim_scope)

        self.actions_row.addStretch()
        status_layout.addLayout(self.actions_row)
        main_layout.addWidget(self.status_card)

        # 5. Docked Log Console Card
        self.console_card = QFrame()
        self.console_card.setObjectName("consoleCard")
        console_layout = QVBoxLayout(self.console_card)
        console_layout.setContentsMargins(12, 10, 12, 10)
        console_layout.setSpacing(6)

        log_header = QHBoxLayout()
        self.label_log = QLabel()
        self.label_log.setObjectName("sectionTitle")
        log_header.addWidget(self.label_log, stretch=1)

        self.label_engine_hint = QLabel()
        self.label_engine_hint.setObjectName("engineHint")
        log_header.addWidget(self.label_engine_hint)

        self.btn_clear_log = QPushButton()
        self.btn_clear_log.setObjectName("btnClearLog")
        self.btn_clear_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_log.clicked.connect(self._clear_logs)
        log_header.addWidget(self.btn_clear_log)
        console_layout.addLayout(log_header)

        self.log_console = QPlainTextEdit()
        self.log_console.setObjectName("logConsole")
        self.log_console.setReadOnly(True)
        self.log_console.setMaximumBlockCount(2000)
        self.log_console.setMinimumHeight(88)
        console_layout.addWidget(self.log_console, stretch=1)

        main_layout.addWidget(self.console_card, stretch=1)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_dwm_theme()

    def _sync_dwm_theme(self) -> None:
        try:
            apply_windows_dwm_theme(int(self.winId()), theme.current_theme)
        except Exception:
            pass

    def _polish_widget(self, widget: QWidget) -> None:
        st = widget.style()
        st.unpolish(widget)
        st.polish(widget)
        widget.update()

    def _set_status_state(self, state: str, elapsed: float | None = None) -> None:
        self._status_state = state
        if elapsed is not None:
            self._last_elapsed = elapsed

        for w in (self.status_dot, self.label_status, self.progress_bar):
            w.setProperty("state", state)
            self._polish_widget(w)

        self._render_status_text()

    def _render_status_text(self) -> None:
        if self._status_state == "idle":
            self.label_status.setText(i18n.t("status_idle"))
        elif self._status_state == "converting":
            self.label_status.setText(i18n.t("status_converting"))
        elif self._status_state == "completed":
            self.label_status.setText(f"{i18n.t('status_completed')} ({self._last_elapsed:.1f}s)")
        elif self._status_state == "cancelled":
            self.label_status.setText(i18n.t("status_cancelled"))
        else:
            self.label_status.setText(i18n.t("status_failed"))

    def _render_output_dir(self) -> None:
        if self.current_output_dir:
            full = str(self.current_output_dir)
            self.label_output_dir.setText(f"{i18n.t('output_dir_label')} {full}")
            self.label_output_dir.setToolTip(full)
            self.label_output_dir.setVisible(True)
        else:
            self.label_output_dir.setVisible(False)

    def _toggle_language(self):
        i18n.toggle_language()

    def _toggle_theme(self):
        theme.toggle_theme()

    def _render_subtitle(self) -> None:
        link_color = theme.tokens["brand_accent"]
        link_html = (
            f'<a href="{DEFAULT_BIM_SCOPE_URL}" '
            f'style="color:{link_color}; text-decoration:underline;">BIM-Scope</a>'
        )
        self.label_app_subtitle.setText(i18n.t("app_subtitle").format(link=link_html))

    def retheme_ui(self, _mode: str | None = None) -> None:
        tokens = theme.tokens
        if theme.current_theme == "light":
            self.btn_theme.setIcon(moon_icon(tokens["text_primary"], size=15))
            self.btn_theme.setText(i18n.t("theme_to_dark"))
        else:
            self.btn_theme.setIcon(sun_icon(tokens["text_primary"], size=15))
            self.btn_theme.setText(i18n.t("theme_to_light"))

        self.btn_lang.setIcon(globe_icon(tokens["text_primary"], size=15))
        self.btn_open_folder.setIcon(folder_icon(tokens["text_primary"], size=15))
        self.btn_bim_scope.setIcon(cube_icon(tokens["text_on_brand"], size=15))
        self.btn_theme.setAccessibleName(self.btn_theme.text())
        self.btn_lang.setAccessibleName(i18n.t("lang_toggle_btn"))
        self._render_subtitle()

        if self.isVisible():
            self._sync_dwm_theme()

    def retranslate_ui(self, _lang: str | None = None) -> None:
        """Update all text components across the window without losing task state."""
        self.setWindowTitle(i18n.t("app_title"))
        self.label_app_title.setText(i18n.t("app_title"))
        self._render_subtitle()
        self.btn_lang.setText(i18n.t("lang_toggle_btn"))
        self.btn_lang.setAccessibleName(i18n.t("lang_toggle_btn"))

        theme_label_key = "theme_to_dark" if theme.current_theme == "light" else "theme_to_light"
        self.btn_theme.setText(i18n.t(theme_label_key))
        self.btn_theme.setAccessibleName(i18n.t(theme_label_key))

        self.label_options_title.setText(i18n.t("options_group"))
        self.label_method.setText(i18n.t("sampling_method"))
        self.label_encoding.setText(i18n.t("encoding"))

        self.combo_method.setItemText(0, i18n.t("method_poisson"))
        self.combo_method.setItemText(1, i18n.t("method_poisson_average"))
        self.combo_method.setItemText(2, i18n.t("method_random"))
        self.combo_encoding.setItemText(0, i18n.t("encoding_uncompressed"))
        self.combo_encoding.setItemText(1, i18n.t("encoding_brotli"))

        self.btn_cancel.setText(i18n.t("btn_cancel"))
        self.btn_open_folder.setText(i18n.t("btn_open_folder"))
        self.btn_bim_scope.setText(i18n.t("btn_view_bim_scope"))
        self.label_log.setText(i18n.t("log_title"))
        self.label_engine_hint.setText(i18n.t("potree_engine_ready"))
        self.btn_clear_log.setText(i18n.t("btn_clear_log"))

        self._render_status_text()
        self._render_output_dir()

    def start_conversion(self, file_paths: list[str]):
        """Triggered immediately when files are dropped or selected."""
        if not file_paths:
            return

        if self.worker and self.worker.isRunning():
            QMessageBox.warning(
                self,
                i18n.t("warn_busy_title"),
                i18n.t("warn_busy_body"),
            )
            return

        if len(file_paths) > 1:
            self.log_console.appendPlainText(f"[Info] {i18n.t('warn_multi_file')}")

        file_path = file_paths[0]
        method = self.combo_method.currentData() or "poisson"
        encoding = self.combo_encoding.currentData() or "UNCOMPRESSED"

        try:
            task = ConversionTask(
                input_file=file_path,
                method=method,
                encoding=encoding,
            )
        except Exception as e:
            logger.exception("Failed to initialize conversion task for %s", file_path)
            self._set_status_state("failed")
            self.log_console.appendPlainText(f"[ERROR] {e}")
            QMessageBox.warning(self, i18n.t("err_title"), str(e))
            return

        self._cancel_requested = False
        self.current_output_dir = task.output_dir
        self._render_output_dir()

        self._last_progress = 0
        self.progress_bar.setValue(0)
        self.label_percent.setText("0%")
        self._set_status_state("converting")

        self.options_group.setEnabled(False)
        self.drop_zone.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_cancel.setVisible(True)
        self.btn_open_folder.setVisible(False)
        self.btn_bim_scope.setVisible(False)

        self.log_console.appendPlainText(f"\n--- New Task: {file_path} ---")

        self.worker = ConversionWorker(task)
        self.worker.progress_updated.connect(self._on_worker_progress)
        self.worker.log_emitted.connect(self._on_worker_log)
        self.worker.finished_result.connect(self._on_worker_finished)
        self.worker.start()

    def _on_worker_progress(self, percent: int, message: str):
        clamped = max(0, min(100, percent))
        self._last_progress = clamped
        self.progress_bar.setValue(clamped)
        self.label_percent.setText(f"{clamped}%")

    def _on_worker_log(self, line: str):
        self.log_console.appendPlainText(line)
        sb = self.log_console.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_worker_finished(self, result: dict):
        self.btn_cancel.setVisible(False)
        self.btn_cancel.setEnabled(True)
        self.options_group.setEnabled(True)
        self.drop_zone.setEnabled(True)
        self.worker = None

        if result.get("success"):
            self._last_progress = 100
            self.progress_bar.setValue(100)
            self.label_percent.setText("100%")
            self._set_status_state("completed", elapsed=float(result.get("elapsed_seconds", 0.0)))
            self.btn_open_folder.setVisible(True)
            self.btn_bim_scope.setVisible(True)
        elif self._cancel_requested or "cancelled" in str(result.get("error", "")).lower():
            self._set_status_state("cancelled")
            self.log_console.appendPlainText(f"[CANCELLED] {result.get('error', '')}")
        else:
            err = result.get("error", "Unknown error")
            self._set_status_state("failed")
            self.log_console.appendPlainText(f"[ERROR] {err}")

    def _cancel_conversion(self):
        if self.worker and self.worker.isRunning():
            self._cancel_requested = True
            self.worker.cancel()
            self.btn_cancel.setEnabled(False)

    def _open_output_folder(self):
        if self.current_output_dir and self.current_output_dir.is_dir():
            try:
                os.startfile(str(self.current_output_dir))
            except OSError as e:
                logger.exception("Failed to open output folder %s", self.current_output_dir)
                QMessageBox.warning(self, i18n.t("err_title"), str(e))

    def _open_in_bim_scope(self):
        if self.current_output_dir and self.current_output_dir.is_dir():
            try:
                url = open_in_bim_scope(self.current_output_dir)
                self.log_console.appendPlainText(f"[BIM-Scope] Opened: {url}")
            except Exception as e:
                logger.exception("Failed to open BIM-Scope for %s", self.current_output_dir)
                self.log_console.appendPlainText(f"[ERROR] Failed to open BIM-Scope: {e}")
                QMessageBox.warning(self, i18n.t("err_title"), str(e))

    def _clear_logs(self):
        self.log_console.clear()

    def closeEvent(self, event):
        """Ensure background worker thread and local HTTP server shut down cleanly."""
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait(3000)
        stop_pointcloud_server()
        event.accept()
