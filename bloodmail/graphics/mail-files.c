#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <string.h>
/* Clipboard images become durable private compose files. Traverse without
   symlinks and never overwrite an existing path. */
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <errno.h>
int64_t blood_ui_mail_save(const uint8_t *path, uint64_t n, const uint8_t *data, uint64_t size) {
    char name[4096];
    if (!path || !data || n < 2 || n >= sizeof(name) || path[0] != '/' ||
        memchr(path, 0, n) || size == 0 || size > 20971520) return 0;
    memcpy(name, path, n); name[n] = 0;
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
        dir = next; part = slash + 1;
    }
    struct stat st;
    if (fstat(dir, &st) || st.st_uid != getuid() || (st.st_mode & 077)) { close(dir); return 0; }
    int fd = openat(dir, part, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) { close(dir); return 0; }
    uint64_t at = 0;
    while (at < size) {
        ssize_t count = write(fd, data + at, (size_t)(size - at));
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) break;
        at += (uint64_t)count;
    }
    int ok = at == size && fsync(fd) == 0;
    if (close(fd)) ok = 0;
    if (!ok) unlinkat(dir, part, 0);
    close(dir);
    return ok;
}

/* Accept local regular files only, without traversing symlinks or opening
   devices/FIFOs. The delivery transport revalidates before reading. */
uint64_t blood_ui_mail_local(const uint8_t *path, uint64_t n) {
    char name[4096];
    if (!path || n < 2 || n >= sizeof(name) || path[0] != '/' || memchr(path, 0, n)) return 0;
    memcpy(name, path, n); name[n] = 0;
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
        dir = next; part = slash + 1;
    }
    struct stat before;
    if (fstatat(dir, part, &before, AT_SYMLINK_NOFOLLOW) || !S_ISREG(before.st_mode)) {
        close(dir); return 0;
    }
    int fd = openat(dir, part, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
    close(dir);
    if (fd < 0) return 0;
    struct stat st;
    int ok = !fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_dev == before.st_dev &&
        st.st_ino == before.st_ino && st.st_size >= 0 && st.st_size <= 20971520;
    close(fd);
    return ok ? 1 : 0;
}

/* Return a verified private parent and a single leaf for ownership checks. */
static int mail_private_parent(const uint8_t *path, uint64_t n, char leaf[256]) {
    char name[4096];
    if (!path || n < 2 || n >= sizeof(name) || path[0] != '/' || memchr(path, 0, n)) return -1;
    memcpy(name, path, n); name[n] = 0;
    int dir = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir < 0) return -1;
    char *part = name + 1;
    for (;;) {
        char *slash = strchr(part, '/');
        if (slash) *slash = 0;
        if (!*part || !strcmp(part, ".") || !strcmp(part, "..")) { close(dir); return -1; }
        if (!slash) break;
        int next = openat(dir, part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(dir);
        if (next < 0) return -1;
        dir = next; part = slash + 1;
    }
    struct stat st;
    if (strlen(part) >= 256 || fstat(dir, &st) || st.st_uid != getuid() || (st.st_mode & 077)) {
        close(dir); return -1;
    }
    strcpy(leaf, part);
    return dir;
}

uint64_t blood_ui_mail_identity(const uint8_t *path, uint64_t n) {
    char leaf[256];
    int dir = mail_private_parent(path, n, leaf);
    if (dir < 0) return 0;
    struct stat st;
    uint64_t ino = !fstatat(dir, leaf, &st, AT_SYMLINK_NOFOLLOW) &&
        S_ISREG(st.st_mode) && st.st_uid == getuid() && st.st_nlink == 1 ? (uint64_t)st.st_ino : 0;
    close(dir);
    return ino;
}

uint64_t blood_ui_mail_remove(const uint8_t *path, uint64_t n, uint64_t ino) {
    if (!ino) return 0;
    char leaf[256];
    int dir = mail_private_parent(path, n, leaf);
    if (dir < 0) return 0;
    struct stat st;
    int ok = !fstatat(dir, leaf, &st, AT_SYMLINK_NOFOLLOW) &&
        S_ISREG(st.st_mode) && st.st_uid == getuid() && st.st_nlink == 1 &&
        (uint64_t)st.st_ino == ino && !unlinkat(dir, leaf, 0);
    close(dir);
    return ok ? 1 : 0;
}
