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

static void restore_screen(void) {
    // A, B and HOME must work even when the host is gone or USB is busy.
    unlink(ROOT "light");
    if (R_SUCCEEDED(lblInitialize())) {
        lblSwitchBacklightOn(0);
        lblExit();
    }
    unlink(ROOT "panel.off");
    put_text(ROOT "light", "on");
}

static void focus_changed(AppletHookType type, void *arg) {
    if (type == AppletHookType_OnResume || type == AppletHookType_OnFocusState) {
        if (!access(ROOT "panel.off",F_OK) || !access(ROOT "light",F_OK)) restore_screen();
        if (appletGetFocusState() == AppletFocusState_InFocus) appletSetAutoSleepDisabled(true);
    }
}

static void draw_header(Result service_rc, Result sleep_rc, bool can_launch) {
    printf("\x1b[2J\x1b[2;4H\x1b[36;1mNX-PortBridge   " PB_LAUNCHER_VERSION
           "\x1b[0m   by " PB_AUTHOR "\n\n");
    printf("   USB service     %08x\n   Auto-sleep      %08x\n   Test launcher   %s\n\n",
           service_rc, sleep_rc, can_launch ? "Application" : "Needs Application Mode + chainload");
    printf("   X  Toggle OLED / LCD             +  Stop USB and exit\n");
    printf("   B  Close launcher, keep USB      A  Turn display on\n");
    printf("\n   USB remains available while a test runs. Keep power connected.\n");
    if (R_FAILED(service_rc)) printf("\n   Check Atmosphere contents and the module status.\n");
    char last[96], p[32], id[33], path[220], result[36];
    if (read_text(ROOT "last",last,sizeof last) && sscanf(last,"%31s %32s",p,id)==2 &&
        project_ok(p) && id_ok(id)) {
        snprintf(path,sizeof path,WORK "%s/runs/%s/exit.txt",p,id);
        if (read_text(path,result,sizeof result) &&
            strspn(result,"abcdefghijklmnopqrstuvwxyz0123456789_-")==strlen(result))
            printf("\x1b[17;4HLast test   %s   %s",p,result);
    }
}

static void finish_upgrade(void) {
    if (access(ROOT "restart-service", F_OK)) return;
    unlink(ROOT "restart-service");
    if (!put_text(ROOT "stop", "1")) return;
    char msg[120];
    for (int i=0; i<100; ++i) {
        svcSleepThread(100000000LL);
        if (read_text(ROOT "service.txt",msg,sizeof msg) && !strncmp(msg,"Stopped",7)) {
            svcSleepThread(700000000LL);
            return;
        }
    }
    // Avoid a delayed stop if the old service has already gone away.
    unlink(ROOT "stop");
}

int main(void) {
    consoleInit(NULL);
    padConfigureInput(8, HidNpadStyleSet_NpadStandard);
    PadState pad;
    padInitializeAny(&pad);
    bool previous = false;
    appletIsAutoSleepDisabled(&previous);
    Result sleep_rc = appletSetAutoSleepDisabled(true);
    unlink(ROOT "close");
    finish_upgrade();
    Result service_rc = start_service();
    bool can_launch = envHasNextLoad() && appletGetAppletType() == AppletType_Application;
    AppletHookCookie hook;
    appletHook(&hook,focus_changed,NULL);
    if (appletGetAppletType() == AppletType_Application)
        appletSetFocusHandlingMode(AppletFocusHandlingMode_SuspendHomeSleepNotify);
    bool dark = !access(ROOT "panel.off", F_OK), launching = false;
    if (!dark) draw_header(service_rc,sleep_rc,can_launch);
    consoleUpdate(NULL);
    u64 last = 0, pid = 0;
    svcGetProcessId(&pid,CUR_PROCESS_HANDLE);
    char job[160], project[32], id[33], current[96] = "";
    unlink(ROOT "ready");
    // A previous process may have crashed. Do not retry its command on startup.
    if (read_text(ROOT "running", current, sizeof current)) {
        if (sscanf(current,"%31s %32s",project,id)==2 && project_ok(project) && id_ok(id)) {
            char file[256];
            snprintf(file,sizeof file,WORK "%s/runs/%s/exit.txt",project,id);
            if (access(file,F_OK)) put_text(file, "interrupted");
        }
        unlink(ROOT "running");
    }
    if (can_launch && R_SUCCEEDED(service_rc)) {
        char text[32];
        snprintf(text,sizeof text,"%llu",(unsigned long long)pid);
        published(ROOT "ready.tmp", ROOT "ready", text);
    }
    while (appletMainLoop()) {
        padUpdate(&pad);
        u64 down = padGetButtonsDown(&pad);
        if (down & HidNpadButton_Plus) { restore_screen(); put_text(ROOT "stop", "1"); break; }
        if (down & HidNpadButton_B) { restore_screen(); break; }
        if (down & HidNpadButton_A) restore_screen();
        else if (down & HidNpadButton_X) {
            if (dark || !access(ROOT "panel.off",F_OK) || !access(ROOT "light",F_OK))
                restore_screen();
            else published(ROOT "light.tmp", ROOT "light", "off");
        }
        if (!access(ROOT "close", F_OK)) { unlink(ROOT "close"); break; }
        bool next_dark = !access(ROOT "panel.off", F_OK);
        if (dark != next_dark) {
            dark = next_dark;
            if (dark) consoleClear();
            else draw_header(service_rc,sleep_rc,can_launch);
            consoleUpdate(NULL);
            last = 0;
        }
        if (!dark && stamp() - last >= 1000) {
            last = stamp();
            char status[120] = "Waiting for USB service";
            read_text(ROOT "service.txt", status, sizeof status);
            printf("\x1b[13;4H\x1b[2K   %s    ", status);
            char warning[100]="";
            read_text(ROOT "quota.txt",warning,sizeof warning);
            printf("\x1b[15;4H\x1b[2K   \x1b[33m%s\x1b[0m",warning);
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
                if (R_SUCCEEDED(envSetNextLoad(path,args))) { launching = true; break; }
                unlink(ROOT "running");
                snprintf(path,sizeof path,WORK "%s/runs/%s/exit.txt",project,id);
                put_text(path,"launch_error");
            }
        }
        if (!dark) consoleUpdate(NULL);
        svcSleepThread(30000000LL);
    }
    unlink(ROOT "ready");
    appletUnhook(&hook);
    if (!launching && !access(ROOT "panel.off",F_OK)) restore_screen();
    if (R_SUCCEEDED(sleep_rc)) appletSetAutoSleepDisabled(previous);
    consoleExit(NULL);
    return 0;
}
