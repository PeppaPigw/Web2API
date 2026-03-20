from core.runtime.browser_manager import BrowserManager
from core.runtime.keys import ProxyKey


def test_build_launch_args_without_proxy_omits_proxy_flags() -> None:
    manager = BrowserManager(chromium_bin='/Applications/Chromium.app/Contents/MacOS/Chromium')
    proxy_key = ProxyKey('', '', 'fp-direct', 'Asia/Shanghai')
    args = manager._build_launch_args(proxy_key, port=9223, extension_path=None)
    assert '--proxy-server=http://' not in args
    assert all(not arg.startswith('--load-extension=') for arg in args)
    assert '--remote-debugging-port=9223' in args
    assert '--user-data-dir=' in ' '.join(args)
