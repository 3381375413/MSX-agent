"""Strict little-endian EPANET-MSX 2.0 series reader adapted from MSX-Agent."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .toolkit import NetworkMetadata


MAGIC = 516114521
VERSION = 200000
FOOTER_SIZE = 16
_FIXED_HEADER_SIZE = 24
_MAX_SPECIES = 100_000
_MAX_ID_BYTES = 1024


class ResultFormatError(ValueError):
    """The binary output is truncated, inconsistent, or unsafe to interpret."""


class NonFiniteResultError(ResultFormatError):
    """The result contains NaN or infinity and cannot be used for validation."""

    classification = "NON_FINITE_RESULT"


@dataclass(frozen=True)
class SpeciesInfo:
    id: str
    units: str
    kind: str | None
    area_units: str = "FT2"


def _parse_msx_species(path: Path) -> tuple[dict[str, tuple[str, str]], str]:
    species: dict[str, tuple[str, str]] = {}
    inside = False
    in_options = False
    area_units = "FT2"
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.split(";", 1)[0].split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            inside = line.upper().startswith("[SPECIE")
            in_options = line.upper().startswith("[OPTION")
            continue
        parts = line.split()
        if in_options and len(parts) >= 2 and parts[0].upper().startswith("AREA_UNITS"):
            area_units = parts[1].upper()
            if area_units not in {"FT2", "M2", "CM2"}:
                raise ResultFormatError("MSX file declares an unknown AREA_UNITS value.")
        if inside:
            if len(parts) >= 3 and parts[0].upper().startswith(("BULK", "WALL")):
                kind = "BULK" if parts[0].upper().startswith("BULK") else "WALL"
                identifier = parts[1]
                units = parts[2]
                if not identifier.isascii() or not units.isascii():
                    raise ResultFormatError("Non-ASCII MSX species identifiers or units are not supported safely.")
                key = identifier.casefold()
                if key in species:
                    raise ResultFormatError("MSX input contains duplicate species ID %r." % identifier)
                species[key] = (kind, units)
    return species, area_units


def _time_axis(start_s: int, step_s: int, duration_s: int, period_count: int) -> range:
    if start_s > duration_s:
        expected = 0
    else:
        expected = (duration_s - start_s) // step_s + 1
    if expected != period_count:
        raise ResultFormatError(
            "Series period count does not match Toolkit report timing: got %d, expected %d."
            % (period_count, expected)
        )
    return range(start_s, start_s + period_count * step_s, step_s)


class ResultFile:
    """Mapped and validated MSX output. Object and species indexes are 1-based."""

    def __init__(self, content: bytes, metadata: NetworkMetadata, msx_path: Path):
        if not _FIXED_HEADER_SIZE + FOOTER_SIZE <= len(content) <= 1_048_576:
            raise ResultFormatError("Unexpected result size for the public case.")
        self.metadata = metadata
        self._map = content
        # EPA builds have used two layouts. Accept a layout only when all
        # header and footer fields match the known inputs and Toolkit timing.
        for layout in ("interleaved-id-units", "split-id-units"):
            self.binary_layout = layout
            try:
                self._read_header(len(content), msx_path)
                break
            except ResultFormatError:
                continue
        else:
            raise ResultFormatError("MSX binary failed header, layout or timing validation.")
        if not all(math.isfinite(value) for (value,) in struct.iter_unpack(
            "<f", content[self.results_offset:-FOOTER_SIZE]
        )):
            raise NonFiniteResultError("Binary result contains NaN or infinity.")

    def _read_header(self, size: int, msx_path: Path) -> None:
        magic, version, node_count, link_count, species_count, report_step = struct.unpack_from("<6i", self._map, 0)
        if magic != MAGIC or version != VERSION:
            raise ResultFormatError("Binary output has an unknown magic number or version.")
        if node_count <= 0 or link_count < 0 or not (0 < species_count <= _MAX_SPECIES) or report_step <= 0:
            raise ResultFormatError("Binary header contains invalid object counts or report step.")
        if node_count != self.metadata.node_count or link_count != self.metadata.link_count:
            raise ResultFormatError("Binary object counts do not match Toolkit index metadata.")
        if report_step != self.metadata.report_step_s:
            raise ResultFormatError("Binary report step does not match Toolkit report timing.")

        cursor = _FIXED_HEADER_SIZE
        species_defs, area_units = _parse_msx_species(msx_path)
        species: list[SpeciesInfo] = []
        seen_species: set[str] = set()
        official_names = []
        if self.binary_layout == "split-id-units":
            for _ in range(species_count):
                if cursor + 4 > size - FOOTER_SIZE:
                    raise ResultFormatError("Truncated official species ID table.")
                length = struct.unpack_from("<i", self._map, cursor)[0]
                cursor += 4
                if not 0 < length <= _MAX_ID_BYTES or cursor + length > size - FOOTER_SIZE:
                    raise ResultFormatError("Invalid official species ID length.")
                official_names.append(self._map[cursor:cursor + length])
                cursor += length
        for species_index in range(species_count):
            if self.binary_layout != "split-id-units" and cursor + 4 > size - FOOTER_SIZE:
                raise ResultFormatError("Truncated species table in binary header.")
            if self.binary_layout == "split-id-units":
                raw_name = official_names[species_index]
                if cursor + 16 > size - FOOTER_SIZE:
                    raise ResultFormatError("Truncated official species units table.")
            else:
                name_length = struct.unpack_from("<i", self._map, cursor)[0]
                cursor += 4
                if name_length <= 0 or name_length > _MAX_ID_BYTES or cursor + name_length + 16 > size - FOOTER_SIZE:
                    raise ResultFormatError("Binary species ID has an invalid length or is truncated.")
                raw_name = self._map[cursor:cursor + name_length]
                cursor += name_length
            raw_units = self._map[cursor:cursor + 16]
            cursor += 16
            try:
                name = raw_name.decode("ascii")
                units = raw_units.split(b"\0", 1)[0].decode("ascii").strip()
            except UnicodeDecodeError as exc:
                raise ResultFormatError("Non-ASCII species identifiers or units are not supported safely.") from exc
            key = name.casefold()
            definition = species_defs.get(key)
            if definition is None:
                raise ResultFormatError("Binary species ID %r is absent from the requested MSX input." % name)
            if key in seen_species:
                raise ResultFormatError("Binary species table contains duplicate ID %r." % name)
            if definition[1].casefold() != units.casefold():
                raise ResultFormatError("Binary units for %s do not match the requested MSX species declaration." % name)
            seen_species.add(key)
            species.append(SpeciesInfo(name, units, definition[0], area_units))
        if seen_species != set(species_defs):
            raise ResultFormatError("Binary species table does not contain exactly the MSX species definitions.")

        results_offset, period_count, error_code, footer_magic = struct.unpack_from("<4i", self._map, size - FOOTER_SIZE)
        if footer_magic != MAGIC:
            raise ResultFormatError("Binary output is missing its completion magic in the footer.")
        if error_code != 0:
            raise ResultFormatError("Binary footer reports backend error code %d." % error_code)
        if results_offset != cursor or results_offset < _FIXED_HEADER_SIZE:
            raise ResultFormatError("Binary results offset does not match the parsed header.")
        if period_count <= 0:
            raise ResultFormatError("Binary output contains no result records.")
        if period_count > 100_000_000:
            raise ResultFormatError("Binary period count exceeds the safe validation limit.")
        values_per_period = species_count * (node_count + link_count)
        if values_per_period > (2**63 - 1) // 4:
            raise ResultFormatError("Binary dimensions overflow the result size calculation.")
        expected_size = results_offset + period_count * values_per_period * 4 + FOOTER_SIZE
        if expected_size != size:
            raise ResultFormatError(
                "Binary length mismatch: file has %d bytes; protocol requires %d."
                % (size, expected_size)
            )
        if self.metadata.statistic_code != 0:
            raise ResultFormatError("The public case requires a time series.")
        times = _time_axis(self.metadata.report_start_s, report_step, self.metadata.duration_s, period_count)

        self.magic = magic
        self.version = version
        self.node_count = node_count
        self.link_count = link_count
        self.species = tuple(species)
        self.report_step_s = report_step
        self.results_offset = results_offset
        self.period_count = period_count
        self.error_code = error_code
        self.times_s = times
        self._values_per_period = values_per_period
        self._node_block_values = node_count * species_count


    def _object(self, object_type: str, object_ref: int | str) -> tuple[str, int]:
        kind = object_type.casefold()
        if kind in {"node", "nodes"}:
            objects = self.metadata.nodes
            kind = "node"
        elif kind in {"link", "links"}:
            objects = self.metadata.links
            kind = "link"
        else:
            raise KeyError("object_type must be 'node' or 'link'.")
        if isinstance(object_ref, str):
            for item in objects:
                if item.id.casefold() == object_ref.casefold():
                    return kind, item.index - 1
            raise KeyError("Unknown %s ID %r." % (kind, object_ref))
        index = int(object_ref)
        if not 1 <= index <= len(objects):
            raise IndexError("%s index must be within 1..%d." % (kind, len(objects)))
        return kind, index - 1

    def _species_index(self, species_ref: int | str) -> int:
        if isinstance(species_ref, str):
            for index, item in enumerate(self.species):
                if item.id.casefold() == species_ref.casefold():
                    return index
            raise KeyError("Unknown species ID %r." % species_ref)
        index = int(species_ref) - 1
        if not 0 <= index < len(self.species):
            raise IndexError("Species index must be within 1..%d." % len(self.species))
        return index

    def _value_offset(self, period: int, kind: str, object_offset: int, species_offset: int) -> int:
        base = self.results_offset + period * self._values_per_period * 4
        if kind == "node":
            value_index = species_offset * self.node_count + object_offset
        else:
            value_index = self._node_block_values + species_offset * self.link_count + object_offset
        return base + value_index * 4

    def value(self, object_type: str, object_ref: int | str, species_ref: int | str, period: int = 0) -> float:
        kind, object_offset = self._object(object_type, object_ref)
        species_offset = self._species_index(species_ref)
        if kind == "node" and self.species[species_offset].kind == "WALL":
            raise ResultFormatError("WALL species have no valid node concentration; MSX writes a placeholder there.")
        if not 0 <= period < self.period_count:
            raise IndexError("Period index must be within 0..%d." % (self.period_count - 1))
        return struct.unpack_from("<f", self._map, self._value_offset(period, kind, object_offset, species_offset))[0]
