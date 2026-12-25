#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

typedef struct {
    int fd;
    SSL_CTX *ctx;
    SSL *ssl;
    unsigned char buf[8192];
    size_t pos, end;
} mb_conn;

static int mb_host_string(const unsigned char *host, size_t n, char out[256]) {
    if (!n || n >= 256 || memchr(host, 0, n)) return 0;
    memcpy(out, host, n);
    out[n] = 0;
    return 1;
}

int64_t mb_open(const unsigned char *host, size_t n, uint64_t port) {
    char name[256], service[6];
    if (!mb_host_string(host, n, name) || !port || port > 65535) return 0;
    snprintf(service, sizeof(service), "%u", (unsigned)port);
    struct addrinfo hints = {0}, *addresses = NULL;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_family = AF_UNSPEC;
    if (getaddrinfo(name, service, &hints, &addresses)) return 0;
    int fd = -1;
    for (struct addrinfo *a = addresses; a; a = a->ai_next) {
        fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (fd < 0) continue;
        int flags = fcntl(fd, F_GETFL, 0);
        if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0) {
            close(fd); fd = -1; continue;
        }
        int rc = connect(fd, a->ai_addr, a->ai_addrlen);
        if (rc < 0 && errno == EINPROGRESS) {
            struct pollfd p = {fd, POLLOUT, 0};
            int error = 0;
            socklen_t len = sizeof(error);
            rc = poll(&p, 1, 10000);
            if (rc > 0 && !getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) && !error) rc = 0;
            else rc = -1;
        }
        if (rc || fcntl(fd, F_SETFL, flags) < 0) {
            close(fd); fd = -1; continue;
        }
        struct timeval timeout = {30, 0};
        if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout))) {
            close(fd); fd = -1; continue;
        }
        break;
    }
    freeaddrinfo(addresses);
    if (fd < 0) return 0;
    mb_conn *c = calloc(1, sizeof(*c));
    if (!c) { close(fd); return 0; }
    c->fd = fd;
    signal(SIGPIPE, SIG_IGN);
    return (int64_t)(intptr_t)c;
}

int64_t mb_tls(int64_t handle, const unsigned char *host, size_t n) {
    mb_conn *c = (mb_conn *)(intptr_t)handle;
    char name[256];
    unsigned char address[16];
    if (!c || c->ssl || c->pos != c->end || !mb_host_string(host, n, name)) return 0;
    c->ctx = SSL_CTX_new(TLS_client_method());
    if (!c->ctx || !SSL_CTX_set_min_proto_version(c->ctx, TLS1_2_VERSION) ||
        !SSL_CTX_set_default_verify_paths(c->ctx)) return 0;
    SSL_CTX_set_verify(c->ctx, SSL_VERIFY_PEER, NULL);
    c->ssl = SSL_new(c->ctx);
    if (!c->ssl || !SSL_set_fd(c->ssl, c->fd)) return 0;
    if (inet_pton(AF_INET, name, address) == 1 || inet_pton(AF_INET6, name, address) == 1) {
        if (!X509_VERIFY_PARAM_set1_ip_asc(SSL_get0_param(c->ssl), name)) return 0;
    } else if (!SSL_set_tlsext_host_name(c->ssl, name) || !SSL_set1_host(c->ssl, name)) return 0;
    return SSL_connect(c->ssl) == 1 && SSL_get_verify_result(c->ssl) == X509_V_OK;
}

static ssize_t mb_fill(mb_conn *c) {
    int n = c->ssl ? SSL_read(c->ssl, c->buf, sizeof(c->buf)) :
        (int)recv(c->fd, c->buf, sizeof(c->buf), 0);
    if (n > 0) { c->pos = 0; c->end = (size_t)n; }
    return n;
}

int64_t mb_line(int64_t handle, unsigned char *out, size_t cap) {
    mb_conn *c = (mb_conn *)(intptr_t)handle;
    if (!c) return -1;
    size_t n = 0;
    while (n < cap) {
        if (c->pos == c->end && mb_fill(c) <= 0) return -1;
        unsigned char b = c->buf[c->pos++];
        out[n++] = b;
        if (b == '\n') return (int64_t)n;
    }
    return -1;
}

