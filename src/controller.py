"""Linux worker lifecycle and bounded activity logs for a local queue."""

import fcntl
import json
import logging
import os
import signal
import subprocess
import sys
from collections import deque
from collections.abc import Iterator
from contextlib import closing, contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import monotonic, sleep

from runner import publish

HOME = Path(".lab")
LOCK = HOME / "projects/worker.lock"
CONFIG = HOME / "worker.json"
LOG = HOME / "activity.log"
logger = logging.getLogger("lab")
logger.setLevel(logging.INFO)


def owner() -> int | None:
    """Only the current kernel lock owner can be a worker, including pre-0.4 workers."""
    if not LOCK.exists():
        return None
    stat = LOCK.stat()
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if fields[1:4] != ["FLOCK", "ADVISORY", "WRITE"]:
            continue
        major, minor, inode = fields[5].split(":")
        if int(inode) == stat.st_ino and os.makedev(int(major, 16), int(minor, 16)) == stat.st_dev:
            return int(fields[4])
    return None


def settings(pid: int | None = None) -> tuple[int, int]:
    if pid and (not CONFIG.exists() or json.loads(CONFIG.read_text())["pid"] != pid):
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        models = int(args[args.index(b"--models") + 1]) if b"--models" in args else 1
        jobs = int(args[args.index(b"--jobs") + 1]) if b"--jobs" in args else 1
        return models, jobs
    if CONFIG.exists():
        data = json.loads(CONFIG.read_text())
        return data["models"], data["jobs"]
    return 1, 1


def worker_info() -> str:
    pid = owner()
    if pid is None:
        return "控制器未运行"
    models, jobs = settings(pid)
    return f"控制器运行中 · PID {pid} · 上限 {models} 模型 / {jobs} 实验"


def manage(command: str, models: int | None, jobs: int | None) -> None:
    HOME.mkdir(exist_ok=True, mode=0o700)
    with (HOME / "manage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pid = owner()
        if pid and command == "start":
            raise RuntimeError(worker_info())
        old = settings(pid) if command == "restart" else (1, 1)
        if pid:
            descriptor = os.pidfd_open(pid)
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                if (
                    owner() != pid
                    or b"work" not in cmdline
                    or not any(Path(os.fsdecode(a)).name in {"lab", "main.py"} for a in cmdline)
                ):
                    raise RuntimeError("无法确认持锁进程身份")
                signal.pidfd_send_signal(descriptor, signal.SIGTERM)
            finally:
                os.close(descriptor)
            print(f"等待控制器 {pid} 完成在途工作…", flush=True)
            while owner() == pid:
                sleep(0.5)
        if command == "stop":
            print(worker_info())
            return
        args = [
            sys.executable,
            str(Path(__file__).with_name("main.py")),
            "work",
            "--models",
            str(models or old[0]),
            "--jobs",
            str(jobs or old[1]),
        ]
        with (HOME / "startup.log").open("w") as errors:
            proc = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True
            )
        until = monotonic() + 10
        while monotonic() < until and proc.poll() is None:
            if owner() == proc.pid and CONFIG.exists() and json.loads(CONFIG.read_text())["pid"] == proc.pid:
                print(worker_info())
                return
            sleep(0.1)
        raise RuntimeError("启动未确认。请检查 .lab/startup.log 和 lab status")


def event(project: str, *parts: object) -> None:
    message = " ".join(" ".join(map(str, parts)).split())
    if logger.handlers:
        logger.info("[%s] %s", project, message)
    print(f"[{project}] {message}", flush=True)


@contextmanager
def recording(models: int, jobs: int) -> Iterator[None]:
    HOME.mkdir(exist_ok=True, mode=0o700)
    with closing(RotatingFileHandler(LOG, maxBytes=2**21, backupCount=4, encoding="utf8")) as handler:
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
        try:
            publish(CONFIG, json.dumps({"pid": os.getpid(), "models": models, "jobs": jobs}))
            event("lab", "启动", worker_info())
            yield
        finally:
            event("lab", "停止")
            logger.removeHandler(handler)


def logs(project: str | None, follow: bool, lines: int) -> None:
    def matches(line: str) -> bool:
        return not project or line[20:].startswith(f"[{project}] ")

    recent: deque[str] = deque(maxlen=lines)
    for number in range(4, 0, -1):
        path = Path(f"{LOG}.{number}")
        if path.exists():
            with path.open() as stream:
                recent.extend(line for line in stream if matches(line))
    first = True
    try:
        while True:
            if LOG.exists():
                with LOG.open() as stream:
                    if first:
                        recent.extend(line for line in stream if matches(line))
                        print("".join(recent) or "暂无匹配日志\n", end="", flush=True)
                        first = False
                    if not follow:
                        return
                    while True:
                        for line in stream:
                            if matches(line):
                                print(line, end="", flush=True)
                        if not LOG.exists() or not os.path.samestat(os.fstat(stream.fileno()), LOG.stat()):
                            break
                        sleep(0.5)
            elif not follow:
                print("".join(recent) or "暂无控制器日志")
                return
            else:
                sleep(0.5)
    except KeyboardInterrupt:
        return
