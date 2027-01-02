// SPDX-License-Identifier: BSD-2-Clause-Patent
// Read-only O(1) BSD sysctl export (`hw.gaokun.telemetry`) for Gaokun3 measured telemetry.
// Kept separate from GaokunBacklightSysctl.c and compiled against BSD sysctl headers.
#include <sys/types.h>
#include <sys/sysctl.h>
#include <sys/errno.h>
#include <libkern/libkern.h>

extern int gaokun_telemetry_read(char *text, size_t capacity);

// Pull this object out of libGaokunEntry alongside GaokunAppleSmc.
int gaokun_telemetry_sysctl_anchor(void);
int gaokun_telemetry_sysctl_anchor(void) { return 0; }

// Never return EAGAIN inside sysctl (XNU retries EAGAIN indefinitely).
static int gaokun_snapshot_out(struct sysctl_req *req, char *text, size_t capacity, int n) {
    if (n <= 0) return EBUSY;
    if ((size_t)n > capacity) return EOVERFLOW;
    return SYSCTL_OUT(req, text, (size_t)n);
}

SYSCTL_NODE(_hw, OID_AUTO, gaokun, CTLFLAG_RD | CTLFLAG_LOCKED, NULL,
            "Gaokun3 platform telemetry");

static int gaokun_telemetry_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
    if (req->newptr) return EPERM;
    char text[512]; // Sized above worst-case integer widths in formatTelemetrySnapshot + NUL.
    int n = gaokun_telemetry_read(text, sizeof(text));
    return gaokun_snapshot_out(req, text, sizeof(text), n);
}
SYSCTL_PROC(_hw_gaokun, OID_AUTO, telemetry, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
            NULL, 0, gaokun_telemetry_sysctl, "A",
            "SC8280XP/Gaokun3 O(1) measured thermal, EC and SMC telemetry snapshot");

extern void gaokun_isa_snapshot(uint64_t out[6]);
extern int gaokun_epss_read(char *text, size_t capacity);

static int gaokun_isa_stats_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
    if (req->newptr) return EPERM;
    uint64_t c[6];
    char text[256];
    gaokun_isa_snapshot(c);
    int n = snprintf(text, sizeof(text),
        "fj0=%llu fj1=%llu frint0=%llu frint1=%llu fcma0=%llu fcma1=%llu",
        (unsigned long long)c[0], (unsigned long long)c[1],
        (unsigned long long)c[2], (unsigned long long)c[3],
        (unsigned long long)c[4], (unsigned long long)c[5]);
    if (n < 0 || (size_t)n >= sizeof(text)) return EOVERFLOW;
    return gaokun_snapshot_out(req, text, sizeof(text), n + 1);
}
SYSCTL_PROC(_kern, OID_AUTO, gaokun_isa_stats, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
            NULL, 0, gaokun_isa_stats_sysctl, "A",
            "Completed FJCVTZS, FRINTTS and FCMA emulations since boot by exception level");

static int gaokun_epss_sysctl SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
    if (req->newptr) return EPERM;
    char text[160];
    int n = gaokun_epss_read(text, sizeof(text));
    return gaokun_snapshot_out(req, text, sizeof(text), n);
}
SYSCTL_PROC(_kern, OID_AUTO, gaokun_epss, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
            NULL, 0, gaokun_epss_sysctl, "A",
            "Cached E/P EPSS observations and E/P/L3 requests in kHz, age in ms");
