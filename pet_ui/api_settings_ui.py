"""Edit and verify credentials for direct provider access."""
import re
import threading
import tkinter as tk
from tkinter import ttk

import api_settings
import translate
import weather


def open_settings(root, focus_field=None):
    window = tk.Toplevel(root)
    window.title('API 设置')
    window.transient(root)
    form = ttk.Frame(window, padding=16)
    form.pack(fill='both', expand=True)
    fields = (
        ('BAIDU_APPID', '百度翻译 APP ID'),
        ('BAIDU_KEY', '百度翻译 API Key'),
        ('QWEATHER_HOST', '和风天气 API Host'),
        ('QWEATHER_KEY', '和风天气 API Key'),
    )
    entries = {}
    for row, (name, label) in enumerate(fields):
        ttk.Label(form, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
        entry = ttk.Entry(form, width=36, show='*' if name.endswith('_KEY') else '')
        entry.grid(row=row, column=1, sticky='ew')
        entry.insert(0, api_settings.value(name))
        entries[name] = entry
    form.columnconfigure(1, weight=1)
    status = tk.StringVar(master=window)
    if focus_field:
        status.set('请填写对应服务的 API 凭据并保存')
        entries[focus_field].focus_set()
    ttk.Label(form, textvariable=status, wraplength=380).grid(
        row=6, column=0, columnspan=2, sticky='w', pady=(8, 0))

    def values():
        data = {name: entry.get().strip() for name, entry in entries.items()}
        host = data['QWEATHER_HOST']
        if host and not re.fullmatch(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+', host):
            status.set('和风天气 API Host 只填写主机名')
            return None
        return data

    def save():
        data = values()
        if data is None:
            return
        try:
            api_settings.save(data)
        except OSError:
            status.set('保存失败')
            return
        translate.clear_cache()
        status.set('已保存')

    def test():
        data = values()
        if data is None:
            return
        test_button.state(['disabled'])
        status.set('正在测试…')

        def worker():
            appid, key = data['BAIDU_APPID'], data['BAIDU_KEY']
            host, weather_key = data['QWEATHER_HOST'], data['QWEATHER_KEY']
            results = []
            if appid and key:
                ok = translate.translate('hello', credentials=(appid, key)).ok
                results.append('百度翻译连接' + ('成功' if ok else '失败'))
            if host and weather_key:
                ok = weather._get('/v7/weather/now', '116.40,39.90',
                                  credentials=('https://' + host, weather_key))
                results.append('和风天气连接' + ('成功' if ok else '失败'))

            def finish():
                if window.winfo_exists():
                    status.set('，'.join(results) or '请填写至少一组完整凭据')
                    test_button.state(['!disabled'])

            try:
                root.after(0, finish)
            except (RuntimeError, tk.TclError):
                pass

        threading.Thread(target=worker, daemon=True).start()

    test_button = ttk.Button(form, text='测试连接', command=test)
    test_button.grid(row=5, column=0, sticky='w', pady=(12, 0))
    ttk.Button(form, text='保存', command=save).grid(
        row=5, column=1, sticky='e', pady=(12, 0))
