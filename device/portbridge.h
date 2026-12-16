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
