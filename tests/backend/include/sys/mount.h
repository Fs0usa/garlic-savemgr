/* Host build: FreeBSD's statfs has f_mntonname, Linux's does not. */
#include_next <sys/mount.h>
#include <sys/statfs.h>
struct ps5_statfs { unsigned long f_bsize, f_blocks, f_bfree; char f_mntonname[1024]; };
static inline int ps5_statfs(const char *path, struct ps5_statfs *out) { (void)path; (void)out; return -1; }
#define statfs ps5_statfs
