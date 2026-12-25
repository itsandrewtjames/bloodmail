#include <wayland-client.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Minimal virtual-pointer protocol for a private, headless Sway instance. */
static const struct wl_interface pointer_iface;
static const struct wl_interface *create_types[] = { &wl_seat_interface, &pointer_iface };
static const struct wl_message pointer_requests[] = {
    {"motion", "uff", NULL}, {"motion_absolute", "uuuuu", NULL},
    {"button", "uuu", NULL}, {"axis", "uuf", NULL}, {"frame", "", NULL}
};
static const struct wl_interface pointer_iface = {
    "zwlr_virtual_pointer_v1", 1, 5, pointer_requests, 0, NULL
};
static const struct wl_message manager_requests[] = { {"create_virtual_pointer", "?on", create_types} };
static const struct wl_interface manager_iface = {
    "zwlr_virtual_pointer_manager_v1", 1, 1, manager_requests, 0, NULL
};
static struct wl_proxy *manager;
static void found(void *data, struct wl_registry *registry, uint32_t name,
                  const char *iface, uint32_t version) {
    (void)data; (void)version;
    if (!strcmp(iface, manager_iface.name)) manager = wl_registry_bind(registry, name, &manager_iface, 1);
}
static void gone(void *data, struct wl_registry *registry, uint32_t name) {
    (void)data; (void)registry; (void)name;
}
static void motion(struct wl_display *d, struct wl_proxy *p, unsigned time, unsigned x, unsigned y) {
    wl_proxy_marshal(p, 1, time, x, y, 1280u, 800u);
    wl_proxy_marshal(p, 4);
    wl_display_roundtrip(d);
}
static void button(struct wl_display *d, struct wl_proxy *p, unsigned time, unsigned code, unsigned down) {
    wl_proxy_marshal(p, 2, time, code, down);
    wl_proxy_marshal(p, 4);
    wl_display_roundtrip(d);
}
int main(int argc, char **argv) {
    const char *display = getenv("WAYLAND_DISPLAY"), *runtime = getenv("XDG_RUNTIME_DIR");
    if (!getenv("BLOODMAIL_ROW_TEST_POINTER") || !display || strcmp(display, "wayland-1") ||
        !runtime || !strstr(runtime, "/bm-row-screen-")) {
        fprintf(stderr, "Refusing pointer outside the private row test.\n");
        return 1;
    }
    int arg = 1, code = 272, drag = 0, move_only = 0;
    if (argc > 1 && !strcmp(argv[1], "--right")) { code = 273; ++arg; }
    else if (argc > 1 && !strcmp(argv[1], "--middle")) { code = 274; ++arg; }
    else if (argc > 1 && !strcmp(argv[1], "--move")) { move_only = 1; ++arg; }
    else if (argc > 1 && !strcmp(argv[1], "--drag")) { drag = 1; ++arg; }
    if (argc != arg + (drag ? 4 : 2)) return 2;
    unsigned x = (unsigned)atoi(argv[arg]), y = (unsigned)atoi(argv[arg+1]);
    unsigned end_x = drag ? (unsigned)atoi(argv[arg+2]) : x;
    unsigned end_y = drag ? (unsigned)atoi(argv[arg+3]) : y;
    if (x >= 1280 || end_x >= 1280 || y >= 800 || end_y >= 800) return 2;
    struct wl_display *d = wl_display_connect(NULL);
    if (!d) return 3;
    struct wl_registry *r = wl_display_get_registry(d);
    const struct wl_registry_listener listener = {found, gone};
    wl_registry_add_listener(r, &listener, NULL);
    wl_display_roundtrip(d);
    if (!manager) return 4;
    struct wl_proxy *p = wl_proxy_marshal_constructor(manager, 0, &pointer_iface, NULL, NULL);
    if (!p) return 5;
    wl_display_roundtrip(d);
    usleep(100000);
    motion(d, p, 100, x, y);
    usleep(150000);
    if (!move_only) {
        button(d, p, 200, code, 1);
        usleep(150000);
        if (drag) {
            for (int i = 1; i <= 16; ++i) {
                int xx = (int)x + ((int)end_x - (int)x) * i / 16;
                int yy = (int)y + ((int)end_y - (int)y) * i / 16;
                motion(d, p, 200u + (unsigned)i * 40u, (unsigned)xx, (unsigned)yy);
                usleep(40000);
            }
            usleep(200000);
            if (getenv("BLOODMAIL_TEST_HOLD_DRAG")) {
                puts("held");
                fflush(stdout);
                if (getchar() == EOF) return 6;
            }
        }
        button(d, p, 1000, code, 0);
        usleep(150000);
    }
    wl_display_disconnect(d);
    return 0;
}