int64_t mb_read(int64_t handle, unsigned char *out, size_t cap) {
    mb_conn *c = (mb_conn *)(intptr_t)handle;
    if (!c || !cap) return -1;
    if (c->pos == c->end && mb_fill(c) <= 0) return -1;
    size_t n = c->end - c->pos;
    if (n > cap) n = cap;
    memcpy(out, c->buf + c->pos, n);
    c->pos += n;
    return (int64_t)n;
}

int64_t mb_write(int64_t handle, const unsigned char *data, size_t n) {
    mb_conn *c = (mb_conn *)(intptr_t)handle;
    if (!c) return 0;
    while (n) {
        int count = n > 16384 ? 16384 : (int)n;
        int rc = c->ssl ? SSL_write(c->ssl, data, count) : (int)send(c->fd, data, count, 0);
        if (rc <= 0) return 0;
        data += rc;
        n -= (size_t)rc;
    }
    return 1;
}

void mb_close(int64_t handle) {
    mb_conn *c = (mb_conn *)(intptr_t)handle;
    if (!c) return;
    if (c->ssl) SSL_free(c->ssl);
    if (c->ctx) SSL_CTX_free(c->ctx);
    close(c->fd);
    free(c);
}

int64_t mb_save(const unsigned char *path, size_t n, const unsigned char *data, size_t size) {
    char name[4096];
    if (n < 2 || n >= sizeof(name) || path[0] != '/' || memchr(path, 0, n)) return 0;
    memcpy(name, path, n);
    name[n] = 0;
    int dir = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir < 0) return 0;
    char *part = name + 1;
    for (;;) {
        char *slash = strchr(part, '/');
        if (slash) *slash = 0;
        if (!*part || !strcmp(part, ".") || !strcmp(part, "..")) { close(dir); return 0; }
        if (!slash) break;
        int next = openat(dir, part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(dir);
        if (next < 0) return 0;
        dir = next;
        part = slash + 1;
    }
    int fd = openat(dir, part, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) { close(dir); return 0; }
    int ok = 1;
    size_t at = 0;
    while (at < size) {
        ssize_t count = write(fd, data + at, size - at);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) { ok = 0; break; }
        at += (size_t)count;
    }
    if (ok && fsync(fd)) ok = 0;
    if (close(fd)) ok = 0;
    if (!ok) unlinkat(dir, part, 0);
    close(dir);
    return ok;
}

int64_t mb_load(const unsigned char *path, size_t n, unsigned char *data, size_t cap) {
    char name[4096];
    if (n < 2 || n >= sizeof(name) || path[0] != '/' || memchr(path, 0, n)) return -1;
    memcpy(name, path, n);
    name[n] = 0;
    int dir = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir < 0) return -1;
    char *part = name + 1;
    int fd = -1;
    for (;;) {
        char *slash = strchr(part, '/');
        if (slash) *slash = 0;
        if (!*part || !strcmp(part, ".") || !strcmp(part, "..")) { close(dir); return -1; }
        if (!slash) {
            fd = openat(dir, part, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
            close(dir);
            break;
        }
        int next = openat(dir, part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(dir);
        if (next < 0) return -1;
        dir = next;
        part = slash + 1;
    }
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 0 || (uint64_t)st.st_size > cap) {
        close(fd); return -1;
    }
    size_t used = 0;
    while (used < cap) {
        ssize_t count = read(fd, data + used, cap - used);
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) { close(fd); return -1; }
        if (!count) { close(fd); return (int64_t)used; }
        used += (size_t)count;
    }
    close(fd);
    return (int64_t)used;
}

// Wait for new bytes without losing data buffered by the line reader or TLS.
int64_t mb_ready(int64_t handle) {
    mb_conn *c = (mb_conn *)(intptr_t)handle;
    if (!c) return -1;
    if (c->pos != c->end || (c->ssl && SSL_pending(c->ssl) > 0)) return 1;
    struct pollfd p = { .fd = c->fd, .events = POLLIN };
    int rc = poll(&p, 1, 2000);
    if (rc == 0 || (rc < 0 && errno == EINTR)) return 0;
    return rc > 0 && (p.revents & POLLIN) ? 1 : -1;
}
