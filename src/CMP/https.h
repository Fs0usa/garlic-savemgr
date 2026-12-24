#ifndef CMP_HTTPS_H
#define CMP_HTTPS_H
#include <stddef.h>
/* HTTPS through the console's own libraries, so certificates are checked
 * against the PS5's store. Returns the HTTP status, or -1 with err set.
 * auth and content_type may be NULL; body may be NULL for no body. */
int cmp_https_request(const char *method, const char *url, const char *auth,
                      const char *content_type, const char *body,
                      char *out, size_t out_cap, char *err, size_t err_cap);
#endif
