"""Isolated development sessions and recoverable, named Docker jobs."""

import base64
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4


@dataclass(frozen=True)
class Limits:
    cpus: float = 2
    memory: int = 4096
    disk: int = 16384
    seconds: int = 3600
    session: int = 1800
    tokens: int = 0
    job_seconds: int = 0
    consult_seconds: int = 180
    image: str = "autoresearch:0.2"

    @classmethod
    def load(cls, root: Path) -> "Limits":
        path = root / "resources.json"
        return cls(**json.loads(path.read_text())) if path.exists() else cls()

    def save(self, root: Path) -> None:
        publish(root / "resources.json", json.dumps(asdict(self), indent=2))


def publish(path: Path, data: str | bytes) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(data.encode() if isinstance(data, str) else data)
    temp.replace(path)


def docker(*args: str, data: bytes | None = None, metrics: Path | None = None) -> bytes:
    proc = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=30, check=False)
    if proc.returncode:
        raise RuntimeError(f"docker {args[0]}: {proc.stderr.decode(errors='replace')[:1000]}")
    if metrics and proc.stderr.startswith(b"LAB_USAGE "):
        publish(metrics, proc.stderr.removeprefix(b"LAB_USAGE "))
    return proc.stdout


def lookup(name: str) -> str:
    return docker("ps", "-aq", "--no-trunc", "--filter", f"name=^/{name}$").decode().strip()


