#include "https.h"
#include "log.h"

#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

int sceNetInit(void);
int sceNetPoolCreate(const char *name, int size, int flags);
int sceSslInit(size_t pool_size);
int sceHttp2Init(int net_pool, int ssl, size_t pool_size, int max_requests);
int sceHttp2CreateTemplate(int context, const char *agent, int version, int auto_proxy);
int sceHttp2CreateRequestWithURL(int template_id, const char *method, const char *url, uint64_t length);
int sceHttp2AddRequestHeader(int request, const char *name, const char *value, uint32_t mode);
int sceHttp2SetConnectTimeOut(int id, uint32_t microseconds);
int sceHttp2SetRecvTimeOut(int id, uint32_t microseconds);
int sceHttp2SendRequest(int request, const void *data, size_t size);
int sceHttp2GetStatusCode(int request, int *status);
int sceHttp2ReadData(int request, void *data, size_t size);
int sceHttp2DeleteRequest(int request);

static pthread_mutex_t g_https_mtx = PTHREAD_MUTEX_INITIALIZER;
static int g_template = -1;

/* Set up once, on first use. A failed step is tried again next time. */
static int https_template(void) {
    static int pool = -1, ssl = -1, context = -1;
    pthread_mutex_lock(&g_https_mtx);
    sceNetInit();
    if (pool < 0) pool = sceNetPoolCreate("pmanager-https", 32 * 1024, 0);
    if (pool >= 0 && ssl < 0) ssl = sceSslInit(256 * 1024);
    if (ssl >= 0 && context < 0) context = sceHttp2Init(pool, ssl, 256 * 1024, 4);
    if (context >= 0 && g_template < 0) g_template = sceHttp2CreateTemplate(context, "PManager", 3, 1);
    if (g_template < 0)
        logprintf("[PManager] ERROR HTTPS setup: net pool 0x%x, SSL 0x%x, HTTP/2 0x%x, template 0x%x",
                  (unsigned)pool, (unsigned)ssl, (unsigned)context, (unsigned)g_template);
    int result = g_template;
    pthread_mutex_unlock(&g_https_mtx);
    return result;
}

int cmp_https_request(const char *method, const char *url, const char *auth,
                      const char *content_type, const char *body,
                      char *out, size_t out_cap, char *err, size_t err_cap) {
    size_t length = body ? strlen(body) : 0, got = 0;
    int status = -1, request = -1, code = 0;
    if (out_cap) out[0] = 0;
    int template_id = https_template();
    if (template_id >= 0) request = sceHttp2CreateRequestWithURL(template_id, method, url, length);
    if (request < 0) {
        snprintf(err, err_cap, "The PS5 could not start an HTTPS connection (0x%x)",
                 (unsigned)(template_id < 0 ? template_id : request));
        logprintf("[PManager] ERROR %s %.*s: %s", method, (int)strcspn(url, "?"), url, err);
        return -1;
    }
    /* Without limits a stalled connection would also block stopping PManager. */
    sceHttp2SetConnectTimeOut(request, 15 * 1000000);
    sceHttp2SetRecvTimeOut(request, 20 * 1000000);
    if (auth) sceHttp2AddRequestHeader(request, "Authorization", auth, 0);
    if (content_type) sceHttp2AddRequestHeader(request, "Content-Type", content_type, 0);

    int sent = sceHttp2SendRequest(request, body, length);
    if (sent == 0) sent = sceHttp2GetStatusCode(request, &code);
    if (sent != 0) {
        snprintf(err, err_cap, "No answer over HTTPS (0x%x). Check the PS5's internet connection and clock",
                 (unsigned)sent);
    } else {
        while (got + 1 < out_cap) {
            int n = sceHttp2ReadData(request, out + got, out_cap - got - 1);
            if (n <= 0) break;
            got += (size_t)n;
        }
        if (out_cap) out[got] = 0;
        status = code;
    }
    sceHttp2DeleteRequest(request);
    /* The query and request body can hold secrets; an error reply does not. */
    if (status < 0)
        logprintf("[PManager] ERROR %s %.*s: %s", method, (int)strcspn(url, "?"), url, err);
    else if (status >= 400 && !(out_cap && strstr(out, "authorization_pending")))
        logprintf("[PManager] ERROR %s %.*s: HTTP %d %.300s", method, (int)strcspn(url, "?"), url,
                  status, out_cap ? out : "");
    return status;
}
