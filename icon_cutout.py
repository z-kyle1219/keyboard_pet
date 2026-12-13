"""AI 抠背景（可选能力，依赖 rembg）。

设计口径：
- **rembg 不在主依赖里**。它会拉进 numpy / onnxruntime / opencv / scipy，
  装完两三百兆，对「记录键盘次数的桌宠」太重，只有真要抠图的人该付这个代价。
  安装方式见 pyproject 的 optional-dependencies：
      uv sync --extra bgremove
- 没装、没网、模型下不下来、抠图抛异常——**一律返回 None**，
  由调用方退回原图。抠图是锦上添花，不能因为它让「换头像」整个失败。
- 模型用 `u2netp`（约 4.7MB）。`u2net` 约 176MB 效果更好，但首次要下很久；
  想要更好的效果就改这里的 MODEL 常量。
"""
MODEL = 'u2netp'

# 进程内缓存：模型加载一次要好几秒，换第二张头像时不该再等一遍
_session = None
_loaded = False


def _get_session():
    """懒加载模型。返回 None 表示这台机器上没有 rembg（或加载失败）。"""
    global _session, _loaded
    if _loaded:
        return _session
    _loaded = True
    try:
        from rembg import new_session
    except Exception:
        _session = None
        return None
    try:
        _session = new_session(MODEL)
    except Exception:
        _session = None
    return _session


def available():
    """抠图能不能用：装了 rembg 且模型能加载。"""
    return _get_session() is not None


def remove_background(img):
    """返回去背景后的 RGBA 图；不可用或失败返回 None。

    注意：首次调用可能要下载模型（几 MB 到一百多 MB），耗时以秒计，
    一定要放在后台线程里调，别卡住界面。
    """
    session = _get_session()
    if session is None:
        return None
    try:
        from rembg import remove
        out = remove(img, session=session)
    except Exception:
        return None
    if out is None:
        return None
    return out if out.mode == 'RGBA' else out.convert('RGBA')