def disk_usage(root: Path) -> int:
    # Do not follow links created by the researcher. Includes frozen evidence.
    command = ["du", "-sb", "--", str(root)]
    # File trees can change during package installation. Retry a racing scan.
    try:
        result = subprocess.check_output(command, timeout=60, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        result = subprocess.check_output(command, timeout=60)
    return int(result.split(maxsplit=1)[0])


def options(root: Path, limits: Limits, *, review: bool = False, checkout: Path | None = None) -> list[str]:
    args = [
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=512",
        f"--memory={limits.memory}m",
        f"--memory-swap={limits.memory}m",
        f"--cpus={limits.cpus}",
        f"--ulimit=fsize={limits.disk * 1048576}",
        f"--user={os.getuid()}:{os.getgid()}",
        "--tmpfs=/tmp:size=512m",
        "--workdir=/work",
    ]
    if review:
        args.extend(["--network=none", "--env=HOME=/tmp", "-v", f"{root.resolve()}/env:/environment:ro"])
    else:
        args.extend(["-v", f"{root.resolve()}/env:/env"])
        index = os.getenv("LAB_UV_INDEX")
        if index:
            args.extend(["-e", f"UV_DEFAULT_INDEX={index}", "-e", f"PIP_INDEX_URL={index}"])
    work = checkout or root / "work"
    args.extend(["-v", f"{work.resolve()}:/work" + (":ro" if review else "")])
    return args


def remove_session(folder: Path) -> None:
    marker = folder / "session.txt"
    if marker.is_file() and (container := lookup(marker.read_text())):
        docker("rm", "-f", container)


@contextmanager
def workspace(folder: Path, review: bool) -> Iterator[str]:
    root = folder.parent
    limits = Limits.load(root)
    if disk_usage(root) > limits.disk * 1048576:
        raise RuntimeError("Project exceeds disk budget")
    name = f"lab-session-{uuid4().hex}"
    publish(folder / "session.txt", name)
    image = docker("image", "inspect", "--format", "{{.Id}}", limits.image).decode().strip()
    publish(folder / "image.txt", image)
    try:
        docker(
            "run",
            "-d",
            "--name",
            name,
            *options(root, limits, review=review),
            "-v",
            f"{root.resolve()}/library:/library:ro",
            "-v",
            f"{Path(__file__).resolve().with_name('shell.py')}:/shell.py:ro",
            "--log-driver=none",
            "--rm",
            image,
            "/usr/bin/sleep",
            str(limits.session + 60),
        )
        yield name
        docker("exec", name, "python", "-I", "-S", "-c", CGROUP, metrics=folder / "model-cgroup.json")
    finally:
        remove_session(folder)


def freeze(folder: Path, command: str, limits: Limits | None = None) -> None:
    root = folder.parent
    archive = root / "library" / folder.name
    archive.mkdir()
    publish(archive / "command.sh", command)
    if (folder / "image.txt").exists():
        publish(archive / "image.txt", (folder / "image.txt").read_bytes())
    (limits or Limits.load(root)).save(archive)
    # Copy only project sources. Reusable environments and datasets live in /env.
    subprocess.run(["cp", "-a", "--reflink=auto", root / "work", archive / "source"], check=True)
    (archive / "results").mkdir()


# The watchdog and byte cap survive controller death. Detailed results go to /results.
MAX_OUTPUT = 2 * 1024 * 1024
CGROUP = """
import json, sys
from pathlib import Path
try:
    base=Path('/sys/fs/cgroup')
    cpu=dict(line.split() for line in (base/'cpu.stat').read_text().splitlines())
    print("LAB_USAGE " + json.dumps(dict(cpu=int(cpu['usage_usec'])/1e6,peak=int((base/'memory.peak').read_text()))),file=sys.stderr)
except (OSError, KeyError, ValueError):
    pass
"""
SUPERVISOR = (
    """
import base64, os, subprocess, sys
command = base64.b64decode(os.environ.pop("LAB_COMMAND")).decode()
child = subprocess.Popen(["bash", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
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
"""
    + CGROUP
    + "\nsys.exit(status if status >= 0 else 128 - status)"
)


def create(folder: Path, name: str) -> str:
    root = folder.parent
    archive = root / "library" / folder.name
    limits = Limits.load(archive)
    image = (archive / "image.txt").read_text()
    command = base64.b64encode((archive / "command.sh").read_bytes())
    checkout = folder / "checkout"
    if not checkout.exists():
        staging = folder / "checkout.tmp"
        if staging.exists():
            shutil.rmtree(staging)
        subprocess.run(["cp", "-a", "--reflink=auto", archive / "source", staging], check=True)
        staging.rename(checkout)
    result = docker(
        "create",
        "--name",
        name,
        *options(root, limits, checkout=checkout),
        "-v",
        f"{archive.resolve()}/results:/results",
        "--log-driver=local",
        "--log-opt=max-size=128m",
        "--log-opt=max-file=1",
        "--log-opt=compress=false",
        "--env-file=/dev/stdin",
        image,
        "/usr/bin/timeout",
        "-s",
        "KILL",
        str(limits.seconds),
        "/usr/local/bin/python",
        "-I",
        "-S",
        "-B",
        "-u",
        "-c",
        SUPERVISOR,
        str(MAX_OUTPUT),
        data=b"LAB_COMMAND=" + command + b"\n",
    )
    return result.decode().strip()


def execute(folder: Path, cancelled: Callable[[], bool] = lambda: False) -> tuple[int, str]:
    name = (folder / "job.txt").read_text()
    marker = folder / "container.txt"
    container = lookup(name)
    if marker.exists() and marker.read_text() != container:
        return 125, "Recorded container missing or replaced. Exit unknown. Job will not be repeated."
    if not container:
        if cancelled():
            return 130, "Cancelled before creation"
        container = create(folder, name)
    if not marker.exists():
        publish(marker, container)
    limits = Limits.load(folder.parent / "library" / folder.name)
    check = 0.0
    over = folder / "disk-exceeded"
    while True:
        state = json.loads(docker("inspect", "--format", "{{json .State}}", container))
        phase = state["Status"]
        if phase == "exited":
            break
        if monotonic() >= check:
            if disk_usage(folder.parent) > limits.disk * 1048576:
                publish(over, "Disk budget exceeded")
            check = monotonic() + 5
        if cancelled() or over.exists():
            if phase == "created":
                return (125, over.read_text()) if over.exists() else (130, "Cancelled before start")
            docker("kill", container)
        elif phase == "created":
            docker("start", container)
        elif phase != "running":
            raise RuntimeError(f"{name} has unexpected state {phase}")
        sleep(1)

    publish(folder / "state.json", json.dumps(state, indent=2))
    raw = docker("logs", container, metrics=folder / "job-cgroup.json")
    publish(folder / "output.bin", raw)
    output = raw[:MAX_OUTPUT].decode(errors="replace")
    if cancelled():
        return 130, output + "\nCancelled"
    if over.exists() or disk_usage(folder.parent) > limits.disk * 1048576:
        return 125, output + "\nDisk budget exceeded"
    if len(raw) > MAX_OUTPUT:
        return 124, output + "\nExperiment exceeded output limit"
    status = int(state["ExitCode"])
    if state["OOMKilled"]:
        return 137, output + "\nOut of memory"
    if status == 137:
        output += f"\nKilled ({limits.seconds} s deadline or SIGKILL)"
    return status, output


def cleanup(folder: Path) -> None:
    marker = folder / "container.txt"
    if marker.exists():
        container = lookup((folder / "job.txt").read_text())
        if container and container == marker.read_text():
            docker("rm", container)
    checkout = folder / "checkout"
    if checkout.is_dir():
        shutil.rmtree(checkout)
