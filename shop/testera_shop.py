"""TESTERA shop station: plug a phone in by USB, the customer accepts on the phone, the device data is read.
Runs on the shop's Windows PC only. Nothing is uploaded; the page is served to this computer alone."""
import asyncio
import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765
PHONE_PORT = 8766  # reachable from the plugged phone only, and only for its test page
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(os.getenv("LOCALAPPDATA") or os.path.expanduser("~"), "Testera")
ARCHIVE = os.path.join(os.path.expanduser("~"), "Documents", "Testera")  # the shop keeps a copy of each certificate
ADB_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
QUICK_URL = "https://sdyqthabtalhwry99-bit.github.io/testera-check/quick.html"
LEDGER = "https://ugndptxvkknetqknkcal.supabase.co/rest/v1/rpc/"
LEDGER_KEY = "sb_publishable_fJGJKiUsc8tmnV8edeznnA_AbTo86Zb"  # public key; the shop's own secret stays in its config file
VERIFY_URL = "https://sdyqthabtalhwry99-bit.github.io/testera-check/v.html?c="
RELEASE_API = "https://api.github.com/repos/sdyqthabtalhwry99-bit/testera-check/releases/tags/shop"
RELEASE_EXE = "https://github.com/sdyqthabtalhwry99-bit/testera-check/releases/download/shop/Testera.exe"
NOWIN = {"creationflags": 0x08000000} if os.name == "nt" else {}

STATE = {"status": "waiting", "device": None, "apple": True, "adb": False, "note": ""}
LOCK = threading.Lock()
TOKEN = secrets.token_urlsafe(18)  # proves a result came from the page this program served
WAKE = threading.Event()  # set by the "I plugged it in" button: look again right now
try:
    with open(os.path.join(HERE, "version.txt")) as _f:
        STATE["version"] = _f.read().strip()
except OSError:
    STATE["version"] = ""
SEEN = {}  # one key per platform: the phone already read on this connection


def put(**kw):
    with LOCK:
        STATE.update(kw)


def size_gb(total_bytes, floor=16):
    for s in (16, 32, 64, 128, 256, 512, 1024, 2048):
        if s >= floor and total_bytes / 1e9 <= s * 1.05:
            return s
    return None


# ------------------------------------------------------------------ iPhone
def iphone_name(product):
    try:
        from pymobiledevice3.irecv_devices import IRECV_DEVICES
        for d in IRECV_DEVICES:
            if d.product_type == product:
                return re.sub(r"\s*\((?:US|Global|GSM|CDMA|China|Global/.*?)\)$", "", d.display_name)
    except Exception:
        pass
    return product


def iphone_color(product, code):
    """(name or None, key). Only black and white are consistent across models; the page learns the rest by key."""
    code = str(code or "").strip()
    return {"1": "أسود", "2": "أبيض"}.get(code), f"{product}/{code}" if code else None


def samsung_color(model, product_code):
    """SM-S928BZKDMEA: the letters after the model name carry the colour."""
    if not product_code or not product_code.startswith(model) or len(product_code) < len(model) + 2:
        return None, None
    c = product_code[len(model):len(model) + 2]
    name = {"K": "أسود", "W": "أبيض", "B": "أزرق", "G": "أخضر", "V": "بنفسجي", "R": "أحمر"}.get(c[1]) if c[0] == "Z" else None
    return name, f"{model}/{c}"


def iphone_battery(raw):
    """Estimate from the battery controller. iOS Settings shows its own smoothed number, which can differ."""
    bd = raw.get("BatteryData") or {}
    design = raw.get("DesignCapacity") or bd.get("DesignCapacity")
    full = raw.get("NominalChargeCapacity") or raw.get("AppleRawMaxCapacity") or bd.get("NominalChargeCapacity")
    health = None
    if design and full and design > 500 and full > 500:
        health = min(100, round(full / design * 100))
    return health, raw.get("CycleCount") or bd.get("CycleCount")


async def read_iphone(serial):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.diagnostics import DiagnosticsService

    ld = await create_using_usbmux(serial=serial, pair_timeout=90)
    try:
        put(status="reading")
        v = await ld.get_value()

        async def val(domain, key):
            try:
                return await ld.get_value(domain=domain, key=key)
            except Exception:
                return None

        health = cycles = panics = None
        try:
            async with DiagnosticsService(ld) as diag:
                health, cycles = iphone_battery(await diag.get_battery() or {})
        except Exception:
            pass
        try:
            from pymobiledevice3.services.crash_reports import CrashReportsManager
            async with CrashReportsManager(ld) as crm:
                since, n = datetime.now() - timedelta(days=30), 0
                for p in await crm.ls("/", depth=2):
                    m = re.search(r"panic-(?:full|base)-(\d{4}-\d{2}-\d{2})", str(p))
                    n += bool(m and datetime.strptime(m.group(1), "%Y-%m-%d") >= since)
                panics = n
        except Exception:
            pass
        total = await val("com.apple.disk_usage", "TotalDiskCapacity")
        findmy = await val("com.apple.fmip", "IsAssociated")
        color, color_key = iphone_color(v.get("ProductType"), v.get("DeviceEnclosureColor") or v.get("DeviceColor"))
        return {
            "os": "ios", "system": "iOS " + str(v.get("ProductVersion", "")), "brand": "Apple",
            "model": iphone_name(v.get("ProductType")), "code": (v.get("ModelNumber") or "") + (v.get("RegionInfo") or ""),
            "gb": size_gb(total, 64) if isinstance(total, int) and total else None, "ram": None,
            "imei": v.get("InternationalMobileEquipmentIdentity"), "imei2": v.get("InternationalMobileEquipmentIdentity2"),
            "serial": v.get("SerialNumber"), "battery": health, "cycles": cycles, "panics": panics, "color": color, "color_key": color_key,
            "locked": findmy if isinstance(findmy, bool) else None, "tampered": None, "sensors": None,
        }
    finally:
        await ld.close()


