# ruff: noqa: INP001, T201  (a standalone CI script that reports on stdout)
"""Smoke-test an installed TestBench Defect Service: ``init``, then ``start``.

Runs the given command the way an operator would on a fresh machine:

1. ``<command> --version``
2. ``<command> init`` in an empty directory. The wizard is interactive, so on
   Linux and macOS this script answers it through a pseudo-terminal: the
   default for every question, a password where one is asked for, and an
   empty data directory where a path is asked for. Windows has no
   pseudo-terminal in the standard library; there the script writes the
   config the wizard would write and sets the credentials with
   ``set-credentials``.
3. ``<command> start`` on a free port, which must serve the API: the OpenAPI
   document, ``/projects`` refused without and answered with credentials.

PyInstaller only logs missing modules and a wheel can miss package data, so
both build without an error and fail only when started. This script is what
finds that.

Usage:
    python smoke_test.py testbench-defect-service
    python smoke_test.py dist/testbench-defect-service/testbench-defect-service

Exits non-zero, with the service's output, when any step fails.
"""

from __future__ import annotations

import argparse
import base64
import importlib
import os
import re
import select
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SERVICE = "testbench-defect-service"
USERNAME = "admin"
PASSWORD = "Smoke-Test-Pw-1!"

# What the wizard writes for "JSONL files" with all defaults, without the
# credentials, which set-credentials adds.
WINDOWS_CONFIG = """\
[testbench-defect-service]
client_class = "testbench_defect_service.clients.JsonlDefectClient"

[testbench-defect-service.client_config]
name = "JSONL"
description = "JSONL client for managing defect records stored in a File."
defects_path = "{data_dir}"
readonly = false
supports_changes_timestamps = true
attributes = ["title", "status"]

[testbench-defect-service.client_config.control_fields]

[testbench-defect-service.client_config.projects]
"""

WIZARD_TIMEOUT = 120  # seconds for the whole wizard
WIZARD_IDLE = 1.0  # seconds without output after which the wizard waits for an answer
WIZARD_MAX_ANSWERS = 40
STARTUP_TIMEOUT = 120  # seconds; a cold PyInstaller binary on macOS is slow
REQUEST_TIMEOUT = 10
HTTP_OK = 200
HTTP_UNAUTHORIZED = 401

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]")
CONTROL_CHARS = re.compile(r"[\x00-\x09\x0b-\x1f]")


class SmokeTestError(Exception):
    pass


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def run(command: list[str], cwd: Path) -> str:
    print(f"\n>>> {' '.join(command)}", flush=True)
    result = subprocess.run(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    output = result.stdout + result.stderr
    print(output, flush=True)
    if result.returncode != 0:
        raise SmokeTestError(f"'{' '.join(command)}' exited with {result.returncode}")
    return output


def answer_for(prompt: str, data_dir: Path) -> str:
    """The answer to one wizard question: its default, unless it needs a value."""
    question = prompt.lower()
    if "password" in question:
        return PASSWORD
    if "path" in question or "directory" in question or "folder" in question:
        return str(data_dir)
    return ""


def run_init_wizard(command: list[str], workdir: Path, data_dir: Path) -> None:  # noqa: C901, PLR0915
    """Answer the interactive ``init`` wizard through a pseudo-terminal."""
    pty = importlib.import_module("pty")  # POSIX only: imported here, not at the top

    full_command = [*command, "init"]
    print(f"\n>>> {' '.join(full_command)}  (answered through a pseudo-terminal)", flush=True)
    pid, fd = pty.fork()
    if pid == 0:  # child
        os.chdir(workdir)
        os.execvp(full_command[0], full_command)

    transcript = ""
    pending = ""
    answers = 0
    last_output = time.monotonic()
    deadline = time.monotonic() + WIZARD_TIMEOUT
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.2)
            if ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:  # the child closed the terminal
                    break
                if not data:
                    break
                text = data.decode("utf-8", errors="replace")
                transcript += text
                pending += text
                last_output = time.monotonic()
                continue
            if not pending or time.monotonic() - last_output < WIZARD_IDLE:
                continue
            screen = CONTROL_CHARS.sub("", ANSI_ESCAPE.sub("", pending))
            questions = [line.strip() for line in screen.split("\n") if line.strip()[:1] == "?"]
            if not questions:
                continue
            answer = answer_for(questions[-1], data_dir)
            shown = "<password>" if answer == PASSWORD else repr(answer or "<default>")
            print(f"  {questions[-1][:100]}  ->  {shown}", flush=True)
            os.write(fd, (answer + "\r").encode())
            pending = ""
            answers += 1
            if answers > WIZARD_MAX_ANSWERS:
                raise SmokeTestError(f"'init' asked more than {WIZARD_MAX_ANSWERS} questions")
        else:
            raise SmokeTestError(f"'init' did not finish within {WIZARD_TIMEOUT} s")
    except SmokeTestError:
        print(CONTROL_CHARS.sub("", ANSI_ESCAPE.sub("", transcript))[-3000:], flush=True)
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        raise
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    if code != 0:
        print(CONTROL_CHARS.sub("", ANSI_ESCAPE.sub("", transcript))[-3000:], flush=True)
        raise SmokeTestError(f"'init' exited with {code}")


