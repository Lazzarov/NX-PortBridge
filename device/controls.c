// An interactive, instrumented test menu. The captured buffer is also presented on Switch.
#include "common.h"
#include "portbridge.h"

enum { W=640, H=360 };
#define RGB(r,g,b) RGBA8_MAXALPHA((r),(g),(b))
static const u32 ink=RGB(11,18,36), text=RGB(253,247,233), muted=RGB(162,180,205),
                 edge=RGB(46,62,88), orange=RGB(255,97,23), green=RGB(84,224,172);
static u32 *pixels;
static u32 stride;

// Five-column glyphs in row order. Uppercase A-Z, then digits.
static const u8 font[][7]={
    {14,17,17,31,17,17,17},{30,17,17,30,17,17,30},{15,16,16,16,16,16,15},
    {30,17,17,17,17,17,30},{31,16,16,30,16,16,31},{31,16,16,30,16,16,16},
    {15,16,16,23,17,17,15},{17,17,17,31,17,17,17},{31,4,4,4,4,4,31},
    {7,2,2,2,2,18,12},{17,18,20,24,20,18,17},{16,16,16,16,16,16,31},
    {17,27,21,21,17,17,17},{17,25,25,21,19,19,17},{14,17,17,17,17,17,14},
    {30,17,17,30,16,16,16},{14,17,17,17,21,18,13},{30,17,17,30,20,18,17},
    {15,16,16,14,1,1,30},{31,4,4,4,4,4,4},{17,17,17,17,17,17,14},
    {17,17,17,17,17,10,4},{17,17,17,21,21,21,10},{17,17,10,4,10,17,17},
    {17,17,10,4,4,4,4},{31,1,2,4,8,16,31},
    {14,17,19,21,25,17,14},{4,12,4,4,4,4,14},{14,17,1,2,4,8,31},
    {30,1,1,14,1,1,30},{2,6,10,18,31,2,2},{31,16,16,30,1,1,30},
    {14,16,16,30,17,17,14},{31,1,2,4,8,8,8},{14,17,17,14,17,17,14},
    {14,17,17,15,1,1,14}
};

static void rect(int x,int y,int w,int h,u32 c) {
    for (int j=y;j<y+h;j++) for (int i=x;i<x+w;i++) pixels[j*stride+i]=c;
}

static void label(int x,int y,int s,const char *word,u32 color) {
    for (;*word;word++,x+=6*s) {
        if (*word==' ') continue;
        int n=(*word>='A' && *word<='Z') ? *word-'A' : *word-'0'+26;
        if (n<0 || n>=36) continue;
        for (int j=0;j<7;j++) for (int i=0;i<5;i++)
            if (font[n][j] & (16>>i)) rect(x+i*s,y+j*s,s,s,color);
    }
}

static void draw(int selected, bool confirmed) {
    rect(0,0,W,H,ink);
    for (int i=0;i<5;i++) {
        rect(34+i*2,22+i*2,5,3,text);
        rect(34+i*2,38-i*2,5,3,text);
    }
    rect(49,37,12,3,text);
    rect(61,35,6,7,orange);
    label(82,25,2,"PORTBRIDGE",text);
    label(484,25,2,"INPUT TEST",muted);
    rect(34,60,572,2,edge);
    label(34,89,4,confirmed?"SLOT SELECTED":"CHOOSE A SLOT",confirmed?green:text);
    for (int i=0;i<3;i++) {
        int x=34+196*i;
        u32 fill=i==selected ? (confirmed?green:orange) : edge;
        rect(x,149,180,103,fill);
        if (i!=selected) rect(x+2,151,176,99,ink);
        char number[]={'0',(char)('1'+i),0};
        label(x+58,180,6,number,i==selected?ink:muted);
    }
    rect(34,286,572,2,edge);
    label(34,313,2,"D PAD",text); label(110,313,2,"MOVE",muted);
    label(245,313,2,"A",orange); label(273,313,2,"SELECT",text);
    label(465,313,2,"B",orange); label(493,313,2,"RESET",text);
}

int main(int argc, char **argv) {
    if (!pb_run_dir()) return 2;
    padConfigureInput(1,HidNpadStyleSet_NpadStandard);
    PadState pad;
    padInitializeDefault(&pad);
    hidInitializeTouchScreen();
    Framebuffer fb;
    if (R_FAILED(framebufferCreate(&fb,nwindowGetDefault(),W,H,PIXEL_FORMAT_RGBA_8888,2))) return 3;
    if (R_FAILED(framebufferMakeLinear(&fb))) { framebufferClose(&fb); return 4; }
    int selected=0;
    bool confirmed=false;
    u64 prior=0;
    unsigned frame=0;
    puts("Input test ready");
    for (int i=1;i<argc;i++) printf("arg %d = %s\n",i,argv[i]);
    pb_stage("menu");
    pb_log("Input test ready");
    int last_direction=0;
    while (appletMainLoop() && !pb_should_stop()) {
        padUpdate(&pad);
        HidAnalogStickState l=padGetStickPos(&pad,0),r=padGetStickPos(&pad,1);
        PbInput input={padGetButtons(&pad),l.x,l.y,r.x,r.y};
        HidTouchScreenState screen;
        if (hidGetTouchScreenStates(&screen,1) && screen.count>0) {
            input.touching=1;
            input.x=screen.touches[0].x;
            input.y=screen.touches[0].y;
        }
        pb_input(frame++,&input);
        u64 held=input.buttons;
        u64 down=held&~prior;
        prior=held;
        int direction=(input.lx>15000 || input.rx>15000)-(input.lx< -15000 || input.rx< -15000);
        if (direction && direction!=last_direction)
            down |= direction>0 ? HidNpadButton_Right : HidNpadButton_Left;
        last_direction=direction;
        if (input.touching && input.y>=298 && input.y<504) {
            for (int i=0;i<3;i++) {
                int x=68+392*i;
                if (input.x>=x && input.x<x+360) { selected=i; confirmed=true; }
            }
        }
        if (down&HidNpadButton_Plus) break;
        if (down&HidNpadButton_B) confirmed=false;
        if (!confirmed) {
            if (down&HidNpadButton_Right) selected=(selected+1)%3;
            if (down&HidNpadButton_Left) selected=(selected+2)%3;
            if (down&HidNpadButton_A) confirmed=true;
        }
        u32 pitch;
        pixels=framebufferBegin(&fb,&pitch);
        stride=pitch/4;
        draw(selected,confirmed);
        if (pb_frame_requested()) {
            pb_metric("slot",selected+1);
            pb_metric("confirmed",confirmed);
            pb_metric("lx",input.lx);
            pb_metric("ly",input.ly);
            pb_metric("rx",input.rx);
            pb_metric("ry",input.ry);
            pb_metric("touch",input.touching);
            pb_metric("touch_x",input.x);
            pb_metric("touch_y",input.y);
            printf("frame %u slot %d touch %d\n",frame,selected+1,input.touching);
            if (!pb_capture_rgba(pixels,W,H,pitch)) fputs("Capture failed\n",stderr);
        }
        framebufferEnd(&fb);
        pb_presented();
    }
    framebufferClose(&fb);
    return 0;
}
