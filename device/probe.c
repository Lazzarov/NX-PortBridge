#include "common.h"
#include "portbridge.h"

int main(void) {
    if (!pb_run_dir()) return 2;
    u64 start=stamp(), seen=0;
    unsigned frame=0;
    puts("NX-PortBridge: foreground entered");
    while (appletMainLoop() && !pb_should_stop() && frame<240) {
        seen |= pb_buttons(frame++,0);
        svcSleepThread(16666667);
    }
    pb_metric("iterations",frame);
    pb_metric("elapsed_probe_ms",stamp()-start);
    pb_metric("buttons_seen",seen);
    puts("NX-PortBridge: returning to launcher");
    return (seen & HidNpadButton_A) ? 0 : 3;
}
