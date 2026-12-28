// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../board/gaokun3/osk/OskPolicy.h"
#include <cassert>

int main() {
    assert(gaokun_osk_boot("cpus=8 gaokun-osk=1 gaokun-osk-lock=1"));
    assert(!gaokun_osk_boot("gaokun-osk=1 gaokun-osk=0"));
    assert(!erhai_osk_is_external_keyboard(false, 0x12d1, 0x10b8, "USB", 1, 6));
    assert(erhai_osk_is_external_keyboard(false, 1, 2, "Bluetooth", 1, 6));
    ErhaiOskPolicy policy{};
    assert(erhai_osk_evaluate(&policy, false, 0, false, false).action == ERHAI_OSK_SHOW);
    assert(erhai_osk_evaluate(&policy, true, 0, true, false).action == ERHAI_OSK_HIDE);
    assert(erhai_osk_evaluate(&policy, false, 0, false, true).action == ERHAI_OSK_NONE);
    GaokunOskLock lock{};
    gaokun_osk_transition(&lock, true);
    auto recover = [&] { return gaokun_osk_recover(&lock, 1, false, true, false, GK_PANEL_MISSING); };
    assert(recover());
    gaokun_osk_transition(&lock, true);
    assert(!recover());
    gaokun_osk_transition(&lock, false);
    gaokun_osk_transition(&lock, true);
    assert(!recover());
    assert(gaokun_osk_recover(&lock, 3, false, true, false, GK_PANEL_MISSING));
}
