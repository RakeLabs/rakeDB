"""PII masking."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from rakedb.config import PiiConfig
from rakedb.engine import DuckDBEngine
from rakedb.engine.masked import export_masked
from rakedb.pii import PiiMasker, mask_value


def test_mask_value() -> None:
    assert mask_value("251711234567", keep_last=3) == "*********567"
    assert mask_value("636010123456789", keep_last=4) == "***********6789"
    assert mask_value("ab", keep_last=3) == "ab"


def test_masker_disabled_by_default() -> None:
    m = PiiMasker(PiiConfig(enabled=False))
    assert m.mask_scalar("e164", "251711234567") == "251711234567"


def test_masker_masks_msisdn_imsi_device() -> None:
    m = PiiMasker(PiiConfig(enabled=True, msisdn_keep_last=3, imsi_keep_last=3, device_keep_last=3))
    assert m.mask_scalar("e164", "251711234567").endswith("567")
    assert m.mask_scalar("msisdn", "251711234567").startswith("*")
    assert m.mask_scalar("imsi", "636010123456789").endswith("789")
    assert m.mask_scalar("imei", "490154203237518").endswith("518")
    assert m.mask_scalar("firstName", "Abebe") == "*****"


def test_mask_row_and_nested() -> None:
    m = PiiMasker(PiiConfig(enabled=True))
    _cols, rows = m.mask_table(["e164", "sub"], [["251711234567", {"imsi": "636010123456789"}]])
    assert rows[0][0] != "251711234567"


def test_masked_excel_export_handles_datetime_decimal_blob_and_nested(tmp_path: Path) -> None:
    out = tmp_path / "masked.xlsx"
    sql = (
        "SELECT TIMESTAMPTZ '2026-12-05 14:03:00+00' AS ts, DATE '2026-12-05' AS d, "
        "TIME '14:03:00' AS t, 12.34::DECIMAL(10,2) AS dec, '\\x41'::BLOB AS b, "
        "[1, 2] AS arr, '251711234567' AS e164"
    )
    masker = PiiMasker(PiiConfig(enabled=True))
    with DuckDBEngine() as engine:
        count = export_masked(engine, sql, out, "excel", masker)
    assert count == 1
    ws = load_workbook(out, read_only=True)["results"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][:5] == ("ts", "d", "t", "dec", "b")
    row = rows[1]
    assert row[0].startswith("2026-12-05")
    assert row[1] == "2026-12-05"
    assert row[2] == "14:03:00"
    assert row[3] == 12.34
    assert row[4] == "A"
    assert row[5] == "[1, 2]"
    assert row[6] != "251711234567"
