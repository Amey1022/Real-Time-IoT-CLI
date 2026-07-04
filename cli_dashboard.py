"""
================================================================
  RTS + IoT CLI Dashboard  —  WITH COMMAND HISTORY
  Python 3.8+  |  Windows CMD compatible

  FEATURES:
    - UP / DOWN arrow keys  : scroll through previous commands
    - Dashboard reprints    : after every command + every 10 s
    - Full command log      : saved to session_log.txt
    - All previous features : pause, resume, alert, log, etc.

  INSTALL:
    pip install pyserial requests pyreadline3

  USAGE:
    python cli_dashboard.py

  KEYBOARD SHORTCUTS AT PROMPT:
    UP arrow     : previous command
    DOWN arrow   : next command
    LEFT / RIGHT : move cursor in current line
    Backspace    : delete character
    Enter        : send command
================================================================
"""

import os
import sys
import time
import threading
import serial
import requests
from datetime import datetime
from collections import deque

# ── Try to load readline (history + arrow keys) ───────────────
try:
    if sys.platform == "win32":
        import pyreadline3 as readline   # pip install pyreadline3
    else:
        import readline                  # built-in on Linux/Mac
    READLINE_OK = True
except ImportError:
    READLINE_OK = False
    print("  [INFO] Install pyreadline3 for arrow-key history:")
    print("         pip install pyreadline3")
    print()

# ── USER CONFIG ───────────────────────────────────────────────
SERIAL_PORT   = "COM5"
BAUD_RATE     = 115200
TS_CHANNEL_ID = "3346671"
TS_READ_KEY   = "WAMSIM8FK3CC2PNE"
HISTORY_FILE  = "cmd_history.txt"    # arrow-key history persists across runs
SESSION_LOG   = "session_log.txt"    # full log of everything printed
# ─────────────────────────────────────────────────────────────

TS_URL = (
    f"https://api.thingspeak.com/channels/{TS_CHANNEL_ID}"
    f"/feeds/last.json?api_key={TS_READ_KEY}"
)

# ── Shared state ──────────────────────────────────────────────
rts = {
    "SensorTask":     "UNKNOWN",
    "AlertTask":      "UNKNOWN",
    "CLITask":        "RUNNING",
    "SendTask":       "UNKNOWN",
    "temp":           "--",
    "humid":          "--",
    "pushcount":      "0",
    "paused":         False,
    "alert":          False,
    "alert_msg":      "",
    "alert_temp_th":  "40.0",
    "alert_humid_th": "80.0",
    "wifi":           "CONNECTING",
    "uptime":         0,
    "log":            False,
    "logfile":        None,
}

iot = {
    "temp":      "--",
    "humid":     "--",
    "alert":     "0",
    "last_push": "--",
    "connected": False,
    "fetch_err": "",
}

ser         = None
_stop       = threading.Event()
_print_lock = threading.Lock()   # prevents serial thread and input from printing simultaneously
session_log = None               # session log file handle


# =============================================================
#  SESSION LOG  — writes everything to session_log.txt
#  Open this file in Notepad to scroll through the full session
# =============================================================
def _slog(line: str):
    """Write a line to the session log file."""
    if session_log:
        try:
            session_log.write(f"{datetime.now().strftime('%H:%M:%S')}  {line}\n")
            session_log.flush()
        except Exception:
            pass


# =============================================================
#  SAFE PRINT  — acquires lock so threads don't interleave
# =============================================================
def sprint(msg: str = ""):
    with _print_lock:
        print(msg)
        _slog(msg)


# =============================================================
#  DASHBOARD PRINTER
# =============================================================
W = 36

def _sep():
    return "+" + "-" * W + "+" + "-" * W + "+"

def _row(left, right=""):
    return f"| {left:<{W-1}}| {right:<{W-1}}|"

def _fmt_uptime(secs):
    h, rem = divmod(secs, 3600)
    m, s   = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"

