"""Resource guards: pause on low RAM, swap growth, CPU heat or a PAUSE file (protocol section 9)."""
from __future__ import annotations

import glob
import os
import subprocess
import time
from pathlib import Path
from typing import Any

# Amendment 3 (2026-12-28): zram swap grows even with plenty of free RAM, so swap growth alone no longer
# pauses. Pause below 4 GiB available, or when swap grew over 512 MiB and less than 6 GiB is available.
MIN_AVAILABLE_KIB = 4 * 1024 * 1024
MAX_SWAP_GROWTH_KIB = 512 * 1024
SWAP_PAUSE_BELOW_AVAILABLE_KIB = 6 * 1024 * 1024
TEMP_MARGIN_C = 10.0
POLL_S = 15.0
LONG_PAUSE_S = 20 * 60.0


def meminfo() -> dict[str, int]:
    out = {}
    for ln in Path("/proc/meminfo").read_text().splitlines():
        k, v = ln.split(":", 1)
        out[k] = int(v.split()[0])
    return out


def swap_used_kib() -> int:
    m = meminfo()
    return m.get("SwapTotal", 0) - m.get("SwapFree", 0)


def cpu_temps() -> tuple[float | None, float | None]:
    """(hottest coretemp/package reading, lowest critical threshold) in degrees C."""
    temps, crits = [], []
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            name = Path(d, "name").read_text().strip()
        except OSError:
            continue
        if name not in ("coretemp", "k10temp", "zenpower"):
            continue
        for f in glob.glob(f"{d}/temp*_input"):
            try:
                temps.append(int(Path(f).read_text()) / 1000)
                crit = Path(f.replace("_input", "_crit"))
                if crit.exists():
                    crits.append(int(crit.read_text()) / 1000)
            except (OSError, ValueError):
                pass
    return (max(temps) if temps else None, min(crits) if crits else None)


def on_ac_power() -> bool | None:
    vals = []
    for f in glob.glob("/sys/class/power_supply/*/online"):
        try:
            vals.append(Path(f).read_text().strip() == "1")
        except OSError:
            pass
    return any(vals) if vals else None


def snapshot() -> dict[str, Any]:
    m = meminfo()
    t, c = cpu_temps()
    st = os.statvfs(str(Path.home()))
    return {"mem_total_kib": m["MemTotal"], "mem_available_kib": m["MemAvailable"], "swap_used_kib": swap_used_kib(),
            "cpu_temp_c": t, "cpu_crit_c": c, "ac_power": on_ac_power(), "disk_free_gib": round(st.f_bavail * st.f_frsize / 2**30, 1),
            "loadavg": os.getloadavg(), "logical_cpus": os.cpu_count()}


def physical_cores() -> int:
    out = subprocess.run(["lscpu", "-p=CORE"], capture_output=True, text=True, check=False).stdout
    cores = {ln for ln in out.splitlines() if ln and not ln.startswith("#")}
    return len(cores) or (os.cpu_count() or 1)


class Guard:
    """Blocks while any pause condition holds. Every pause is logged with its reason."""

    def __init__(self, run_dir: Path, log: Any):
        self.run_dir = run_dir
        self.log = log
        self.swap0 = swap_used_kib()

    def reason(self) -> str | None:
        if (self.run_dir / "PAUSE").exists():
            return "PAUSE file present"
        m = meminfo()
        if m["MemAvailable"] < MIN_AVAILABLE_KIB:
            return f"low RAM ({m['MemAvailable'] // 1024} MiB available)"
        grown = swap_used_kib() - self.swap0
        if grown > MAX_SWAP_GROWTH_KIB and m["MemAvailable"] < SWAP_PAUSE_BELOW_AVAILABLE_KIB:
            return f"swap grew by {grown // 1024} MiB with {m['MemAvailable'] // 1024} MiB available"
        t, c = cpu_temps()
        if t is not None and t >= (c or 100.0) - TEMP_MARGIN_C:
            return f"CPU at {t:.0f} C (critical {c or 100:.0f} C)"
        return None

    def wait(self) -> None:
        why = self.reason()
        if why is None:
            return
        self.log(f"paused: {why}")
        t0 = next_note = time.monotonic()
        next_note += LONG_PAUSE_S
        while (why := self.reason()) is not None:
            time.sleep(POLL_S)
            if time.monotonic() >= next_note and why is not None:  # a long pause is logged every 20 min
                self.log(f"still paused after {(time.monotonic() - t0) / 60:.0f} min: {why}")
                next_note += LONG_PAUSE_S
        self.log("resumed")
