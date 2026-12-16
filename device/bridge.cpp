#include "common.h"
#include <cstdlib>
#include <dirent.h>
#include <sys/statvfs.h>
#include "SwitchMtpDatabase.h"
#include "MtpServer.h"
#include "MtpStorage.h"

using namespace android;
int nxlink = 0;
static Service idle;
static Result idle_result = 1;
static bool screen_off, received, mounted;
static Result panel_rc;
static u64 last_light_check;
static u64 last_idle;
static u8 key[32], nonce[16], block[32768];
static char ack[33]="-", project[32]="-", run_id[33]="-", outcome[48]="ready";
static char digest[65]="-";
static u32 chunk_len;
static u64 file_len;
static char build_id[65]="-";

extern "C" {
u32 __nx_applet_type = AppletType_None;
u32 __nx_fs_num_sessions = 1;

void __libnx_initheap(void) {
    static u8 heap[0xC0000];
    extern void *fake_heap_start, *fake_heap_end;
    fake_heap_start=heap;
    fake_heap_end=heap+sizeof heap;
}
void __appInit(void) {
    if (R_FAILED(smInitialize())) svcExitProcess();
    if (R_SUCCEEDED(setsysInitialize())) {
        SetSysFirmwareVersion fw;
        if (R_SUCCEEDED(setsysGetFirmwareVersion(&fw)))
            hosversionSet(MAKEHOSVERSION(fw.major,fw.minor,fw.micro));
        setsysExit();
    }
    if (R_FAILED(fsInitialize())) svcExitProcess();
    mounted=R_SUCCEEDED(fsdevMountSdmc());
    idle_result=smGetService(&idle,"idle:sys");
}
void __appExit(void) {
    if (serviceIsActive(&idle)) serviceClose(&idle);
    fsdevUnmountAll();
    fsExit();
    smExit();
}
}

static void keep_awake() {
    if (serviceIsActive(&idle) && (!last_idle || stamp()-last_idle>=10000)) {
        idle_result=serviceDispatch(&idle,5);
        last_idle=stamp();
    }
}
static Result display(bool off) {
    // Keep scan-out running. Powering down the VI display can stall a foreground
    // framebuffer and leave the OLED dark even after VI acknowledges "on".
    Result rc=lblInitialize();
    if (R_FAILED(rc)) return panel_rc=rc;
    rc=off ? lblSwitchBacklightOff(0) : lblSwitchBacklightOn(0);
    LblBacklightSwitchStatus actual=LblBacklightSwitchStatus_Enabling;
    if (R_SUCCEEDED(rc)) {
        for (int i=0;i<10;i++) {
            svcSleepThread(20000000LL);
            rc=lblGetBacklightSwitchStatus(&actual);
            if (R_FAILED(rc) || actual==(off ? LblBacklightSwitchStatus_Disabled :
                                              LblBacklightSwitchStatus_Enabled)) break;
        }
        if (R_SUCCEEDED(rc) && actual!=(off ? LblBacklightSwitchStatus_Disabled :
                                              LblBacklightSwitchStatus_Enabled))
            rc=MAKERESULT(Module_Libnx,LibnxError_BadInput);
    }
    if (R_FAILED(rc) && off) lblSwitchBacklightOn(0);
    lblExit();
    if (R_SUCCEEDED(rc)) screen_off=off;
    if (screen_off) put_text(ROOT "panel.off","1");
    else unlink(ROOT "panel.off");
    return panel_rc=rc;
}
static void notice(const char *text) {
    char msg[110];
    snprintf(msg,sizeof msg,"%s | idle %08x | panel %s %08x",text,idle_result,screen_off?"off":"on",panel_rc);
    put_text(ROOT "service.txt",msg);
}
static void hex(char *dest,const u8 *src,size_t n) {
    for (size_t i=0;i<n;++i) {
        dest[2*i]="0123456789abcdef"[src[i]>>4];
        dest[2*i+1]="0123456789abcdef"[src[i]&15];
    }
    dest[n*2]=0;
}
static bool safe_path(const char *s) {
    if (!*s || strlen(s)>200) return false;
    size_t part=0;
    for (const char *p=s; ;p++) {
        if (!*p || *p=='/') {
            if (!part || part>96 || p[-1]=='.' || p[-1]==' ') return false;
            if (!*p) return true;
            part=0;
        } else {
            if ((!part && (*p=='.'|| *p==' ')) || (unsigned char)*p<32 || strchr(":\\*?\"<>|",*p)) return false;
            part++;
        }
    }
}
static bool mkdirs(char *s) {
    for (char *p=s+strlen(WORK);*p;p++) {
        if (*p!='/') continue;
        *p=0;
        int rc=mkdir(s,0777);
        *p='/';
        if (rc && errno!=EEXIST) return false;
    }
    return true;
}
static bool copy_to(FILE *in, const char *path, u64 n) {
    FILE *out=fopen(path,"wb");
    if (!out) return false;
    while (n) {
        size_t k=n>sizeof block?sizeof block:(size_t)n;
        if (fread(block,1,k,in)!=k || fwrite(block,1,k,out)!=k) break;
        n-=k;
        keep_awake();
    }
    bool ok=fclose(out)==0 && !n;
    if (!ok) unlink(path);
    return ok;
}
static int owner_state(const char *file) {
    char text[32];
    if (!read_text(file,text,sizeof text)) return 0;
    if (R_FAILED(pmshellInitialize())) return -1;
    u64 pid=0;
    Result rc=pmshellGetApplicationProcessIdForShell(&pid);
    pmshellExit();
    if (R_FAILED(rc)) return 0;
    return pid==strtoull(text,nullptr,10) ? 1 : 0;
}
static bool launcher_ready() {
    char buf[32];
    if (!read_text(ROOT "ready",buf,sizeof buf)) return false;
    return owner_state(ROOT "ready")!=0 && access(ROOT "running",F_OK) && access(ROOT "queued",F_OK);
}
static void run_path(char *dest,size_t cap,const char *name) {
    snprintf(dest,cap,WORK "%s/runs/%s/%s",project,run_id,name);
}
static void phase(char *state,size_t cap) {
    strcpy(state,"idle");
    if (!id_ok(run_id)) return;
    char path[224];
    run_path(path,sizeof path,"exit.txt");
    if (read_text(path,state,cap)) {
        if (strspn(state,"abcdefghijklmnopqrstuvwxyz_0123456789-")!=strlen(state)) strcpy(state,"invalid_exit");
        return;
    }
    if (!access(ROOT "queued",F_OK)) strcpy(state,"queued");
    else if (!access(ROOT "running",F_OK))
        strcpy(state,owner_state(ROOT "owner")==0 ? "interrupted" : "running");
    else strcpy(state,"interrupted");
}

