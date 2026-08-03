# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('config', 'config'),
        ('assets', 'assets'),
        ('icon.ico', '.'),
        ('RELEASE_NOTES.md', '.'),
        ('USER_GUIDE.md', '.'),
    ],
    hiddenimports=[
        'backend.app_info',
        'backend.config',
        'backend.logger',
        'backend.tally_client',
        'backend.report_builder',
        'openpyxl',
        'openpyxl.styles',
        'openpyxl.utils',
        'openpyxl.drawing',
        'openpyxl.chart',
        'openpyxl.worksheet',
        'requests',
        'xml.etree.ElementTree',
        'lxml',
        'lxml.etree',
        'pandas',
        'numpy',
        'logging',
        'logging.handlers',
        'json',
        'pathlib',
        'datetime',
        'collections',
        'ttkbootstrap',
        'ui',
        'ui.app',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch', 'tensorflow', 'scipy', 'pyarrow', 'numba', 'llvmlite',
        'fsspec', 'botocore', 'boto3', 'matplotlib', 'IPython',
        'PyQt5', 'PyQt6', 'wx', 'gi',
        'sklearn', 'cv2',
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TallyExtractor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
    version='version_info.txt',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='TallyExtractor',
)
