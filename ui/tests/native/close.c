// Xvfb has no window manager. Send the same close request to the visible
// top-level window owned by the test process, leaving the app to handle it.
#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    Display *display = XOpenDisplay(NULL);
    if (!display || argc != 2) return 1;
    unsigned long pid = strtoul(argv[1], NULL, 10);
    Window root, parent, *windows;
    unsigned int count;
    if (!XQueryTree(display, DefaultRootWindow(display), &root, &parent, &windows, &count))
        return 1;
    Atom property = XInternAtom(display, "_NET_WM_PID", False);
    for (unsigned int i = 0; i < count; i++) {
        Window window = windows[i];
        XWindowAttributes attributes;
        if (!XGetWindowAttributes(display, window, &attributes) ||
            attributes.map_state != IsViewable || attributes.override_redirect) continue;
        Atom type;
        int format;
        unsigned long items, remaining;
        unsigned char *value = NULL;
        if (XGetWindowProperty(display, window, property, 0, 1, False, XA_CARDINAL,
                               &type, &format, &items, &remaining, &value) != Success) continue;
        int owned = items == 1 && format == 32 && *(unsigned long *)value == pid;
        XFree(value);
        if (!owned) continue;
        XEvent event = {0};
        event.xclient.type = ClientMessage;
        event.xclient.window = window;
        event.xclient.message_type = XInternAtom(display, "WM_PROTOCOLS", False);
        event.xclient.format = 32;
        event.xclient.data.l[0] = XInternAtom(display, "WM_DELETE_WINDOW", False);
        int sent = XSendEvent(display, window, False, NoEventMask, &event);
        XSync(display, False);
        return sent ? 0 : 1;
    }
    return 1;
}
