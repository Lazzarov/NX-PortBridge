#include "common.h"
#include "portbridge.h"
#include <stdlib.h>
#include <stdatomic.h>

static char run[160], data[128], stop_path[196];
static unsigned long long started, budget;
static atomic_bool stopping, finished;
static struct { unsigned start, end; unsigned long long mask; } script[128];
static unsigned events;
static Thread monitor;
static bool watching;
static char command_path[200], snapshot[33];
static u64 next_poll, live_mask;
static unsigned live_left;

const char *pb_run_dir(void) { return run[0] ? run : NULL; }
const char *pb_data_dir(void) { return data[0] ? data : NULL; }
bool pb_should_stop(void) { return atomic_load(&stopping); }
bool pb_frame_requested(void) { return snapshot[0] && !live_left; }

static void check_input(void) {
    if (!command_path[0] || snapshot[0] || stamp()<next_poll) return;
    next_poll=stamp()+100;
    char text[100], id[33];
    unsigned frames;
    unsigned long long mask;
    if (!read_text(command_path,text,sizeof text)) return;
    if (sscanf(text,"%32s %u %llx",id,&frames,&mask)!=3 || !id_ok(id) || !frames || frames>600) return;
    if (unlink(command_path)) return;
    strcpy(snapshot,id);
    live_mask=mask;
    live_left=frames;
}

uint64_t pb_buttons(uint32_t frame, uint64_t physical) {
    check_input();
    if (live_left) { physical |= live_mask; live_left--; }
    for (unsigned i=0; i<events; i++)
        if (frame>=script[i].start && frame<script[i].end) physical |= script[i].mask;
    return physical;
}
void pb_metric(const char *name, double value) {
    if (!run[0] || !name || strpbrk(name, "\t\r\n")) return;
    char path[200];
    snprintf(path,sizeof path,"%smetrics.tsv",run);
    FILE *f=fopen(path,"ab");
    if (f) {
        fprintf(f,"%llu\t%s\t%.8g\n",(unsigned long long)(stamp()-started),name,value);
        fclose(f);
    }
}
bool pb_capture_rgba(const void *rgba, unsigned w, unsigned h, unsigned pitch) {
    if (!run[0] || !rgba || !w || !h || w>1920 || h>1080 || pitch<w*4) return false;
    char path[240], tmp[240];
    bool requested=pb_frame_requested();
    snprintf(path,sizeof path,"%s%s.ppm",run,requested?snapshot:"frame");
    snprintf(tmp,sizeof tmp,"%sframe.tmp",run);
    FILE *f=fopen(tmp,"wb");
    if (!f) return false;
    bool ok=fprintf(f,"P6\n%u %u\n255\n",w,h)>0;
    unsigned char row[1920*3];
    for (unsigned y=0;ok && y<h;y++) {
        const unsigned char *p=(const unsigned char*)rgba+(size_t)y*pitch;
        for (unsigned x=0;x<w;x++) memcpy(row+3*x,p+4*x,3);
        ok=fwrite(row,3,w,f)==w;
    }
    if (fclose(f) || !ok) { unlink(tmp); return false; }
    if (!requested) unlink(path);
    if (rename(tmp,path)) { unlink(tmp); return false; }
    if (requested) snapshot[0]=0;
    return true;
}
static void watchdog(void *unused) {
    while (!atomic_load(&finished)) {
        if ((budget && stamp()-started>=budget) || !access(stop_path,F_OK)) {
            atomic_store(&stopping,true);
            break;
        }
        svcSleepThread(250000000LL);
    }
}

extern int __real_main(int, char**);
int __wrap_main(int argc,char **argv) {
    if (argc!=4 || strcmp(argv[1],"--portbridge") || !project_ok(argv[2]) || !id_ok(argv[3]))
        return __real_main(argc,argv);
    if (R_FAILED(envSetNextLoad(LOADER,LOADER))) return 100;
    snprintf(run,sizeof run,WORK "%s/runs/%s/",argv[2],argv[3]);
    snprintf(data,sizeof data,WORK "%s/data/",argv[2]);
    snprintf(stop_path,sizeof stop_path,"%sstop",run);
    snprintf(command_path,sizeof command_path,"%spb-%s.cmd",data,argv[3]);
    bool previous=false;
    appletIsAutoSleepDisabled(&previous);
    Result rc=appletSetAutoSleepDisabled(true);
    started=stamp();
    char path[200];
    snprintf(path,sizeof path,"%splan.txt",run);
    FILE *f=fopen(path,"rb");
    if (f) {
        if (fscanf(f,"%llu",&budget)!=1) budget=0;
        while (events<128 && fscanf(f,"%u %u %llx",&script[events].start,&script[events].end,
                                    &script[events].mask)==3) events++;
        fclose(f);
    }
    snprintf(path,sizeof path,"%sstdout.log",run);
    if (freopen(path,"wb",stdout)) setvbuf(stdout,NULL,_IONBF,0);
    snprintf(path,sizeof path,"%sstderr.log",run);
    if (freopen(path,"wb",stderr)) setvbuf(stderr,NULL,_IONBF,0);
    pb_metric("sleep_result",rc);
    pb_metric("input_events",events);
    u64 total=0,used=0;
    svcGetInfo(&total,InfoType_TotalMemorySize,CUR_PROCESS_HANDLE,0);
    svcGetInfo(&used,InfoType_UsedMemorySize,CUR_PROCESS_HANDLE,0);
    pb_metric("memory_total",total);
    pb_metric("memory_used",used);
    if (R_SUCCEEDED(threadCreate(&monitor,watchdog,NULL,NULL,0x5000,0x30,-2)))
        watching=R_SUCCEEDED(threadStart(&monitor));
    char *args[]={argv[0],NULL};
    int code=__real_main(1,args);
    atomic_store(&finished,true);
    if (watching) { threadWaitForExit(&monitor); threadClose(&monitor); }
    pb_metric("elapsed_ms",stamp()-started);
    char value[36];
    snprintf(value,sizeof value,"%d",code);
    snprintf(path,sizeof path,"%sexit.txt",run);
    put_text(path,pb_should_stop() ? "stopped" : value);
    if (R_SUCCEEDED(rc)) appletSetAutoSleepDisabled(previous);
    return code;
}
