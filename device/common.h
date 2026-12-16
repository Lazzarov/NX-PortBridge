#pragma once
#include <switch.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>
#define ROOT "sdmc:/switch/NX-PortBridge/"
#define LOADER ROOT "NX-PortBridge.nro"
#define MODULE_ID 0x4200000050425247ULL
#define WORK ROOT "work/"
#define BOX ROOT "usb/"
#define CHUNK 1048576u

static inline bool put_text(const char *path, const char *s) {
    FILE *f = fopen(path, "wb");
    if (!f) return false;
    bool ok = fwrite(s, 1, strlen(s), f) == strlen(s);
    return fclose(f) == 0 && ok;
}
static inline bool read_text(const char *path, char *s, size_t cap) {
    FILE *f = fopen(path, "rb");
    if (!f) return false;
    size_t n = fread(s, 1, cap - 1, f);
    s[n] = 0;
    fclose(f);
    return n > 0;
}
static inline bool project_ok(const char *s) {
    return *s && strlen(s) < 32 && strspn(s, "abcdefghijklmnopqrstuvwxyz0123456789_-") == strlen(s);
}
static inline bool id_ok(const char *s) {
    return strlen(s) == 32 && strspn(s,"0123456789abcdef") == 32;
}
static inline u64 stamp(void) { return armTicksToNs(armGetSystemTick()) / 1000000ULL; }
static inline bool published(const char *temp, const char *path, const char *data) {
    return put_text(temp, data) && rename(temp, path) == 0;
}
