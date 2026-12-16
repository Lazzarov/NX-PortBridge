#pragma once
#include "portbridge.h"

/* SDL2/SDL3 engine-side adapter. Pass your game's mapped libnx button mask,
 * signed SDL axes (Y down), and the current normalized SDL finger position.
 * Use the returned copy for this tick only. Do not feed it back as physical input. */
typedef struct {
    uint64_t buttons;
    int16_t lx, ly, rx, ry;
    int touching;
    float x, y;
} PbSdlState;

static inline int32_t pb_sdl_y(int16_t y) { return y == -32768 ? 32767 : -(int32_t)y; }

static inline PbSdlState pb_sdl_sample(uint32_t frame,PbSdlState s) {
    if (!pb_run_dir()) return s;
    PbInput p = {s.buttons,s.lx,pb_sdl_y(s.ly),s.rx,pb_sdl_y(s.ry),s.touching,0,0};
    if (s.touching && s.x>=0 && s.x<=1 && s.y>=0 && s.y<=1) {
        p.x=(int32_t)(s.x*1279+0.5f);
        p.y=(int32_t)(s.y*719+0.5f);
    }
    pb_input(frame,&p);
    s.buttons=p.buttons;
    s.lx=(int16_t)p.lx;
    s.ly=(int16_t)-p.ly;
    s.rx=(int16_t)p.rx;
    s.ry=(int16_t)-p.ry;
    s.touching=p.touching;
    s.x=p.x/1279.0f;
    s.y=p.y/719.0f;
    return s;
}
