#include <wayland-client.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* The minimal virtual pointer protocol needed by the private Sway test. */
static const struct wl_interface pointer_iface;
static const struct wl_interface *create_types[] = {
    &wl_seat_interface, &pointer_iface
};
static const struct wl_message pointer_requests[] = {
    {"motion", "uff", NULL}, {"motion_absolute", "uuuuu", NULL},
    {"button", "uuu", NULL}, {"axis", "uuf", NULL}, {"frame", "", NULL}
};
static const struct wl_interface pointer_iface = {
    "zwlr_virtual_pointer_v1", 1, 5, pointer_requests, 0, NULL
};
static const struct wl_message manager_requests[] = {
    {"create_virtual_pointer", "?on", create_types}
};
static const struct wl_interface manager_iface = {
    "zwlr_virtual_pointer_manager_v1", 1, 1, manager_requests, 0, NULL
};
static struct wl_proxy *manager;
static void found(void *data, struct wl_registry *registry, uint32_t name,
                  const char *iface, uint32_t version) {
    (void)data;
    (void)version;
    if (!strcmp(iface, manager_iface.name))
        manager = wl_registry_bind(registry, name, &manager_iface, 1);
}
static void gone(void *data, struct wl_registry *registry, uint32_t name) {
    (void)data; (void)registry; (void)name;
}
int main(int argc, char **argv) {
    const char *display = getenv("WAYLAND_DISPLAY");
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    if ((argc != 3 && argc != 4) || !getenv("BLOODMAIL_CALENDAR_TEST_POINTER") ||
        !display || strcmp(display, "wayland-1") || !runtime ||
        !strstr(runtime, "/bm-calendar-screen-")) {
        fprintf(stderr, "Refusing pointer outside the private calendar test.\n");
        return 1;
    }
    struct wl_display *d = wl_display_connect(NULL);
    if (!d) { fprintf(stderr, "Cannot connect to private display.\n"); return 2; }
    struct wl_registry *r = wl_display_get_registry(d);
    const struct wl_registry_listener listener = {found, gone};
    wl_registry_add_listener(r, &listener, NULL);
    wl_display_roundtrip(d);
    if (!manager) { fprintf(stderr, "Virtual pointer unavailable.\n"); return 3; }
    struct wl_proxy *p = wl_proxy_marshal_constructor(manager, 0, &pointer_iface, NULL, NULL);
    if (!p) { fprintf(stderr, "Cannot create virtual pointer.\n"); return 4; }
    wl_display_roundtrip(d);
    usleep(100000);
    wl_proxy_marshal(p, 1, 100u, (uint32_t)atoi(argv[1]), (uint32_t)atoi(argv[2]), 1280u, 800u);
    wl_proxy_marshal(p, 4);
    wl_display_roundtrip(d);
    usleep(90000);
    if (argc == 4) {
        wl_proxy_marshal(p, 3, 200u, 0u, wl_fixed_from_int(atoi(argv[3])));
        wl_proxy_marshal(p, 4);
        wl_display_roundtrip(d);
        wl_display_disconnect(d);
        return 0;
    }
    for (int state = 1; state >= 0; --state) {
        wl_proxy_marshal(p, 2, (uint32_t)(300-state*100), 272u, (uint32_t)state);
        wl_proxy_marshal(p, 4);
        wl_display_roundtrip(d);
        usleep(120000);
    }
    wl_display_disconnect(d);
    return 0;
}
