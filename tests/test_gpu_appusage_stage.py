#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Dry-run desktop_gpu.core() staging to verify all S1-a AppUsage hooks apply cleanly."""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/_lib"))


class TestGpuAppUsageStage(unittest.TestCase):
    def test_desktop_gpu_core_stages_appusage_hooks(self):
        src650 = ROOT / ".build/src/Adreno650"
        src740 = ROOT / ".build/src/Adreno740"
        if not (src650 / "NativeAdrenoPublish.cpp").is_file() or not (src740 / "NativeAdrenoVm.cpp").is_file():
            self.skipTest("pinned Adreno650/Adreno740 source cache not present")
        import desktop_gpu

        with tempfile.TemporaryDirectory() as tmp:
            ring = Path(tmp)
            # desktop_gpu.core() instruments NativeAdrenoRing.cpp already copied by kernel_board.py.
            shutil.copyfile(src740 / "NativeAdrenoRing.cpp", ring / "NativeAdrenoRing.cpp")
            shutil.copyfile(src740 / "NativeAdrenoRing.h", ring / "NativeAdrenoRing.h")
            with mock.patch.dict(os.environ, {"GK3_BUILD_KIND": "stable"}, clear=False):
                outs = desktop_gpu.core(ring)
            self.assertTrue(any(p.name == "NativeAdrenoPublish.cpp" for p in outs))

            pub = (ring / "NativeAdrenoPublish.cpp").read_text()
            sub_h = (ring / "NativeAdrenoSubmit.h").read_text()
            sub_c = (ring / "NativeAdrenoSubmit.cpp").read_text()
            uc_h = (ring / "NativeAdrenoUserClient.h").read_text()
            uc_c = (ring / "NativeAdrenoUserClient.cpp").read_text()

            self.assertIn("#include <libkern/c++/OSSerialize.h>", pub)
            self.assertIn('setProperty("IOUserClientCreator",creator)', pub)
            self.assertIn('setProperty("AppUsage",ser)', pub)
            self.assertIn("gAppUsagePool.acquire(", pub)
            self.assertIn("LedgerPool::readSnapshot(", pub)
            self.assertIn("OSSerializer::forTarget(accountingSlot_,&serializeClientAppUsage", pub)
            self.assertIn("ownerTask_ && current_task()==ownerTask_", pub)
            self.assertIn("ml_gpu_stat_update(deltaNs)", pub)
            self.assertIn('removeProperty("AppUsage")', pub)
            self.assertEqual(pub.count('removeProperty("AppUsage")'), 2)
            self.assertIn('if(!status){removeProperty("AppUsage");if(accountingSlot_)gAppUsagePool.markClosing(accountingSlot_,accountingGen_);terminate();}', pub)
            self.assertIn("__atomic_load_n(&state,__ATOMIC_RELAXED)", pub)
            self.assertIn("detachAccounting(accountingSlot_,accountingGen_)", pub)
            self.assertIn("gk-gpustat", pub)

            self.assertIn("gaokun::appusage::RingTimeline timeline_{};", sub_h)
            self.assertIn("timeline_.retireSlot(job.accounting,job.accounting_gen,job.submit_ns,nowNs,irqNs);", sub_c)
            self.assertIn("gaokun_flush_last_ticks", sub_c)
            self.assertIn("attachAccounting(gaokun::appusage::ClientSlot *acct,uint64_t gen)", uc_h)
            self.assertIn("accounting_->ledger.setQueueCount(activeQueueCount())", uc_c)


if __name__ == "__main__":
    unittest.main()