def print_dashboard(reason=""):
    lines = []

    title = "  RTS + IoT CLI DASHBOARD"
    if reason:
        title += f"  [{reason}]"

    sep  = "=" * (W * 2 + 3)
    lines.append(sep)
    lines.append(title)
    lines.append(
        f"  Serial: {SERIAL_PORT}  |  "
        f"Channel: {TS_CHANNEL_ID}  |  "
        f"Uptime: {_fmt_uptime(rts['uptime'])}"
    )
    lines.append(sep)

    lines.append(_row("  [ REAL-TIME SYSTEM ]", "  [ IoT / THINGSPEAK ]"))
    lines.append(_sep())

    tasks    = ["SensorTask", "AlertTask", "CLITask", "SendTask"]
    iot_rows = [
        ("Channel ID",    TS_CHANNEL_ID),
        ("Status",        "CONNECTED" if iot["connected"] else "DISCONNECTED"),
        ("Last Push",     iot["last_push"]),
        ("",              ""),
        ("Temp (cloud)",  f"{iot['temp']} C"),
        ("Humid (cloud)", f"{iot['humid']} %"),
        ("Alert Flag",    "HIGH !!!" if iot["alert"] == "1" else "OK"),
    ]
    if iot["fetch_err"]:
        iot_rows.append(("Fetch Err", iot["fetch_err"][:25]))

    n = max(len(tasks), len(iot_rows))
    for i in range(n):
        left  = f"  v{tasks[i]:<16} {rts[tasks[i]]}" if i < len(tasks) else ""
        k, v  = iot_rows[i] if i < len(iot_rows) else ("", "")
        right = f"  {k:<14} {v}" if k else ""
        lines.append(_row(left, right))

    lines.append(_sep())

    alert_str = f"  <<< {rts['alert_msg']} >>>" if rts["alert"] else ""
    lines.append(_row(
        f"  Temp {rts['temp']:>6} C   Humid {rts['humid']:>5} %",
        f"  Thr: {rts['alert_temp_th']}C / {rts['alert_humid_th']}%"
    ))
    if alert_str:
        lines.append(_row(alert_str, ""))

    lines.append(_sep())

    paused_str  = "YES" if rts["paused"] else "NO"
    logging_str = "ON"  if rts["log"]    else "OFF"
    lines.append(_row(
        f"  Paused:{paused_str:>5}   Logging:{logging_str:>4}",
        f"  Pushes:{rts['pushcount']:>6}   WiFi:{rts['wifi']:>12}"
    ))
    lines.append(sep)
    lines.append("  Commands: pause|resume|status|interval <s>|alert temp <v>")
    lines.append("            alert humid <v>|log start|log stop|history|help|quit")
    lines.append("  UP/DOWN arrows = scroll command history")
    lines.append(sep)

    # Print all lines at once under the lock so nothing interleaves
    with _print_lock:
        for line in lines:
            print(line)
            _slog(line)

    # Reprint the prompt after the dashboard
    with _print_lock:
        print("  > ", end="", flush=True)


# =============================================================
#  SERIAL PARSE
# =============================================================
def _parse_serial(line: str):
    if line.startswith("STATUS:vSensorTask"):
        parts = line.split(",")
        if len(parts) >= 5:
            rts["SensorTask"] = parts[1]
            rts["temp"]       = parts[2]
            rts["humid"]      = parts[3]
            rts["pushcount"]  = parts[4].strip()

    elif line.startswith("STATUS:vAlertTask"):
        parts = line.split(",")
        if len(parts) >= 2:
            rts["AlertTask"] = parts[1]
        if len(parts) >= 3:
            rts["alert_temp_th"]  = parts[2]
        if len(parts) >= 4:
            rts["alert_humid_th"] = parts[3].strip()

    elif line.startswith("STATUS:vSendTask"):
        parts = line.split(",")
        if len(parts) >= 2:
            rts["SendTask"] = parts[1]

    elif line.startswith("ALERT:TEMP_HIGH"):
        parts = line.split(",")
        val = parts[1] if len(parts) > 1 else "?"
        thr = parts[2] if len(parts) > 2 else "?"
        rts["alert"]     = True
        rts["AlertTask"] = "ALERT"
        rts["alert_msg"] = f"TEMP HIGH {val}C > {thr}C"

    elif line.startswith("ALERT:HUMID_HIGH"):
        parts = line.split(",")
        val = parts[1] if len(parts) > 1 else "?"
        thr = parts[2] if len(parts) > 2 else "?"
        rts["alert"]     = True
        rts["AlertTask"] = "ALERT"
        rts["alert_msg"] = f"HUMID HIGH {val}% > {thr}%"

    elif line.startswith("TS_PUSH:OK"):
        rts["SendTask"] = "READY"
        parts = line.split(",")
        if len(parts) >= 2:
            rts["pushcount"] = parts[1].strip()

    elif line.startswith("TS_PUSH:FAIL"):
        rts["SendTask"] = "BLOCKED"

    elif line.startswith("TS_PUSH:NO_WIFI"):
        rts["SendTask"] = "BLOCKED"
        rts["wifi"]     = "DISCONNECTED"

    elif line.startswith("WIFI:CONNECTED"):
        rts["wifi"] = "CONNECTED"

    elif line.startswith("WIFI:RECONNECTING"):
        rts["wifi"] = "RECONNECTING"

    elif line.startswith("WIFI:FAILED"):
        rts["wifi"] = "FAILED"

    elif line.startswith("CMD_ACK:PAUSED"):
        rts["paused"]     = True
        rts["SensorTask"] = "PAUSED"

    elif line.startswith("CMD_ACK:RESUMED"):
        rts["paused"]     = False
        rts["alert"]      = False
        rts["alert_msg"]  = ""
        rts["SensorTask"] = "RUNNING"

    if rts["log"] and rts["logfile"]:
        try:
            rts["logfile"].write(f"{datetime.now().isoformat()},{line}\n")
            rts["logfile"].flush()
        except Exception:
            pass


