"""One named Docker container per durable job. Keep it until SQLite commits."""

import base64
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from time import sleep

IMAGE = "python:3.12-slim"
MAX_OUTPUT = 256 * 1024
# Run the watchdog inside Docker so controller death cannot remove the deadline.
# Read one extra byte so an output overflow is distinguishable from a clean EOF.
SUPERVISOR = """
import base64, os, subprocess, sys
code = base64.b64decode(os.environ.pop("LAB_SOURCE")).decode()
child = subprocess.Popen([sys.executable, "-I", "-B", "-u", "-c", code],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
left = int(sys.argv[1]) + 1
while left:
    block = child.stdout.read1(min(left, 16384))
    if not block:
        break
    sys.stdout.buffer.write(block)
    left -= len(block)
if left == 0:
    child.kill()
    sys.exit(124)
status = child.wait()
sys.exit(status if status >= 0 else 128 - status)
"""


def publish(path: Path, data: str | bytes) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(data.encode() if isinstance(data, str) else data)
    temp.replace(path)


def docker(*args: str, data: bytes | None = None) -> bytes:
    proc = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=30, check=False)
    if proc.returncode:
        raise RuntimeError(f"docker {args[0]}: {proc.stderr.decode(errors='replace')[:1000]}")
    return proc.stdout


def lookup(name: str) -> str:
    return docker("ps", "-aq", "--no-trunc", "--filter", f"name=^/{name}$").decode().strip()


def create(folder: Path, name: str) -> str:
    image = docker("image", "inspect", "--format", "{{.Id}}", IMAGE).decode().strip()
    publish(folder / "image.txt", image)
    source = base64.b64encode((folder / "experiment.py").read_bytes())
    return (
        docker(
            "create",
            "--name",
            name,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=64",
            "--memory=512m",
            "--memory-swap=512m",
            "--cpus=1",
            "--user=65534:65534",
            "--tmpfs=/tmp:size=64m",
            "--log-driver=local",
            # Allow per-line metadata even for a stream of single-byte lines.
            "--log-opt=max-size=32m",
            "--log-opt=max-file=1",
            "--log-opt=compress=false",
            "--env-file=/dev/stdin",
            image,
            "timeout",
            "-s",
            "KILL",
            "120",
            "python",
            "-I",
            "-B",
            "-u",
            "-c",
            SUPERVISOR,
            str(MAX_OUTPUT),
            data=b"LAB_SOURCE=" + source + b"\n",
        )
        .decode()
        .strip()
    )


def execute(folder: Path, cancelled: Callable[[], bool] = lambda: False) -> tuple[int, str]:
    name = (folder / "job.txt").read_text()
    marker = folder / "container.txt"
    container = lookup(name)
    if marker.exists() and not container and cancelled():
        return 130, "Container missing. Cancelled"
    if marker.exists() and not container:
        return 125, "Recorded container missing. Exit unknown. Job will not be repeated."
    if marker.exists() and marker.read_text() != container:
        raise RuntimeError(f"Missing or replaced container {name}. Refusing to repeat this job.")
    if not container:
        if cancelled():
            return 130, "Cancelled before creation"
        container = create(folder, name)
    publish(marker, container)
    while True:
        state = json.loads(docker("inspect", "--format", "{{json .State}}", container))
        phase = state["Status"]
        if phase == "exited":
            break
        if cancelled():
            if phase == "created":
                return 130, "Cancelled before start"
            docker("kill", container)
        elif phase == "created":
            docker("start", container)
        elif phase != "running":
            raise RuntimeError(f"{name} has unexpected state {phase}")
        sleep(0.5)

    publish(folder / "state.json", json.dumps(state, indent=2))
    raw = docker("logs", container)
    publish(folder / "output.bin", raw)
    output = raw[:MAX_OUTPUT].decode(errors="replace")
    if cancelled():
        return 130, output + "\nCancelled"
    if len(raw) > MAX_OUTPUT:
        return 124, output + "\nExperiment exceeded output limit"
    status = int(state["ExitCode"])
    if state["OOMKilled"]:
        return 137, output + "\nOut of memory"
    if status == 137:
        output += "\nKilled (120 s deadline or SIGKILL)"
    return status, output


def cleanup(folder: Path) -> None:
    marker = folder / "container.txt"
    if marker.exists():
        container = lookup((folder / "job.txt").read_text())
        if container and container == marker.read_text():
            docker("rm", container)
