# SPDX-License-Identifier: GPL-2.0-only
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
sys.path.insert(0, str(ROOT / "tools"))

DAILY = """[[entry]]
id = "d31"
type = "xnu"
path = "Payloads/kernel-d31.macho"
"""


class AudioTrial(unittest.TestCase):
    def test_export_menu(self):
        from esp_export import speaker_menu, slpi_menu
        from nvme_esp_tool import _menu_paths
        source = ('[boot]\ndefault = "d31"\n' + DAILY + 'args = "gkh=8 gpu-addon=1 gk-vfw=1 gk-vt=1"\n').encode()
        menu = speaker_menu(source)
        self.assertIn(b"gk-spk=1 gk-mic=1", menu)
        self.assertEqual(speaker_menu(source, microphone=False), menu.replace(b"gk-spk=1 gk-mic=1", b"gk-spk=1"))
        self.assertEqual(speaker_menu(source, microphone=False, slpi=True), speaker_menu(source, microphone=False))
        with self.assertRaises((ValueError, SystemExit)):
            speaker_menu(source.replace(b"gkh=8", b"gk-mic=1"), microphone=True)
        with self.assertRaises((ValueError, SystemExit)):
            speaker_menu(source.replace(b"gkh=8", b"gk-slpi-pre=0"))
        with self.assertRaises((ValueError, SystemExit)):
            speaker_menu(source.replace(b"gkh=8", b"x=" + b"a" * 903), microphone=True)
        # Exact 935 B cap including EFI handoff: ADSP-only (+14 B) vs ADSP+SLPI (+28 B)
        base_ok = ('[boot]\ndefault = "d31"\n' + DAILY + f'args = "{"a"*912}"\n').encode()
        speaker_menu(base_ok, microphone=False)  # 912 + 9 (" gk-spk=1") + 14 (" gk-adsp-pre=0") = 935
        with self.assertRaises((ValueError, SystemExit)):
            speaker_menu(base_ok, microphone=False, slpi=True)  # 912 + 9 + 28 = 949 > 935
        both_ok = ('[boot]\ndefault = "d31"\n' + DAILY + f'args = "{"a"*898}"\n').encode()
        speaker_menu(both_ok, microphone=False, slpi=True)  # 898 + 9 + 28 = 935
        with self.assertRaises((ValueError, SystemExit)):
            speaker_menu(('[boot]\ndefault = "d31"\n' + DAILY + f'args = "{"a"*899}"\n').encode(), microphone=False, slpi=True)
        paths = _menu_paths(menu)
        self.assertIn("EFI/UniXNU/Payloads/AdspTrial.efi", paths)
        self.assertEqual(len(paths), 6)
        self.assertTrue(all("rw2" in name for name in paths if ".macho" in name))
        for altered in (menu.replace(b"gk-spk=1",b"gk-spk=0"),
                        menu.replace(b"gk-vfw=1",b"gk-adsp-pre=0"),
                        menu.replace(b"gk-vfw=1",b"gk-slpi-pre=0"),
                        menu.replace(b"AdspTrial",b"OtherApp")):
            with self.assertRaises(ValueError):
                _menu_paths(altered)
        with self.assertRaises((ValueError,SystemExit)):
            speaker_menu(source.replace(b"gkh=8",b"gaokun-usb-store=2"))

        # SLPI-only menu: 0 B added to unixnu.toml args, strict <= 935 B with +14 B handoff
        smenu = slpi_menu(source)
        self.assertNotIn(b"gk-spk=", smenu)
        self.assertNotIn(b"gk-adsp-pre=", smenu)
        self.assertNotIn(b"gk-slpi-pre=", smenu)
        spaths = _menu_paths(smenu)
        self.assertIn("EFI/UniXNU/Payloads/SlpiTrial.efi", spaths)
        self.assertEqual(len(spaths), 6)
        self.assertTrue(all("rw2" in name for name in spaths if ".macho" in name))
        slpi_menu(('[boot]\ndefault = "d31"\n'+DAILY+f'args = "{"a"*921}"\n').encode())  # 921 + 14 = 935
        with self.assertRaises((ValueError,SystemExit)):
            slpi_menu(('[boot]\ndefault = "d31"\n'+DAILY+f'args = "{"a"*922}"\n').encode())
        for bad_tok in (b"gk-slpi-pre=0", b"gk-adsp-pre=0", b"gk-spk=1", b"gk-mic=1", b"gaokun-usb-store=2"):
            with self.assertRaises((ValueError,SystemExit)):
                slpi_menu(source.replace(b"gkh=8", bad_tok))
        for altered in (smenu.replace(b"gk-vfw=1", b"gk-slpi-pre=0"),
                        smenu.replace(b"gk-vfw=1", b"gk-adsp-pre=0"),
                        smenu.replace(b"gk-vfw=1", b"gk-spk=1")):
            with self.assertRaises(ValueError):
                _menu_paths(altered)

    def test_slpi_lock_pin_and_verify(self):
        import tomllib
        from build_adsp_efi import SLPI_FW_BYTES, read_verified
        lock = tomllib.loads((ROOT / "pins/sources.lock.toml").read_text())
        slpi = lock["slpi"]["firmware"]
        self.assertEqual(slpi["sha256"], "9c1ce6f51fc51b624906966b2ca3865f51b8922df07c22262f831aa923c51cad")
        self.assertIn("qcslpi8280.mbn", slpi["source"])
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "qcslpi8280.mbn"
            with self.assertRaises(SystemExit):
                read_verified(bad, "slpi", SLPI_FW_BYTES, "SLPI", "--slpi-firmware qcslpi8280.mbn")
            bad.write_bytes(b"\x00" * 1024)
            with self.assertRaises(ValueError):
                read_verified(bad, "slpi", SLPI_FW_BYTES, "SLPI", "--slpi-firmware qcslpi8280.mbn")


if __name__ == "__main__":
    unittest.main()