static bool export_chunk(const char *path,u32 offset) {
    FILE *in=fopen(path,"rb");
    if (!in) return false;
    if (fseek(in,0,SEEK_END) || ftell(in)<0) { fclose(in); return false; }
    file_len=(u64)ftell(in);
    if (offset>file_len || fseek(in,offset,SEEK_SET)) { fclose(in); return false; }
    FILE *out=fopen(BOX "data.bin","wb");
    if (!out) { fclose(in); return false; }
    Sha256Context h;
    sha256ContextCreate(&h);
    chunk_len=0;
    bool ok=true;
    for (size_t i=0; i<CHUNK; i+=sizeof block) {
        memset(block,0,sizeof block);
        size_t n=fread(block,1,sizeof block,in);
        chunk_len+=n;
        sha256ContextUpdate(&h,block,n);
        if (ferror(in) || fwrite(block,1,sizeof block,out)!=sizeof block) { ok=false; break; }
    }
    fclose(in);
    u8 hash[32];
    sha256ContextGetHash(&h,hash);
    hex(digest,hash,32);
    return fclose(out)==0 && ok;
}
#include "retention.h"

static bool hash_file(const char *path) {
    FILE *f=fopen(path,"rb");
    if (!f) return false;
    Sha256Context h;
    sha256ContextCreate(&h);
    file_len=chunk_len=0;
    size_t n;
    while ((n=fread(block,1,sizeof block,f))) {
        if (!file_len && n>=96 && !memcmp(block+16,"NRO0",4)) hex(build_id,block+64,32);
        sha256ContextUpdate(&h,block,n);
        file_len+=n;
        keep_awake();
    }
    bool ok=feof(f) && !ferror(f);
    fclose(f);
    if (!ok) return false;
    u8 hash[32];
    sha256ContextGetHash(&h,hash);
    hex(digest,hash,32);
    return true;
}
static bool list_folder(const char *path) {
    DIR *dir=opendir(path);
    if (!dir) return false;
    FILE *f=fopen(ROOT "listing","wb");
    if (!f) { closedir(dir); return false; }
    while (dirent *e=readdir(dir)) {
        if (!safe_path(e->d_name)) continue;
        fprintf(f,"%c\t%s\n",e->d_type==DT_DIR?'d':'f',e->d_name);
        if (ftell(f)>=(long)CHUNK-128) break;
    }
    closedir(dir);
    return fclose(f)==0 && export_chunk(ROOT "listing",0);
}

