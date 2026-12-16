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
uint64_t pb_buttons(uint32_t frame, uint64_t physical);
/* Call after pb_buttons and rendering. Capture this frame if the host asked for it. */
bool pb_frame_requested(void);
void pb_metric(const char *name, double value);
bool pb_capture_rgba(const void *rgba, unsigned width, unsigned height, unsigned pitch);
#ifdef __cplusplus
}
#endif
