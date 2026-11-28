"""Average memory of the player: app processes + their WebView2 tree."""
import subprocess
import sys
import time


def _wmic(where: str, fields: str):
    out = subprocess.run(
        ["wmic", "process", "where", where, "get", fields, "/format:csv"],
        capture_output=True, text=True, errors="replace").stdout
    rows = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.strip().split(",")]
        if len(parts) >= 3 and parts[-1].isdigit():
            rows.append(parts[1:])  # drop Node column
    return rows


def snapshot() -> dict:
    apps = []
    for row in _wmic("name='SoundCloudPlayer.exe'", "ProcessId,WorkingSetSize"):
        try:
            apps.append((int(row[1]), int(row[0]) / 1048576))
        except (ValueError, IndexError):
            continue
    roots = {pid for pid, _ in apps}
    total_app = sum(mb for _, mb in apps)

    parent_of = {}
    mem_of = {}
    for row in _wmic("name='msedgewebview2.exe'", "ProcessId,ParentProcessId,WorkingSetSize"):
        try:
            pid, ppid, ws = int(row[2]), int(row[1]), int(row[0]) / 1048576
        except (ValueError, IndexError):
            continue
        parent_of[pid] = ppid
        mem_of[pid] = ws

    def desc(pid, depth=0):
        if depth > 8:
            return False
        parent = parent_of.get(pid)
        if parent is None:
            return False
        return parent in roots or desc(parent, depth + 1)

    wv_pids = [p for p in parent_of if desc(p)]
    total_wv = sum(mem_of[p] for p in wv_pids)
    return {
        "app_mb": round(total_app, 1),
        "webview_mb": round(total_wv, 1),
        "webview_procs": len(wv_pids),
        "total_mb": round(total_app + total_wv, 1),
    }


def average(samples: int = 5, delay: float = 2.0) -> dict:
    runs = []
    for _ in range(samples):
        runs.append(snapshot())
        time.sleep(delay)
    keys = ("app_mb", "webview_mb", "webview_procs", "total_mb")
    return {k: round(sum(r[k] for r in runs) / len(runs), 1) for k in keys}


if __name__ == "__main__":
    label = sys.argv[1] if len(sys.argv) > 1 else "state"
    result = average()
    print(f"{label:12} app={result['app_mb']:6} MB  webview={result['webview_mb']:6} MB "
          f"({int(result['webview_procs'])} proc)  TOTAL={result['total_mb']:6} MB")
