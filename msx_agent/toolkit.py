"""Read EPANET Toolkit metadata in a short-lived, isolated child process."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


class MetadataError(RuntimeError):
    """The EPANET Toolkit could not safely inspect a network input."""


@dataclass(frozen=True)
class NetworkObject:
    id: str
    index: int
    type: str
    from_node_index: int | None = None
    to_node_index: int | None = None


@dataclass(frozen=True)
class NetworkMetadata:
    schema_version: int
    input_sha256: str
    toolkit_sha256: str
    nodes: tuple[NetworkObject, ...]
    links: tuple[NetworkObject, ...]
    duration_s: int
    report_start_s: int
    report_step_s: int
    statistic_code: int
    statistic: str
    pattern_step_s: int | None = None
    pattern_start_s: int | None = None
    flow_units: str | None = None
    hydraulic_step_s: int | None = None
    quality_step_s: int | None = None
    start_clock_s: int | None = None

    @property
    def has_native_inp_fields(self) -> bool:
        return (self.flow_units in _FLOW_UNITS and self.hydraulic_step_s is not None
                and self.quality_step_s is not None and self.start_clock_s is not None)

    @property
    def node_count(self) -> int:
        return len(self.nodes)

    @property
    def link_count(self) -> int:
        return len(self.links)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "NetworkMetadata":
        return cls(
            schema_version=int(value["schema_version"]),
            input_sha256=str(value["input_sha256"]),
            toolkit_sha256=str(value["toolkit_sha256"]),
            nodes=tuple(NetworkObject(**item) for item in value["nodes"]),
            links=tuple(NetworkObject(**item) for item in value["links"]),
            duration_s=int(value["duration_s"]),
            report_start_s=int(value["report_start_s"]),
            report_step_s=int(value["report_step_s"]),
            statistic_code=int(value["statistic_code"]),
            statistic=str(value["statistic"]),
            pattern_step_s=int(value["pattern_step_s"]) if value.get("pattern_step_s") is not None else None,
            pattern_start_s=int(value["pattern_start_s"]) if value.get("pattern_start_s") is not None else None,
            flow_units=value.get("flow_units"),
            hydraulic_step_s=int(value["hydraulic_step_s"]) if value.get("hydraulic_step_s") is not None else None,
            quality_step_s=int(value["quality_step_s"]) if value.get("quality_step_s") is not None else None,
            start_clock_s=int(value["start_clock_s"]) if value.get("start_clock_s") is not None else None,
        )


_STATISTICS = {0: "SERIES", 1: "AVERAGE", 2: "MINIMUM", 3: "MAXIMUM", 4: "RANGE"}
_FLOW_UNITS = ("CFS", "GPM", "MGD", "IMGD", "AFD", "LPS", "LPM", "MLD", "CMH", "CMD")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _child_payload(inp_name: str, dll_path: str) -> dict[str, Any]:
    if os.name != "nt":
        raise MetadataError("The frozen EPANET Toolkit adapter is Windows-only.")
    dll = Path(dll_path).resolve()
    if not dll.is_file():
        raise MetadataError("epanet2.dll was not found beside the fixed executor.")
    add_dll_directory = getattr(os, "add_dll_directory", None)
    if add_dll_directory:
        directory_handle = add_dll_directory(str(dll.parent))
    else:  # pragma: no cover - retained for older local interpreters
        directory_handle = None
    try:
        library = ctypes.WinDLL(str(dll))
        c_int = ctypes.c_int
        c_long = ctypes.c_long  # Windows EPANET 2.2 ABI uses 32-bit long.
        c_char_p = ctypes.c_char_p

        def bind(name: str, argtypes: list[Any], restype: Any = c_int) -> Any:
            function = getattr(library, name)
            function.argtypes = argtypes
            function.restype = restype
            return function

        en_open = bind("ENopen", [c_char_p, c_char_p, c_char_p])
        en_close = bind("ENclose", [])
        en_getcount = bind("ENgetcount", [c_int, ctypes.POINTER(c_int)])
        en_getnodeid = bind("ENgetnodeid", [c_int, ctypes.POINTER(ctypes.c_char)])
        en_getnodetype = bind("ENgetnodetype", [c_int, ctypes.POINTER(c_int)])
        en_getlinkid = bind("ENgetlinkid", [c_int, ctypes.POINTER(ctypes.c_char)])
        en_getlinktype = bind("ENgetlinktype", [c_int, ctypes.POINTER(c_int)])
        en_getlinknodes = bind("ENgetlinknodes", [c_int, ctypes.POINTER(c_int), ctypes.POINTER(c_int)])
        en_gettimeparam = bind("ENgettimeparam", [c_int, ctypes.POINTER(c_long)])
        en_getflowunits = bind("ENgetflowunits", [ctypes.POINTER(c_int)])

        input_arg = inp_name.encode("ascii")
        open_code = en_open(input_arg, b"network.rpt", b"")
        if open_code:
            raise MetadataError("ENopen returned error code %d." % open_code)
        try:
            node_count, link_count = c_int(), c_int()
            for object_kind, output in ((0, node_count), (2, link_count)):
                code = en_getcount(object_kind, ctypes.byref(output))
                if code:
                    raise MetadataError("ENgetcount(%d) returned error code %d." % (object_kind, code))
            if not (0 < node_count.value <= 2_000_000 and 0 <= link_count.value <= 2_000_000):
                raise MetadataError("Toolkit returned implausible network object counts.")

            node_types = {0: "JUNCTION", 1: "RESERVOIR", 2: "TANK"}
            link_types = {
                0: "CVPIPE", 1: "PIPE", 2: "PUMP", 3: "PRV", 4: "PSV",
                5: "PBV", 6: "FCV", 7: "TCV", 8: "GPV",
            }
            nodes: list[dict[str, Any]] = []
            for index in range(1, node_count.value + 1):
                name = ctypes.create_string_buffer(256)
                kind = c_int()
                code = en_getnodeid(index, name)
                if code:
                    raise MetadataError("ENgetnodeid(%d) returned error code %d." % (index, code))
                code = en_getnodetype(index, ctypes.byref(kind))
                if code:
                    raise MetadataError("ENgetnodetype(%d) returned error code %d." % (index, code))
                if kind.value not in node_types:
                    raise MetadataError("Toolkit returned unknown node type %d." % kind.value)
                try:
                    object_id = name.value.decode("ascii")
                except UnicodeDecodeError as exc:
                    raise MetadataError("Non-ASCII Toolkit node IDs are not supported safely.") from exc
                nodes.append({"id": object_id, "index": index, "type": node_types[kind.value]})

            links: list[dict[str, Any]] = []
            for index in range(1, link_count.value + 1):
                name = ctypes.create_string_buffer(256)
                kind, from_node, to_node = c_int(), c_int(), c_int()
                code = en_getlinkid(index, name)
                if code:
                    raise MetadataError("ENgetlinkid(%d) returned error code %d." % (index, code))
                code = en_getlinktype(index, ctypes.byref(kind))
                if code:
                    raise MetadataError("ENgetlinktype(%d) returned error code %d." % (index, code))
                code = en_getlinknodes(index, ctypes.byref(from_node), ctypes.byref(to_node))
                if code:
                    raise MetadataError("ENgetlinknodes(%d) returned error code %d." % (index, code))
                if kind.value not in link_types:
                    raise MetadataError("Toolkit returned unknown link type %d." % kind.value)
                try:
                    object_id = name.value.decode("ascii")
                except UnicodeDecodeError as exc:
                    raise MetadataError("Non-ASCII Toolkit link IDs are not supported safely.") from exc
                links.append({
                    "id": object_id, "index": index,
                    "type": link_types[kind.value], "from_node_index": from_node.value,
                    "to_node_index": to_node.value,
                })

            times: dict[str, int] = {}
            for param, field in (
                (0, "duration_s"), (1, "hydraulic_step_s"), (2, "quality_step_s"),
                (3, "pattern_step_s"), (4, "pattern_start_s"), (5, "report_step_s"),
                (6, "report_start_s"), (8, "statistic_code"), (10, "start_clock_s"),
            ):
                value = c_long()
                code = en_gettimeparam(param, ctypes.byref(value))
                if code:
                    raise MetadataError("ENgettimeparam(%d) returned error code %d." % (param, code))
                times[field] = int(value.value)
            if (times["duration_s"] < 0 or times["report_start_s"] < 0 or times["report_step_s"] <= 0
                    or times["pattern_start_s"] < 0 or times["pattern_step_s"] <= 0
                    or times["hydraulic_step_s"] <= 0 or times["quality_step_s"] <= 0
                    or not 0 <= times["start_clock_s"] < 86400):
                raise MetadataError("Toolkit returned invalid report timing parameters.")
            if times["statistic_code"] not in _STATISTICS:
                raise MetadataError("Toolkit returned unknown report statistic code.")
            flow = c_int()
            code = en_getflowunits(ctypes.byref(flow))
            if code or not 0 <= flow.value < len(_FLOW_UNITS):
                raise MetadataError("ENgetflowunits failed or returned an unknown unit code.")
            return {"nodes": nodes, "links": links, **times, "statistic": _STATISTICS[times["statistic_code"]],
                    "flow_units": _FLOW_UNITS[flow.value]}
        finally:
            close_code = en_close()
            if close_code:
                raise MetadataError("ENclose returned error code %d." % close_code)
    finally:
        if directory_handle is not None:
            directory_handle.close()


def _worker() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--input", required=True)
    parser.add_argument("--dll", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(_child_payload(args.input, args.dll), ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error": str(exc), "error_type": type(exc).__name__}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_worker())
