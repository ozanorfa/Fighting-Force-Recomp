/* TEST ONLY (macOS): virtual gamepads inside the game's own SDL3.
 *
 * Loaded with DYLD_INSERT_LIBRARIES by tools/ff_local_pads.py. After the
 * process starts SDL's joystick system it attaches VPADS_COUNT virtual
 * gamepads (SDL_AttachVirtualJoystick), so the game enumerates, opens and
 * reads them exactly like controllers that were plugged in before the start.
 * Pads 2 and 3 are the same model (one GUID). VPADS_CLASSIC=1 makes pads 1
 * and 2 look like a PlayStation Classic's: 10 buttons, the d-pad on axes 0
 * and 1, no sticks, and no mapping in SDL. VPADS_STICK_ONLY=1 makes pads 1
 * and 2 look as such a pad does through macOS's GameController framework: a
 * known gamepad without d-pad buttons, its d-pad is the left stick, Select
 * arrives as Guide. A UDP port on 127.0.0.1
 * (VPADS_PORT) takes one command per packet:
 *     b PAD BUTTON 0|1     the pad's own button number (SDL gamepad order)
 *     a PAD AXIS VALUE     the pad's own axis number, -32768..32767
 *     detach PAD | attach PAD
 *     list                 -> "0:12 1:13 2:14" (SDL instance ids, 0 = gone)
 * Never part of a build or a package. */
#include <SDL3/SDL.h>
#include <arpa/inet.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define MAX_PADS 5
static SDL_JoystickID ids[MAX_PADS];
static SDL_Joystick *joys[MAX_PADS];
static int wanted[MAX_PADS];
static int count, classic, stick_only;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;

static const struct { Uint16 vid, pid; const char *name; } MODEL[MAX_PADS] = {
    {0x045e, 0x0b13, "Test Pad A"}, {0x054c, 0x0ce6, "Test Pad B"}, {0x054c, 0x0ce6, "Test Pad B"},
    {0x057e, 0x2009, "Test Pad C"}, {0x057e, 0x2009, "Test Pad C"}};

static int alive(int i) { return ids[i] && joys[i] && SDL_JoystickConnected(joys[i]); }

static void attach(int i) {
    SDL_VirtualJoystickDesc d;
    if (alive(i)) return;
    SDL_INIT_INTERFACE(&d);
    d.type = SDL_JOYSTICK_TYPE_GAMEPAD;
    d.naxes = 6; d.nbuttons = 15;
    d.axis_mask = (1u << 6) - 1; d.button_mask = (1u << 15) - 1;
    d.vendor_id = MODEL[i].vid; d.product_id = MODEL[i].pid; d.name = MODEL[i].name;
    if (classic && i < 2) {
        d.type = SDL_JOYSTICK_TYPE_UNKNOWN;
        d.naxes = 2; d.nbuttons = 10; d.axis_mask = d.button_mask = 0;
        d.vendor_id = 0x054c; d.product_id = 0x0cda; d.name = "Classic Pad";
    }
    if (stick_only && i < 2) {          /* the same button and axis numbers, d-pad and Back never pressed */
        d.vendor_id = 0x05ac; d.product_id = 0x0004; d.name = "Controller";
    }
    ids[i] = SDL_AttachVirtualJoystick(&d);
    joys[i] = ids[i] ? SDL_OpenJoystick(ids[i]) : NULL;
    fprintf(stderr, "vpads: pad %d attached as instance %u (%s, %s)\n", i + 1, (unsigned)ids[i],
            joys[i] ? "open" : SDL_GetError(), SDL_IsGamepad(ids[i]) ? "known gamepad" : "unknown to SDL");
}

static void attach_wanted(void) {
    pthread_mutex_lock(&mu);
    for (int i = 0; i < count; i++) if (wanted[i]) attach(i);
    pthread_mutex_unlock(&mu);
}

