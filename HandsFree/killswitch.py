"""Kill switch: press Ctrl+Alt+Q anywhere and BillyBob shuts up at once, cancels any macro that's
still opening things, and goes back to waiting for "BillyBob". Plain Windows hotkey, no extra installs."""
import ctypes
import ctypes.wintypes as wt
import logging
import threading

log = logging.getLogger("handsfree")
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
VK_Q, WM_HOTKEY, HOTKEY_ID = 0x51, 0x0312, 0xB0B
LABEL = "Ctrl+Alt+Q"


def start(on_press):
    """Register the hotkey on its own thread. on_press() runs on that thread, so keep it quick."""
    def run():
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_Q):
            log.warning("Kill switch: %s is taken by another app; the hotkey is off (saying 'stop' still works).", LABEL)
            return
        log.info("Kill switch ready: %s", LABEL)
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                try:
                    on_press()
                except Exception as e:
                    log.error("Kill switch handler failed: %s", e)
    t = threading.Thread(target=run, daemon=True, name="killswitch")
    t.start()
    return t
