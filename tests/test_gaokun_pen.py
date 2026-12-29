"""Unit tests for the Gaokun3 M-Pencil (HX83121A slave + HPP3 integer solver + HID wiring)."""
from pathlib import Path
import subprocess, tempfile

root = Path(__file__).resolve().parents[1]
native = root / "board/gaokun3/native"

touch_src = (native / "GaokunTouch.cpp").read_text()
hid_src = (native / "GaokunBoardHid.cpp").read_text()
pen_src = (native / "GaokunPen.inc").read_text()
abi_src = (root / "tools/_lib/device_abi.py").read_text()

# Static wiring invariants
assert '#include "GaokunPen.inc"' in touch_src
assert "ego_pen::start();" in touch_src
assert "ego_pen::palmActive()" in touch_src
assert "gaokun_pen_report(pkt,n);" in hid_src
assert "gaokun_pen_disconnected();" in hid_src
assert 'verify_hid(hid, prior, "__ZTV9GaokunPen")' in abi_src
assert "gaokun_pen_stream" in pen_src
assert "gaokun_pen_frame" in pen_src and "gaokun_pen_diag" in pen_src and "gaokun_pen_ctrl" in pen_src
assert "kTlmmSpan = 0x60000" in pen_src
assert "gaokun_ec_is_lid_closed()" in pen_src
assert "kGaokunPriHidPoll" in pen_src

# Host C++ verification of protocol, 4-slot pressure decode, and pure-integer HPP3 solver
test_cpp = r"""
#include "GaokunPenProtocol.h"
#include "GaokunPenSolver.h"
#include <cassert>
#include <cstdio>
#include <cstring>

static void put16(uint8_t *p, int16_t v) {
    uint16_t u = static_cast<uint16_t>(v);
    p[0] = uint8_t(u & 0xffu);
    p[1] = uint8_t(u >> 8);
}

int main() {
    using namespace ego_pen;
    using namespace ego_pen::solver;

    // 1. Struct layout invariants
    static_assert(sizeof(Snapshot) == 384);
    static_assert(FrameBytes == 336);

    // 2. Frame header validation (5a a5 + non-zero payload, no fake checksum)
    uint8_t frame[FrameBytes] = {};
    assert(!frameValid(frame, sizeof(frame)));
    frame[0] = 0x5a; frame[1] = 0xa5;
    assert(!frameValid(frame, sizeof(frame))); // all-zero payload rejected
    frame[2] = 0x12; frame[3] = 0x34;          // arbitrary IC counter/header bytes
    frame[4] = 20; frame[6] = 30;
    put16(frame + 8 + 40 * 2, 1200);           // center of 9x9 TX1 grid
    assert(frameValid(frame, sizeof(frame)));
    assert(!frameValid(frame, FrameBytes - 1));

    // 3. 4-slot USB IF#0 pressure decode (0x55 report, 11 bytes)
    uint8_t rep[11] = {0x55, 0x00, 0x00, 0x64, 0x00, 0x64, 0x00, 0xc8, 0x00, 0xc8, 0x00};
    uint16_t slots[4] = {};
    assert(decodePressure4(0x55, rep, sizeof(rep), slots));
    assert(slots[0] == 100 && slots[1] == 100 && slots[2] == 200 && slots[3] == 200);
    assert(!decodePressure4(0x55, rep, 10, slots));
    assert(!decodePressure4(0x54, rep, sizeof(rep), slots));
    unsigned latest = 0;
    assert(decodePressure(0x55, rep, sizeof(rep), latest) && latest == 200);
    uint8_t repHi[11] = {0x55, 0, 0, 0xff, 0x1f, 0xff, 0x1f, 0xff, 0x2f, 0xff, 0x2f};
    assert(decodePressure4(0x55, repHi, sizeof(repHi), slots));
    assert(slots[0] == 0x1fff && slots[3] == 0x2fff);
    for (int i = 0; i < 4; ++i) assert(mapPressure(slots[i]) == 4095);

    // 4. Pure-integer HPP3 local region solver (9x9 TX1 grid centered at (4,4))
    int grid[81] = {};
    grid[4 * 9 + 4] = 1500;
    grid[4 * 9 + 3] = 600;
    grid[4 * 9 + 5] = 750;
    grid[3 * 9 + 4] = 500;
    grid[5 * 9 + 4] = 800;
    int col = 0, row = 0;
    solveLocalRegion(grid, 20, 30, col, row, 1);
    assert(col > 3 * kUnit && col < 6 * kUnit);
    assert(row > 3 * kUnit && row < 6 * kUnit);

    // 5. Pressure LUT monotonicity & bounds
    int prevP = 0;
    for (int p = 0; p <= 4095; p += 17) {
        int mp = mapPressure(p);
        assert(mp >= prevP && mp <= 4095);
        prevP = mp;
    }
    assert(mapPressure(0) == 0 && mapPressure(4095) == 4095);

    // 6. Tilt solver & integer asin LUT bounds (-90..90 deg)
    assert(tiltDeg(0, kTiltLenCols) == 0);
    assert(tiltDeg(kTiltLenCols, kTiltLenCols) == 90);
    assert(tiltDeg(-kTiltLenCols, kTiltLenCols) == -90);
    TiltState ts{};
    for (int i = 0; i < 6; ++i) {
        ts.update(30 * kUnit, 20 * kUnit, 30 * kUnit - 400, 20 * kUnit + 300, 1500, 1200, 800);
        assert(ts.outC >= -90 && ts.outC <= 90 && ts.outR >= -90 && ts.outR <= 90);
    }

    // 7. Stale & smooth filters
    StaleFilter sf{};
    assert(!sf.check(grid, 20, 30));
    assert(sf.check(grid, 20, 30)); // identical second frame flagged stale
    SmoothFilter sm{};
    int sx = 10000, sy = 8000;
    sm.apply(sx, sy, true);
    assert(sx == 10000 && sy == 8000);
    int nx = 10100, ny = 8100;
    sm.apply(nx, ny, false);
    assert(nx > 10000 && nx <= 10100 && ny > 8000 && ny <= 8100);

    puts("PASS GaokunPen protocol, 4-slot pressure, HPP3 integer solver, tilt & filters");
    return 0;
}
"""

with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / "test_pen.cpp"
    exe = src.with_suffix(".exe")
    src.write_text(test_cpp)
    subprocess.run(
        ["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(native), str(src), "-o", str(exe)],
        check=True,
    )
    subprocess.run([str(exe)], check=True)
