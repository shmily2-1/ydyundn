# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：移动云电脑保活面板 Windows 版（onedir）。

构建：.venv-win\\Scripts\\pyinstaller.exe packaging\\windows.spec --noconfirm
产物：dist/EcloudPanel/EcloudPanel.exe（内含 Python 运行时，目标机无需安装 Python）
"""
import os
from pathlib import Path

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    (os.path.join(ROOT, "templates"), "templates"),
    (os.path.join(ROOT, "static"), "static"),
    (os.path.join(ROOT, "vendor", "public", "assets"), os.path.join("vendor", "public", "assets")),
    (os.path.join(ROOT, "vendor", "public", "data", "config"), os.path.join("vendor", "public", "data", "config")),
    (os.path.join(ROOT, "vendor", "public", "web", "templates"), os.path.join("vendor", "public", "web", "templates")),
    (os.path.join(ROOT, "vendor", "public", "web", "static"), os.path.join("vendor", "public", "web", "static")),
]

# 控制脚本平铺到 exe 同目录（onedir 根）
for _sp in sorted(Path(os.path.join(ROOT, "packaging", "scripts")).iterdir()):
    if _sp.is_file():
        datas.append((str(_sp), "."))

hiddenimports = [
    "panel",
    "ent_zte_loop",
    "ent_zte_worker",
    "ent_pathb_worker",
    # vendor.zte（session 内相对导入）
    "vendor.zte",
    "vendor.zte.session",
    "vendor.zte.zte_cag",
    "vendor.zte.zte_cag_mux",
    "vendor.zte.zte_cag_proxy",
    "vendor.zte.zte_connect_params",
    "vendor.zte.zte_raw_spice",
    "vendor.zte.zte_security",
    # vendor/public 顶层（同名模块在子进程各自 sys.path 下解析）
    "config", "device", "login", "login_rate_limit", "ka_stats",
    "desktop_list", "desktop_session", "ecloud_client", "keepalive",
    "vendor_paths",
    "web", "web.server", "web.account_runtime", "web.accounts_routes",
    "web.keepalive_manager",
    "l3", "l3.platform_paths", "l3.gateway_config", "l3.csap_aes_encode",
    "l3.aes_decode_connstr", "l3.product_setup", "l3.desktop_power_once",
    "l3.spice_oracle_keepalive_loop", "l3.path_b_cag_posttls",
    "l3.spice_frame_builder", "l3.spice_handshake", "l3.connectstr_mint",
    "l3.connectstr_k_session", "l3.key_provider", "l3.short_connect_skeleton",
    "l3.path_b_keepalive_package", "l3.spice_pure_proto", "l3.spice_pure_link",
    "l3.auth220_layout", "l3.auth220_blob_crypto", "l3.redq_ticket_rsa",
    "l3.rsa_connect", "l3.phase_c_offline_chain",
    # l3 内部平铺兄弟导入（frozen 下无源码目录可 sys.path 兜底，必须显式收集）
    "csap_aes_encode", "aes_decode_connstr", "platform_paths", "spice_frame_builder",
    "connectstr_mint", "gateway_config", "connect_schema", "connectstr_k_session",
    "key_provider", "short_connect_skeleton", "short_connect_path_b_glue",
    "spice_handshake", "spice_keepalive_loop", "spice_pure_link", "spice_pure_proto",
    "spice_pure_session", "path_b_keepalive_loop", "path_b_keepalive_package",
    "path_a_session", "desktop_power_once", "product_setup", "vendor_paths",
    "vendor_resolver", "vdconn_encrypt_with_key", "vdi_launcher",
    "guest_encrypt_track", "gw_ztec_heart_keepalive", "no_sdk_boundary",
    "phase_c_offline_chain", "redq_ticket_rsa", "rsa_connect",
    "auth220_layout", "auth220_blob_crypto", "local_15900", "longtest_runner",
    # pycryptodome 动态子模块
    "Crypto.Cipher.AES", "Crypto.Cipher.PKCS1_v1_5", "Crypto.PublicKey.RSA",
    "Crypto.Util.Padding", "Crypto.Random", "Crypto.Hash", "Crypto.Hash.SHA1",
    "Crypto.Hash.SHA256", "Crypto.Math.Numbers",
    # Windows 设备指纹
    "winreg",
]

a = Analysis(
    [os.path.join(ROOT, "desktop_app.py")],
    pathex=[
        ROOT,
        os.path.join(ROOT, "vendor", "public"),
        os.path.join(ROOT, "vendor", "public", "l3"),
        os.path.join(ROOT, "vendor", "enterprise"),
    ],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "PIL", "PyQt5", "PySide2", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="EcloudPanel",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="EcloudPanel",
)