struct __attribute__((packed)) Header {
    char magic[8];
    u8 challenge[16], id[16];
    u32 op, arg;
    char name[32];
    u32 path_size;
    u64 size;
};
static_assert(sizeof(Header)==92);
static bool authenticate(FILE *f, Header &h) {
    if (fread(&h,1,sizeof h,f)!=sizeof h || memcmp(h.magic,"NXBR0001",8) ||
        memcmp(h.challenge,nonce,16) || h.path_size>4096 || h.size>(512u<<20) ||
        h.name[31] || !project_ok(h.name)) return false;
    rewind(f);
    HmacSha256Context mac;
    hmacSha256ContextCreate(&mac,key,32);
    for (u64 n=sizeof h+h.path_size+h.size;n;) {
        size_t k=n>sizeof block?sizeof block:(size_t)n;
        if (fread(block,1,k,f)!=k) return false;
        hmacSha256ContextUpdate(&mac,block,k);
        n-=k;
        keep_awake();
    }
    u8 expected[32], got[32], diff=0;
    hmacSha256ContextGetMac(&mac,expected);
    if (fread(got,1,32,f)!=32 || fgetc(f)!=EOF) return false;
    for (int i=0;i<32;++i) diff|=expected[i]^got[i];
    return !diff && !fseek(f,sizeof h,SEEK_SET);
}
#include "transfers.h"

static const char *dispatch(FILE *f, const Header &h, const char *path) {
    char dst[480], alt[512];
    switch (h.op) {
    case 1: { // New build. Publish the command only after writing every file.
        if (!launcher_ready()) return "launcher_missing";
        if (!access(ROOT "running",F_OK) || !access(ROOT "queued",F_OK)) return "busy";
        if (h.size<128) return "invalid_nro";
        u8 head[32];
        if (fread(head,1,32,f)!=32 || memcmp(head+16,"NRO0",4) || fseek(f,-32,SEEK_CUR)) return "invalid_nro";
        snprintf(dst,sizeof dst,WORK "%s/runs/%s/app.nro",h.name,ack);
        if (!mkdirs(dst) || !access(dst,F_OK) || !copy_to(f,dst,h.size)) return "write_failed";
        snprintf(dst,sizeof dst,WORK "%s/data/",h.name);
        if (!mkdirs(dst)) return "mkdir_failed";
        snprintf(dst,sizeof dst,WORK "%s/runs/%s",h.name,ack);
        if (!retention::numbered(dst)) return "write_failed";
        const char *args=strstr(path,"\n--args\n");
        if (args) {
            snprintf(dst,sizeof dst,WORK "%s/runs/%s/args.txt",h.name,ack);
            if (!put_text(dst,args+8)) return "write_failed";
        }
        snprintf(dst,sizeof dst,WORK "%s/runs/%s/plan.txt",h.name,ack);
        if (!put_text(dst,path)) return "write_failed";
        snprintf(alt,sizeof alt,"%s %s",h.name,ack);
        char pid[32]={};
        if (!read_text(ROOT "ready",pid,sizeof pid) || !put_text(ROOT "owner",pid)) return "launcher_missing";
        if (!published(ROOT "queue.tmp",ROOT "queued",alt)) return "queue_failed";
        strcpy(project,h.name);
        strcpy(run_id,ack);
        put_text(ROOT "last",alt);
        retention::next_scan=stamp()+10000;
        return "ok";
    }
    case 2: // Project asset
        if (!safe_path(path)) return "invalid_path";
        snprintf(dst,sizeof dst,WORK "%s/data/%s",h.name,path);
        if (h.arg) {
            if (h.arg>2 || strncmp(path,"test-saves/",11)) return "invalid_path";
            if (!launcher_ready()) return "busy";
            const char *profile=path+11;
            const char *slash=strchr(profile,'/');
            if (!slash || slash==profile || slash-profile>=32) return "invalid_path";
            char name[32]={};
            memcpy(name,profile,(size_t)(slash-profile));
            if (!project_ok(name)) return "invalid_path";
            snprintf(alt,sizeof alt,WORK "%s/data/test-saves/%s",h.name,name);
            if (h.arg==2) {
                if (!mkdirs(alt) || mkdir(alt,0777)) return "profile_exists";
            } else if (access(alt,F_OK)) return "profile_missing";
            if (!mkdirs(dst) || !access(dst,F_OK) || errno!=ENOENT) return "already_exists";
            if (!copy_to(f,ROOT "stage",h.size)) return "write_failed";
            if (!launcher_ready() || !access(dst,F_OK) || errno!=ENOENT || rename(ROOT "stage",dst)) {
                unlink(ROOT "stage");
                return "publish_failed";
            }
            return "ok";
        }
        if (!mkdirs(dst) || !copy_to(f,ROOT "stage",h.size)) return "write_failed";
        snprintf(alt,sizeof alt,WORK "%s/backup/%s/%s",h.name,ack,path);
        if (!mkdirs(alt)) return "mkdir_failed";
        if (!access(dst,F_OK) && rename(dst,alt)) return "backup_failed";
        if (rename(ROOT "stage",dst)) { rename(alt,dst); return "publish_failed"; }
        return "ok";
    case 3: // Chunked project readback
    case 4:
        if ((*path || h.op==3) && !safe_path(path)) return "invalid_path";
        snprintf(dst,sizeof dst,WORK "%s/%s",h.name,path);
        return (h.op==3 ? export_chunk(dst,h.arg) : list_folder(dst)) ? "ok" : "not_found";
    case 5:
        if (strcmp(path,run_id) || !id_ok(run_id)) return "wrong_run";
        run_path(dst,sizeof dst,"stop");
        return put_text(dst,"1")?"ok":"write_failed";
    case 6:
        if (R_FAILED(display(h.arg!=0))) return "display_error";
        notice("USB online");
        return "ok";
    case 7:
        if (id_ok(run_id) && !access(ROOT "running",F_OK)) {
            run_path(dst,sizeof dst,"stop");
            put_text(dst,"1");
        }
        put_text(ROOT "close","1");
        put_text(ROOT "stop","1");
        return "ok";
    case 8: return "ok";
    case 9:
        if (!safe_path(path)) return "invalid_path";
        snprintf(dst,sizeof dst,WORK "%s/%s",h.name,path);
        return hash_file(dst)?"ok":"not_found";
    case 10:
        return retention::manage(h.name,path,h.arg);
    case 11:
        return transfers::handle(f,h,path);
    default: return "unsupported";
    }
}
static void consume() {
    received=false;
    FILE *f=fopen(BOX "incoming.bin","rb");
    if (!f) return;
    Header h={};
    char path[4097]={};
    if (authenticate(f,h) && fread(path,1,h.path_size,f)==h.path_size && strlen(path)==h.path_size) {
        hex(ack,h.id,16);
        strcpy(build_id,"-");
        randomGet(nonce,sizeof nonce);
        strcpy(outcome,dispatch(f,h,path));
    } else strcpy(outcome,"invalid_request");
    fclose(f);
    unlink(BOX "incoming.bin");
}

