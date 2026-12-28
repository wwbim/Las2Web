"""
Internationalization (i18n) manager for Las2Web.
Provides zero-restart instant toggling between Simplified Chinese and English.
"""

from PyQt6.QtCore import QObject, pyqtSignal

STRINGS = {
    "app_title": {
        "zh": "Las2Web - 极简点云格式转换工具 (Potree 2.x)",
        "en": "Las2Web - Minimal Point Cloud Converter (Potree 2.x)",
    },
    "app_subtitle": {
        "zh": "拖入点云就地转换为 {link} 可读取格式",
        "en": "Drag & drop point clouds for in-place conversion for {link}",
    },
    "lang_toggle_btn": {
        "zh": "English",
        "en": "简体中文",
    },
    "theme_to_dark": {
        "zh": "深色",
        "en": "Dark",
    },
    "theme_to_light": {
        "zh": "浅色",
        "en": "Light",
    },
    "drop_prompt_title": {
        "zh": "拖入点云文件立即开始转换",
        "en": "Drop Point Cloud Files to Convert Immediately",
    },
    "drop_prompt_sub": {
        "zh": "支持 .las / .laz • 自动就地输出至同级 _potree 目录",
        "en": "Supports .las / .laz • Outputs to _potree beside your file",
    },
    "drop_active_prompt": {
        "zh": "松开鼠标立即开始转换",
        "en": "Release to start conversion immediately",
    },
    "btn_select_file": {
        "zh": "选择点云文件",
        "en": "Select Point Cloud File",
    },
    "options_group": {
        "zh": "转换选项",
        "en": "Conversion Options",
    },
    "sampling_method": {
        "zh": "采样方式",
        "en": "Sampling",
    },
    "method_poisson": {
        "zh": "泊松盘采样 (Poisson，推荐)",
        "en": "Poisson (Recommended)",
    },
    "method_poisson_average": {
        "zh": "泊松均值采样 (Poisson Average)",
        "en": "Poisson Average",
    },
    "method_random": {
        "zh": "随机采样 (Random，较快)",
        "en": "Random (Faster)",
    },
    "encoding": {
        "zh": "数据编码",
        "en": "Encoding",
    },
    "encoding_uncompressed": {
        "zh": "未压缩 (UNCOMPRESSED，高兼容)",
        "en": "UNCOMPRESSED (Compatible)",
    },
    "encoding_brotli": {
        "zh": "Brotli 压缩 (体积更小)",
        "en": "BROTLI (Smaller Size)",
    },
    "status_idle": {
        "zh": "就绪 - 等待拖入点云文件",
        "en": "Ready - Waiting for point cloud files",
    },
    "status_converting": {
        "zh": "正在转换中，请稍候...",
        "en": "Converting, please wait...",
    },
    "status_completed": {
        "zh": "转换已完成",
        "en": "Conversion Completed",
    },
    "status_failed": {
        "zh": "转换失败，请检查日志",
        "en": "Conversion Failed. Inspect logs.",
    },
    "status_cancelled": {
        "zh": "转换已取消",
        "en": "Conversion Cancelled",
    },
    "btn_open_folder": {
        "zh": "打开输出文件夹",
        "en": "Open Output Folder",
    },
    "btn_view_bim_scope": {
        "zh": "在 BIM-Scope 中查看 3D",
        "en": "View in BIM-Scope 3D",
    },
    "btn_cancel": {
        "zh": "取消转换",
        "en": "Cancel",
    },
    "log_title": {
        "zh": "运行日志",
        "en": "Process Logs",
    },
    "btn_clear_log": {
        "zh": "清空日志",
        "en": "Clear Logs",
    },
    "err_unsupported_file": {
        "zh": "不支持的文件格式，仅支持 .las 或 .laz 点云文件。",
        "en": "Unsupported format. Only .las or .laz point cloud files are supported.",
    },
    "err_title": {
        "zh": "操作失败",
        "en": "Error",
    },
    "warn_busy_title": {
        "zh": "任务进行中",
        "en": "Task In Progress",
    },
    "warn_busy_body": {
        "zh": "当前已有正在执行的转换任务，请等待完成或先取消。",
        "en": "A conversion task is already in progress. Please wait or cancel it first.",
    },
    "warn_multi_file": {
        "zh": "当前一次仅转换 1 个文件，已优先处理首个文件；其余文件未入队。",
        "en": "Only one file is converted at a time; processing the first file and skipping the rest.",
    },
    "output_dir_label": {
        "zh": "输出位置:",
        "en": "Output:",
    },
    "potree_engine_ready": {
        "zh": "PotreeConverter 2.1.5 引擎",
        "en": "PotreeConverter 2.1.5 Engine",
    },
    "file_dialog_filter": {
        "zh": "点云文件 (*.las *.laz);;所有文件 (*.*)",
        "en": "Point Cloud Files (*.las *.laz);;All Files (*.*)",
    },
}


class I18nManager(QObject):
    """Singleton language controller emitting signals upon locale toggle."""

    language_changed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._current_lang = "zh"  # Default to Simplified Chinese

    @property
    def current_lang(self) -> str:
        return self._current_lang

    def set_language(self, lang: str):
        if lang in ("zh", "en") and lang != self._current_lang:
            self._current_lang = lang
            self.language_changed.emit(self._current_lang)

    def toggle_language(self):
        new_lang = "en" if self._current_lang == "zh" else "zh"
        self.set_language(new_lang)

    def t(self, key: str) -> str:
        """Translate key into current language."""
        entry = STRINGS.get(key)
        if not entry:
            return key
        return entry.get(self._current_lang, entry.get("en", key))


# Global singleton instance
i18n = I18nManager()