static bool my_Init(SDL_InitFlags f) {
    bool ok = SDL_Init(f);
    if (ok && (f & (SDL_INIT_JOYSTICK | SDL_INIT_GAMEPAD))) attach_wanted();
    return ok;
}
static bool my_InitSubSystem(SDL_InitFlags f) {
    bool ok = SDL_InitSubSystem(f);
    if (ok && (f & (SDL_INIT_JOYSTICK | SDL_INIT_GAMEPAD))) attach_wanted();
    return ok;
}
static void forget(void) {              /* SDL is going down: its virtual pads go with it */
    pthread_mutex_lock(&mu);
    memset(ids, 0, sizeof ids); memset(joys, 0, sizeof joys);
    pthread_mutex_unlock(&mu);
}
static void my_Quit(void) { forget(); SDL_Quit(); }

__attribute__((used, section("__DATA,__interpose"))) static struct { const void *a, *b; } interpose[] = {
    {(const void *)my_Init, (const void *)SDL_Init},
    {(const void *)my_InitSubSystem, (const void *)SDL_InitSubSystem},
    {(const void *)my_Quit, (const void *)SDL_Quit},
};

static void *server(void *arg) {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in a = {0}, from;
    (void)arg;
    a.sin_family = AF_INET; a.sin_port = htons((uint16_t)atoi(getenv("VPADS_PORT")));
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&a, sizeof a)) { perror("vpads: bind"); return NULL; }
    for (;;) {
        char buf[128], out[128] = "ok"; int p, x, v; socklen_t fl = sizeof from;
        ssize_t n = recvfrom(fd, buf, sizeof buf - 1, 0, (struct sockaddr *)&from, &fl);
        if (n <= 0) continue;
        buf[n] = 0;
        pthread_mutex_lock(&mu);
        if (sscanf(buf, "b %d %d %d", &p, &x, &v) == 3 && p >= 0 && p < count && alive(p)) {
            if (!SDL_SetJoystickVirtualButton(joys[p], x, v != 0)) snprintf(out, sizeof out, "err %s", SDL_GetError());
        } else if (sscanf(buf, "a %d %d %d", &p, &x, &v) == 3 && p >= 0 && p < count && alive(p)) {
            if (!SDL_SetJoystickVirtualAxis(joys[p], x, (Sint16)v)) snprintf(out, sizeof out, "err %s", SDL_GetError());
        } else if (sscanf(buf, "detach %d", &p) == 1 && p >= 0 && p < count) {
            wanted[p] = 0;
            if (ids[p]) { SDL_DetachVirtualJoystick(ids[p]); SDL_CloseJoystick(joys[p]); }
            ids[p] = 0; joys[p] = NULL;
        } else if (sscanf(buf, "attach %d", &p) == 1 && p >= 0 && p < count) {
            wanted[p] = 1; attach(p);
        } else if (!strncmp(buf, "list", 4)) {
            out[0] = 0;
            for (int i = 0; i < count; i++) {
                char one[32]; snprintf(one, sizeof one, "%s%d:%u", i ? " " : "", i, alive(i) ? (unsigned)ids[i] : 0);
                strlcat(out, one, sizeof out);
            }
        } else snprintf(out, sizeof out, "err bad command or pad gone");
        pthread_mutex_unlock(&mu);
        sendto(fd, out, strlen(out), 0, (struct sockaddr *)&from, fl);
    }
}

__attribute__((constructor)) static void start(void) {
    const char *n = getenv("VPADS_COUNT");
    pthread_t t;
    if (!n || !getenv("VPADS_PORT")) return;
    count = atoi(n); if (count > MAX_PADS) count = MAX_PADS;
    classic = getenv("VPADS_CLASSIC") != NULL;
    stick_only = getenv("VPADS_STICK_ONLY") != NULL;
    int first = getenv("VPADS_FIRST") ? atoi(getenv("VPADS_FIRST")) : count;   /* the rest: "attach" later */
    for (int i = 0; i < count && i < first; i++) wanted[i] = 1;
    /* leave any real controller of this Mac out of the test */
    SDL_SetHint(SDL_HINT_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT, "0x045e/0x0b13,0x054c/0x0ce6,0x057e/0x2009,0x054c/0x0cda,0x05ac/0x0004");
    pthread_create(&t, NULL, server, NULL);
}
