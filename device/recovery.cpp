// Harmless test fixture. It never corrupts memory or terminates the host OS.
#include "common.h"
#include "portbridge.h"
#include <stdexcept>
#include <cstdlib>

static __attribute__((noinline)) void fail_test() {
    throw std::runtime_error("PortBridge test exception");
}
static unsigned wakes;
static void wake_game() { __atomic_add_fetch(&wakes,1,__ATOMIC_RELEASE); }

int main(int argc,char **argv) {
    if (!pb_run_dir() || argc!=2) return 2;
    pb_stage("recovery_probe");
    pb_set_stop_callback(wake_game);
    pb_progress();
    if (!strcmp(argv[1],"exit")) std::exit(37);
    if (!strcmp(argv[1],"exception")) {
        char path[260];
        snprintf(path,sizeof path,"%sportbridge-missing-test-asset.bin",pb_data_dir());
        FILE *asset=fopen(path,"rb");
        if (asset) fclose(asset);
        static u32 sample[4]={0xff205099,0xff114422,0xff334466,0xff212121};
        pb_capture_rgba(sample,2,2,8);
        fail_test();
    }
    bool pause=!strcmp(argv[1],"pause");
    if (!pause && strcmp(argv[1],"stall")) return 2;
    pb_pause_watchdog(pause);
    u64 start=stamp();
    while (appletMainLoop() && stamp()-start<8500 && !__atomic_load_n(&wakes,__ATOMIC_ACQUIRE)) {
        svcSleepThread(50000000LL);
    }
    pb_pause_watchdog(false);
    pb_metric("notifications",__atomic_load_n(&wakes,__ATOMIC_ACQUIRE));
    if (pause) return pb_should_stop()?3:0;
    return pb_should_stop()?0:4;
}
