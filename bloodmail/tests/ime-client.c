// Fixture for the private Sway seat in tests/screen. Exercise the actual
// compositor text-input protocol, including Enter during composition.
#include <wayland-client.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static const struct wl_message methods[] = {
    {"commit_string","s",NULL}, {"set_preedit_string","sii",NULL},
    {"delete_surrounding_text","uu",NULL}, {"commit","u",NULL}
};
static const struct wl_message events[] = {
    {"activate","",NULL}, {"deactivate","",NULL}, {"surrounding_text","suu",NULL},
    {"text_change_cause","u",NULL}, {"content_type","uu",NULL}, {"done","",NULL},
    {"unavailable","",NULL}
};
static const struct wl_interface input = {"zwp_input_method_v2",1,4,methods,7,events};
static const struct wl_interface *types[] = {&wl_seat_interface,&input};
static const struct wl_message requests[] = {{"get_input_method","on",types}};
static const struct wl_interface manager_iface = {"zwp_input_method_manager_v2",1,1,requests,0,NULL};
static struct wl_proxy *manager, *seat;
static unsigned serial;
static int active;

static void find(void *data, struct wl_registry *reg, uint32_t id, const char *iface, uint32_t version) {
    (void)data; (void)version;
    if (!strcmp(iface,manager_iface.name)) manager=wl_registry_bind(reg,id,&manager_iface,1);
    if (!strcmp(iface,"wl_seat")) seat=wl_registry_bind(reg,id,&wl_seat_interface,1);
}
static void gone(void *data, struct wl_registry *reg, uint32_t id) {
    (void)data; (void)reg; (void)id;
}
static int dispatch(const void *impl, void *proxy, uint32_t op, const struct wl_message *event, union wl_argument *args) {
    (void)impl; (void)proxy; (void)event; (void)args;
    if (op==0) active=1;
    if (op==1) active=0;
    if (op==5) serial++;
    if (op==6) exit(4);
    return 0;
}
static void ready(const char *msg) { puts(msg); fflush(stdout); }

int main(void) {
    const char *runtime=getenv("XDG_RUNTIME_DIR"), *home=getenv("HOME"), *display=getenv("WAYLAND_DISPLAY");
    if (!runtime || !home || strcmp(home,runtime) || !strstr(runtime,"/bm-ime-") ||
        !display || strcmp(display,"wayland-1") || getenv("WAYLAND_SOCKET")) return 2;
    struct wl_display *d=wl_display_connect(NULL);
    if (!d) return 3;
    struct wl_registry *r=wl_display_get_registry(d);
    static const struct wl_registry_listener listener={find,gone};
    wl_registry_add_listener(r,&listener,NULL);
    if (wl_display_roundtrip(d)<0 || !manager || !seat) return 4;
    struct wl_proxy *ime=wl_proxy_marshal_constructor(manager,0,&input,seat,NULL);
    if (!ime || wl_proxy_add_dispatcher(ime,dispatch,NULL,NULL)<0 || wl_display_roundtrip(d)<0) return 5;
    ready("listening");
    if (getchar()!='g' || wl_display_roundtrip(d)<0) return 6;
    for (int i=0;i<200 && (!active || !serial);i++) {
        usleep(25000);
        if (wl_display_roundtrip(d)<0) return 6;
    }
    if (!active || !serial) {fputs("No focused text input\n",stderr); return 7;}
    wl_proxy_marshal(ime,1,"かな",6,6);
    wl_proxy_marshal(ime,3,serial);
    if (wl_display_roundtrip(d)<0) return 8;
    ready("preedit");
    if (getchar()!='y' || wl_display_roundtrip(d)<0 || !active) return 9;
    wl_proxy_marshal(ime,1,"",0,0);
    wl_proxy_marshal(ime,0,"仮名");
    wl_proxy_marshal(ime,3,serial);
    if (wl_display_roundtrip(d)<0) return 10;
    ready("commit");
    wl_display_disconnect(d);
    return 0;
}
