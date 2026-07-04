import asyncio
import serial
import requests
from datetime import datetime
from rich.live import Live
from rich.table import Table
from rich.panel import Panel
from rich.columns import Columns
from rich.console import Console
from rich import box

# ─── CONFIG ───────────────────────────────────────
SERIAL_PORT   = "COM5"        # Windows: COM3, Linux: /dev/ttyUSB0
BAUD_RATE     = 115200
TS_CHANNEL_ID = "3346671"
TS_READ_KEY   = "WAMSIM8FK3CC2PNE"
TS_URL        = f"https://api.thingspeak.com/channels/{TS_CHANNEL_ID}/feeds/last.json?api_key={TS_READ_KEY}"

# ─── SHARED STATE ─────────────────────────────────
rts_state = {
    "SensorTask": "UNKNOWN",
    "AlertTask":  "UNKNOWN",
    "CLITask":    "RUNNING",
    "SendTask":   "UNKNOWN",
    "temp":       "--",
    "adc":        "--",
    "pushcount":  "0",
    "paused":     False,
    "alert":      False,
    "alert_msg":  "",
    "wifi":       "CONNECTING",
    "uptime":     0,
    "log":        False,
    "logfile":    None,
}

iot_state = {
    "temp":      "--",
    "adc":       "--",
    "alert":     "--",
    "last_push": "--",
    "connected": False,
}

console = Console()

# ─── BUILD DISPLAY ────────────────────────────────
def build_display():
    # RTS Panel
    rts_table = Table(box=box.SIMPLE, show_header=True, header_style="bold cyan")
    rts_table.add_column("Task", style="bold")
    rts_table.add_column("State")

    colors = {"RUNNING": "green", "READY": "yellow",
              "BLOCKED": "blue", "UNKNOWN": "dim", "ALERT": "red"}

    for task in ["SensorTask", "AlertTask", "CLITask", "SendTask"]:
        state = rts_state[task]
        color = colors.get(state, "white")
        rts_table.add_row(f"v{task}", f"[{color}]{state}[/{color}]")

    rts_table.add_row("", "")
    rts_table.add_row("Temp",     f"[green]{rts_state['temp']} °C[/green]")
    rts_table.add_row("ADC Raw",  rts_state['adc'])
    rts_table.add_row("Pushes",   rts_state['pushcount'])
    rts_table.add_row("Paused",   "[red]YES[/red]" if rts_state['paused'] else "[green]NO[/green]")
    rts_table.add_row("Uptime",   f"{rts_state['uptime']}s")
    rts_table.add_row("Logging",  "[green]ON[/green]" if rts_state['log'] else "OFF")

    alert_style = "bold red" if rts_state['alert'] else "dim"
    rts_panel = Panel(rts_table,
                      title="[bold cyan]🔧 REAL-TIME SYSTEM[/bold cyan]",
                      subtitle=f"[{alert_style}]{rts_state['alert_msg'] or 'No Alerts'}[/{alert_style}]",
                      border_style="cyan")

    # IoT Panel
    iot_table = Table(box=box.SIMPLE, show_header=True, header_style="bold magenta")
    iot_table.add_column("Field", style="bold")
    iot_table.add_column("Value")

    iot_table.add_row("Channel ID", TS_CHANNEL_ID)
    iot_table.add_row("Temp",       f"[green]{iot_state['temp']} °C[/green]")
    iot_table.add_row("ADC Raw",    iot_state['adc'])
    iot_table.add_row("Alert",      "[red]HIGH[/red]" if iot_state['alert'] == "1" else "[green]OK[/green]")
    iot_table.add_row("Last Push",  iot_state['last_push'])
    iot_table.add_row("Status",     "[green]CONNECTED[/green]" if iot_state['connected'] else "[red]DISCONNECTED[/red]")

    iot_panel = Panel(iot_table,
                      title="[bold magenta]🌐 IoT / THINGSPEAK[/bold magenta]",
                      border_style="magenta")

    return Columns([rts_panel, iot_panel])

# ─── SERIAL READER ────────────────────────────────
async def read_serial(ser):
    loop = asyncio.get_event_loop()
    while True:
        if ser.in_waiting:
            line = await loop.run_in_executor(None, ser.readline)
            line = line.decode("utf-8", errors="ignore").strip()
            parse_serial(line)
        await asyncio.sleep(0.05)

