/* PS5 system calls for the host build.
 * The "running game" is read from /data/test/running as "<app id> <title id>".
 * PManager must not send notifications; any it does send are appended to /data/test/notifications.
 * Anything that needs a real console (mounting, registry) reports failure. */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int running(char *title) {
    FILE *f = fopen("/data/test/running", "r");
    int app = 0;
    char id[16] = {0};
    if (!f) return 0;
    if (fscanf(f, "%d %15s", &app, id) != 2) app = 0;
    fclose(f);
    if (title) strcpy(title, id);
    return app;
}
int sceSystemServiceGetAppIdOfRunningBigApp(void) { return running(NULL); }
void sceLncUtilGetAppTitleId(unsigned app, char *title) { (void)app; running(title); }

int sceKernelSendNotificationRequest(int device, const void *request, size_t size, int blocking) {
    (void)device; (void)blocking;
    FILE *f = fopen("/data/test/notifications", "a");
    /* The message is the text that follows a fixed 45-byte header. */
    if (f && size > 45) fprintf(f, "%.200s\n", (const char *)request + 45);
    if (f) fclose(f);
    return 0;
}
int sceKernelSetProcessName(const char *name) { (void)name; return 0; }
int sceNetInit(void) { return 0; }
int sceNetPoolCreate(const char *name, int size, int flags) { (void)name; (void)size; (void)flags; return 1; }
int sceUserServiceInitialize(void *p) { (void)p; return 0; }
int sceUserServiceGetForegroundUser(int *user) { *user = 0x10000000; return 0; }
int sceRegMgrGetBin() { return -1; }
int sceRegMgrGetStr() { return -1; }
int sceKernelGetOpenPsId() { return -1; }
int sceKernelGetOpenPsIdForSystem() { return -1; }
int kernel_set_ucred_authid() { return 0; }
int kernel_get_ucred_caps() { return -1; }
int kernel_set_ucred_caps() { return -1; }
int sceFsInitUmountSaveDataOpt() { return 0; }
int sceFsInitMountSaveDataOpt() { return 0; }
int sceFsInitCreatePfsSaveDataOpt() { return 0; }

/* Save images that can be opened: 4096 bytes of header, then a tar of the
 * files. As on the console, the image belongs to the PS5 while it is open, so
 * a change to it from outside is noted in /data/test/image_abuse. */
#include <stdlib.h>
#include <sys/stat.h>
static char open_image[1024];
static struct stat open_stat;

int sceFsMountSaveData(const void *options, const char *image, const char *point, const void *key) {
    (void)options; (void)key;
    char magic[6] = {0}, command[4096];
    FILE *f = fopen(image, "rb");
    if (!f) return -1;
    if (fseek(f, 4096 + 257, SEEK_SET) || fread(magic, 1, 5, f) != 5) magic[0] = 0;
    fclose(f);
    if (strcmp(magic, "ustar") || open_image[0]) return -1;
    snprintf(command, sizeof(command), "mkdir -p '%s' && tail -c +4097 '%s' | tar -x -C '%s'", point, image, point);
    if (system(command)) return -1;
    snprintf(open_image, sizeof(open_image), "%s", image);
    stat(image, &open_stat);
    return 1;
}
int sceFsUmountSaveData(const void *options, const char *point, int handle, int force) {
    (void)options; (void)handle; (void)force;
    char command[4096];
    struct stat now;
    FILE *f = fopen("/data/test/unmount_fails", "r");
    if (f) { fclose(f); return -1; }
    if (!open_image[0]) return -1;
    if (stat(open_image, &now) || now.st_ino != open_stat.st_ino || now.st_size != open_stat.st_size ||
        now.st_mtim.tv_nsec != open_stat.st_mtim.tv_nsec) {
        f = fopen("/data/test/image_abuse", "a");
        if (f) { fprintf(f, "%s\n", open_image); fclose(f); }
    }
    snprintf(command, sizeof(command),
             "head -c 4096 '%s' > /data/test/head; { cat /data/test/head; tar -c --format=ustar -C '%s' .; } > '%s';"
             " find '%s' -mindepth 1 -delete", open_image, point, open_image, point);
    open_image[0] = 0;
    return system(command) ? -1 : 0;
}
int sceFsCreatePfsSaveDataImage() { return -1; }
int sceFsUfsAllocateSaveData() { return -1; }
int sysctlbyname() { return -1; }
int kernel_set_ucred_uid() { return 0; }

