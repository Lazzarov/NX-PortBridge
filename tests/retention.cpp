// Compile as a host program only. The runner supplies a new empty temp directory.
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cerrno>
#include <filesystem>
#include <fstream>
#include <string>
#include <sys/stat.h>
#ifdef _WIN32
#include <io.h>
#include <direct.h>
#define access _access
#define F_OK 0
#define unlink _unlink
#define rmdir _rmdir
#define S_ISREG(m) (((m)&_S_IFMT)==_S_IFREG)
struct dirent { char d_name[256]; };
struct DIR { std::filesystem::directory_iterator entries; dirent item; };
static DIR *opendir(const char *p) {
    if (!std::filesystem::is_directory(p)) { errno=ENOENT; return nullptr; }
    return new DIR{std::filesystem::directory_iterator(p),{}};
}
static dirent *readdir(DIR *d) {
    if (d->entries==std::filesystem::directory_iterator{}) return nullptr;
    strcpy(d->item.d_name,d->entries->path().filename().string().c_str());
    ++d->entries;
    return &d->item;
}
static void closedir(DIR *dir) { delete dir; }
#else
#include <dirent.h>
#include <unistd.h>
#endif
using namespace std;
using u64=unsigned long long;
using u32=unsigned;
#define PB_TEST_QUOTA
#define ROOT "sandbox/"
#define WORK ROOT "work/"
#define CHUNK 1048576u
static const char *project="demo", *run_id="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
static bool id_ok(const char *s) { return strlen(s)==32 && strspn(s,"0123456789abcdef")==32; }
static bool project_ok(const char *s) { return *s && strlen(s)<32 && strspn(s,"abcdefghijklmnopqrstuvwxyz_-0123456789")==strlen(s); }
static bool read_text(const char *p,char *s,size_t n) {
    ifstream f(p); f.getline(s,n); return f.gcount()>0;
}
static bool put_text(const char *p,const char *s) { return bool(ofstream(p)<<s); }
static void keep_awake() {}
static u64 stamp() { static u64 t; return t+=60001; }
static bool export_chunk(const char*,u32) { return true; }
#include "../device/retention.h"
#include "../device/watchdog.h"
static void check_watchdog() {
    PbWatchdog timer{};
    for (unsigned now=100;now<20000;now+=250)
        assert(!pb_stalled(&timer,now,0,5000,true,false)); // no hooks yet
    for (unsigned now=20000;now<30000;now+=250)
        assert(!pb_stalled(&timer,now,20000,5000,true,true));
    for (unsigned now=30000;now<40000;now+=250)
        assert(!pb_stalled(&timer,now,20000,5000,false,false));
    for (unsigned now=40000;now<45000;now+=250)
        assert(!pb_stalled(&timer,now,20000,5000,true,false));
    assert(pb_stalled(&timer,45000,20000,5000,true,false));
    assert(!pb_stalled(&timer,45250,45250,5000,true,false));
    assert(!pb_stalled(&timer,100000,45250,5000,true,false)); // resume after sleep
    for (unsigned now=100250;now<110000;now+=250)
        assert(!pb_stalled(&timer,now,45250,0,true,false));
}
static string create(string p,char id,const char *exit,size_t bytes) {
    string dir=WORK+p+"/runs/"+string(32,id);
    filesystem::create_directories(dir);
    assert(retention::numbered(dir.c_str()));
    if (exit) ofstream(dir+"/exit.txt") << exit;
    ofstream(dir+"/app.nro") << string(bytes,'x');
    return dir;
}
int main() {
    check_watchdog();
    assert(!filesystem::exists(ROOT));
    auto old=create("demo",'1',"0",200);
    auto last=create("demo",'2',"0",500);
    auto other=create("second",'3',"0",100);
    auto active=create("demo",'a',nullptr,100);
    ofstream(old+"/save.dat")<<"keep me";
    ofstream(old+"/stdout.log")<<"log";
    auto manage=[](string name,unsigned op,string expected="ok") {
        assert(retention::manage("demo",name.c_str(),op)==expected);
    };
    string id(32,'1');
    manage(id+"/stdout.log",1);
    manage(id+"/../save.dat",3,"invalid_path");
    manage(id+"/save.dat",3,"invalid_path");
    manage(string(32,'2'),3,"protected");
    manage(string(32,'a'),3,"protected");
    manage("",4);
    retention::poll();
    assert(retention::usage.total==903 && retention::usage.reclaim==200);
    assert(filesystem::exists(ROOT "quota.txt") && filesystem::exists(old+"/app.nro"));
    auto pinned=create("demo",'4',"stopped",97);
    manage(string(32,'4'),1);
    retention::poll();
    assert(retention::usage.total==800 && retention::usage.reclaim==0);
    assert(!filesystem::exists(old+"/app.nro"));
    for (auto path:{last,other,active,pinned}) assert(filesystem::exists(path+"/app.nro"));
    assert(filesystem::exists(old+"/stdout.log") && filesystem::exists(old+"/save.dat"));
    manage(id+"/stdout.log",3,"protected");
    manage(id+"/stdout.log",2);
    manage(id+"/stdout.log",3);
    manage(string(32,'4'),2);
    manage(string(32,'4'),3);
    retention::poll();
    assert(!filesystem::exists(pinned) && !filesystem::exists(ROOT "quota.txt"));
    assert(filesystem::exists(old+"/save.dat") && !filesystem::exists(old+"/stdout.log"));
    auto stale=create("demo",'5',"stopped",500);
    manage("",5);
    retention::poll();
    assert(filesystem::exists(stale+"/app.nro"));
    manage("",0);
    puts("Retention OK: warning, exact threshold, ordering, pins, protected files and opt-out");
}
