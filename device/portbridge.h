#pragma once
#include <stdbool.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Link libportbridge.a with -Wl,--wrap=main. Safe no-ops outside a test. */
const char *pb_run_dir(void);
const char *pb_data_dir(void);
bool pb_should_stop(void);
/* Mark progress during long loads and explicitly suspend monitoring for pause screens. */
void pb_progress(void);
void pb_pause_watchdog(bool paused);
/* Optional nonblocking notification from the SDK thread. Only signal the game loop here. */
void pb_set_stop_callback(void (*callback)(void));
/* Log an open failure from a port's asset layer, preserving errno. */
void pb_file_error(const char *relative_path, int error);
/* Use measured busy time from your renderer. No system-wide GPU estimate is inferred. */
void pb_gpu_time(uint64_t busy_ns, uint64_t interval_ns);
/* Call once per frame with fresh physical state. Sticks +/-32767, Y up.
 * Single contact at x=0..1279, y=0..719, origin top left. */
typedef struct {
    uint64_t buttons;
    int32_t lx, ly, rx, ry, touching, x, y;
} PbInput;
void pb_input(uint32_t frame, PbInput *state);
void pb_presented(void);
void pb_stage(const char *label);
void pb_log(const char *line);
/* Call from a normal error/catch path, never from a signal handler. */
void pb_failure(const char *description, const char *stack);
uint64_t pb_buttons(uint32_t frame, uint64_t physical);
/* Call after pb_buttons and rendering. Capture this frame if the host asked for it. */
bool pb_frame_requested(void);
void pb_metric(const char *name, double value);
bool pb_capture_rgba(const void *rgba, unsigned width, unsigned height, unsigned pitch);
#ifdef __cplusplus
}
#endif
