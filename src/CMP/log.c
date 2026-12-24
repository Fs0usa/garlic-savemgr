#include "log.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>

#define LOG_FILE_LIMIT (512 * 1024)

static pthread_mutex_t g_mtx = PTHREAD_MUTEX_INITIALIZER;
static char g_buf[LOG_BUF_SIZE];
static size_t g_len, g_file_len;
static char g_path[256], g_last[1024];
static unsigned g_repeats;
static int g_fd = -1;
static uintptr_t g_base;

/* Call with g_mtx held. When full, the oldest half is dropped. */
static void append(const char *text, size_t n) {
    if (n >= LOG_BUF_SIZE / 2) n = LOG_BUF_SIZE / 2 - 1;
    if (g_len + n >= LOG_BUF_SIZE) {
        size_t keep = LOG_BUF_SIZE / 2;
        if (keep > g_len) keep = g_len;
        memmove(g_buf, g_buf + g_len - keep, keep);
        g_len = keep;
    }
    memcpy(g_buf + g_len, text, n);
    g_len += n;
    if (g_fd < 0) return;
    if (g_file_len + n > LOG_FILE_LIMIT) {
        char old[280];
        snprintf(old, sizeof(old), "%s.old", g_path);
        rename(g_path, old);
        int fd = open(g_path, O_WRONLY | O_CREAT | O_APPEND, 0666);
        if (fd >= 0) { dup2(fd, g_fd); close(fd); g_file_len = 0; }
    }
    if (write(g_fd, text, n) == (ssize_t)n) g_file_len += n;
}

static void stamp(const char *message) {
    char line[1100];
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    size_t n = strftime(line, sizeof(line), "%Y-%m-%d %H:%M:%S ", &tm);
    int m = snprintf(line + n, sizeof(line) - n, "%s\n", message);
    if (m > 0) n += (size_t)m < sizeof(line) - n ? (size_t)m : sizeof(line) - n - 1;
    append(line, n);
}

void logprintf(const char *fmt, ...) {
    char message[1024];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(message, sizeof(message), fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    size_t len = strlen(message);
    while (len && message[len - 1] == '\n') message[--len] = 0;
    printf("%s\n", message);
    pthread_mutex_lock(&g_mtx);
    if (!strcmp(message, g_last)) {
        g_repeats++;   /* a failure that repeats must not push everything else out */
    } else {
        if (g_repeats) {
            char note[64];
            snprintf(note, sizeof(note), "(previous line repeated %u more times)", g_repeats);
            stamp(note);
            g_repeats = 0;
        }
        snprintf(g_last, sizeof(g_last), "%s", message);
        stamp(message);
    }
    pthread_mutex_unlock(&g_mtx);
}

void log_open(const char *path) {
    pthread_mutex_lock(&g_mtx);
    snprintf(g_path, sizeof(g_path), "%s", path);
    g_fd = open(path, O_RDWR | O_CREAT | O_APPEND, 0666);
    struct stat st;
    if (g_fd >= 0 && fstat(g_fd, &st) == 0) {
        g_file_len = (size_t)st.st_size;
        size_t want = g_file_len < LOG_BUF_SIZE / 2 ? g_file_len : LOG_BUF_SIZE / 2;
        ssize_t got = pread(g_fd, g_buf, want, (off_t)(g_file_len - want));
        g_len = got > 0 ? (size_t)got : 0;
    }
    pthread_mutex_unlock(&g_mtx);
}

size_t log_copy(char *out, size_t cap) {
    pthread_mutex_lock(&g_mtx);
    size_t n = g_len < cap ? g_len : cap;
    memcpy(out, g_buf + g_len - n, n);
    pthread_mutex_unlock(&g_mtx);
    return n;
}

/* No lock here: the crash may have happened while it was held. */
static void crash_line(const char *label, uintptr_t value) {
    char line[128];
    int n = snprintf(line, sizeof(line), "  %s 0x%llx (main%+lld)\n", label,
                     (unsigned long long)value, (long long)(value - g_base));
    if (n > 0 && g_fd >= 0 && write(g_fd, line, (size_t)n) < 0) return;
}

static void crashed(int sig, siginfo_t *info, void *context) {
    char line[160];
    int n = snprintf(line, sizeof(line), "CRASH: signal %d (%s), address %p, errno %d\n", sig,
                     sig == SIGSEGV ? "invalid memory access" : sig == SIGABRT ? "aborted"
                     : sig == SIGBUS ? "bus error" : sig == SIGFPE ? "arithmetic error"
                     : "illegal instruction", info ? info->si_addr : NULL, errno);
    if (n > 0 && g_fd >= 0 && write(g_fd, line, (size_t)n) < 0) _exit(128 + sig);
    ucontext_t *uc = context;
#ifdef __linux__
    if (uc) crash_line("failed at", (uintptr_t)uc->uc_mcontext.gregs[REG_RIP]);
#else
    if (uc) crash_line("failed at", (uintptr_t)uc->uc_mcontext.mc_rip);
#endif
    /* Follow the saved frame pointers, never leaving this stack. */
    uintptr_t *frame = __builtin_frame_address(0), *start = frame;
    for (int depth = 0; depth < 24 && frame; depth++) {
        if (frame[1]) crash_line("called from", frame[1]);
        uintptr_t *next = (uintptr_t *)frame[0];
        if (next <= frame || (uintptr_t)next & 7 || (char *)next - (char *)start > 256 * 1024) break;
        frame = next;
    }
    signal(sig, SIG_DFL);
    raise(sig);
}

void log_catch_crashes(void *code_base) {
    g_base = (uintptr_t)code_base;
    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_sigaction = crashed;
    action.sa_flags = SA_SIGINFO;
    sigemptyset(&action.sa_mask);
    int signals[] = { SIGSEGV, SIGABRT, SIGBUS, SIGFPE, SIGILL };
    for (size_t i = 0; i < sizeof(signals) / sizeof(signals[0]); i++)
        sigaction(signals[i], &action, NULL);
}
