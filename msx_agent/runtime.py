"""Run only the approved public case and validate the numerical output structure."""

import csv
import json
import os
import subprocess
import sys
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .binary import ResultFile
from .inp_patch import sha256_bytes
from .plan import PlanError, json_bytes
from .temporary import scratch_directory
from .toolkit import NetworkMetadata

SOLVER = "runepanetmsx.exe"
REQUIRED = {SOLVER, "epanet2.dll", "epanetmsx.dll"}
SUCCESS_MARKER = b"... EPANET-MSX completed successfully."


def read_bounded(path, limit):
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise PlanError(f"File exceeds the prototype size limit: {path.name}.")
    return content


def backend_snapshot(directory):
    if os.name != "nt":
        raise PlanError("Physical runs use the Windows EPANET-MSX 2.0 console backend.")
    files = {}
    remaining = 32 * 1024 * 1024
    for path in sorted(directory.iterdir()):
        name = path.name.lower()
        if name == SOLVER or (path.is_file() and path.suffix.lower() == ".dll"):
            if name in files:
                raise PlanError("The solver directory contains case-duplicate files.")
            content = read_bounded(path, remaining)
            if not content.startswith(b"MZ"):
                raise PlanError(f"Expected a Windows executable or DLL: {path.name}.")
            files[name] = content
            remaining -= len(content)
    if not REQUIRED.issubset(files):
        missing = ", ".join(sorted(REQUIRED - files.keys()))
        raise PlanError(f"Choose the trusted EPANET-MSX Bin folder. Missing {missing}.")
    return files


def backend_hashes(files):
    return {name: sha256_bytes(data) for name, data in files.items()}


def _open_solver_input(path):
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    # GENERIC_READ | FILE_SHARE_READ permits solver readers and denies writers
    # and renames for the lifetime of this handle.
    handle = create_file(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle(handle)
        raise
    return os.fdopen(descriptor, "rb")


@contextmanager
def _checked_inputs(work, expected):
    with ExitStack() as files:
        observed = {}
        for name, digest in expected.items():
            stream = files.enter_context(_open_solver_input(work / name))
            data = stream.read(1_048_577)
            actual = sha256_bytes(data)
            if len(data) > 1_048_576 or actual != digest:
                raise PlanError(f"On-disk solver input differs from approval: {name}.")
            observed[name] = actual
        yield observed


def _process_env():
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP") if key in os.environ}
    system = Path(env.get("SystemRoot", r"C:\Windows"))
    env["PATH"] = os.pathsep.join((str(system / "System32"), str(system)))
    env["OMP_NUM_THREADS"] = "1"
    return env


def _network_metadata(work, backend, plan, input_sha256, env):
    command = [sys.executable, "-I", str(Path(__file__).with_name("toolkit.py").resolve()),
               "--worker", "--input", "network.inp", "--dll", str(backend / "epanet2.dll")]
    process = subprocess.run(command, cwd=work, env=env, capture_output=True, timeout=30, check=False)
    if process.returncode != 0:
        (work / "toolkit.log").write_bytes(process.stdout + process.stderr)
        raise PlanError("EPANET Toolkit could not read the approved network. See toolkit.log.")
    data = json.loads(process.stdout)
    metadata = NetworkMetadata.from_dict({**data, "schema_version": 1,
        "input_sha256": input_sha256,
        "toolkit_sha256": plan["backend_sha256"]["epanet2.dll"]})
    for name in ("duration_s", "report_start_s", "report_step_s"):
        if getattr(metadata, name) != plan["run_scope"][name]:
            raise PlanError(f"Toolkit readback differs from the approved {name}.")
    return metadata


def _export_result(work, metadata, scope):
    binary = read_bounded(work / "result.bin", 1_048_576)
    result = ResultFile(binary, metadata, work / "reactions.msx")
    node = scope["node"]
    curves = {}
    with (work / "curves.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("node_id", "species_id", "time_s", "value", "unit"))
        for species_id in scope["species"]:
            unit = result.species[result._species_index(species_id)].units
            values = [result.value("node", node, species_id, period) for period in range(result.period_count)]
            writer.writerows((node, species_id, time, f"{value:.9g}", unit + "/L")
                             for time, value in zip(result.times_s, values, strict=True))
            curves[species_id] = {"first": values[0], "last": values[-1], "unit": unit + "/L"}
    report = read_bounded(work / "report.rpt", 1_048_576)
    if not report.strip():
        raise PlanError("The EPANET-MSX report is empty.")
    return {"node": node, "periods": result.period_count, "first_time_s": result.times_s[0],
            "last_time_s": result.times_s[-1], "binary_layout": result.binary_layout, "curves": curves}


def run(plan, raw_plan, patched, msx, files, root):
    root.mkdir(parents=True, exist_ok=True)
    attempt = (root / ("msx-" + uuid.uuid4().hex)).resolve()
    attempt.mkdir()
    receipt = {
        "schema_version": 1,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "approved_proposal_sha256": sha256_bytes(raw_plan),
        "approved_inputs_sha256": plan["run_inputs_sha256"],
        "backend_sha256": plan["backend_sha256"],
        "execution_status": "NOT_STARTED",
        "integrity_validation_status": "NOT_EVALUATED",
        "numerical_validation_status": "NOT_EVALUATED",
    }
    try:
        for name, data in (("network.inp", patched), ("reactions.msx", msx), ("approved-proposal.json", raw_plan)):
            (attempt / name).write_bytes(data)
        scope = plan["run_scope"]
        with _checked_inputs(attempt, plan["run_inputs_sha256"]) as observed:
            receipt["inputs_sha256"] = observed
            with scratch_directory(prefix="solver-", dir=attempt) as directory:
                backend = Path(directory)
                for name, data in files.items():
                    (backend / name).write_bytes(data)
                env = _process_env()
                metadata = _network_metadata(attempt, backend, plan, observed["network.inp"], env)
                (attempt / "network-metadata.json").write_bytes(json_bytes(metadata.to_dict()))
                command = [str(backend / SOLVER), "network.inp", "reactions.msx", "report.rpt", "result.bin"]
                receipt["execution_status"] = "FAILED"
                result = subprocess.run(command, cwd=attempt, env=env, capture_output=True,
                                        timeout=scope["timeout_s"], check=False)
                (attempt / "stdout.log").write_bytes(result.stdout)
                (attempt / "stderr.log").write_bytes(result.stderr)
                receipt["exit_code"] = result.returncode
                if result.returncode != 0 or SUCCESS_MARKER not in result.stdout:
                    raise PlanError("EPANET-MSX did not complete successfully. See stdout.log and stderr.log.")
                receipt["execution_status"] = "SUCCEEDED"
            receipt["integrity_validation_status"] = "FAIL"
            receipt["result"] = _export_result(attempt, metadata, scope)
        receipt["outputs_sha256"] = {name: sha256_bytes(read_bounded(attempt / name, 1_048_576))
                                     for name in ("report.rpt", "result.bin", "curves.csv", "network-metadata.json")}
        receipt["integrity_validation_status"] = "PASS"
    except subprocess.TimeoutExpired as exc:
        receipt["error"] = "EPANET-MSX or Toolkit inspection timed out."
        raise PlanError(f"{receipt['error']} See {attempt / 'receipt.json'}.") from exc
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        receipt["error"] = str(exc)
        raise PlanError(f"{exc} See {attempt / 'receipt.json'}.") from exc
    finally:
        receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
        (attempt / "receipt.json").write_bytes(json_bytes(receipt))
    return attempt, receipt