# =============================================================
#  BACKGROUND THREADS
# =============================================================
def thread_serial():
    while not _stop.is_set():
        try:
            if ser and ser.in_waiting:
                raw  = ser.readline()
                line = raw.decode("utf-8", errors="ignore").strip()
                if line:
                    _parse_serial(line)
        except Exception:
            pass
        time.sleep(0.05)


def thread_thingspeak():
    while not _stop.is_set():
        try:
            resp = requests.get(TS_URL, timeout=8)
            if resp.status_code == 200:
                data = resp.json()
                iot["temp"]      = data.get("field1") or "--"
                iot["humid"]     = data.get("field2") or "--"
                iot["alert"]     = data.get("field3") or "0"
                raw_ts           = data.get("created_at", "")
                iot["last_push"] = raw_ts[11:19] if len(raw_ts) >= 19 else raw_ts
                iot["connected"] = True
                iot["fetch_err"] = ""
            else:
                iot["connected"] = False
                iot["fetch_err"] = f"HTTP {resp.status_code}"
        except Exception as e:
            iot["connected"] = False
            iot["fetch_err"] = str(e)[:35]
        for _ in range(150):
            if _stop.is_set():
                break
            time.sleep(0.1)


def thread_uptime():
    while not _stop.is_set():
        time.sleep(1)
        rts["uptime"] += 1


def thread_auto_print():
    """Reprint dashboard every 10 s automatically."""
    time.sleep(8)
    while not _stop.is_set():
        print_dashboard("auto-refresh")
        for _ in range(100):
            if _stop.is_set():
                break
            time.sleep(0.1)


# =============================================================
#  SERIAL SEND
# =============================================================
def _serial_send(msg: str):
    if ser and ser.is_open:
        try:
            ser.write((msg + "\n").encode())
            return True
        except Exception as e:
            sprint(f"  [error] Serial write failed: {e}")
            return False
    sprint("  [error] Serial port not open")
    return False


# =============================================================
#  COMMAND HANDLER
# =============================================================
HELP_TEXT = """
  Available Commands:
  ────────────────────────────────────────────────────
  pause               suspend sensor task on ESP32
  resume              resume  sensor task
  status              request ESP32 status
  interval <s>        set interval (min 15 s)
  alert temp <val>    set temperature threshold (C)
  alert humid <val>   set humidity threshold (%)
  log start           start logging serial data to CSV
  log stop            stop  logging
  dashboard / d       reprint dashboard now
  history             show last 20 commands typed
  help                show this list
  quit / exit         exit
  ────────────────────────────────────────────────────
  Keyboard shortcuts:
    UP / DOWN arrows  scroll through command history
    LEFT / RIGHT      move cursor in current line
  ────────────────────────────────────────────────────
"""

# In-memory command history (separate from readline history)
_cmd_history = deque(maxlen=100)


