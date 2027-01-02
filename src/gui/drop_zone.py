"""
Fluent 2 Drag-and-Drop zone widget with crisp vector iconography,
verified hover/error states, and instant conversion trigger.
"""

from pathlib import Path
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from ..core.converter import SUPPORTED_EXTENSIONS, collect_pointcloud_files, is_supported_file
from .i18n import i18n
from .icons import cloud_upload_pixmap
from .theme import theme


class DropZoneWidget(QFrame):
    """Visual drop target for point cloud files."""

    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(168)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._has_error = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)
        layout.addStretch(1)

        # Crisp HiDPI vector icon
        self.icon_label = QLabel()
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon_label)

        # Title
        self.title_label = QLabel()
        self.title_label.setObjectName("dropTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)

        # Subtitle
        self.subtitle_label = QLabel()
        self.subtitle_label.setObjectName("dropSubtitle")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.subtitle_label)

        # Validation feedback message (hidden unless unsupported file dropped/chosen)
        self.feedback_label = QLabel()
        self.feedback_label.setObjectName("dropFeedback")
        self.feedback_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        layout.addWidget(self.feedback_label)

        layout.addSpacing(4)

        # Browse button
        self.btn_select = QPushButton()
        self.btn_select.setObjectName("btnSelectFile")
        self.btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select.clicked.connect(self._on_browse_click)
        layout.addWidget(self.btn_select, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)

        self.retheme_ui()
        self.retranslate_ui()
        i18n.language_changed.connect(self.retranslate_ui)
        theme.theme_changed.connect(self.retheme_ui)

    def _polish(self) -> None:
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def _set_hover(self, active: bool) -> None:
        """Toggle dynamic hover property and force QSS re-evaluation."""
        if active:
            self._set_error(False)
        self.setProperty("hover", active)
        self._update_icon(hover=active, error=self._has_error)
        self._polish()

    def _set_error(self, active: bool) -> None:
        self._has_error = active
        self.setProperty("error", active)
        self.feedback_label.setVisible(active)
        if active:
            self.feedback_label.setText(i18n.t("err_unsupported_file"))
        self._update_icon(hover=bool(self.property("hover")), error=active)
        self._polish()

    def _update_icon(self, hover: bool = False, error: bool = False) -> None:
        tokens = theme.tokens
        if error:
            color = tokens["danger_fg"]
        elif hover:
            color = tokens["brand_accent"]
        else:
            color = tokens["text_muted"]
        self.icon_label.setPixmap(cloud_upload_pixmap(color, size=44))

    def retheme_ui(self, _mode: str | None = None) -> None:
        self._update_icon(hover=bool(self.property("hover")), error=self._has_error)

    def retranslate_ui(self, _lang: str | None = None) -> None:
        """Update strings on locale change."""
        self.title_label.setText(i18n.t("drop_prompt_title"))
        self.subtitle_label.setText(i18n.t("drop_prompt_sub"))
        self.btn_select.setText(i18n.t("btn_select_file"))
        self.btn_select.setAccessibleName(i18n.t("btn_select_file"))
        if self._has_error:
            self.feedback_label.setText(i18n.t("err_unsupported_file"))

    def _on_browse_click(self):
        """File open dialog fallback."""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            i18n.t("drop_prompt_title"),
            "",
            i18n.t("file_dialog_filter"),
        )
        if files:
            valid_files = [f for f in files if is_supported_file(f)]
            if valid_files:
                self._set_error(False)
                self.files_dropped.emit(valid_files)
            else:
                self._set_error(True)

    def _has_supported_path(self, path: Path) -> bool:
        if path.is_file():
            return path.suffix.lower() in SUPPORTED_EXTENSIONS
        if path.is_dir():
            return any(
                child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS
                for child in path.rglob("*")
            )
        return False

    def dragEnterEvent(self, event):
        """Check if dragged content contains valid point cloud files or folders."""
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            has_supported = any(
                self._has_supported_path(Path(u.toLocalFile()))
                for u in urls
                if u.isLocalFile()
            )
            if has_supported:
                self._set_hover(True)
                self.title_label.setText(i18n.t("drop_active_prompt"))
                event.acceptProposedAction()
                return
        event.ignore()

    def dragLeaveEvent(self, event):
        """Reset hover styling."""
        self._set_hover(False)
        self.retranslate_ui()
        event.accept()

    def dropEvent(self, event):
        """Handle dropped files or folders and forward to conversion pipeline."""
        self._set_hover(False)
        self.retranslate_ui()

        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            raw_paths = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
            valid_raw = [str(p) for p in raw_paths if p.exists()]
            if valid_raw and collect_pointcloud_files(valid_raw):
                self._set_error(False)
                event.acceptProposedAction()
                self.files_dropped.emit(valid_raw)
                return

        self._set_error(True)
        event.ignore()
