"""Unit tests for `extract_filament_requirements` (#1188).

The helper is the parser the scheduler used to own and the VP queue-mode
write path now also uses. Pin the contract end-to-end so a refactor of one
caller can't silently break the other.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from backend.app.services.filament_requirements import extract_filament_requirements


def _make_3mf(
    file_path: Path,
    *,
    plates: list[tuple[int, list[dict]]] | None = None,
    flat_filaments: list[dict] | None = None,
) -> None:
    """Build a minimal 3MF zip. Either ``plates`` (list of
    ``(plate_index, filaments)``) or ``flat_filaments`` (no plate wrapper)
    drives the slice_info.config shape."""

    def _filament_xml(filaments: list[dict]) -> str:
        return "".join(
            f'<filament id="{f["id"]}" type="{f["type"]}" color="{f["color"]}" '
            f'used_g="{f["used_g"]}" tray_info_idx="{f.get("tray_info_idx", "")}"/>'
            for f in filaments
        )

    if plates is not None:
        plate_xml = "".join(
            f'<plate><metadata key="index" value="{idx}"/>{_filament_xml(fs)}</plate>' for idx, fs in plates
        )
        body = plate_xml
    elif flat_filaments is not None:
        body = _filament_xml(flat_filaments)
    else:
        body = ""
    config = f'<?xml version="1.0" encoding="utf-8"?><config>{body}</config>'
    with zipfile.ZipFile(file_path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", config)


class TestExtractFilamentRequirements:
    def test_returns_per_slot_dicts_for_plate(self, tmp_path: Path):
        f = tmp_path / "model.3mf"
        _make_3mf(
            f,
            plates=[
                (
                    1,
                    [
                        {"id": "1", "type": "PLA", "color": "#FFFFFF", "used_g": "12.5"},
                        {"id": "2", "type": "PETG", "color": "#000000", "used_g": "4.2"},
                    ],
                )
            ],
        )
        out = extract_filament_requirements(f, plate_id=1)
        assert out == [
            {"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "tray_info_idx": "", "used_grams": 12.5},
            {"slot_id": 2, "type": "PETG", "color": "#000000", "tray_info_idx": "", "used_grams": 4.2},
        ]

    def test_skips_zero_use_filaments(self, tmp_path: Path):
        """Slot present in slice_info.config but `used_g <= 0` means the
        plate doesn't actually consume that filament — must not show up."""
        f = tmp_path / "model.3mf"
        _make_3mf(
            f,
            plates=[
                (
                    1,
                    [
                        {"id": "1", "type": "PLA", "color": "#FFFFFF", "used_g": "10.0"},
                        {"id": "2", "type": "ABS", "color": "#FF0000", "used_g": "0"},
                        {"id": "3", "type": "PETG", "color": "#00FF00", "used_g": "-1"},
                    ],
                )
            ],
        )
        out = extract_filament_requirements(f, plate_id=1)
        assert [r["slot_id"] for r in out] == [1]

    def test_filters_to_requested_plate(self, tmp_path: Path):
        f = tmp_path / "multi.3mf"
        _make_3mf(
            f,
            plates=[
                (1, [{"id": "1", "type": "PLA", "color": "#FFF", "used_g": "5"}]),
                (2, [{"id": "1", "type": "PETG", "color": "#000", "used_g": "5"}]),
            ],
        )
        assert extract_filament_requirements(f, plate_id=1)[0]["type"] == "PLA"
        assert extract_filament_requirements(f, plate_id=2)[0]["type"] == "PETG"

    def test_no_plate_id_walks_flat_filaments(self, tmp_path: Path):
        """When the slice_info.config has no plate wrapper (some older
        Studio versions), we still pick up flat ``./filament`` children."""
        f = tmp_path / "flat.3mf"
        _make_3mf(
            f,
            flat_filaments=[{"id": "1", "type": "PLA", "color": "#FFF", "used_g": "5"}],
        )
        out = extract_filament_requirements(f, plate_id=None)
        assert len(out) == 1
        assert out[0]["type"] == "PLA"

    def test_no_plate_id_collects_from_all_plates(self, tmp_path: Path):
        """Modern BambuStudio wraps filaments inside <plate> elements.  When
        plate_id=None, every plate's filaments must be returned (deduplicated)."""
        f = tmp_path / "multi.3mf"
        _make_3mf(
            f,
            plates=[
                (1, [{"id": "1", "type": "PLA", "color": "#FFFFFF", "used_g": "5"}]),
                (2, [{"id": "2", "type": "PETG", "color": "#000000", "used_g": "3"}]),
            ],
        )
        out = extract_filament_requirements(f, plate_id=None)
        assert len(out) == 2
        slot_ids = [r["slot_id"] for r in out]
        assert 1 in slot_ids
        assert 2 in slot_ids

    def test_no_plate_id_deduplicates_shared_slots(self, tmp_path: Path):
        """Same slot_id on multiple plates keeps only the entry with the
        highest used_grams (the plate that actually consumes more)."""
        f = tmp_path / "shared.3mf"
        _make_3mf(
            f,
            plates=[
                (1, [{"id": "1", "type": "PLA", "color": "#FFFFFF", "used_g": "5"}]),
                (2, [{"id": "1", "type": "PLA", "color": "#FFFFFF", "used_g": "8"}]),
            ],
        )
        out = extract_filament_requirements(f, plate_id=None)
        assert len(out) == 1
        assert out[0]["slot_id"] == 1
        assert out[0]["used_grams"] == 8.0

    def test_no_plate_id_single_plate_modern_format(self, tmp_path: Path):
        """Single-plate 3MF using modern <plate> wrapping is parsed correctly
        when plate_id=None — this is the common queue scenario where no specific
        plate is targeted."""
        f = tmp_path / "single.3mf"
        _make_3mf(
            f,
            plates=[(1, [{"id": "1", "type": "PLA", "color": "#CBC6B8", "used_g": "0.12"}])],
        )
        out = extract_filament_requirements(f, plate_id=None)
        assert len(out) == 1
        assert out[0]["slot_id"] == 1
        assert out[0]["type"] == "PLA"
        assert out[0]["color"] == "#CBC6B8"

    def test_returns_empty_list_for_unparseable_file(self, tmp_path: Path):
        f = tmp_path / "bad.3mf"
        f.write_bytes(b"not a zip")
        assert extract_filament_requirements(f, plate_id=1) == []

    def test_returns_empty_list_for_missing_file(self, tmp_path: Path):
        assert extract_filament_requirements(tmp_path / "nope.3mf", plate_id=1) == []

    def test_returns_empty_list_when_slice_info_missing(self, tmp_path: Path):
        """3MF without `Metadata/slice_info.config` (e.g. a model-only
        export) must degrade gracefully."""
        f = tmp_path / "no-config.3mf"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr("3D/3dmodel.model", "<model/>")
        assert extract_filament_requirements(f, plate_id=1) == []

    def test_reads_per_tool_weights_from_raw_orca_gcode(self, tmp_path: Path):
        """Standalone Orca G-code (not a 3MF) keeps colours and `; filament used [g]`
        in the footer stats block. Edit Queue Item reads this path."""
        f = tmp_path / "gta-cake-topper_PETG_38.2g_1h18m.gcode"
        f.write_text(
            "; HEADER_BLOCK_START\n; generated by OrcaSlicer 2.5.3\n; HEADER_BLOCK_END\n"
            "G28\n"
            "; filament_colour = #26A69A;#D1C737;#FF1D1D;#292DB2\n"
            "; filament_type = PETG;PETG;PETG;PETG\n"
            "; filament used [g] = 23.28, 4.54, 10.39, 0.00\n"
            "; total filament used [g] = 38.21\n"
        )
        out = extract_filament_requirements(f, plate_id=None)
        assert [(r["slot_id"], r["used_grams"], r["color"], r["type"]) for r in out] == [
            (1, 23.28, "#26A69A", "PETG"),
            (2, 4.54, "#D1C737", "PETG"),
            (3, 10.39, "#FF1D1D", "PETG"),
        ]

    def test_reads_per_tool_weights_from_gcode_footer_past_header_window(self, tmp_path: Path):
        f = tmp_path / "big.gcode"
        footer = (
            "; filament_colour = #26A69A;#D1C737;#FF1D1D;#292DB2\n"
            "; filament_type = PETG;PETG;PETG;PETG\n"
            "; filament used [g] = 23.28, 4.54, 10.39, 0.00\n"
            "; total filament used [g] = 38.21\n"
        )
        f.write_bytes(b"; HEADER_BLOCK_START\nG28\n" + b"G1 X0\n" * 90_000 + footer.encode())
        out = extract_filament_requirements(f, plate_id=None)
        assert [(r["slot_id"], r["used_grams"]) for r in out] == [(1, 23.28), (2, 4.54), (3, 10.39)]
        assert [r["color"] for r in out] == ["#26A69A", "#D1C737", "#FF1D1D"]

    def test_results_are_sorted_by_slot_id(self, tmp_path: Path):
        f = tmp_path / "unordered.3mf"
        _make_3mf(
            f,
            plates=[
                (
                    1,
                    [
                        {"id": "3", "type": "PLA", "color": "#FFF", "used_g": "1"},
                        {"id": "1", "type": "PLA", "color": "#000", "used_g": "1"},
                        {"id": "2", "type": "PLA", "color": "#F00", "used_g": "1"},
                    ],
                )
            ],
        )
        out = extract_filament_requirements(f, plate_id=1)
        assert [r["slot_id"] for r in out] == [1, 2, 3]
