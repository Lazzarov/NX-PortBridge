// One-shot migration of the two known PortBridge binaries. No other SD locations are accepted.
#include "common.h"
#include "portbridge.h"
#include "launcher_image.h"

#define PREVIOUS "4f8de5ecf8fae8739d140c3b7b816c69e83a09661e2db301267b3da80ecd9003"
#define PREVIEW "918577268ff9a8be89f69f9e65708a069c57f6240083ecab9f1e73c4609a2b44"
#define OLD_SERVICE "59715fbf64a6f4b2111108d8cd4e5d66c1f42746c52e38f6afc9c3a073e1c297"
#define RELEASE_021 "b496620a622d242736607f7269d46a599ec958cb66dc8927ab09d02fd10f35bf"
#define SERVICE_021 "1132f8ce7784fe48cda2511c0b451900862cce301b0d37f61e2255d6e7e657ef"
#define RELEASE_030 "092a9feb990c00b73123ef675a0b7d22c75a343d175bfc03688d0f479f6b0aa2"
#define SERVICE_030 "70e3663c4f2da351f5d7c73a0047ada3fe4d01b4e921431ebb434828aa0db32b"
#define SERVICE "sdmc:/atmosphere/contents/4200000050425247/exefs.nsp"

static bool matches(const char *path, const char *expected) {
    FILE *f = fopen(path, "rb");
    if (!f) return false;
    Sha256Context ctx;
    sha256ContextCreate(&ctx);
    static u8 buffer[16384];
    size_t n;
    while ((n = fread(buffer, 1, sizeof buffer, f))) sha256ContextUpdate(&ctx, buffer, n);
    bool ok = feof(f) && !ferror(f);
    if (fclose(f) || !ok) return false;
    u8 hash[32];
    char hex[65];
    sha256ContextGetHash(&ctx, hash);
    for (int i = 0; i < 32; ++i) snprintf(hex + 2*i, 3, "%02x", hash[i]);
    return !strcmp(hex, expected);
}

typedef struct {
    const char *path, *backup, *old_hash, *new_hash, *stage;
    const unsigned char *data;
    size_t size;
    bool changed;
} FileUpdate;

static bool prepare(FileUpdate *item) {
    if (matches(item->path,item->new_hash)) return true;
    if (!matches(item->path,item->old_hash) || !access(item->backup,F_OK) ||
        !access(item->stage,F_OK)) return false;
    FILE *f=fopen(item->stage,"wb");
    if (!f) return false;
    size_t n=fwrite(item->data,1,item->size,f);
    return !fclose(f) && n==item->size && matches(item->stage,item->new_hash);
}

static bool rollback(FileUpdate *item) {
    if (!item->changed) return true;
    if (!access(item->path,F_OK) && rename(item->path,item->stage)) return false;
    return !rename(item->backup,item->path) && matches(item->path,item->old_hash);
}

static bool replace_file(FileUpdate *item) {
    if (matches(item->path,item->new_hash)) return true;
    if (!matches(item->path,item->old_hash) || !access(item->backup,F_OK) ||
        rename(item->path,item->backup)) return false;
    item->changed=true;
    return !rename(item->stage,item->path) && matches(item->path,item->new_hash);
}

int main(int argc, char **argv) {
    if (!pb_run_dir() || !pb_data_dir() || strcmp(pb_data_dir(),WORK "launcher_update/data/")) return 1;
    char app_stage[240], service_stage[240];
    snprintf(app_stage,sizeof app_stage,"%slauncher.tmp",pb_run_dir());
    snprintf(service_stage,sizeof service_stage,"%sservice.tmp",pb_run_dir());
    bool preview=matches(LOADER,PREVIEW);
    FileUpdate app={LOADER,preview ? ROOT "NX-PortBridge.0.2.0.bak" : ROOT "NX-PortBridge.0.1.0.bak",
                    preview ? PREVIEW : PREVIOUS,LAUNCHER_SHA,app_stage,launcher_image,sizeof launcher_image,false};
    FileUpdate service={SERVICE,SERVICE ".0.1.0.bak",OLD_SERVICE,SERVICE_SHA,service_stage,
                        service_image,sizeof service_image,false};
    if (matches(LOADER, RELEASE_021)) {
        app.old_hash=RELEASE_021;
        app.backup=ROOT "NX-PortBridge.0.2.1.bak";
    }
    if (matches(SERVICE, SERVICE_021)) {
        service.old_hash=SERVICE_021;
        service.backup=SERVICE ".0.2.1.bak";
    }
    if (matches(LOADER, RELEASE_030)) {
        app.old_hash=RELEASE_030;
        app.backup=ROOT "NX-PortBridge.0.3.0.bak";
    }
    if (matches(SERVICE, SERVICE_030)) {
        service.old_hash=SERVICE_030;
        service.backup=SERVICE ".0.3.0.bak";
    }
    if (!prepare(&app) || !prepare(&service) || pb_should_stop()) {
        fputs("Unknown build, occupied backup or staging error. No installed files changed.\n",stderr);
        return 2;
    }
    if (!replace_file(&app) || !replace_file(&service) ||
        (service.changed && !published(ROOT "restart.tmp",ROOT "restart-service","1"))) {
        bool module_ok=rollback(&service);
        bool app_ok=rollback(&app);
        fprintf(stderr,"Update failed. Rollback service=%d launcher=%d\n",module_ok,app_ok);
        return 3;
    }
    puts("Verified launcher SHA-256 " LAUNCHER_SHA);
    puts("Verified service SHA-256 " SERVICE_SHA);
    if (app.changed) printf("Launcher backup %s\n",app.backup);
    if (service.changed) printf("Service backup %s\n",service.backup);
    return 0;
}