def configure_without_wizard(command: list[str], workdir: Path, data_dir: Path) -> None:
    print("\nThe init wizard needs a pseudo-terminal, which Windows lacks: writing the", flush=True)
    print("config it would write and setting the credentials with set-credentials.", flush=True)
    config = workdir / "config.toml"
    config.write_text(WINDOWS_CONFIG.format(data_dir=data_dir.as_posix()), encoding="utf-8")
    run([*command, "set-credentials", "--username", USERNAME, "--password", PASSWORD], workdir)


def check_config(workdir: Path) -> None:
    config = workdir / "config.toml"
    if not config.is_file():
        raise SmokeTestError("no config.toml was written")
    text = config.read_text(encoding="utf-8")
    for key in ("password_hash", "salt"):
        if not re.search(rf"^{key}\s*=", text, re.MULTILINE):
            raise SmokeTestError(f"config.toml has no {key}")
    print("\nconfig.toml:\n" + re.sub(r'(password_hash|salt) = ".*"', r"\1 = <set>", text))


def get(url: str, *, authenticated: bool = False) -> tuple[int, str]:
    request = urllib.request.Request(url)
    if authenticated:
        token = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def wait_until_serving(process: subprocess.Popen[bytes], base_url: str) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeTestError(f"'start' exited with {process.returncode} before serving")
        try:
            get(f"{base_url}/docs/openapi.json")
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            time.sleep(1)
            continue
        return
    raise SmokeTestError(f"'start' did not serve within {STARTUP_TIMEOUT} s")


def expect(base_url: str, path: str, status: int, *, authenticated: bool) -> str:
    actual, body = get(f"{base_url}{path}", authenticated=authenticated)
    who = "with" if authenticated else "without"
    print(f"GET {path} {who} credentials -> {actual}", flush=True)
    if actual != status:
        raise SmokeTestError(f"GET {path} {who} credentials answered {actual}, not {status}")
    return body


def check_serving(base_url: str) -> None:
    body = expect(base_url, "/docs/openapi.json", HTTP_OK, authenticated=False)
    # The spec is served as written in openapi.yaml, YAML or JSON.
    if not re.search(r'^\s*"?paths"?\s*:', body, re.MULTILINE):
        raise SmokeTestError("GET /docs/openapi.json answered without an API description")
    expect(base_url, "/projects", HTTP_UNAUTHORIZED, authenticated=False)
    expect(base_url, "/projects", HTTP_OK, authenticated=True)


def stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def start_and_check(command: list[str], workdir: Path) -> None:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    log_path = workdir / "start.out"
    start = [*command, "start", "--port", str(port)]
    print(f"\n>>> {' '.join(start)}", flush=True)
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            start, cwd=workdir, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            wait_until_serving(process, base_url)
            check_serving(base_url)
            if process.poll() is not None:
                raise SmokeTestError(f"'start' exited with {process.returncode}")
        finally:
            stop(process)
            output = log_path.read_text(encoding="utf-8", errors="replace")
            print(output, flush=True)
    if "Traceback (most recent call last)" in output:
        raise SmokeTestError("'start' logged a traceback")


def smoke_test(command: list[str]) -> None:
    with tempfile.TemporaryDirectory(prefix="smoke-") as tmp:
        workdir = Path(tmp)
        data_dir = workdir / "data"
        data_dir.mkdir()
        run([*command, "--version"], workdir)
        if sys.platform == "win32":
            configure_without_wizard(command, workdir, data_dir)
        else:
            run_init_wizard(command, workdir, data_dir)
        check_config(workdir)
        start_and_check(command, workdir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", nargs="+", help=f"The {SERVICE} command to test.")
    args = parser.parse_args()

    command = list(args.command)
    executable = Path(command[0])
    if executable.parent != Path() and not executable.is_absolute():
        command[0] = str(executable.resolve())

    try:
        smoke_test(command)
    except (SmokeTestError, subprocess.TimeoutExpired) as e:
        print(f"\nSMOKE TEST FAILED: {e}", file=sys.stderr, flush=True)
        return 1
    print("\nSmoke test passed: version, init and start work.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
