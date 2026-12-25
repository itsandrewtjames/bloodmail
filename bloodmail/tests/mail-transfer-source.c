#define _GNU_SOURCE
#include <wayland-client.h>
#include "xdg-shell-client-protocol.h"
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static struct wl_compositor *compositor;
static struct xdg_wm_base *wm;
static struct wl_shm *shm;
static struct wl_seat *seat;
static struct wl_data_device_manager *manager;
static struct wl_data_device *device;
static struct wl_surface *surface;
static struct wl_buffer *buffer;
static const char *uri;

static void global(void *d, struct wl_registry *r, uint32_t n, const char *name, uint32_t v) {
    (void)d;
    if (!strcmp(name, "xdg_wm_base")) wm = wl_registry_bind(r,n,&xdg_wm_base_interface,1);
    if (!strcmp(name, "wl_compositor")) compositor = wl_registry_bind(r,n,&wl_compositor_interface,1);
    if (!strcmp(name, "wl_shm")) shm = wl_registry_bind(r,n,&wl_shm_interface,1);
    if (!strcmp(name, "wl_seat")) seat = wl_registry_bind(r,n,&wl_seat_interface,1);
    if (!strcmp(name, "wl_data_device_manager") && v >= 3)
        manager = wl_registry_bind(r,n,&wl_data_device_manager_interface,3);
}
static void gone(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static void ping(void *d, struct xdg_wm_base *wm, uint32_t serial) { (void)d; xdg_wm_base_pong(wm,serial); }
static void configured(void *d, struct xdg_surface *s, uint32_t serial) {
    (void)d; xdg_surface_ack_configure(s,serial);
    if (buffer) { wl_surface_attach(surface,buffer,0,0); wl_surface_damage(surface,0,0,240,180); }
    wl_surface_commit(surface);
}
static void top_config(void *d, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *a) {
    (void)d; (void)t; (void)w; (void)h; (void)a;
}
static void top_close(void *d, struct xdg_toplevel *t) { (void)d; (void)t; exit(0); }
static void enter(void *d, struct wl_pointer *p, uint32_t s, struct wl_surface *w, wl_fixed_t x, wl_fixed_t y) {
    (void)d; (void)p; (void)s; (void)w; (void)x; (void)y;
}
static void leave(void *d, struct wl_pointer *p, uint32_t s, struct wl_surface *w) { (void)d; (void)p; (void)s; (void)w; }
static void motion(void *d, struct wl_pointer *p, uint32_t t, wl_fixed_t x, wl_fixed_t y) {
    (void)d; (void)p; (void)t; (void)x; (void)y;
}
static void axis(void *d, struct wl_pointer *p, uint32_t t, uint32_t a, wl_fixed_t v) {
    (void)d; (void)p; (void)t; (void)a; (void)v;
}
static void target(void *d, struct wl_data_source *s, const char *mime) { (void)d; (void)s; (void)mime; }
static void send_data(void *d, struct wl_data_source *s, const char *mime, int32_t fd) {
    (void)d; (void)s;
    if (!strcmp(mime,"text/uri-list")) {
        size_t n = strlen(uri);
        if (write(fd,uri,n) == (ssize_t)n) (void)write(fd,"\r\n",2);
    }
    close(fd);
}
static void cancelled(void *d, struct wl_data_source *s) { (void)d; wl_data_source_destroy(s); }
static void performed(void *d, struct wl_data_source *s) { (void)d; (void)s; }
static void finished(void *d, struct wl_data_source *s) { (void)d; wl_data_source_destroy(s); }
static void action(void *d, struct wl_data_source *s, uint32_t a) { (void)d; (void)s; (void)a; }
static const struct wl_data_source_listener source_listener = {
    .target=target, .send=send_data, .cancelled=cancelled, .dnd_drop_performed=performed,
    .dnd_finished=finished, .action=action
};
static void button(void *d, struct wl_pointer *p, uint32_t serial, uint32_t time, uint32_t b, uint32_t state) {
    (void)d; (void)p; (void)time;
    if (b != 272 || state != WL_POINTER_BUTTON_STATE_PRESSED) return;
    struct wl_data_source *source = wl_data_device_manager_create_data_source(manager);
    wl_data_source_add_listener(source,&source_listener,NULL);
    wl_data_source_offer(source,"text/uri-list");
    wl_data_source_set_actions(source,WL_DATA_DEVICE_MANAGER_DND_ACTION_COPY);
    wl_data_device_start_drag(device,source,surface,NULL,serial);
}
static void offered(void *d, struct wl_data_offer *o, const char *mime) { (void)d; (void)o; (void)mime; }
static void source_actions(void *d, struct wl_data_offer *o, uint32_t a) { (void)d; (void)o; (void)a; }
static const struct wl_data_offer_listener offer_listener = {
    .offer=offered, .source_actions=source_actions, .action=source_actions
};
static void offer(void *d, struct wl_data_device *dev, struct wl_data_offer *o) {
    (void)d; (void)dev; wl_data_offer_add_listener(o,&offer_listener,NULL);
}
static void dd_enter(void *d, struct wl_data_device *dev, uint32_t s, struct wl_surface *w,
                     wl_fixed_t x, wl_fixed_t y, struct wl_data_offer *o) {
    (void)d; (void)dev; (void)s; (void)w; (void)x; (void)y; (void)o;
}
static void dd_leave(void *d, struct wl_data_device *dev) { (void)d; (void)dev; }
static void dd_motion(void *d, struct wl_data_device *dev, uint32_t t, wl_fixed_t x, wl_fixed_t y) {
    (void)d; (void)dev; (void)t; (void)x; (void)y;
}
static void dd_drop(void *d, struct wl_data_device *dev) { (void)d; (void)dev; }
static void selection(void *d, struct wl_data_device *dev, struct wl_data_offer *o) {
    (void)d; (void)dev; if (o) wl_data_offer_destroy(o);
}
int main(int argc, char **argv) {
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    if (argc != 2 || !getenv("BLOODMAIL_TRANSFER_TEST") || !runtime ||
        !strstr(runtime,"/bloodmail-transfer-")) return 2;
    uri=argv[1];
    struct wl_display *display=wl_display_connect(NULL);
    if (!display) return 3;
    struct wl_registry *registry=wl_display_get_registry(display);
    const struct wl_registry_listener reg={global,gone};
    wl_registry_add_listener(registry,&reg,NULL);
    wl_display_roundtrip(display);
    if (!compositor || !shm || !seat || !manager) return 4;
    if (!wm) return 4;
    static const struct xdg_wm_base_listener wm_listener={ping};
    xdg_wm_base_add_listener(wm,&wm_listener,NULL);
    struct wl_pointer *pointer=wl_seat_get_pointer(seat);
    static const struct wl_pointer_listener pointer_listener={
        .enter=enter, .leave=leave, .motion=motion, .button=button, .axis=axis
    };
    wl_pointer_add_listener(pointer,&pointer_listener,NULL);
    device=wl_data_device_manager_get_data_device(manager,seat);
    static const struct wl_data_device_listener device_listener={
        .data_offer=offer, .enter=dd_enter, .leave=dd_leave, .motion=dd_motion,
        .drop=dd_drop, .selection=selection
    };
    wl_data_device_add_listener(device,&device_listener,NULL);
    surface=wl_compositor_create_surface(compositor);
    struct xdg_surface *xdg=xdg_wm_base_get_xdg_surface(wm,surface);
    static const struct xdg_surface_listener surface_listener={configured};
    xdg_surface_add_listener(xdg,&surface_listener,NULL);
    struct xdg_toplevel *top=xdg_surface_get_toplevel(xdg);
    static const struct xdg_toplevel_listener top_listener={.configure=top_config,.close=top_close};
    xdg_toplevel_add_listener(top,&top_listener,NULL);
    xdg_toplevel_set_title(top,"Synthetic file drag");
    xdg_toplevel_set_app_id(top,"bloodmail-test-drag");
    int fd=memfd_create("bloodmail-test-drag",0);
    const size_t size=240*180*4;
    if (fd<0 || ftruncate(fd,(off_t)size)) return 5;
    void *pixels=mmap(NULL,size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
    if (pixels==MAP_FAILED) return 5;
    memset(pixels,0x44,size);
    struct wl_shm_pool *pool=wl_shm_create_pool(shm,fd,(int32_t)size);
    buffer=wl_shm_pool_create_buffer(pool,0,240,180,240*4,WL_SHM_FORMAT_XRGB8888);
    wl_surface_commit(surface);
    while (wl_display_dispatch(display)>=0) {}
    return 0;
}
