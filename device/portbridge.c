#include "common.h"
#include "portbridge.h"
#include <stdlib.h>
#include <stdatomic.h>
#include <sys/iosupport.h>
#include <fcntl.h>

static char run[160], data[128], stop_path[196];
static unsigned long long started, budget;
static atomic_bool stopping, finished;
static struct { unsigned start, end; unsigned long long mask; } script[128];
static unsigned events;
static Thread monitor;
static bool watching;
static char command_path[200], snapshot[33];
static u64 next_poll, expires;
static unsigned live_left, duration;
static PbInput live;
static int end_x, end_y;
static atomic_ullong last_tick, last_present, presents;
static atomic_bool detached;
static bool announced;

/* Horizon may deny a second open while a writer holds the file. Close after
 * each flushed line so the independent USB process can tail the log. */
static ssize_t append_line(const char *name,const char *ptr,size_t len) {
    char path[204];
    snprintf(path,sizeof path,"%s%s",run,name);
    for (int i=0;i<5;i++) {
        int fd=open(path,O_WRONLY|O_CREAT|O_APPEND,0666);
        if (fd>=0) {
            ssize_t n=write(fd,ptr,len);
            close(fd);
            return n;
        }
        svcSleepThread(5000000LL);
    }
    return -1;
}
static ssize_t out_write(struct _reent *r,void *fd,const char *ptr,size_t n) {
    return append_line("stdout.log",ptr,n);
}
static ssize_t err_write(struct _reent *r,void *fd,const char *ptr,size_t n) {
    return append_line("stderr.log",ptr,n);
}
static const devoptab_t pb_out={.name="pbout",.write_r=out_write};
static const devoptab_t pb_err={.name="pberr",.write_r=err_write};

const char *pb_run_dir(void) { return run[0] ? run : NULL; }
const char *pb_data_dir(void) { return data[0] ? data : NULL; }
bool pb_should_stop(void) { return atomic_load(&stopping); }
bool pb_frame_requested(void) { return snapshot[0] && !live_left; }

static void check_input(bool extended) {
    if (!command_path[0] || snapshot[0] || stamp()<next_poll) return;
    next_poll=stamp()+100;
    char text[224], id[33];
    unsigned frames;
    unsigned long long mask, until=0;
    PbInput request={0};
    int x=0,y=0;
    if (!read_text(command_path,text,sizeof text) || unlink(command_path)) return;
    int count=sscanf(text,"%32s %u %llx %d %d %d %d %d %d %d %d %d %llu",
        id,&frames,&mask,&request.lx,&request.ly,&request.rx,&request.ry,
        &request.touching,&request.x,&request.y,&x,&y,&until);
    if ((count!=3 && !(extended && count==13)) || !id_ok(id) || !frames || frames>600 ||
        mask>65535 || (until && stamp()>=until)) return;
    if (request.lx < -32767 || request.lx > 32767 || request.ly < -32767 || request.ly > 32767 ||
        request.rx < -32767 || request.rx > 32767 || request.ry < -32767 || request.ry > 32767 ||
        (unsigned)request.touching>1 || (unsigned)request.x>=1280 || (unsigned)request.y>=720 ||
        (unsigned)x>=1280 || (unsigned)y>=720) return;
    strcpy(snapshot,id);
    request.buttons=mask;
    live=request;
    end_x=x;
    end_y=y;
    live_left=duration=frames;
    expires=until ? until : stamp()+30000;
}

