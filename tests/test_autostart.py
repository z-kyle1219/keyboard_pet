"""开机自启动启动器（VBS）生成逻辑的回归测试。"""
import os

import autostart


def _run_line(content):
    return next(line for line in content.splitlines()
                if line.startswith('shell.Run'))


def test_launcher_escapes_quoted_paths(monkeypatch, tmp_path):
    """路径含引号时必须按 VBScript 规则转义，否则整个脚本解析失败。"""
    launcher = tmp_path / 'KeyboardPet.vbs'
    monkeypatch.setattr(autostart, 'LAUNCHER_PATH', str(launcher))

    assert autostart.enable() is True
    line = _run_line(launcher.read_text(encoding='ascii'))
    expected = 'shell.Run """{}"" ""{}""", 0, False'.format(
        autostart._pythonw(),
        os.path.join(autostart.PROJECT_ROOT, 'main.py'),
    )
    assert line == expected


def test_ensure_enabled_is_idempotent(monkeypatch, tmp_path):
    """内容一致时不应重写启动项（CRLF 不能被文本模式悄悄改成 LF）。"""
    launcher = tmp_path / 'KeyboardPet.vbs'
    monkeypatch.setattr(autostart, 'LAUNCHER_PATH', str(launcher))

    assert autostart.ensure_enabled() is True
    before = launcher.read_bytes()
    mtime_before = launcher.stat().st_mtime_ns

    assert autostart.ensure_enabled() is True
    assert launcher.read_bytes() == before
    assert launcher.stat().st_mtime_ns == mtime_before
