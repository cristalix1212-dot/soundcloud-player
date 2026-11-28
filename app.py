"""SoundCloud Player — desktop entry point (native window, low memory).

Kept deliberately small: one Flask thread serving the local UI, one WebView2
window, no helper processes and no ffmpeg. Audio is streamed straight from
SoundCloud through the local HLS proxy, so nothing is re-encoded or cached.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import APP_DIR  # noqa: E402  (after sys.path setup)

DEFAULT_PORT = 8770
LOG_PATH = APP_DIR / "data" / "app.log"


# --------------------------------------------------------------------- utils
def _log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            if fh.tell() > 128_000:
                fh.seek(0)
                fh.truncate()
            fh.write(line + "\n")
    except OSError:
        pass


def _install_excepthooks() -> None:
    import traceback

    def _hook(exc_type, exc, tb):
        _log("UNCAUGHT: " + "".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = _hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)


def _is_clean_path(path: Path | str) -> bool:
    """ASCII and free of 8.3 ``~`` segments (both break pythonnet's loader)."""
    s = str(path)
    return s.isascii() and "~" not in s


def _clean_env() -> dict:
    env = dict(os.environ)
    for key in ("_MEIPASS", "_MEIPASS2", "_PYI_APPLICATION_HOME_DIR",
                "_PYI_ARCHIVE_FILE", "_PYI_APPLICATION_HOME"):
        env.pop(key, None)
    bundle = {str(ROOT).rstrip("\\").lower(), str(ROOT / "_internal").rstrip("\\").lower()}
    parts = env.get("PATH", "").split(os.pathsep)
    kept = [p for p in parts
            if p.strip() and p.strip().rstrip("\\").lower() not in bundle
            and "_internal" not in p.lower()]
    if kept:
        env["PATH"] = os.pathsep.join(kept)
    return env


def _child_env() -> dict:
    """Environment for our own re-exec in a one-file build.

    Setting ``_PYI_PARENT_PROCESS_LEVEL`` makes PyInstaller *reuse* the parent's
    extracted folder instead of unpacking the whole 17 MB archive a second time
    (which doubled both startup time and memory).
    """
    env = _clean_env()
    try:
        level = int(os.environ.get("_PYI_PARENT_PROCESS_LEVEL") or 0)
    except ValueError:
        level = 0
    env["_PYI_PARENT_PROCESS_LEVEL"] = str(level + 1)
    return env


def _relocate_target() -> Path | None:
    drive = os.environ.get("SystemDrive") or "C:"
    for c in (Path(f"{drive}\\SoundCloudPlayer"),
              Path(os.environ.get("PUBLIC") or r"C:\Users\Public") / "SoundCloudPlayer",
              Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "SoundCloudPlayer"):
        if not _is_clean_path(c):
            continue
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / ".w"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            return c
        except OSError:
            continue
    return None


def _relocate_if_needed() -> bool:
    """Copy the app to an ASCII folder and relaunch (native window requires it)."""
    if not FROZEN or os.environ.get("SCP_RELOCATED"):
        return False
    exe = Path(sys.executable)
    if _is_clean_path(exe):
        return False
    target = _relocate_target()
    if target is None:
        _log("relocate: no ASCII folder available")
        return False
    target_exe = target / exe.name
    if target_exe.resolve() == exe.resolve():
        return False
    try:
        need = not target_exe.is_file() or target_exe.stat().st_size != exe.stat().st_size
        if need:
            _log(f"relocate: {exe.parent} -> {target}")
            shutil.copytree(exe.parent, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("data", "webview-data", "*.log"))
    except OSError as exc:
        _log(f"relocate: copy failed ({exc})")
        return False
    env = _clean_env()
    env["SCP_RELOCATED"] = "1"
    try:
        subprocess.Popen([str(target_exe), *sys.argv[1:]], env=env, close_fds=True)
    except OSError as exc:
        _log(f"relocate: launch failed ({exc})")
        return False
    _log(f"relocate: started {target_exe}")
    return True


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ----------------------------------------------------------------- GUI window
def _global_hotkeys(window) -> None:
    """Register system-wide playback hotkeys (media keys + Ctrl+Alt combos).

    A music player is usually not the focused window, so the media keys on the
    keyboard and a few global shortcuts must work from anywhere — otherwise the
    user has to alt-tab just to change the song.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
    VK_MEDIA_NEXT, VK_MEDIA_PREV, VK_MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB3
    VK_RIGHT, VK_LEFT, VK_SPACE = 0x27, 0x25, 0x20
    WM_HOTKEY = 0x0312

    bindings = {
        1: (0, VK_MEDIA_NEXT, "player.next()"),
        2: (0, VK_MEDIA_PREV, "player.prev()"),
        3: (0, VK_MEDIA_PLAY_PAUSE, "player.toggle()"),
        11: (MOD_CONTROL | MOD_ALT, VK_RIGHT, "player.next()"),
        12: (MOD_CONTROL | MOD_ALT, VK_LEFT, "player.prev()"),
        13: (MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_SPACE, "player.toggle()"),
    }
    registered = []
    for hotkey_id, (mods, vk, _js) in bindings.items():
        try:
            if user32.RegisterHotKey(None, hotkey_id, mods | MOD_NOREPEAT, vk):
                registered.append(hotkey_id)
        except Exception:
            continue
    _log(f"hotkeys: registered {len(registered)}/{len(bindings)}")

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            entry = bindings.get(int(msg.wParam))
            if not entry:
                continue
            try:
                window.evaluate_js(entry[2])
            except Exception:
                pass
    for hotkey_id in registered:
        try:
            user32.UnregisterHotKey(None, hotkey_id)
        except Exception:
            pass


def _is_onedir() -> bool:
    return (Path(sys.executable).parent / "_internal").is_dir()


def _gui_window(url: str) -> int:
    """Child process: owns the WebView2 window and its lifetime.

    WebView2 (Chromium) is by far the largest consumer here, so it is started
    with a deliberately economical profile: no GPU process, a single renderer,
    a small V8 heap and no background renderer processes. Audio playback must
    survive window minimisation, so timer throttling is explicitly disabled.
    """
    import traceback

    try:
        import inspect

        args = " ".join([
            "--disable-features=ElasticOverscroll",
            "--js-flags=--max-old-space-size=48",
            # keep the stream loading while the window is minimised
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
        ])
        os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", args)

        import webview  # type: ignore

        # pywebview always assigns AdditionalBrowserArguments itself, which
        # overrides WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS. Subclassing the .NET
        # creation-properties type lets us append our own economical flags.
        try:
            import webview.platforms.edgechromium as ec

            extra = (" --renderer-process-limit=1"
                     " --disable-gpu"
                     " --js-flags=--max-old-space-size=48"
                     " --disable-extensions --disable-sync --disable-default-apps"
                     " --no-first-run --disable-background-networking"
                     " --disable-domain-reliability --no-pings")
            base_props = ec.CoreWebView2CreationProperties

            class LeanProps(base_props):  # type: ignore[misc, valid-type]
                def set_AdditionalBrowserArguments(self, value):
                    base_props.set_AdditionalBrowserArguments(self, str(value) + extra)

            ec.CoreWebView2CreationProperties = LeanProps
            _log("gui: lean WebView2 arguments installed")
        except Exception as exc:
            _log(f"gui: could not tweak WebView2 arguments ({exc})")

        kwargs = {
            "width": 1180, "height": 800, "min_size": (860, 560),
            "background_color": "#0d0e12", "text_select": True,
        }
        start_kwargs: dict = {}
        icon = ROOT / "assets" / "icon.ico"
        if icon.is_file():
            if "icon" in inspect.signature(webview.create_window).parameters:
                kwargs["icon"] = str(icon)
            if "icon" in inspect.signature(webview.start).parameters:
                start_kwargs["icon"] = str(icon)
        data_dir = APP_DIR / "webview-data"
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", str(data_dir))
        except OSError:
            pass
        if "private_mode" in inspect.signature(webview.start).parameters:
            start_kwargs["private_mode"] = True
        # Opt-in remote debugging, used by the automated UI test only.
        debug_port = os.environ.get("SCP_DEBUG_PORT")
        if debug_port and debug_port.isdigit():
            try:
                import webview.platforms.edgechromium as ec  # noqa: F401

                from webview import settings as _wv_settings

                _wv_settings["REMOTE_DEBUGGING_PORT"] = int(debug_port)
                _log(f"gui: remote debugging on {debug_port}")
            except Exception as exc:
                _log(f"gui: remote debugging unavailable ({exc})")
        webview.create_window("SoundCloud Player", url, **kwargs)
        _log("gui: window created")
        window = webview.windows[0] if webview.windows else None
        if window is not None:
            threading.Thread(target=_global_hotkeys, args=(window,),
                             name="hotkeys", daemon=True).start()
        webview.start(**start_kwargs)
        _log("gui: window closed")
        return 0
    except Exception:
        _log("gui: FAILED\n" + traceback.format_exc())
        return 1


def _spawn_window(url: str) -> subprocess.Popen | None:
    cmd = [sys.executable, "--gui-window", url]
    if not FROZEN:
        cmd = [sys.executable, str(Path(__file__).resolve()), "--gui-window", url]
    try:
        proc = subprocess.Popen(cmd, env=_child_env(), close_fds=True,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except OSError as exc:
        _log(f"gui: spawn failed ({exc})")
        return None
    time.sleep(3)
    if proc.poll() is not None:
        _log(f"gui: exited early ({proc.returncode})")
        return None
    return proc


# ---------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description="SoundCloud Player")
    parser.add_argument("--browser", action="store_true", help="open in the default browser")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--gui-window", metavar="URL", help="internal")
    args = parser.parse_args()

    if args.gui_window:
        return _gui_window(args.gui_window)
    if _relocate_if_needed():
        return 0

    from web.app import app, bootstrap

    bootstrap()
    port = args.port
    if not port:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", DEFAULT_PORT))
            port = DEFAULT_PORT
        except OSError:
            port = _find_free_port()
    url = f"http://127.0.0.1:{port}"

    def serve() -> None:
        # threaded but with no extra workers; the UI is one client
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=serve, name="web", daemon=True).start()
    for _ in range(120):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    _log(f"server listening on {url}")
    try:
        (APP_DIR / "data" / "url.txt").write_text(url, encoding="utf-8")
    except OSError:
        pass

    if args.browser:
        webbrowser.open(url)
        _serve_forever()

    if _is_clean_path(Path(sys.executable)):
        if _is_onedir():
            # folder build: keep the UI in its own process
            proc = _spawn_window(url)
            if proc is not None:
                try:
                    proc.wait()
                except KeyboardInterrupt:
                    proc.terminate()
                return 0
            _log("native window unavailable, using the browser")
        else:
            # one-file build: starting a second copy would unpack the whole
            # archive again (double memory, slower start), so the window runs
            # in this very process.
            try:
                import webview  # noqa: F401

                _log("single-process window")
                return _gui_window(url)
            except Exception as exc:
                _log(f"native window unavailable ({exc}), using the browser")
    else:
        _log("install path is not ASCII, using the browser")

    webbrowser.open(url)
    _serve_forever()
    return 0


def _serve_forever() -> None:
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    _install_excepthooks()
    _log(f"--- start (frozen={FROZEN}, app_dir={APP_DIR}) ---")
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback

        _log("FATAL: " + traceback.format_exc())
        raise