async def poll_iphone():
    from pymobiledevice3.exceptions import (ConnectionFailedToUsbmuxdError, PasswordRequiredError,
                                            UserDeniedPairingError)
    from pymobiledevice3.usbmux import list_devices
    try:
        devs = [d for d in await list_devices() if d.is_usb]
        put(apple=True)
    except (ConnectionFailedToUsbmuxdError, OSError):
        put(apple=False)
        return False
    if not devs:
        SEEN.pop("ios", None)
        return False
    serial = devs[0].serial
    if SEEN.get("ios") == serial:
        return True
    put(status="trust", device=None, note="ios")
    try:
        dev = await read_iphone(serial)
    except PasswordRequiredError:
        put(status="trust", note="ios-locked")
        return True
    except UserDeniedPairingError:
        SEEN["ios"] = serial
        put(status="denied", note="ios")
        return True
    except Exception as e:
        # unplugged or still waiting for the customer: try again on the next round
        put(status="trust", note="ios", error=type(e).__name__)
        return True
    SEEN["ios"] = serial
    put(status="done", device=dev, note="")
    return True


# ------------------------------------------------------------------ Android
def adb_path():
    own = os.path.join(DATA, "platform-tools", "adb.exe")
    return own if os.path.exists(own) else shutil.which("adb")


