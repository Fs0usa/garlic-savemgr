#ifndef PM_LOG_H
#define PM_LOG_H

#include <stddef.h>

/* Keeps the last lines in memory and in a file that survives restarts. */
void logprintf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
/* Reads the earlier runs' log and starts writing to `path`. */
void log_open(const char *path);
/* Copies the log into `out` and returns its length. */
size_t log_copy(char *out, size_t cap);
/* Writes the signal and a stack trace to the log when PManager crashes. */
void log_catch_crashes(void *code_base);

#define LOG_BUF_SIZE (128 * 1024)

#endif
