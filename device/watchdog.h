#pragma once
#include <stdint.h>
#include <stdbool.h>

// Once a frame loop starts, require useful progress. Suspend deadlines on
// HOME, explicit pauses and scheduling gaps such as suspend/resume.
typedef struct {
    uint64_t checked_ms;
    uint64_t grace_ms;
    bool armed;
} PbWatchdog;

static inline bool pb_stalled(PbWatchdog *w, uint64_t now, uint64_t progress,
                              uint64_t timeout, bool focused, bool paused) {
    if (!w->checked_ms || now<w->checked_ms || now-w->checked_ms>3000 ||
        !focused || paused || !progress) {
        w->grace_ms=now;
        w->armed=false;
    } else if (!w->armed) {
        w->grace_ms=now;
        w->armed=true;
    }
    w->checked_ms=now;
    uint64_t since=progress>w->grace_ms ? progress : w->grace_ms;
    return w->armed && timeout && now>=since && now-since>=timeout;
}
