/* PS5 system calls for the host build.
 * The "running game" is read from /data/test/running as "<app id> <title id>".
 * Notifications are appended to /data/test/notifications.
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
int sceFsMountSaveData() { return -1; }
int sceFsUmountSaveData() { return -1; }
int sceFsCreatePfsSaveDataImage() { return -1; }
int sceFsUfsAllocateSaveData() { return -1; }
int sysctlbyname() { return -1; }
int kernel_set_ucred_uid() { return 0; }