static void sample(uint32_t frame,PbInput *state,bool extended) {
    if (!run[0] || !state) return;
    atomic_store(&last_tick,stamp());
    if (extended && !announced) {
        char path[200];
        snprintf(path,sizeof path,"%ssdk.json",run);
        announced=put_text(path,"{\"input\":2,\"contacts\":1}");
    }
    check_input(extended);
    bool manual=state->buttons || state->touching || state->lx>5000 || state->lx< -5000 ||
        state->ly>5000 || state->ly< -5000 || state->rx>5000 || state->rx< -5000 ||
        state->ry>5000 || state->ry< -5000;
    if (manual && live_left && !live.buttons && !live.touching &&
        !live.lx && !live.ly && !live.rx && !live.ry) {
        live_left--;
        return;
    }
    if (manual || pb_should_stop() || appletGetFocusState()!=AppletFocusState_InFocus ||
        atomic_load(&detached) || (live_left && stamp()>=expires)) {
        if (live_left) {
            live_left=0;
            snapshot[0]=0;
            pb_log("Remote input cancelled");
        }
        return;
    }
    if (live_left) {
        unsigned elapsed=duration-live_left--;
        *state=live;
        if (duration>1 && live.touching) {
            state->x+=(end_x-live.x)*(int)elapsed/(int)(duration-1);
            state->y+=(end_y-live.y)*(int)elapsed/(int)(duration-1);
        }
    }
    for (unsigned i=0; i<events; i++)
        if (frame>=script[i].start && frame<script[i].end) state->buttons |= script[i].mask;
}
void pb_input(uint32_t frame, PbInput *state) { sample(frame,state,true); }
uint64_t pb_buttons(uint32_t frame, uint64_t physical) {
    PbInput state={.buttons=physical};
    sample(frame,&state,false);
    return state.buttons;
}
void pb_presented(void) {
    if (!run[0]) return;
    atomic_fetch_add(&presents,1);
    atomic_store(&last_present,stamp());
}
void pb_stage(const char *label) {
    if (!run[0] || !label || strlen(label)>128 || strpbrk(label,"\r\n")) return;
    char path[200];
    snprintf(path,sizeof path,"%sstage.txt",run);
    put_text(path,label);
    printf("[stage] %s\n",label);
}
void pb_log(const char *line) {
    if (!run[0] || !line) return;
    char path[200];
    snprintf(path,sizeof path,"%sgame.log",run);
    FILE *f=fopen(path,"ab");
    if (f) { fprintf(f,"%llu\t%s\n",(unsigned long long)(stamp()-started),line); fclose(f); }
}
void pb_failure(const char *description, const char *stack) {
    if (!run[0] || !description) return;
    char path[200];
    snprintf(path,sizeof path,"%sfailure.txt",run);
    FILE *f=fopen(path,"wb");
    if (f) { fprintf(f,"%.2048s\n%.16384s\n",description,stack?stack:""); fclose(f); }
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
    setvbuf(f,NULL,_IOFBF,128*1024);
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
    char index[220];
    snprintf(index,sizeof index,"%slatest.txt",run);
    put_text(index,requested?snapshot:"frame");
    if (requested) snapshot[0]=0;
    return true;
}
static void watchdog(void *unused) {
    char path[204], text[384];
    snprintf(path,sizeof path,"%shealth.json",run);
    u64 last=0, prior=0, peak=0;
    while (!atomic_load(&finished)) {
        u64 now=stamp();
        atomic_store(&detached,!access(ROOT "detached",F_OK));
        if (!last || now-last>=2000) {
            u64 used=0,total=0;
            svcGetInfo(&used,InfoType_UsedMemorySize,CUR_PROCESS_HANDLE,0);
            svcGetInfo(&total,InfoType_TotalMemorySize,CUR_PROCESS_HANDLE,0);
            if (used>peak) peak=used;
            u64 count=atomic_load(&presents);
            snprintf(text,sizeof text,
                "{\"sample_ms\":%llu,\"tick_ms\":%llu,\"present_ms\":%llu,\"frames\":%llu,"
                "\"fps_x100\":%llu,\"used\":%llu,\"peak\":%llu,\"total\":%llu}",
                (unsigned long long)now,atomic_load(&last_tick),atomic_load(&last_present),
                (unsigned long long)count,(unsigned long long)(last ? (count-prior)*100000/(now-last) : 0),
                (unsigned long long)used,(unsigned long long)peak,(unsigned long long)total);
            put_text(path,text);
            prior=count;
            last=now;
        }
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
    put_text(path,"");
    devoptab_list[STD_OUT]=&pb_out;
    setvbuf(stdout,NULL,_IOLBF,4096);
    snprintf(path,sizeof path,"%sstderr.log",run);
    put_text(path,"");
    devoptab_list[STD_ERR]=&pb_err;
    setvbuf(stderr,NULL,_IONBF,0);
    pb_metric("sleep_result",rc);
    pb_metric("input_events",events);
    u64 total=0,used=0;
    svcGetInfo(&total,InfoType_TotalMemorySize,CUR_PROCESS_HANDLE,0);
    svcGetInfo(&used,InfoType_UsedMemorySize,CUR_PROCESS_HANDLE,0);
    pb_metric("memory_total",total);
    pb_metric("memory_used",used);
    if (R_SUCCEEDED(threadCreate(&monitor,watchdog,NULL,NULL,0x5000,0x30,-2)))
        watching=R_SUCCEEDED(threadStart(&monitor));
    pb_stage("loading");
    char *args[34]={argv[0]}, options[4097];
    int count=1;
    snprintf(path,sizeof path,"%sargs.txt",run);
    if (read_text(path,options,sizeof options)) {
        char *save=NULL;
        for (char *arg=strtok_r(options,"\n",&save);arg && count<33;arg=strtok_r(NULL,"\n",&save))
            args[count++]=arg;
    }
    int code=__real_main(count,args);
    fflush(stdout);
    fflush(stderr);
    unlink(command_path);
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