def parse_serial(line):
    if line.startswith("STATUS:vSensorTask"):
        parts = line.split(",")
        # FORMAT: STATUS:vSensorTask,STATE,TEMP,HUMID,PUSHCOUNT
        if len(parts) >= 5:
            rts_state["SensorTask"] = parts[1]
            rts_state["temp"]       = parts[2]
            rts_state["humid"]      = parts[3]   # ← new
            rts_state["pushcount"]  = parts[4]

    elif line.startswith("STATUS:vAlertTask"):
        parts = line.split(",")
        if len(parts) >= 2:
            rts_state["AlertTask"]       = parts[1]
            rts_state["alert_temp_th"]   = parts[2] if len(parts) > 2 else "--"
            rts_state["alert_humid_th"]  = parts[3] if len(parts) > 3 else "--"

    elif line.startswith("ALERT:TEMP_HIGH"):
        rts_state["alert"]     = True
        rts_state["alert_msg"] = "⚠ TEMP HIGH"

    elif line.startswith("ALERT:HUMID_HIGH"):
        rts_state["alert"]     = True
        rts_state["alert_msg"] = "⚠ HUMIDITY HIGH"

    elif line.startswith("TS_PUSH:OK"):
        rts_state["SendTask"] = "READY"

    elif line.startswith("TS_PUSH:FAIL"):
        rts_state["SendTask"] = "BLOCKED"

    elif line.startswith("WIFI:CONNECTED"):
        rts_state["wifi"] = "CONNECTED"

    elif line.startswith("CMD_ACK:PAUSED"):
        rts_state["paused"] = True

    elif line.startswith("CMD_ACK:RESUMED"):
        rts_state["paused"]    = False
        rts_state["alert"]     = False
        rts_state["alert_msg"] = ""

    # Log if enabled
    if rts_state["log"] and rts_state["logfile"]:
        rts_state["logfile"].write(f"{datetime.now()},{line}\n")
        rts_state["logfile"].flush()

# ─── THINGSPEAK POLLER ────────────────────────────
async def poll_thingspeak():
    while True:
        try:
            r = requests.get(TS_URL, timeout=5)
            if r.status_code == 200:
                data = r.json()
                iot_state["temp"]      = data.get("field1", "--")
                iot_state["adc"]       = data.get("field2", "--")
                iot_state["alert"]     = data.get("field3", "--")
                iot_state["last_push"] = data.get("created_at", "--")[11:19]
                iot_state["connected"] = True
        except Exception:
            iot_state["connected"] = False
        await asyncio.sleep(15)

# ─── UPTIME COUNTER ───────────────────────────────
async def uptime_counter():
    while True:
        await asyncio.sleep(1)
        rts_state["uptime"] += 1

# ─── COMMAND INPUT ────────────────────────────────
async def handle_input(ser, live):
    loop = asyncio.get_event_loop()
    while True:
        cmd = await loop.run_in_executor(None, input, "")
        cmd = cmd.strip().lower()

        if cmd in ("quit", "exit"):
            if rts_state["logfile"]:
                rts_state["logfile"].close()
            console.print("[bold red]Exiting...[/bold red]")
            raise SystemExit

        elif cmd == "pause":
            ser.write(b"pause\n")

        elif cmd == "resume":
            ser.write(b"resume\n")

        elif cmd == "status":
            ser.write(b"status\n")

        elif cmd.startswith("interval "):
            ser.write(cmd.encode() + b"\n")

        elif cmd.startswith("alert set "):
            val = cmd.replace("alert set ", "")
            ser.write(f"alert {val}\n".encode())

        elif cmd == "log start":
            rts_state["log"]     = True
            rts_state["logfile"] = open(f"log_{datetime.now().strftime('%H%M%S')}.csv", "w")
            rts_state["logfile"].write("timestamp,data\n")
            console.print("[green]Logging started[/green]")

        elif cmd == "log stop":
            rts_state["log"] = False
            if rts_state["logfile"]:
                rts_state["logfile"].close()
            console.print("[yellow]Logging stopped[/yellow]")

        elif cmd == "help":
            console.print("[cyan]Commands:[/cyan] pause, resume, status, interval <s>, alert set <val>, log start, log stop, quit")

# ─── MAIN ─────────────────────────────────────────
async def main():
    ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=1)
    await asyncio.sleep(2)  # wait for ESP32 boot

    with Live(build_display(), refresh_per_second=2, screen=False) as live:
        async def refresh_loop():
            while True:
                live.update(build_display())
                await asyncio.sleep(0.5)

        await asyncio.gather(
            read_serial(ser),
            poll_thingspeak(),
            uptime_counter(),
            handle_input(ser, live),
            refresh_loop(),
        )

if __name__ == "__main__":
    asyncio.run(main())