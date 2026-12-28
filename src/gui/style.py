"""
Backward-compatible QSS facade delegating to the Fluent 2 theme engine.
"""

from .theme import build_stylesheet

APP_STYLESHEET = build_stylesheet("light")
