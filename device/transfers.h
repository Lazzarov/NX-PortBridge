#pragma once
#include <cerrno>
// Signed asset requests. Only a verified, complete file can replace data/<name>.
// A single project-local scratch file per destination survives client or USB loss.
namespace transfers {
constexpr u64 max_file=0xffffffffULL;
constexpr u64 max_chunk=16ULL<<20;

static bool number(const char *&cursor,u64 &value) {
    size_t n=strspn(cursor,"0123456789");
    if (!n || n>10 || cursor[n]!='\n') return false;
    value=strtoull(cursor,nullptr,10);
    cursor+=n+1;
    return value<=max_file;
}

static const char *handle(FILE *in,const Header &h,const char *spec) {
    const char *name=spec;
    if (strspn(name,"0123456789abcdef")!=64 || name[64]!='\n') return "invalid_digest";
    name+=65;
    u64 total=0,offset=0;
    if (!number(name,total) || !total || !number(name,offset) || !safe_path(name) || strlen(name)>195)
        return "invalid_transfer";
    if (h.arg>3 || (h.arg!=1 && h.size) ||
        (h.arg==1 && (!h.size || h.size>max_chunk || offset+h.size>total))) return "invalid_chunk";

    char stage[220],dst[400],backup[400],token[65];
    u8 hash[32];
    sha256CalculateHash(hash,name,strlen(name));
    hex(token,hash,sizeof hash);
    snprintf(stage,sizeof stage,WORK "%.31s/transfers/%s.part",h.name,token);
    snprintf(dst,sizeof dst,WORK "%.31s/data/%.200s",h.name,name);
    struct stat status={};
    bool exists=!stat(stage,&status);
    if ((!exists && errno!=ENOENT) || (exists && (!S_ISREG(status.st_mode) || status.st_size<0)))
        return "stage_unavailable";
    file_len=exists?(u64)status.st_size:0;
    chunk_len=0;
    strcpy(digest,"-");
    if (h.arg==0) {
        if (offset) return "invalid_offset";
        if (exists && !hash_file(stage)) return "stage_read_failed";
        return "ok";
    }
    if (file_len!=offset) return "offset_changed";
    if (h.arg==3) {
        // Reset only the rejected staging prefix. Never remove the installed asset.
        if (exists && unlink(stage)) return "reset_failed";
        file_len=0;
        return "ok";
    }
    if (h.arg==1) {
        if (!mkdirs(stage)) return "mkdir_failed";
        FILE *out=fopen(stage,"ab");
        if (!out) return "stage_open_failed";
        u64 remaining=h.size;
        while (remaining) {
            size_t n=remaining>sizeof block?sizeof block:(size_t)remaining;
            if (fread(block,1,n,in)!=n || fwrite(block,1,n,out)!=n) break;
            remaining-=n;
            keep_awake();
        }
        if (fclose(out) || remaining || stat(stage,&status) ||
            (u64)status.st_size!=offset+h.size) return "stage_write_failed";
        file_len=offset+h.size;
        return "ok";
    }

    if (offset!=total || !hash_file(stage) || file_len!=total || strncmp(digest,spec,64))
        return "transfer_digest_mismatch";
    if (!mkdirs(dst)) return "mkdir_failed";
    bool replace=!stat(dst,&status);
    if ((!replace && errno!=ENOENT) || (replace && !S_ISREG(status.st_mode))) return "invalid_destination";
    if (replace) {
        snprintf(backup,sizeof backup,WORK "%.31s/backup/%.32s/%.200s",h.name,ack,name);
        if (!mkdirs(backup) || !access(backup,F_OK) || errno!=ENOENT || rename(dst,backup))
            return "backup_failed";
    }
    if (rename(stage,dst)) {
        if (replace && rename(backup,dst)) return "restore_backup_required";
        return "publish_failed";
    }
    return "ok";
}
} // namespace transfers
