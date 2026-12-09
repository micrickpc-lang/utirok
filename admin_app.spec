from pathlib import Path

block_cipher = None

analysis = Analysis(
    ['admin_app.py'],
    pathex=[str(Path('.').resolve())],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, analysis.binaries, analysis.datas, [], name='UtirokAdmin', debug=False, bootloader_ignore_signals=False, strip=False, upx=True, console=False)