def fetch_adb():
    """Google's own USB tool, downloaded once from Google to this computer."""
    if os.name != "nt" or adb_path():
        return
    try:
        raw = urllib.request.urlopen(ADB_URL, timeout=120).read()
        out = os.path.join(DATA, "platform-tools")
        os.makedirs(out, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = [n for n in z.namelist() if n.endswith(".dll") or n.endswith("/adb.exe")]
            for n in sorted(names, key=lambda n: n.endswith("adb.exe")):  # adb.exe last: its presence means complete
                with open(os.path.join(out, os.path.basename(n)), "wb") as f:
                    f.write(z.read(n))
    except Exception:
        pass


def adb(*args, timeout=12):
    r = subprocess.run([adb_path(), *args], capture_output=True, timeout=timeout, **NOWIN)
    return r.stdout.decode("utf-8", "replace")


def android_battery(dump, files=""):
    def num(name, text=dump):
        m = re.search(name + r"\s*[:=]\s*(-?\d+(?:\.\d+)?)", text, re.I)
        return float(m.group(1)) if m else None
    health = num("mSavedBatteryAsoc")
    if health is None or not 1 <= health <= 100:
        full = num("Maximum capacity") or num("full")
        design = num("Design capacity") or num("design")
        f2, d2 = num("full", files), num("design", files)
        if f2 and d2:
            full, design = f2, d2
        elif not (num("Maximum capacity") and num("Design capacity")):
            full = design = None
        health = min(100, full / design * 100) if full and design and full != design and full / design > .2 else None
    use = num("mSavedBatteryUsage")
    cycles = use / 100 if use and use > 0 else (num("cycle", files) or num("Cycle count") or None)
    if cycles is not None and cycles <= 0:
        cycles = None
    return (round(health) if health else None), (round(cycles) if cycles else None)


def luhn(n):
    t = 0
    for i, c in enumerate(reversed(n)):
        d = int(c) * (1 + i % 2)
        t += d - 9 if d > 9 else d
    return t % 10 == 0


def parse_imei(out):
    """`service call` prints a UTF-16 string as quoted chunks with dots between characters."""
    text = "".join(re.findall(r"'(.*?)'", out)).replace(".", "") or out
    return next((n for n in re.findall(r"(?<!\d)\d{15}(?!\d)", text) if luhn(n) and n != "0" * 15), None)


def deep_battery(health_hal, sticky, stats, health, cycles):
    """Further places Android keeps battery wear: the health service, the battery broadcast, learned capacity."""
    def num(pat, text):
        m = re.search(pat + r"\D{0,3}(\d+)", text, re.I)
        return int(m.group(1)) if m else 0
    src = None
    if not cycles:
        cycles = num("batteryCycleCount", health_hal) or num(r"CYCLE_COUNT", sticky) or None
    if not health:
        full = num("batteryFullChargeUah", health_hal)
        design = num("batteryFullChargeDesignCapacityUah", health_hal)
        src = "hal"
        if not (full and design and full != design):
            full = num("Last learned battery capacity:", stats) or num("Max learned battery capacity:", stats)
            design = num("Estimated battery capacity:", stats)
            src = "learned"
        if full and design and .3 < full / design < 1.3:
            health = min(100, round(full / design * 100))
        else:
            src = None
    return health, cycles, src


def boot_state(props, samsung):
    """True only when the phone clearly says it is unlocked, False when it clearly says locked, else unknown."""
    says = []
    for key, bad, good in (("ro.boot.vbmeta.device_state", "unlocked", "locked"), ("ro.secureboot.lockstate", "unlocked", "locked"),
                           ("ro.boot.flash.locked", "0", "1"), ("ro.boot.verifiedbootstate", "orange", "green")):
        v = props.get(key)
        says += [True] if v == bad else [False] if v == good else []
    if samsung and (props.get("ro.boot.warranty_bit") == "1" or props.get("ro.warranty_bit") == "1"):
        return True
    return says[0] if says and len(set(says)) == 1 else None


def read_android(serial):
    def sh(cmd):
        try:
            return adb("-s", serial, "shell", cmd)
        except subprocess.TimeoutExpired:
            return ""
    props = dict(re.findall(r"\[(.+?)\]: \[(.*?)\]", sh("getprop")))
    g = lambda *k: next((props[x] for x in k if props.get(x)), None)
    files = sh("for f in full:charge_full design:charge_full_design cycle:cycle_count; do "
               "echo ${f%%:*}=$(cat /sys/class/power_supply/battery/${f#*:} 2>/dev/null); done")
    bat = sh("dumpsys battery")
    health, cycles = android_battery(bat, files)
    hal = sh("dumpsys android.hardware.health.IHealth/default 2>&1 | head -c 4000")
    sticky = sh("dumpsys activity broadcasts | grep -o -i 'CYCLE_COUNT=[0-9]*' | head -1")
    stats = sh("dumpsys batterystats | grep -i 'battery capacity' | head -5")
    health, cycles, src = deep_battery(hal, sticky, stats, health, cycles)
    # a nearly perfect learned capacity after hundreds of cycles usually means the gauge just echoes the design value
    unsure = bool(src == "learned" and health and health >= 97 and (cycles or 0) >= 300)
    imei = [parse_imei(sh("service call iphonesubinfo 1 s16 com.android.shell")),
            parse_imei(sh("cmd phone get-imei 2>&1")), parse_imei(sh("service call iphonesubinfo 1"))]
    imei = next((n for n in imei if n), None)
    df = re.search(r"\s(\d+)\s+\d+\s+\d+\s+\d+%", sh("df -k /data"))
    data = int(df.group(1)) * 1024 if df else 0
    mem = re.search(r"MemTotal:\s+(\d+)", sh("cat /proc/meminfo"))
    acc = re.search(r"Accounts:\s*(\d+)", sh("dumpsys account"))  # only the number, never the names
    tampered = boot_state(props, (g("ro.product.brand") or "").lower() == "samsung")
    # technical readings only (no names, numbers or accounts), to improve support for more models
    diag = {"bat": bat[-700:], "files": files.strip(), "hal": re.sub(r"\s+", " ", hal)[:900], "sticky": sticky.strip(), "stats": stats.strip(), "src": src,
            "boot": {k: props.get(k) for k in ("ro.boot.verifiedbootstate", "ro.boot.vbmeta.device_state", "ro.boot.flash.locked",
                                              "ro.secureboot.lockstate", "ro.boot.warranty_bit", "ro.build.tags", "ro.miui.region", "ro.product.mod_device")},
            "ps": sh("ls /sys/class/power_supply/ /sys/class/power_supply/battery/ 2>&1")[:900]}
    sens = sh("dumpsys sensorservice").lower()
    ram = None
    if mem:
        gb = int(mem.group(1)) / 1048576
        ram = next((s for s in (1, 2, 3, 4, 6, 8, 12, 16, 24) if gb <= s), None)
    brand = g("ro.product.brand", "ro.product.manufacturer") or ""
    code = g("ro.product.model") or ""
    name = g("ro.product.marketname", "ro.product.vendor.marketname", "ro.config.marketing_name", "ro.vendor.oplus.market.name")
    color, color_key = samsung_color(code, g("ril.product_code", "vendor.ril.product_code"))
    return {
        "os": "android", "system": "Android " + (g("ro.build.version.release") or ""), "brand": brand.capitalize(),
        "model": name or f"{brand.capitalize()} {code}".strip(), "code": code,
        "gb": size_gb(data * 1.02) if data else None, "ram": ram, "imei": imei, "imei2": None,
        "serial": g("ro.serialno", "ro.boot.serialno"), "battery": health, "cycles": cycles, "panics": None, "color": color, "color_key": color_key,
        "locked": int(acc.group(1)) > 0 if acc else None, "tampered": tampered, "battery_unsure": unsure, "charging": bool(re.search(r"^\s*status:\s*[25]\b", bat, re.M)), "extra": more_android(sh, props, bat), "diag": diag,
        "sensors": [n for n, k in (("التسارع", "accelerometer"), ("الدوران", "gyroscope"), ("القرب", "proximity"), ("الإضاءة", "light"))
                    if k not in sens] if sens else None,
    }


def open_on_phone():
    """Open the touch/camera/sound tests on the plugged phone itself; the page travels over the cable."""
    serial = SEEN.get("android")
    if not serial:
        return put(phone_test="no_phone")
    try:
        adb("-s", serial, "reverse", f"tcp:{PHONE_PORT}", f"tcp:{PHONE_PORT}")
        adb("-s", serial, "shell", "input keyevent KEYCODE_WAKEUP")
        go = f"am start -a android.intent.action.VIEW -d http://127.0.0.1:{PHONE_PORT}/"
        out = adb("-s", serial, "shell", go + " -p com.android.chrome 2>&1")
        if "Error" in out or "unable" in out.lower():
            out = adb("-s", serial, "shell", go + " 2>&1")
        put(phone_test="failed" if "Error" in out or "unable" in out.lower() else "opened", tests={}, phone_seen=[0, 0])
    except Exception as e:
        put(phone_test="failed", error=f"phone: {type(e).__name__}")


class Watch:
    """While the quick check runs, the PC watches for proof: real key presses, a real fingerprint unlock, a real call.
    Only three keys and the call state are looked at; numbers, names and other input are never read."""
    KEYS = {"KEY_VOLUMEUP": "up", "KEY_VOLUMEDOWN": "down", "KEY_POWER": "power"}

    def __init__(self, serial):
        self.serial, self.stop, self.until = serial, False, time.time() + 420
        self.seen = {"up": False, "down": False, "power": False, "finger": None, "call": 0, "sim": None}
        self.proc = None
        threading.Thread(target=self.keys, daemon=True).start()
        threading.Thread(target=self.poll, daemon=True).start()

    def line(self, text):
        m = re.search(r"(KEY_VOLUMEUP|KEY_VOLUMEDOWN|KEY_POWER)\s+DOWN", text)
        if m:
            self.seen[self.KEYS[m.group(1)]] = True

    def keys(self):
        try:
            self.proc = subprocess.Popen([adb_path(), "-s", self.serial, "shell", "-tt", "getevent -lq"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **NOWIN)
            for raw in self.proc.stdout:
                self.line(raw.decode("ascii", "replace"))
                if self.stop:
                    break
        except Exception as e:
            put(error=f"keys: {type(e).__name__}")

    @staticmethod
    def accepts(dump):
        n = [int(x) for x in re.findall(r'"accept"\s*:\s*(\d+)', dump)]
        return sum(n) if n else None

    def poll(self):
        sh = lambda c: adb("-s", self.serial, "shell", c)
        base = began = None
        try:
            sim = sh("getprop gsm.sim.state")
            self.seen["sim"] = bool(re.search(r"LOADED|READY", sim)) if sim.strip() else None
            base = self.accepts(sh("dumpsys fingerprint"))
            self.seen["finger"] = None if base is None else False
            while not self.stop and time.time() < self.until:
                if "mCallState=2" in sh("dumpsys telephony.registry | grep -o 'mCallState=[0-9]'"):
                    began = began or time.time()
                    self.seen["call"] = max(self.seen["call"], round(time.time() - began, 1))
                else:
                    began = None
                if base is not None and (self.accepts(sh("dumpsys fingerprint")) or 0) > base:
                    self.seen["finger"] = True
                time.sleep(.7)
        except Exception as e:
            put(error=f"watch: {type(e).__name__}")
        self.end()

    def end(self):
        self.stop = True
        if self.proc:
            self.proc.kill()


WATCH = None


def start_watch():
    global WATCH
    if WATCH:
        WATCH.end()
    serial = SEEN.get("android")
    WATCH = Watch(serial) if serial else None


CONFIG = os.path.join(DATA, "config.json")
CONF = {}
try:
    with open(CONFIG, encoding="utf-8") as _f:
        CONF = json.load(_f)
except (OSError, ValueError):
    pass
STATE["call_no"] = CONF.get("call_no", "")
STATE["shop"] = CONF.get("shop", "") if CONF.get("key") else ""


def save_conf(**kw):
    CONF.update(kw)
    os.makedirs(DATA, exist_ok=True)
    with open(CONFIG + ".new", "w", encoding="utf-8") as f:
        json.dump(CONF, f, ensure_ascii=False)
    os.replace(CONFIG + ".new", CONFIG)


def ledger(fn, body):
    """Returns (result, error). The certificate record lives online so that nobody, this shop included, can alter it."""
    req = urllib.request.Request(LEDGER + fn, data=json.dumps(body).encode(), method="POST",
                                 headers={"apikey": LEDGER_KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read() or b"null"), None
    except urllib.error.HTTPError as e:
        try:
            return None, json.loads(e.read()).get("message", "failed")
        except ValueError:
            return None, "failed"
    except OSError:
        return None, "offline"


def activate(code, name):
    key = secrets.token_urlsafe(36)
    save_conf(pending=key)  # kept first, so a lost reply cannot strand the shop's key
    _, err = ledger("fc_shop_activate", {"p_code": code, "p_name": name, "p_key": key})
    if err:
        return err
    save_conf(key=key, shop=name.strip(), pending=None)
    put(shop=name.strip())
    return None


BUY_COLS = ["التاريخ", "الجهاز", "السعة", "اللون", "IMEI", "الرقم التسلسلي", "البطارية", "دورات الشحن", "الشاشة", "الهيكل", "الملحقات",
            "سعر الشراء", "اسم البائع", "جوال البائع", "الموظف", "ملاحظات"]


def save_buy(row):
    """Purchases, with the seller's name, stay in a file on this computer only."""
    os.makedirs(ARCHIVE, exist_ok=True)
    path = os.path.join(ARCHIVE, "purchases.csv")
    new = not os.path.exists(path)
    def cell(v):
        v = re.sub(r"[\r\n\t]+", " ", str(v or ""))[:220]
        return "'" + v if v.startswith(("=", "+", "-", "@")) else v
    cells = [cell(row.get(c)) for c in BUY_COLS]
    for c in ("IMEI", "جوال البائع"):  # keep Excel from rounding long numbers or dropping the leading zero
        k = BUY_COLS.index(c)
        cells[k] = f'="{cells[k]}"' if re.fullmatch(r"\d+", cells[k]) else cells[k]
    with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(BUY_COLS)
        w.writerow(cells)


def more_android(sh, props, bat):
    rows = []
    def add(name, value):
        if value:
            rows.append([name, str(value)])
    size = re.findall(r"(\d+x\d+)", sh("wm size"))
    cams = re.search(r"Number of camera devices:\s*(\d+)", sh("dumpsys media.camera | head -40"))
    feats = sh("pm list features")
    temp = re.search(r"temperature:\s*(\d+)", bat)
    add("دقة الشاشة", size[-1] if size else None)
    add("عدد الكاميرات المكتشفة", cams.group(1) if cams else None)
    if feats:
        add("قارئ البصمة", "موجود" if "hardware.fingerprint" in feats else "غير موجود")
        add("NFC", "موجود" if re.search(r"hardware\.nfc\b", feats) else "غير موجود")
    add("حرارة البطارية", f"{int(temp.group(1)) / 10:g}°" if temp else None)
    add("آخر تحديث أمان", props.get("ro.build.version.security_patch"))
    return rows


def poll_android():
    path = adb_path()
    put(adb=bool(path))
    if not path:
        return False
    rows = [l.split() for l in adb("devices").splitlines()[1:] if len(l.split()) >= 2]
    rows = [r for r in rows if not r[0].startswith("emulator-")]
    if not rows:
        SEEN.pop("android", None)
        return False
    serial, st = rows[0][0], rows[0][1]
    if st != "device":
        SEEN.pop("android", None)
        put(status="trust", device=None, note="android")
        return True
    if SEEN.get("android") == serial:
        if STATE.get("phone_test") == "opened":  # the link over the cable is lost whenever USB hiccups: keep it alive
            adb("-s", serial, "reverse", f"tcp:{PHONE_PORT}", f"tcp:{PHONE_PORT}")
        return True
    put(status="reading", device=None, note="android")
    dev = read_android(serial)
    SEEN["android"] = serial
    put(status="done", device=dev, note="", tests={}, proof=[], phone_test=None)
    return True


# ------------------------------------------------------------------ cable detection (before any permission)
VENDORS = {"2717": "شاومي", "18D1": "أندرويد", "12D1": "هواوي", "22D9": "أوبو", "2A70": "ون بلس", "2D95": "فيفو",
           "339B": "هونر", "22B8": "موتورولا", "0E8D": "أندرويد", "0FCE": "سوني", "2A45": "ميزو", "1EBF": "أندرويد"}


def match_phone(ids):
    """Windows device ids look like USB\\VID_04E8&PID_6860\\SERIAL. Returns (platform, brand, serial)."""
    for i in ids:
        m = re.match(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\(.+)", i, re.I)
        if not m:
            continue  # parts of a composite device carry &MI_ and are skipped here
        vid, pid, serial = m.group(1).upper(), m.group(2).upper(), m.group(3)
        if vid == "05AC" and pid.startswith("12"):
            return "ios", "آيفون", serial
        if vid == "04E8" and pid.startswith("68"):
            return "android", "سامسونج", serial
        if vid in VENDORS:
            return "android", VENDORS[vid], serial
    return None


def usb_ids():
    if os.name != "nt":
        return []
    import ctypes
    cm, flags, size = ctypes.windll.cfgmgr32, 0x101, ctypes.c_ulong()  # present devices, USB only
    if cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), "USB", flags) or not size.value:
        return []
    buf = ctypes.create_unicode_buffer(size.value)
    if cm.CM_Get_Device_ID_ListW("USB", buf, size, flags):
        return []
    return [i for i in buf[:].split("\0") if i]


def usb_phone():
    return match_phone(usb_ids())


def pick_name(names):
    """The phone announces its own market name to Windows; skip Windows' generic driver labels."""
    generic = re.compile(r"\b(adb|mtp|usb|composite|modem|com\d*|serial|rndis|interface|device)\b|^@", re.I)
    return next((n.strip() for n in names if n and not generic.search(n)), None)


def quick_android(brand, serial):
    """What Windows itself learns from the cable, with no permission on the phone: its name and serial."""
    import winreg
    names, ids = [], usb_ids()
    vid = next((i[4:12] for i in ids if i.endswith("\\" + serial)), "VID_")
    for i in ids:
        if vid in i:
            for field in ("FriendlyName", "DeviceDesc"):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Enum\\" + i) as k:
                        names.append(winreg.QueryValueEx(k, field)[0])
                except OSError:
                    pass
    dev = dict.fromkeys(("code", "gb", "ram", "imei", "imei2", "battery", "cycles", "panics", "color", "color_key",
                         "locked", "tampered", "sensors", "system"))
    dev.update(os="android", brand=brand, model=pick_name(names) or "جوال " + brand, quick=True,
               serial=None if "&" in serial else serial)
    return dev


def sizes_to_gb(text):
    """Explorer prints sizes in binary units, e.g. "107 GB" for a 128 GB phone."""
    best = 0
    for n, u in re.findall(r"(\d+(?:[.,]\d+)?)\s*(GB|TB|جيجابايت|غيغابايت|تيرابايت)", text, re.I):
        v = float(n.replace(",", ".")) * (1024 if u.upper() == "TB" or u == "تيرابايت" else 1)
        best = max(best, v)
    for num in re.findall(r"\b\d{10,13}\b", text):
        best = max(best, int(num) / 1024 ** 3)
    return size_gb(best * 1024 ** 3) if best > 8 else None


def mtp_gb(model):
    script = ("$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8;$s=New-Object -ComObject Shell.Application;"
              "foreach($p in $s.NameSpace(17).Items()){if($p.Name -eq $env:TESTERA_PHONE){foreach($d in $p.GetFolder.Items()){"
              "$d.ExtendedProperty('System.Capacity');0..12|%{$p.GetFolder.GetDetailsOf($d,$_)}}}}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                           timeout=12, env={**os.environ, "TESTERA_PHONE": model}, **NOWIN)
        return sizes_to_gb(r.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


def beep():
    try:
        import winsound
        winsound.MessageBeep()
    except Exception:
        pass


def worker():
    fetch_adb()
    plugged = done_serial = None
    sized = {}
    while True:
        busy = False
        for name in ("ios", "android"):
            try:
                found = asyncio.run(poll_iphone()) if name == "ios" else poll_android()
            except Exception as e:
                found = False
                put(error=f"{name}: {type(e).__name__}")
            busy = busy or found
        try:
            usb = usb_phone()
        except Exception as e:
            usb = None
            put(error=f"usb: {type(e).__name__}")
        serial = usb[2] if usb else None
        if serial and serial != plugged:
            beep()
        plugged = serial
        status = STATE["status"]
        if status == "done" and busy and done_serial != (serial or "-"):
            done_serial = serial or "-"
            beep()
        elif not busy:
            if usb and not (status == "done" and serial == done_serial):
                if usb[0] == "android":
                    try:
                        dev = quick_android(usb[1], serial)
                        put(status="done", device=dev, note="", phone=usb[1])
                        done_serial = serial
                        sized.pop(serial, None)
                    except Exception as e:
                        put(status="plugged", device=None, note=usb[0], phone=usb[1], error=type(e).__name__)
                else:
                    put(status="plugged", device=None, note=usb[0], phone=usb[1])
            elif usb and (STATE["device"] or {}).get("quick") and not STATE["device"].get("gb") and sized.get(serial, 0) < 20:
                # the phone asks "allow access / file transfer" by itself; once accepted, Windows can see its storage
                sized[serial] = sized.get(serial, 0) + 1
                gb = mtp_gb(STATE["device"]["model"])
                if gb:
                    put(device={**STATE["device"], "gb": gb})
            elif not usb and status != "done":
                put(status="waiting", device=None, note="")
        WAKE.wait(1.5)  # a finished reading stays on screen after unplugging
        WAKE.clear()


# ------------------------------------------------------------------ update and single copy
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def update():
    """Runs only when the Update button is pressed. The download must match the digest GitHub publishes."""
    exe = sys.executable
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return put(update="latest")
    try:
        put(update="checking")
        req = urllib.request.Request(RELEASE_API, headers={"User-Agent": "Testera"})
        asset = next(a for a in json.load(urllib.request.urlopen(req, timeout=30))["assets"] if a["name"] == "Testera.exe")
        want = asset["digest"].removeprefix("sha256:")
        if sha(exe) == want:
            return put(update="latest")
        put(update="downloading")
        new, old = exe + ".new", exe + ".old"
        with urllib.request.urlopen(RELEASE_EXE, timeout=60) as r, open(new, "wb") as f:
            shutil.copyfileobj(r, f)
        if sha(new) != want:
            os.remove(new)
            return put(update="failed")
        if os.path.exists(old):
            os.remove(old)
        os.rename(exe, old)  # Windows lets a running program be renamed, not overwritten
        try:
            os.rename(new, exe)
        except OSError:
            os.rename(old, exe)
            raise
        put(update="restarting")
        time.sleep(1.5)
        subprocess.Popen([exe, "--replaced"], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                         creationflags=0x00000010)  # its own window
        time.sleep(1)
        os._exit(0)
    except Exception as e:
        put(update="failed", error=f"update: {type(e).__name__}")


def close_previous():
    """Opening a newer copy must replace the one already running. Only a Testera program is ever closed."""
    if os.name != "nt":
        return
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, **NOWIN).stdout.decode("ascii", "replace")
    for pid in set(re.findall(rf"127\.0\.0\.1:{PORT}\s+0\.0\.0\.0:0\s+\S+\s+(\d+)", out)):
        name = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, **NOWIN).stdout
        if int(pid) != os.getpid() and name.lower().startswith(b'"testera'):
            subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True, **NOWIN)


def bind():
    for i in range(20):
        try:
            return ThreadingHTTPServer(("127.0.0.1", PORT), Page)
        except OSError:
            if i == 0:
                close_previous()
            time.sleep(1)
    return None


# ------------------------------------------------------------------ local page
class Page(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, body, kind, code=200):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def local(self):  # refuse other sites that try to reach this page through DNS tricks
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        if not self.local():
            return self.reply(b"", "text/plain", 403)
        if self.path == "/state":
            with LOCK:
                return self.reply(json.dumps(STATE, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if self.path == "/":
            with open(os.path.join(HERE, "shop.html"), "rb") as f:
                return self.reply(f.read(), "text/html; charset=utf-8")
        qr = re.fullmatch(r"/qr(?:/([0-9A-F]{12}))?\.svg", self.path)
        if self.path == "/fp.js":
            with open(os.path.join(HERE, "fp.js"), "rb") as f:
                return self.reply(f.read(), "text/javascript; charset=utf-8")
        if qr:
            import segno
            buf = io.BytesIO()
            segno.make(VERIFY_URL + qr.group(1) if qr.group(1) else QUICK_URL, error="m").save(buf, kind="svg", scale=6, border=2, dark="#07231d", light="#ffffff")
            return self.reply(buf.getvalue(), "image/svg+xml")
        if re.fullmatch(r"/[a-z0-9-]+\.woff2", self.path) and os.path.exists(os.path.join(HERE, self.path[1:])):
            with open(os.path.join(HERE, self.path[1:]), "rb") as f:
                return self.reply(f.read(), "font/woff2")
        self.reply(b"", "text/plain", 404)

    def do_POST(self):
        if not self.local() or self.headers.get("Origin") not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self.reply(b"", "text/plain", 403)
        if self.path == "/again":
            SEEN.clear()
            put(status="waiting", device=None, note="")
            WAKE.set()
            return self.reply(b"{}", "application/json")
        if self.path in ("/issue", "/activate", "/buy"):
            size = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(size)) if 0 < size < 20000 else None
                assert isinstance(body, dict)
            except (ValueError, AssertionError):
                return self.reply(b"", "text/plain", 400)
            out, err = None, None
            if self.path == "/activate":
                err = activate(str(body.get("code", "")), str(body.get("name", "")))
            elif self.path == "/issue":
                if CONF.get("key"):
                    out, err = ledger("fc_ledger_issue", {"p_key": CONF["key"], "p_kind": body.get("kind"), "p_imei": body.get("imei"), "p": body.get("p")})
                    if out:
                        out["url"] = VERIFY_URL + out["code"]
                else:
                    err = "not_activated"
            else:
                try:
                    save_buy(body)
                except PermissionError:
                    err = "open"  # the file is open in Excel
                except OSError:
                    err = "failed"
            return self.reply(json.dumps({"ok": out if out else not err, "error": err}).encode(), "application/json")
        m = re.fullmatch(r"/call-no/(\+?\d{3,15})?", self.path)
        if m:
            put(call_no=m.group(1) or "")
            save_conf(call_no=STATE["call_no"])
            return self.reply(b"{}", "application/json")
        if self.path == "/phone-test":
            put(phone_test="opening")
            threading.Thread(target=open_on_phone, daemon=True).start()
            return self.reply(b"{}", "application/json")
        if self.path == "/update":
            if STATE.get("update") not in ("checking", "downloading", "restarting"):
                put(update="checking")
                threading.Thread(target=update, daemon=True).start()
            return self.reply(b"{}", "application/json")
        m = re.fullmatch(r"/save/(TS-\d{6}-\d{6}|[0-9A-F]{12})", self.path)
        size = int(self.headers.get("Content-Length") or 0)
        if m and 0 < size < 40_000_000:
            body = self.rfile.read(size)
            if body[:8] != b"\x89PNG\r\n\x1a\n":
                return self.reply(b"", "text/plain", 400)
            os.makedirs(ARCHIVE, exist_ok=True)
            with open(os.path.join(ARCHIVE, m.group(1) + ".png"), "wb") as f:
                f.write(body)
            return self.reply(b"{}", "application/json")
        self.reply(b"", "text/plain", 404)


class PhoneSide(Page):
    """A separate door for the phone: it can load its test page and hand back results, nothing else."""
    TESTS = {"touch", "multi", "colors", "rear", "front", "speaker", "mic", "vibrate", "bio", "buttons", "calls", "parts", "body"}

    def seen(self, i):  # [page opened, results received], for troubleshooting
        n = list(STATE.get("phone_seen") or [0, 0])
        n[i] += 1
        put(phone_seen=n)

    def mine(self):
        return secrets.compare_digest(self.headers.get("X-Testera") or "", TOKEN)

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{PHONE_PORT}":
            return self.reply(b"", "text/plain", 404)
        if self.path == "/watch" and self.mine():
            return self.reply(json.dumps(WATCH.seen if WATCH else {}).encode(), "application/json")
        if self.path != "/":
            return self.reply(b"", "text/plain", 404)
        self.seen(0)
        with open(os.path.join(HERE, "phone.html"), "rb") as f:
            self.reply(f.read().replace(b"__TOKEN__", TOKEN.encode()).replace(b"__CALLNO__", STATE["call_no"].encode()), "text/html; charset=utf-8")

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not self.mine() or not 0 < size < 8000:
            return self.reply(b"", "text/plain", 403)
        body = self.rfile.read(size)
        if self.path == "/watch":
            start_watch()
            return self.reply(b"{}", "application/json")
        if self.path != "/result":
            return self.reply(b"", "text/plain", 404)
        try:
            got = {k: v for k, v in json.loads(body).items() if k in self.TESTS and v.get("s") in ("pass", "fail", "skip")}
            put(tests={k: v["s"] for k, v in got.items()}, proof=[k for k, v in got.items() if v.get("p") is True])
        except (ValueError, AttributeError, KeyError, TypeError):
            return self.reply(b"", "text/plain", 400)
        self.seen(1)
        self.reply(b"{}", "application/json")


def selftest():
    import pymobiledevice3.lockdown  # noqa: F401
    import pymobiledevice3.services.crash_reports  # noqa: F401
    import pymobiledevice3.services.diagnostics  # noqa: F401
    asyncio.run(poll_iphone())
    fetch_adb()
    print("usb scan:", usb_phone(), len(usb_ids()))
    assert pick_name(["@wpdmtp.inf,%x%;MTP USB Device", "USB Composite Device", "Redmi 14C"]) == "Redmi 14C"
    if os.name == "nt":
        assert quick_android("شاومي", "ABC123")["serial"] == "ABC123"
    assert samsung_color("SM-S928B", "SM-S928BZKDMEA") == ("أسود", "SM-S928B/ZK")
    assert match_phone(["USB\\ROOT_HUB30\\4&1", "USB\\VID_04E8&PID_6860&MI_00\\7&2", "USB\\VID_04E8&PID_6860\\R5X"])[2] == "R5X"
    assert match_phone(["USB\\VID_05AC&PID_12A8\\0000"])[0] == "ios" and match_phone(["USB\\VID_046D&PID_C52B\\1"]) is None
    assert iphone_name("iPhone16,1") == "iPhone 15 Pro", iphone_name("iPhone16,1")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    html = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/").read().decode()
    assert "TESTERA" in html and urllib.request.urlopen(f"http://127.0.0.1:{PORT}/k.woff2").status == 200
    if os.name == "nt":
        assert "Android Debug Bridge" in adb("version")
    assert sizes_to_gb("107 GB free of 110 GB") == 128 and sizes_to_gb("") is None
    assert b"<svg" in urllib.request.urlopen(f"http://127.0.0.1:{PORT}/qr.svg").read()
    print("mtp:", mtp_gb("none"))
    print("SELFTEST OK adb=", adb_path(), "apple=", STATE["apple"])


def main():
    if "--selftest" in sys.argv:
        return selftest()
    url = f"http://127.0.0.1:{PORT}/"
    srv = bind()
    if not srv:  # something else holds the port
        webbrowser.open(url)
        return
    try:
        os.remove(sys.executable + ".old") if getattr(sys, "frozen", False) else None
    except OSError:
        pass
    try:
        phone = ThreadingHTTPServer(("127.0.0.1", PHONE_PORT), PhoneSide)
        threading.Thread(target=phone.serve_forever, daemon=True).start()
    except OSError:
        pass
    threading.Thread(target=worker, daemon=True).start()
    print("TESTERA is running. Keep this window open.\n" + url)
    if "--replaced" not in sys.argv:  # after an update the open page refreshes itself
        webbrowser.open(url)
    srv.serve_forever()


if __name__ == "__main__":
    ThreadingHTTPServer.allow_reuse_address = os.name != "nt"
    main()
