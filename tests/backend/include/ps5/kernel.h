/* Host build stand-in for the PS5 SDK header. */
#include <stdint.h>
#include <sys/types.h>
int kernel_set_ucred_authid(pid_t pid, uint64_t authid);
int kernel_get_ucred_caps(pid_t pid, uint8_t caps[16]);
int kernel_set_ucred_caps(pid_t pid, const uint8_t caps[16]);