def handle_command(raw: str) -> bool:
    """Returns False to quit."""
    cmd = raw.strip().lower()
    if not cmd:
        return True

    # Save to in-memory history
    _cmd_history.append(f"[{datetime.now().strftime('%H:%M:%S')}]  > {raw.strip()}")
    _slog(f"CMD: {raw.strip()}")

    print()   # blank line so response doesn't run into prompt

    if cmd in ("quit", "exit"):
        return False

    elif cmd in ("dashboard", "d"):
        print_dashboard("manual")
        return True

    elif cmd == "history":
        sprint("  ── Command History ──────────────────────────")
        for entry in list(_cmd_history)[-20:]:   # show last 20
            sprint(f"  {entry}")
        sprint("  ─────────────────────────────────────────────")
        sprint("  (Full session saved in: session_log.txt)")
        print()
        return True

    elif cmd == "pause":
        _serial_send("pause")
        sprint("  -> pause sent to ESP32")

    elif cmd == "resume":
        _serial_send("resume")
        sprint("  -> resume sent to ESP32")

    elif cmd == "status":
        _serial_send("status")
        sprint("  -> status requested from ESP32")

    elif cmd.startswith("interval "):
        parts = cmd.split()
        if len(parts) == 2 and parts[1].isdigit():
            s = max(int(parts[1]), 15)
            _serial_send(f"interval {s}")
            sprint(f"  -> interval set to {s} s")
        else:
            sprint("  Usage: interval <seconds>   e.g.  interval 15")

    elif cmd.startswith("alert temp "):
        val = cmd[len("alert temp "):]
        try:
            float(val)
            _serial_send(f"alert temp {val}")
            sprint(f"  -> temperature threshold -> {val} C")
        except ValueError:
            sprint("  Usage: alert temp <number>   e.g.  alert temp 38")

    elif cmd.startswith("alert humid "):
        val = cmd[len("alert humid "):]
        try:
            float(val)
            _serial_send(f"alert humid {val}")
            sprint(f"  -> humidity threshold -> {val} %")
        except ValueError:
            sprint("  Usage: alert humid <number>   e.g.  alert humid 75")

    elif cmd == "log start":
        if not rts["log"]:
            fname = f"log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
            rts["logfile"] = open(fname, "w")
            rts["logfile"].write("timestamp,raw_serial\n")
            rts["log"] = True
            sprint(f"  -> Logging started  =>  {fname}")
        else:
            sprint("  Logging already active")

    elif cmd == "log stop":
        if rts["log"]:
            rts["log"] = False
            if rts["logfile"]:
                rts["logfile"].close()
                rts["logfile"] = None
            sprint("  -> Logging stopped")
        else:
            sprint("  Logging not active")

    elif cmd == "help":
        sprint(HELP_TEXT)
        return True

    else:
        sprint(f"  Unknown command: '{raw.strip()}'  —  type 'help'")
        return True

    # After most commands, wait briefly then reprint dashboard
    time.sleep(0.4)
    print_dashboard(f"after: {cmd}")
    return True


# =============================================================
#  READLINE SETUP  (arrow-key history)
# =============================================================
def setup_readline():
    if not READLINE_OK:
        return
    try:
        # Load history from previous sessions
        if os.path.exists(HISTORY_FILE):
            readline.read_history_file(HISTORY_FILE)
        readline.set_history_length(500)
    except Exception:
        pass


def save_readline():
    if not READLINE_OK:
        return
    try:
        readline.write_history_file(HISTORY_FILE)
    except Exception:
        pass


# =============================================================
#  MAIN
# =============================================================
def main():
    global ser, session_log

    # Open session log
    try:
        session_log = open(SESSION_LOG, "a", encoding="utf-8")
        session_log.write(f"\n{'='*60}\n")
        session_log.write(f"SESSION START: {datetime.now()}\n")
        session_log.write(f"{'='*60}\n")
    except Exception:
        session_log = None

    setup_readline()

    print("=" * (W * 2 + 3))
    print("  RTS + IoT CLI Dashboard  —  starting up")
    print(f"  Serial  : {SERIAL_PORT} @ {BAUD_RATE}")
    print(f"  Channel : {TS_CHANNEL_ID}")
    if READLINE_OK:
        print("  History : UP/DOWN arrows to scroll previous commands")
    else:
        print("  TIP     : pip install pyreadline3  for arrow-key history")
    print("=" * (W * 2 + 3))

    # Open serial port
    try:
        ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=1)
        print(f"  [OK] Serial port {SERIAL_PORT} opened.")
        _slog(f"Serial port {SERIAL_PORT} opened.")
    except serial.SerialException as e:
        print(f"  [WARNING] Cannot open {SERIAL_PORT}: {e}")
        print("  Running without ESP32 (ThingSpeak panel only).")
        ser = None

    print("  Waiting 2 s for ESP32 boot...")
    time.sleep(2)

    # Start background threads
    for fn, name in [
        (thread_serial,     "Serial"),
        (thread_thingspeak, "ThingSpeak"),
        (thread_uptime,     "Uptime"),
        (thread_auto_print, "AutoPrint"),
    ]:
        t = threading.Thread(target=fn, name=name, daemon=True)
        t.start()

    # Print dashboard at startup
    print_dashboard("startup")

    # ── Input loop (main thread) ──────────────────────────────
    # readline gives us arrow-key history at the prompt.
    # Nothing in the background touches the input line.
    while True:
        try:
            raw = input("")   # prompt already printed by print_dashboard
        except (EOFError, KeyboardInterrupt):
            break

        if not handle_command(raw):
            break

    # ── Shutdown ─────────────────────────────────────────────
    print("\n  Shutting down...")
    _stop.set()
    save_readline()
    if rts["logfile"]:
        rts["logfile"].close()
    if ser and ser.is_open:
        ser.close()
    if session_log:
        session_log.write(f"SESSION END: {datetime.now()}\n")
        session_log.close()
    print("  Goodbye.")
    print(f"  Full session saved in: {SESSION_LOG}")


if __name__ == "__main__":
    main()