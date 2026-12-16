// Optional exception boundary for C++ test builds. Collect module offsets
// while unwinding is still possible, then allow normal C++ destruction.
#include "portbridge.h"
#include <exception>
#include <cstdio>
#include <unwind.h>

extern "C" int __real_main(int, char**);
extern "C" void pb_mark_exception(void);
extern "C" char _start[];
extern "C" [[noreturn]] void __real___cxa_throw(void *, void *, void (*)(void *));

struct Trace { uintptr_t offsets[24]; unsigned count; };
static thread_local Trace trace;

static _Unwind_Reason_Code trace_pc(_Unwind_Context *context, void *data) {
    auto *t=static_cast<Trace *>(data);
    uintptr_t pc=_Unwind_GetIP(context), base=(uintptr_t)_start;
    if (t->count>=24) return _URC_END_OF_STACK;
    if (pc>=base+4 && pc-base<0x20000000) t->offsets[t->count++]=pc-base-4;
    return _URC_NO_REASON;
}

extern "C" [[noreturn]] void __wrap___cxa_throw(void *object, void *type, void (*destroy)(void *)) {
    if (pb_run_dir()) {
        trace.count=0;
        _Unwind_Backtrace(trace_pc,&trace);
    }
    __real___cxa_throw(object,type,destroy);
}

static int report_exception(const char *what) {
    char stack[1024]={};
    size_t pos=0;
    for (unsigned i=0;i<trace.count && pos+40<sizeof stack;i++)
        pos+=std::snprintf(stack+pos,sizeof stack-pos,"#%u 0x%llx\n",i,
                          (unsigned long long)trace.offsets[i]);
    pb_failure(what,stack);
    pb_mark_exception();
    return 125;
}

extern "C" int pb_run_guarded(int argc, char **argv) {
    try { return __real_main(argc,argv); }
    catch (const std::exception &e) { return report_exception(e.what()); }
    catch (...) { return report_exception("Unhandled C++ exception"); }
}
