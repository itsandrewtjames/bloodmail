#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <wayland-client.h>

enum { EV_MOVE = 3, EV_DOWN = 4, EV_UP = 5, EV_SCROLL = 6 };
typedef struct { uint32_t kind, mods; int32_t a, b; uint64_t t_ns; } HostEvent;
typedef struct {
    struct wl_surface *wl_surf;
    struct wl_touch *wl_touch;
    bool touch_active;
    int32_t touch_id;
    int touch_axis;
    double touch_x, touch_y, touch_start_x, touch_start_y;
} LinuxShell;
static HostEvent events[32];
static unsigned count;
static uint64_t mono_ns(void) { return count + 1; }
static float ui_scale_of(const LinuxShell *s) { (void)s; return 2.0f; }
static int32_t clamp_fp16(double v) { return (int32_t)(v * 16.0); }
static void wl_clip_set_serial(LinuxShell *s, uint32_t serial) { (void)s; (void)serial; }
static void ui_linux_push(LinuxShell *s, HostEvent ev) {
    (void)s;
    assert(count < sizeof(events) / sizeof(events[0]));
    events[count++] = ev;
}

#include "touch_callbacks.inc"

static wl_fixed_t point(int value) { return wl_fixed_from_int(value); }

int main(void) {
    LinuxShell shell = { .wl_surf = (struct wl_surface *)(uintptr_t)1 };
    assert(touch_l.down == touch_down);
    touch_down(&shell, NULL, 1, 0, shell.wl_surf, 7, point(20), point(40));
    assert(count == 1 && events[0].kind == EV_DOWN && events[0].mods == WL_TOUCH_FLAG);
    assert(events[0].a == 160 && events[0].b == 320);
    touch_down(&shell, NULL, 2, 0, shell.wl_surf, 8, point(40), point(40));
    touch_motion(&shell, NULL, 0, 8, point(80), point(40));
    assert(count == 1);
    touch_motion(&shell, NULL, 0, 7, point(60), point(42));
    assert(count == 2 && shell.touch_axis == 1 && events[1].kind == EV_MOVE);
    touch_up(&shell, NULL, 3, 0, 7);
    assert(count == 3 && events[2].kind == EV_UP && events[2].mods == WL_TOUCH_FLAG);

    touch_down(&shell, NULL, 4, 0, shell.wl_surf, 9, point(100), point(100));
    touch_motion(&shell, NULL, 0, 9, point(102), point(70));
    assert(count == 7 && shell.touch_axis == 2);
    assert(events[4].kind == EV_MOVE);
    assert(events[5].kind == EV_UP && events[5].mods == (WL_TOUCH_FLAG | WL_TOUCH_CANCEL_FLAG));
    assert(events[6].kind == EV_SCROLL && events[6].b == -240);
    touch_motion(&shell, NULL, 0, 9, point(102), point(40));
    touch_up(&shell, NULL, 5, 0, 9);
    assert(count == 8 && events[7].kind == EV_SCROLL && events[7].b == -240);

    touch_down(&shell, NULL, 6, 0, shell.wl_surf, 10, point(20), point(20));
    touch_cancel(&shell, NULL);
    assert(count == 10 && events[9].kind == EV_UP && (events[9].mods & WL_TOUCH_CANCEL_FLAG));
    touch_up(&shell, NULL, 7, 0, 10);
    assert(count == 10 && !shell.touch_active);
    return 0;
}
