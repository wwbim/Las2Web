"""
Las2Web - Unified Entry Point.
Launches the PyQt6 GUI when started with no arguments,
or executes headless command-line conversion when arguments are supplied.
"""

import os
import sys
from pathlib import Path

# Fix for Windows --windowed executable when launched with CLI arguments
if sys.platform == "win32":
    import ctypes
    # Only attach to parent console if stdout/stderr are missing (never clobber redirected pipes)
    if (sys.stdout is None or sys.stderr is None) and ctypes.windll.kernel32.AttachConsole(-1):
        try:
            if sys.stdout is None:
                sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            if sys.stderr is None:
                sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        except Exception:
            pass
    # Fallback so print() never raises AttributeError in headless invocations
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def run_gui():
    from PyQt6.QtWidgets import QApplication
    from src.gui.main_window import MainWindow
    from src.gui.theme import build_stylesheet, theme

    app = QApplication(sys.argv)
    app.setApplicationName("Las2Web")
    app.setStyleSheet(build_stylesheet(theme.current_theme))
    theme.theme_changed.connect(lambda mode: app.setStyleSheet(build_stylesheet(mode)))

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


def main():
    from src.core.logging_utils import install_excepthook, setup_logging

    setup_logging()
    install_excepthook()

    # If arguments are passed (and not just script name / gui flag), route to CLI
    args = sys.argv[1:]
    if args and not (len(args) == 1 and args[0].lower() in ("--gui", "-g")):
        from cli import main as cli_main

        cli_main()
    else:
        run_gui()


if __name__ == "__main__":
    main()
