"""Run generated code only inside a bounded, disposable Docker container."""

import os
import subprocess
from pathlib import Path
from selectors import EVENT_READ, DefaultSelector
from time import monotonic
from uuid import uuid4

IMAGE = "python:3.14-slim"
MAX_OUTPUT = 256 * 1024


def collect(process: subprocess.Popen[bytes]) -> tuple[int, str]:
    deadline = monotonic() + 120
    output = bytearray()
    assert process.stdout is not None
    with DefaultSelector() as selector:
        selector.register(process.stdout, EVENT_READ)
        while selector.select(deadline - monotonic()):
            data = os.read(process.stdout.fileno(), 8192)
            if not data:
                code = process.wait(timeout=max(0, deadline - monotonic()))
                return code, output.decode(errors="replace")
            output.extend(data)
            if len(output) > MAX_OUTPUT:
                return 124, "Experiment exceeded output limit"
            if monotonic() >= deadline:
                break
    return 124, "Experiment exceeded 120 seconds"


def execute(folder: Path) -> tuple[int, str]:
    name = f"lab-{uuid4().hex}"
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE], text=True).strip()
    (folder / "image.txt").write_text(image)
    options = [
        "--rm",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--memory=512m",
        "--cpus=1",
        "--user=65534:65534",
        "--tmpfs=/tmp:size=64m",
        "--log-driver=none",
    ]
    command = ["docker", "run", *options, "-i", image, "python", "-I", "-B", "-"]
    with (folder / "experiment.py").open("rb") as script:
        with subprocess.Popen(command, stdin=script, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            try:
                code, output = collect(process)
            finally:
                if process.poll() is None:
                    process.kill()
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15, check=False)
    if code == 125:
        raise RuntimeError(output[:1000])
    return code, output