void bridge_received() { received=true; }
void bridge_refresh(const char *path) {
    if (!strstr(path,"state.bin")) return;
    char buf[1024]={}, token[33], state[36];
    phase(state,sizeof state);
    char failure[224];
    run_path(failure,sizeof failure,"failure.txt");
    bool saved=id_ok(run_id) && !access(failure,F_OK);
    hex(token,nonce,16);
    struct statvfs space={};
    statvfs(ROOT,&space);
    snprintf(buf,sizeof buf-32,
        "{\"version\":\"" PB_VERSION "\",\"nonce\":\"%s\",\"ack\":\"%s\",\"result\":\"%s\","
        "\"launcher\":%s,\"run\":\"%s\",\"project\":\"%s\",\"phase\":\"%s\",\"sleep_rc\":%u,"
        "\"panel\":\"%s\",\"panel_rc\":%u,\"panel_driver\":\"lbl\",\"uptime_ms\":%llu,\"size\":%llu,\"chunk\":%u,\"sha256\":\"%s\","
        "\"free\":%llu,\"hos\":\"%u.%u.%u\",\"build_id\":\"%s\","
        "\"test_bytes\":%llu,\"reclaimable\":%llu,\"auto_clean\":%s,\"storage_warning\":%s,"
        "\"storage_limit\":%llu,\"scan_incomplete\":%s,\"failure_saved\":%s,\"asset_protocol\":1}",
        token,ack,outcome,launcher_ready()?"true":"false",run_id,project,state,idle_result,
        panel_rc?"unknown":(screen_off?"off":"on"),panel_rc,(unsigned long long)stamp(),(unsigned long long)file_len,chunk_len,digest,
        (unsigned long long)space.f_bavail*space.f_bsize,HOSVER_MAJOR(hosversionGet()),
        HOSVER_MINOR(hosversionGet()),HOSVER_MICRO(hosversionGet()),build_id,
        retention::usage.total,retention::usage.reclaim,retention::enabled?"true":"false",
        retention::usage.total>=retention::warning?"true":"false",retention::limit,
        retention::usage.incomplete?"true":"false",saved?"true":"false");
    hmacSha256CalculateMac(buf+992,key,32,buf,992);
    FILE *f=fopen(BOX "state.bin","wb");
    if (f) { fwrite(buf,1,sizeof buf,f); fclose(f); }
}
bool bridge_poll() {
    keep_awake();
    if (received) consume();
    static int disconnected=-1;
    UsbState link;
    if (R_SUCCEEDED(usbDsGetState(&link)) && disconnected!=(link==UsbState_Detached)) {
        disconnected=link==UsbState_Detached;
        if (disconnected) put_text(ROOT "detached","1");
        else unlink(ROOT "detached");
    }
    retention::poll();
    if (screen_off) {
        UsbState usb_state;
        if (R_SUCCEEDED(usbDsGetState(&usb_state)) && usb_state==UsbState_Detached) {
            display(false);
            notice("USB disconnected");
        } else if (stamp()-last_light_check>=1500) {
            last_light_check=stamp();
            // HOME, a manual wake or the launcher's emergency on command can
            // independently restore the display. Never force it back off.
            if (R_SUCCEEDED(lblInitialize())) {
                LblBacklightSwitchStatus status;
                if (R_SUCCEEDED(lblGetBacklightSwitchStatus(&status)) &&
                    status==LblBacklightSwitchStatus_Enabled) {
                    screen_off=false;
                    panel_rc=0;
                    unlink(ROOT "panel.off");
                    notice("Display restored");
                }
                lblExit();
            }
        }
    }
    if (!access(ROOT "stop",F_OK)) {
        unlink(ROOT "stop");
        return false;
    }
    char mode[16];
    if (read_text(ROOT "light",mode,sizeof mode)) {
        unlink(ROOT "light");
        Result rc=display(!strcmp(mode,"off"));
        notice(R_FAILED(rc)?"Panel command failed":"USB online");
    }
    return true;
}
int main() {
    if (!mounted) return 1;
    FILE *f=fopen(ROOT "pair.bin","rb");
    if (!f || fread(key,1,32,f)!=32) return 2;
    fclose(f);
    mkdir(BOX,0777);
    mkdir(WORK,0777);
    unlink(BOX "incoming.bin");
    unlink(ROOT "light");
    if (!access(ROOT "panel.off",F_OK)) display(false);
    unlink(ROOT "stop");
    unlink(ROOT "close");
    unlink(ROOT "queued");
    char last[96];
    if (read_text(ROOT "last",last,sizeof last)) {
        char p[32],id[33];
        if (sscanf(last,"%31s %32s",p,id)==2 && project_ok(p) && id_ok(id)) {
            strcpy(project,p);
            strcpy(run_id,id);
        }
    }
    keep_awake();
    randomGet(nonce,sizeof nonce);
    char config[4];
    retention::enabled=read_text(ROOT "auto-clean",config,sizeof config) && !strcmp(config,"1");
    retention::poll();
    bridge_refresh("state.bin");
    if (!export_chunk(BOX "state.bin",0)) { notice("SD write error"); return 3; }
    struct usb_device_descriptor desc={};
    desc.bLength=USB_DT_DEVICE_SIZE; desc.bDescriptorType=USB_DT_DEVICE;
    desc.bcdUSB=0x0110; desc.bMaxPacketSize0=0x40; desc.idVendor=0x057e;
    desc.idProduct=0x4000; desc.bcdDevice=0x0100; desc.bNumConfigurations=1;
    UsbInterfaceDesc info={};
    USBMtpInterface usb(0,&info);
    Result rc=usbInitialize(&desc,1,&info);
    if (R_FAILED(rc)) {
        char msg[64];
        snprintf(msg,sizeof msg,"USB error %08x",rc);
        notice(msg);
        return 4;
    }
    MtpStorage storage(MTP_STORAGE_REMOVABLE_RAM,BOX,"PortBridge",128u<<20,true,512u<<20);
    SwitchMtpDatabase database;
    database.addStoragePath(BOX,"PortBridge",MTP_STORAGE_REMOVABLE_RAM,true);
    MtpServer server(&usb,&database,false,0,0,0);
    server.addStorage(&storage);
    notice("USB online");
    server.run();
    if (screen_off || R_FAILED(panel_rc)) display(false);
    notice("Stopped");
    usbExit();
    return 0;
}
