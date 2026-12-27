# SPDX-License-Identifier: GPL-2.0-only
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))
from test_efi_pair import sample
import device_install as inst

DAILY = """[[entry]]
id = "d31"
type = "xnu"
path = "Payloads/kernel-d31.macho"
"""
TEST = """[[entry]]
id = "audio"
type = "efi"
title = "Audio"
path = "Payloads/AdspTrial.efi"
args = "gkh=8"
"""
MENU = '[boot]\ndefault = "audio"\n' + TEST + DAILY


class AudioTrial(unittest.TestCase):
    def test_export_menu(self):
        sys.path.insert(0,str(ROOT/"tools"))
        from esp_export import speaker_menu
        from nvme_esp_tool import _menu_paths
        source=('[boot]\ndefault = "d31"\n'+DAILY+'args = "gkh=8 gpu-addon=1 gk-vfw=1 gk-vt=1"\n').encode()
        menu=speaker_menu(source)
        self.assertNotIn(b"gk-mic=",menu)
        self.assertEqual(speaker_menu(source,microphone=True),menu.replace(b"gk-spk=1",b"gk-spk=1 gk-mic=1"))
        with self.assertRaises((ValueError,SystemExit)):
            speaker_menu(source.replace(b"gkh=8",b"gk-mic=1"),microphone=True)
        with self.assertRaises((ValueError,SystemExit)):
            speaker_menu(source.replace(b"gkh=8",b"x=" + b"a"*903),microphone=True)
        paths=_menu_paths(menu)
        self.assertIn("EFI/UniXNU/Payloads/AdspTrial.efi",paths)
        self.assertEqual(len(paths),6)
        self.assertTrue(all("rw2" in name for name in paths if ".macho" in name))
        for altered in (menu.replace(b"gk-spk=1",b"gk-spk=0"),
                        menu.replace(b"gk-vfw=1",b"gk-adsp-pre=0"),
                        menu.replace(b"AdspTrial",b"OtherApp")):
            with self.assertRaises(ValueError):
                _menu_paths(altered)
        with self.assertRaises((ValueError,SystemExit)):
            speaker_menu(source.replace(b"gkh=8",b"gaokun-usb-store=2"))

    def test_complete_slot_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            image=Path(tmp)/"AdspTrial.efi"
            image.write_bytes(sample(10))
            cfg=Path(tmp)/"unixnu.toml"
            cfg.write_text(MENU.replace("d31","rw5"))
            names=("",".adt",".trustcache",".gpuaddon",".vroot")
            old={f"EFI/UniXNU/Payloads/kernel-rw5.macho{suffix}":"d"*64 for suffix in names}
            new={**old,**{k.replace("rw5","rw2"):"e"*64 for k in old},inst.ADSP_TRIAL:inst.digest(image)}
            delta=list(new.keys()-old.keys())
            inst.check_adsp_trial(image,old,new,{inst.MENU:cfg},[],delta)
            bad=dict(new)
            bad.pop("EFI/UniXNU/Payloads/kernel-rw2.macho.adt")
            with self.assertRaises(ValueError):
                inst.check_adsp_trial(image,old,bad,{inst.MENU:cfg},[],list(bad.keys()-old.keys()))
            cfg.write_text('[boot]\ndefault = "rw5"\n'+DAILY.replace("d31","rw5"))
            inst.check_adsp_trial(image,new,old,{inst.MENU:cfg},delta,[])

    def test_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)/"AdspTrial.efi"
            menu = Path(tmp)/"unixnu.toml"
            app.write_bytes(sample(10))
            keep = {f"EFI/UniXNU/Payloads/kernel-{name}.macho{suffix}": "a"*64
                    for name in ("d31", "rw2")
                    for suffix in ("", ".adt", ".vroot", ".gpuaddon", ".trustcache")}
            both = {**keep, inst.ADSP_TRIAL: inst.digest(app)}

            def plan(text, adding=True, table=both):
                menu.write_text(text)
                args = (keep, table, [], [inst.ADSP_TRIAL]) if adding else (table, keep, [inst.ADSP_TRIAL], [])
                inst.check_adsp_trial(app, args[0], args[1], {inst.MENU:menu}, *args[2:])

            plan(MENU)
            plan('[boot]\ndefault = "d31"\n'+DAILY, False)
            for bad in (MENU.replace(DAILY, ""), MENU+DAILY, MENU.replace('type = "efi"', 'type = "xnu"'),
                        MENU.replace("gkh=8", "gk-adsp-pre=0"), MENU.replace("AdspTrial.efi", "DarwinBoot.efi"),
                        MENU.replace("gkh=8", "gaokun-bt-probe=1")):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    plan(bad)
            with self.assertRaises(ValueError):
                plan(MENU, False)
            with self.assertRaises(ValueError):
                plan(MENU, table={**both,next(iter(keep)): "b"*64})
            with self.assertRaises(ValueError):
                plan(MENU, table={**both,"EFI/other": "b"*64})
            app.write_bytes(sample(11))
            with self.assertRaises(ValueError):
                plan(MENU, table={**both,inst.ADSP_TRIAL: inst.digest(app)})


if __name__ == "__main__":
    unittest.main()
