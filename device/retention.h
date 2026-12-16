#pragma once
// Only known bridge artifacts under work/<project>/runs/<id> are eligible.
// Kept separate from asset handling. A missing exit record always protects a run.
namespace retention {
using Bytes = unsigned long long;
#ifndef PB_TEST_QUOTA
constexpr Bytes limit=15ULL<<30, warning=limit*9/10;
#else
constexpr Bytes limit=1000, warning=900;
#endif
struct Usage {
    Bytes total=0, reclaim=0, oldest=0;
    char project[32]={}, id[33]={};
    bool incomplete=false;
};
static Usage usage;
static Bytes max_order;
static bool enabled;
static u64 next_scan;
static int last_warning=-1;

static bool artifact(const char *s) {
    for (const char *name: {"app.nro","plan.txt","args.txt","stdout.log","stderr.log","game.log",
        "metrics.tsv","stage.txt","health.json","sdk.json","failure.txt","frame.ppm","latest.txt",
        "stop","frame.tmp"}) if (!strcmp(name,s)) return true;
    if (strlen(s)!=36 || strcmp(s+32,".ppm")) return false;
    char token[33]={};
    memcpy(token,s,32);
    return id_ok(token);
}
static bool marker(const char *dir,const char *name) {
    char path[300];
    snprintf(path,sizeof path,"%s/keep%s%.36s",dir,*name?"-":"",name);
    return !access(path,F_OK) || errno!=ENOENT;
}
struct Record {
    Bytes age=0;
    bool complete=false, success=false;
};
static Record record(const char *dir) {
    Record r;
    char path[300], text[40];
    snprintf(path,sizeof path,"%.219s/order.txt",dir);
    if (read_text(path,text,sizeof text) && strspn(text,"0123456789")==strlen(text)) {
        Bytes seq=strtoull(text,nullptr,10);
        if (seq && seq<(1ULL<<62)) {
            if (seq>max_order) max_order=seq;
            r.age=(1ULL<<62)+seq;
        }
    }
    snprintf(path,sizeof path,"%s/exit.txt",dir);
    if (!read_text(path,text,sizeof text)) return r;
    if (!r.age) {
        struct stat st={};
        if (!stat(path,&st) && st.st_mtime>0) r.age=(Bytes)st.st_mtime;
    }
    r.complete=true;
    r.success=!strcmp(text,"0");
    return r;
}
static bool numbered(const char *dir) {
    char path[300], text[40];
    snprintf(path,sizeof path,"%.219s/order.txt",dir);
    snprintf(text,sizeof text,"%llu",++max_order);
    return put_text(path,text);
}
static bool is_active(const char *p,const char *id) {
    return !strcmp(p,project) && !strcmp(id,run_id) &&
        (!access(ROOT "running",F_OK) || !access(ROOT "queued",F_OK));
}
static const char *scan(FILE *out=nullptr,const char *filter="",const char *target="",
                        const char *file="",bool remove=false) {
    Usage u;
    bool found=false, removed=false;
    DIR *projects=opendir(WORK);
    if (!projects) return "scan_failed";
    while (dirent *entry=readdir(projects)) {
        const char *p=entry->d_name;
        if (!project_ok(p)) continue;
        char base[144], dir[220];
        snprintf(base,sizeof base,WORK "%.31s/runs",p);
        DIR *runs=opendir(base);
        if (!runs) { if (errno!=ENOENT) u.incomplete=true; continue; }
        Bytes newest=0;
        bool uncertain=false;
        while (dirent *item=readdir(runs)) {
            if (!id_ok(item->d_name)) continue;
            snprintf(dir,sizeof dir,"%s/%.32s",base,item->d_name);
            Record r=record(dir);
            if (r.success && !r.age) uncertain=true;
            if (r.success && r.age>newest) newest=r.age;
            keep_awake();
        }
        closedir(runs);
        runs=opendir(base);
        if (!runs) { u.incomplete=true; continue; }
        while (dirent *item=readdir(runs)) {
            const char *id=item->d_name;
            if (!id_ok(id)) continue;
            snprintf(dir,sizeof dir,"%s/%.32s",base,id);
            Record r=record(dir);
            const bool match=!strcmp(p,filter) && !strcmp(id,target);
            const char *reason=marker(dir,"") ? "pinned" :
                (!r.complete || is_active(p,id)) ? "unfinished" :
                r.success && (uncertain || r.age>=newest) ? "latest_success" : nullptr;
            DIR *files=opendir(dir);
            if (!files) { u.incomplete=true; continue; }
            Bytes total=0, eligible=0;
            bool leftovers=false;
            if (match && !*file) found=true;
            while (dirent *e=readdir(files)) {
                const char *n=e->d_name;
                if (!strcmp(n,".") || !strcmp(n,"..") || !strcmp(n,"exit.txt") || !strcmp(n,"order.txt")) continue;
                if (!artifact(n)) { leftovers=true; continue; }
                char path[300];
                snprintf(path,sizeof path,"%s/%.36s",dir,n);
                struct stat st={};
                if (stat(path,&st) || !S_ISREG(st.st_mode) || st.st_size<0) {
                    leftovers=true;
                    if (r.complete) u.incomplete=true;
                    continue;
                }
                keep_awake();
                bool selected=match && (!*file || !strcmp(n,file));
                if (selected) found=true;
                const char *why=marker(dir,n) ? "pinned" : reason ? reason : "eligible";
                bool allowed=!strcmp(why,"eligible");
                if (remove && allowed && selected && !is_active(p,id) &&
                    !marker(dir,"") && !marker(dir,n)) {
                    if (!unlink(path)) { removed=true; continue; }
                    u.incomplete=true;
                }
                leftovers=true;
                total+=st.st_size;
                if (allowed) eligible+=st.st_size;
                if (out && match && ftell(out)<(long)CHUNK-220)
                    fprintf(out,"%s\t%s\t%s\t%llu\t%llu\t%s\n",p,id,n,(Bytes)st.st_size,
                            allowed?(Bytes)st.st_size:0ULL,why);
            }
            closedir(files);
            if (remove && match && removed && !*file && !leftovers && !reason) {
                char path[300];
                snprintf(path,sizeof path,"%.219s/order.txt",dir); unlink(path);
                snprintf(path,sizeof path,"%s/exit.txt",dir); unlink(path);
                rmdir(dir);
            }
            if (out && !*target && ftell(out)<(long)CHUNK-220)
                fprintf(out,"%s\t%s\t-\t%llu\t%llu\t%s\n",p,id,total,eligible,
                        reason?reason:(eligible<total?"partial":"eligible"));
            u.total+=total;
            u.reclaim+=eligible;
            if (eligible && (!u.id[0] || r.age<u.oldest)) {
                u.oldest=r.age;
                strcpy(u.id,id);
                strcpy(u.project,p);
            }
        }
        closedir(runs);
    }
    closedir(projects);
    usage=u;
    if (u.incomplete) return "scan_incomplete";
    if (*target && !found) return "not_found";
    return remove && !removed ? "protected" : "ok";
}
static void notify() {
    int level=usage.incomplete ? 4 : usage.total>=limit ? (usage.reclaim ? 2 : 3) : usage.total>=warning ? 1 : 0;
    int mode=level+(enabled?10:0);
    if (mode==last_warning) return;
    last_warning=mode;
    if (!level) unlink(ROOT "quota.txt");
    else put_text(ROOT "quota.txt",level==4 ? "Test storage scan incomplete. Check SD." :
        level==3 ? "15 GiB reached. Only protected test files remain." :
        !enabled ? "Test storage near 15 GiB. Auto-clean is disabled." :
        "13.5 GiB used. At 15 GiB oldest unpinned test files will be deleted.");
}
static void poll() {
    if (stamp()<next_scan) return;
    const char *result=scan();
    if (enabled && !strcmp(result,"ok") && usage.total>=limit && usage.id[0]) {
        Usage before=usage;
        result=scan(nullptr,before.project,before.id,"",true);
    }
    notify();
    next_scan=stamp()+(enabled && usage.total>=limit && usage.reclaim && !strcmp(result,"ok")?5000:60000);
}
static const char *manage(const char *p,const char *spec,u32 action) {
    char id[33]={}, dir[220], path[300];
    const char *file="";
    if (*spec) {
        if (strlen(spec)<32) return "invalid_path";
        memcpy(id,spec,32);
        if (!id_ok(id)) return "invalid_path";
        if (spec[32]) {
            if (spec[32]!='/' || !artifact(spec+33)) return "invalid_path";
            file=spec+33;
        }
        snprintf(dir,sizeof dir,WORK "%s/runs/%s",p,id);
    }
    if (action==0) {
        if (*file) return "invalid_path";
        FILE *out=fopen(ROOT "quota.tsv","wb");
        if (!out) return "write_failed";
        const char *result=scan(out,p,id);
        bool failed=ferror(out);
        bool full=ftell(out)>=(long)CHUNK-220;
        if (fclose(out) || failed) return "write_failed";
        if (full) return "listing_too_large";
        notify();
        if (strcmp(result,"ok")) return result;
        return export_chunk(ROOT "quota.tsv",0)?"ok":"read_failed";
    }
    if (action==4 || action==5) {
        if (*spec || !put_text(ROOT "auto-clean",action==4?"1":"0")) return "write_failed";
        enabled=action==4;
        next_scan=0;
        return "ok";
    }
    if (!*id) return "invalid_path";
    if (action==1 || action==2) {
        if (*file) {
            snprintf(path,sizeof path,"%s/%.36s",dir,file);
            if (action==1 && access(path,F_OK)) return "not_found";
        }
        snprintf(path,sizeof path,"%s/keep%s%.36s",dir,*file?"-":"",file);
        bool ok=action==1 ? put_text(path,"1") : (!unlink(path) || errno==ENOENT);
        next_scan=0;
        return ok?"ok":"write_failed";
    }
    if (action!=3) return "invalid_action";
    const char *result=scan(nullptr,p,id,file,true);
    notify();
    return result;
}
} // namespace retention