/* ── HTTPS ──────────────────────────────────────────────────────
 * Stands in for sceHttp2: requests go in plain text to a fake Google on
 * 127.0.0.1, at the port written in /data/test/google_port. */
#include <arpa/inet.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>

static struct { char head[4096], reply[8192]; size_t at, size; int status; } web;

int sceSslInit(size_t size) { (void)size; return 1; }
int sceHttp2Init(int pool, int ssl, size_t size, int max) { (void)pool; (void)ssl; (void)size; (void)max; return 1; }
int sceHttp2CreateTemplate(int context, const char *agent, int version, int proxy) {
    (void)context; (void)agent; (void)version; (void)proxy; return 1;
}
int sceHttp2CreateRequestWithURL(int id, const char *method, const char *url, uint64_t length) {
    (void)id;
    snprintf(web.head, sizeof(web.head), "%s %s HTTP/1.0\r\nContent-Length: %llu\r\n", method, url,
             (unsigned long long)length);
    return 1;
}
int sceHttp2AddRequestHeader(int id, const char *name, const char *value, uint32_t mode) {
    (void)id; (void)mode;
    size_t used = strlen(web.head);
    snprintf(web.head + used, sizeof(web.head) - used, "%s: %s\r\n", name, value);
    return 0;
}
int sceHttp2SetConnectTimeOut(int id, uint32_t us) { (void)id; (void)us; return 0; }
int sceHttp2SetRecvTimeOut(int id, uint32_t us) { (void)id; (void)us; return 0; }
int sceHttp2SendRequest(int id, const void *body, size_t size) {
    (void)id;
    FILE *f = fopen("/data/test/google_port", "r");
    int port = 0;
    if (!f) return -1;
    if (fscanf(f, "%d", &port) != 1) port = 0;
    fclose(f);
    struct sockaddr_in to = { .sin_family = AF_INET, .sin_port = htons((uint16_t)port) };
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0 || connect(fd, (struct sockaddr *)&to, sizeof(to))) { close(fd); return -1; }
    if (write(fd, web.head, strlen(web.head)) < 0 || write(fd, "\r\n", 2) < 0 ||
        (size && write(fd, body, size) < 0)) { close(fd); return -1; }
    size_t got = 0;
    ssize_t n;
    while (got < sizeof(web.reply) - 1 && (n = read(fd, web.reply + got, sizeof(web.reply) - 1 - got)) > 0)
        got += (size_t)n;
    close(fd);
    web.reply[got] = 0;
    char *start = strstr(web.reply, "\r\n\r\n");
    if (got < 12 || !start) return -1;
    web.status = atoi(web.reply + 9);
    web.at = (size_t)(start + 4 - web.reply);
    web.size = got;
    return 0;
}
int sceHttp2GetStatusCode(int id, int *status) { (void)id; *status = web.status; return 0; }
int sceHttp2ReadData(int id, void *out, size_t cap) {
    (void)id;
    size_t n = web.size - web.at;
    if (n > cap) n = cap;
    memcpy(out, web.reply + web.at, n);
    web.at += n;
    return (int)n;
}
int sceHttp2DeleteRequest(int id) { (void)id; return 0; }

/* Never powers anything off: records the call for the test to check. */
int sceShellCoreUtilRequestShutdown(void *options) {
    int zeroed = 1, result = 0;
    for (int i = 0; i < 64; i++) zeroed &= !((unsigned char *)options)[i];
    FILE *f = fopen("/data/test/shutdown_calls", "a");
    if (f) { fprintf(f, "%s\n", zeroed ? "zeroed" : "dirty"); fclose(f); }
    f = fopen("/data/test/shutdown_code", "r");
    if (f) { if (fscanf(f, "%d", &result) != 1) result = 0; fclose(f); }
    return result;
}
