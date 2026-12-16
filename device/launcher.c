#include "common.h"
#include <stdlib.h>

// This application can disappear without taking the USB service with it.
static Result start_service(void) {
    u64 pid = 0;
    Result rc = pmdmntInitialize();
    if (R_SUCCEEDED(rc)) {
        rc = pmdmntGetProcessId(&pid, MODULE_ID);
        pmdmntExit();
        if (R_SUCCEEDED(rc) && pid) return 0;
    }
    rc = pmshellInitialize();
    if (R_FAILED(rc)) return rc;
    NcmProgramLocation loc = { .program_id = MODULE_ID, .storageID = NcmStorageId_None };
    rc = pmshellLaunchProgram(0, &loc, &pid);
    pmshellExit();
    return rc;
}

int main(void) {
    consoleInit(NULL);
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    PadState pad;
    padInitializeDefault(&pad);
    bool previous = false;
    appletIsAutoSleepDisabled(&previous);
    Result sleep_rc = appletSetAutoSleepDisabled(true);
    unlink(ROOT "close");
    Result service_rc = start_service();
    bool can_launch = envHasNextLoad() && appletGetAppletType() == AppletType_Application;
    printf("\x1b[2J\x1b[2;4H\x1b[36;1mNX-PortBridge   " PB_LAUNCHER_VERSION
           "\x1b[0m   by " PB_AUTHOR "\n\n");
    printf("   USB service     %08x\n   Auto-sleep      %08x\n   Test launcher   %s\n\n",
           service_rc, sleep_rc, can_launch ? "Application" : "Needs Application Mode + chainload");
    printf("   X  Toggle built-in display       +  Stop USB and exit\n");
    printf("   B  Close launcher, keep USB      A  Turn display on\n");
    printf("\n   USB remains available while a test runs. Keep power connected.\n");
    if (R_FAILED(service_rc)) printf("\n   Check Atmosphere contents and the module status.\n");
    consoleUpdate(NULL);
    u64 last = 0, pid = 0;
    svcGetProcessId(&pid,CUR_PROCESS_HANDLE);
    if (can_launch && R_SUCCEEDED(service_rc)) {
        char text[32];
        snprintf(text,sizeof text,"%llu",(unsigned long long)pid);
        put_text(ROOT "ready",text);
    }
    char job[160], project[32], id[33], current[96] = "";
    // A previous process may have crashed. Do not retry its command on startup.
    if (read_text(ROOT "running", current, sizeof current)) {
        if (sscanf(current,"%31s %32s",project,id)==2 && project_ok(project) && id_ok(id)) {
            char file[256];
            snprintf(file,sizeof file,WORK "%s/runs/%s/exit.txt",project,id);
            if (access(file,F_OK)) put_text(file, "interrupted");
        }
        unlink(ROOT "running");
    }
    while (appletMainLoop()) {
        padUpdate(&pad);
        u64 down = padGetButtonsDown(&pad);
        if (down & HidNpadButton_Plus) { put_text(ROOT "stop", "1"); break; }
        if (down & HidNpadButton_B) { put_text(ROOT "display", "on"); break; }
        if (down & HidNpadButton_X) put_text(ROOT "display", "toggle");
        if (down & HidNpadButton_A) put_text(ROOT "display", "on");
        if (!access(ROOT "close", F_OK)) { unlink(ROOT "close"); break; }
        if (stamp() - last >= 1000) {
            last = stamp();
            char status[120] = "Waiting for USB service";
            read_text(ROOT "service.txt", status, sizeof status);
            printf("\x1b[13;4H\x1b[2K   %s    ", status);

        }
        if (can_launch && !access(ROOT "queued",F_OK) &&
            read_text(ROOT "queued",job,sizeof job) && sscanf(job,"%31s %32s",project,id)==2 &&
            project_ok(project) && id_ok(id)) {
            char path[256], args[512];
            snprintf(path,sizeof path,WORK "%s/runs/%s/app.nro",project,id);
            snprintf(args,sizeof args,"%s --portbridge %s %s",path,project,id);
            if (!access(path, F_OK) && !rename(ROOT "queued",ROOT "running")) {
                char owner[32];
                snprintf(owner,sizeof owner,"%llu",(unsigned long long)pid);
                put_text(ROOT "owner",owner);
                if (R_SUCCEEDED(envSetNextLoad(path,args))) break;
                unlink(ROOT "running");
                snprintf(path,sizeof path,WORK "%s/runs/%s/exit.txt",project,id);
                put_text(path,"launch_error");
            }
        }
        consoleUpdate(NULL);
        svcSleepThread(30000000LL);
    }
    unlink(ROOT "ready");
    if (R_SUCCEEDED(sleep_rc)) appletSetAutoSleepDisabled(previous);
    consoleExit(NULL);
    return 0;
}
