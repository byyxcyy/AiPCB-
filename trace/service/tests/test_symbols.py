"""符号引脚表（v0.15）：`.elibu` 解析、指纹、与芯片库比对。"""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from tracelab.chips import LdoTable, pin_fingerprint
from tracelab.symbols import (
    SymbolError, compare_with_record, fingerprint_pairs, parse_elibu,
    pin_table_fingerprint, read_archive,
)


def _elibu(client: str = "c1", version: int = 1, pins: list[tuple[str, str]] | None = None) -> str:
    pins = pins or [("1", "OUT"), ("2", "FB/SNS"), ("3", "GND"),
                    ("4", "EN"), ("5", "GND"), ("6", "IN"), ("7", "EP")]
    lines = [
        f'{{"type":"DOCHEAD","id":"d1"}}||{{"docType":"SYMBOL","client":"{client}","updateTime":{version}}}',
        '{"type":"META","id":"META"}||{"title":"TESTLDO"}',
        '{"type":"CANVAS","id":"CANVAS"}||{"originX":0,"originY":0}',
    ]
    for i, (number, name) in enumerate(pins, start=1):
        pid = f"p{i}"
        lines += [
            f'{{"type":"PIN","id":"{pid}"}}||{{"x":-45,"y":{i},"rotation":0}}',
            f'{{"type":"ATTR","id":"a{i}n"}}||{{"parentId":"{pid}","key":"Pin Name","value":"{name}"}}',
            f'{{"type":"ATTR","id":"a{i}k"}}||{{"parentId":"{pid}","key":"Pin Number","value":"{number}"}}',
        ]
    lines.append('{"type":"UNKNOWN","id":"u1"}||{"anything":1}')
    return "\n".join(lines) + "\n"


class TestElibuParse(unittest.TestCase):
    def test_parses_pins_with_trailing_pipe(self):
        parsed = parse_elibu(_elibu())
        self.assertEqual(parsed["title"], "TESTLDO")
        self.assertEqual([p["number"] for p in parsed["pins"]],
                         ["1", "2", "3", "4", "5", "6", "7"])
        self.assertEqual(parsed["pins"][1]["name"], "FB/SNS")
        self.assertEqual(parsed["pins"][0]["x"], -45)

    def test_duplicate_number_is_rejected(self):
        with self.assertRaises(SymbolError) as ctx:
            parse_elibu(_elibu(pins=[("1", "OUT"), ("1", "IN")]))
        self.assertIn("重复脚号", str(ctx.exception))

    def test_missing_pin_number_is_rejected(self):
        text = _elibu().replace('"key":"Pin Number","value":"3"',
                                '"key":"Other","value":"3"')
        with self.assertRaises(SymbolError) as ctx:
            parse_elibu(text)
        self.assertIn("Pin Number", str(ctx.exception))

    def test_malformed_record_is_rejected_not_skipped(self):
        text = _elibu() + '{"type":"PIN","id":"p99"}||not-json|\n'
        with self.assertRaises(SymbolError):
            parse_elibu(text)

    def test_no_pins_is_rejected(self):
        with self.assertRaises(SymbolError) as ctx:
            parse_elibu('{"type":"META","id":"META"}||{"title":"X"}')
        self.assertIn("PIN", str(ctx.exception))


class TestFingerprint(unittest.TestCase):
    def test_export_noise_does_not_change_fingerprint(self):
        a = parse_elibu(_elibu(client="c1", version=100))
        b = parse_elibu(_elibu(client="c2", version=200))
        self.assertEqual(pin_table_fingerprint(a["pins"]),
                         pin_table_fingerprint(b["pins"]))

    def test_renamed_pin_changes_fingerprint(self):
        a = parse_elibu(_elibu())
        b = parse_elibu(_elibu(pins=[("1", "OUT"), ("2", "FB"), ("3", "GND"),
                                     ("4", "EN"), ("5", "GND"), ("6", "IN"),
                                     ("7", "EP")]))
        self.assertNotEqual(pin_table_fingerprint(a["pins"]),
                            pin_table_fingerprint(b["pins"]))

    def test_chips_fingerprint_agrees_with_symbol_table(self):
        # chips 的口径（角色→脚号 + 名字）与符号表口径必须是同一个哈希
        chip = LdoTable().require("C2867572")
        archive = read_archive(_write_zip(_elibu()))
        self.assertEqual(pin_table_fingerprint(archive["pins"]),
                         pin_fingerprint(chip.pins, chip.pin_names))


def _write_zip(text: str, members: int = 1) -> Path:
    tmp = tempfile.NamedTemporaryFile(suffix=".elibz2", delete=False)
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w") as zf:
        for i in range(members):
            zf.writestr(f"ProLib_pc_2026-12-11_{i}.elibu", text)
    return Path(tmp.name)


class TestArchive(unittest.TestCase):
    def test_reads_single_member(self):
        parsed = read_archive(_write_zip(_elibu()))
        self.assertEqual(len(parsed["pins"]), 7)
        self.assertEqual(len(parsed["sourceSha256"]), 64)

    def test_multiple_members_are_rejected(self):
        with self.assertRaises(SymbolError) as ctx:
            read_archive(_write_zip(_elibu(), members=2))
        self.assertIn("恰好 1 个", str(ctx.exception))

    def test_non_zip_is_rejected(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".elibz2", delete=False)
        tmp.write(b"not a zip")
        tmp.close()
        with self.assertRaises(SymbolError):
            read_archive(Path(tmp.name))


class TestCompareWithRecord(unittest.TestCase):
    def _record(self):
        return {
            "symbolUuid": "sym-1", "pinCount": 7,
            "pins": {"vin": ["6"], "vout": ["1"], "gnd": ["3", "5"],
                     "en": ["4"], "sns": ["2"], "ep": ["7"]},
            "pin_names": {"1": "OUT", "2": "FB/SNS", "3": "GND", "4": "EN",
                          "5": "GND", "6": "IN", "7": "EP"},
            "pinSource": {"pinFingerprint": pin_table_fingerprint(
                parse_elibu(_elibu())["pins"])},
        }

    def _fetched(self, **over):
        parsed = parse_elibu(_elibu())
        return {"symbolUuid": "sym-1", "pins": parsed["pins"], **over}

    def test_matching_table_has_no_problems(self):
        self.assertEqual(compare_with_record(self._fetched(), self._record()), [])

    def test_changed_symbol_uuid_is_reported(self):
        problems = compare_with_record(self._fetched(symbolUuid="sym-2"), self._record())
        self.assertTrue(any("symbolUuid" in p for p in problems))

    def test_changed_name_is_reported(self):
        parsed = parse_elibu(_elibu(pins=[("1", "VOUT2"), ("2", "FB/SNS"),
                                         ("3", "GND"), ("4", "EN"), ("5", "GND"),
                                         ("6", "IN"), ("7", "EP")]))
        problems = compare_with_record(
            {"symbolUuid": "sym-1", "pins": parsed["pins"]}, self._record())
        self.assertTrue(any("1 脚名字变了" in p for p in problems))

    def test_missing_ep_is_reported(self):
        parsed = parse_elibu(_elibu(pins=[("1", "OUT"), ("2", "FB/SNS"),
                                         ("3", "GND"), ("4", "EN"), ("5", "GND"),
                                         ("6", "IN")]))
        problems = compare_with_record(
            {"symbolUuid": "sym-1", "pins": parsed["pins"]}, self._record())
        self.assertTrue(any("脚号集合" in p for p in problems))
        self.assertTrue(any("脚数" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
