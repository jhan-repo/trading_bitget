# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec 파일
빌드: pyinstaller build_exe.spec
출력: dist/BitgetBot.exe
"""
import sys
from pathlib import Path

block_cipher = None
ROOT = Path(".").resolve()

a = Analysis(
    ["main_gui.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        ("config/settings.yaml", "config"),
        ("docs", "docs"),
        ("ui", "ui"),
        ("strategies", "strategies"),
    ],
    hiddenimports=[
        # asyncio/ccxt
        "ccxt.pro",
        "ccxt.async_support",
        "ccxt.pro.bitget",
        # streamlit
        "streamlit",
        "streamlit.web.cli",
        "plotly",
        "plotly.graph_objects",
        "plotly.express",
        # 프로젝트 패키지
        "main",
        "core.data.database",
        "core.data.market_data",
        "core.data.historical",
        "core.exchange.bitget_rest",
        "core.exchange.bitget_ws",
        "core.order.position_tracker",
        "core.order.order_manager",
        "core.order.limit_order_grid",
        "core.risk.risk_manager",
        "strategies.base_strategy",
        "strategies.candle_builder",
        "strategies.strategy_manager",
        "strategies.strategy_01_grid_martingale.config_defaults",
        "strategies.strategy_01_grid_martingale.trend_detector",
        "strategies.strategy_01_grid_martingale.basket_manager",
        "strategies.strategy_01_grid_martingale.grid_martingale",
        "backtest.engine",
        "backtest.metrics",
        "notifier.message_formatter",
        "notifier.telegram_notifier",
        "notifier.telegram_bot",
        "logger.async_logger",
        "ui.state",
        "utils.crypto",
        # 의존성
        "cryptography",
        "aiosqlite",
        "yaml",
        "telegram",
        "pandas",
        "numpy",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BitgetBot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # GUI 모드 (콘솔 창 없음)
    disable_windowed_traceback=False,
    icon=None,  # 아이콘 경로 설정 가능: "assets/icon.ico"
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="BitgetBot",
)
