#import <AppKit/AppKit.h>
#import <IOSurface/IOSurface.h>
#import <OpenGL/CGLIOSurface.h>
#import <OpenGL/gl3.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstring>
#include <dlfcn.h>
#include <mutex>
#include <thread>
#include <mpv/client.h>
#include <mpv/render_gl.h>

using ResizeCallback = void (*)(double, double, double *, double *);
using ResizeNotice = void (*)();
using ScrollCallback = bool (*)(double, double, double, double, int, bool);
using StartupFrameCallback = void (*)(uint32_t, int, int, bool);

enum class ScrollPhase { Wheel, Begin, Update, End, Momentum };

extern "C" void *chik_layer_monitor_scroll(void *viewPointer, ScrollCallback callback)
{
    __weak NSView *view = (__bridge NSView *)viewPointer;
    id monitor = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskScrollWheel
                                                       handler:^NSEvent *(NSEvent *event) {
        NSWindow *window = view.window;
        if (!window.isKeyWindow || (event.window && event.window != window))
            return event;

        const NSEventPhase phase = event.phase;
        const NSEventPhase momentum = event.momentumPhase;
        if (phase == NSEventPhaseMayBegin)
            return event;

        ScrollPhase scroll = ScrollPhase::Wheel;
        if ((phase | momentum) & (NSEventPhaseEnded | NSEventPhaseCancelled))
            scroll = ScrollPhase::End;
        else if (momentum != NSEventPhaseNone)
            scroll = ScrollPhase::Momentum;
        else if (phase & NSEventPhaseBegan)
            scroll = ScrollPhase::Begin;
        else if (phase != NSEventPhaseNone)
            scroll = ScrollPhase::Update;

        const bool handled = callback(event.scrollingDeltaX, event.scrollingDeltaY,
                                      event.deltaX, event.deltaY, static_cast<int>(scroll),
                                      event.isDirectionInvertedFromDevice);
        return handled ? nil : event;
    }];
    return (__bridge_retained void *)monitor;
}

extern "C" void chik_layer_remove_scroll_monitor(void *pointer)
{
    if (pointer)
        [NSEvent removeMonitor:(__bridge_transfer id)pointer];
}

@interface ChikChikResizeDelegate : NSObject <NSWindowDelegate>
@property(nonatomic, weak) id<NSWindowDelegate> original;
@property(nonatomic) ResizeCallback resize;
@property(nonatomic) ResizeNotice didResize;
@end

@implementation ChikChikResizeDelegate
- (BOOL)respondsToSelector:(SEL)selector
{
    return [super respondsToSelector:selector] || [self.original respondsToSelector:selector];
}

- (id)forwardingTargetForSelector:(SEL)selector
{
    return [self.original respondsToSelector:selector] ? self.original
                                                       : [super forwardingTargetForSelector:selector];
}

- (NSSize)windowWillResize:(NSWindow *)window toSize:(NSSize)size
{
    if ([self.original respondsToSelector:_cmd])
        size = [self.original windowWillResize:window toSize:size];
    if (window.inLiveResize && (NSEvent.modifierFlags & NSEventModifierFlagShift)) {
        NSSize frame = window.frame.size;
        self.resize(frame.width, frame.height, &size.width, &size.height);
    } else {
        self.resize(0, 0, nullptr, nullptr);
    }
    return size;
}

- (void)windowDidEndLiveResize:(NSNotification *)notification
{
    self.resize(0, 0, nullptr, nullptr);
    if ([self.original respondsToSelector:_cmd])
        [self.original windowDidEndLiveResize:notification];
    if (self.didResize)
        self.didResize();
}

- (void)windowDidResize:(NSNotification *)notification
{
    if ([self.original respondsToSelector:_cmd])
        [self.original windowDidResize:notification];
    if (self.didResize)
        self.didResize();
}
@end

static char resizeDelegateKey;

extern "C" void chik_layer_window_resize(void *view, ResizeCallback callback, ResizeNotice didResize)
{
    NSWindow *window = [(__bridge NSView *)view window];
    if (!window)
        return;
    ChikChikResizeDelegate *installed = objc_getAssociatedObject(window, &resizeDelegateKey);
    if (installed && window.delegate == installed)
        window.delegate = installed.original;
    if (callback) {
        ChikChikResizeDelegate *delegate = [ChikChikResizeDelegate new];
        delegate.original = window.delegate;
        delegate.resize = callback;
        delegate.didResize = didResize;
        window.delegate = delegate;
        installed = delegate;
    } else {
        installed = nil;
    }
    objc_setAssociatedObject(window, &resizeDelegateKey, installed, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}

static void *glSymbol(void *library, const char *name)
{
    return dlsym(library, name);
}

// Output colors and fixed-width bits survive OBS scaling and video compression.
static void burnRow(uint32_t value, int x, int y, int cellWidth, int rowHeight, int bits)
{
    glScissor(x, y, cellWidth * (bits + 4), rowHeight);
    glClearColor(0, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    for (int cell = 0; cell < bits + 4; ++cell) {
        bool white = cell == 0 || cell == 2 || cell == 3 ||
            (cell >= 4 && ((value >> (cell - 4)) & 1));
        if (white) {
            glScissor(x + cellWidth * cell + cellWidth / 6, y + rowHeight / 8,
                      cellWidth * 3 / 4, rowHeight * 3 / 4);
            glClearColor(1, 1, 1, 1);
            glClear(GL_COLOR_BUFFER_BIT);
        }
    }
}

static void burnID(uint32_t id, uint32_t generation, int width, int height)
{
    glDisable(GL_FRAMEBUFFER_SRGB);
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glEnable(GL_SCISSOR_TEST);
    // Relative placement preserves readability while the layer is resizing.
    const int x = width / 12;
    const int cell = std::max(1, (int)std::lround(width / 85.0));
    const int rowHeight = std::max(1, height / 36);
    burnRow(id, x, height / 28, cell, rowHeight, 24);
    burnRow(generation, x, height * 2 / 25, cell, rowHeight, 16);
    glDisable(GL_SCISSOR_TEST);
}

struct Geometry {
    int width = 0, height = 0;
    uint32_t generation = 0;
    uint64_t presentationEpoch = 0;
};

@interface ChikChikVideoHost : NSView
@property(nonatomic, strong) NSCursor *hoverCursor;
@end
@implementation ChikChikVideoHost
- (NSView *)hitTest:(NSPoint)point { return nil; }

- (void)resetCursorRects
{
    [super resetCursorRects];
    if (self.hoverCursor) [self addCursorRect:self.visibleRect cursor:self.hoverCursor];
}
@end

static bool m4Enabled()
{
    const char *value = getenv("QTC_MAC_M4");
    return value == nullptr || strcmp(value, "0") != 0;
}

struct Renderer {
    ChikChikVideoHost *host = nil;
    CALayer *video = [CALayer layer];
    CALayer *heldFrame = nil;
    bool revealOnPublish = false;
    CAShapeLayer *cropShade = [CAShapeLayer layer];
    CGRect cropHole = CGRectZero;
    CALayer *overlay = [CALayer layer];
    CAShapeLayer *cropOutline = [CAShapeLayer layer];
    CAShapeLayer *cropHandleFill = [CAShapeLayer layer];
    const bool counters;
    std::mutex mutex;
    std::condition_variable ready;
    Geometry geometry;
    Geometry publishedFrame;
    uint32_t pendingStartupId = 0;
    bool pendingNonBlack = false;
    mpv_handle *pendingPlayer = nullptr;
    bool playerBound = false;
    bool pending = false;
    bool redraw = false;
    bool stopping = false;
    bool transitioning = false;
    bool initialized = false;
    bool hasVideoFrame = false;
    bool layerVisible = false;
    int status = MPV_ERROR_VO_INIT_FAILED;
    double dlopenMs = 0.0;
    double cglMs = 0.0;
    double mpvCtxMs = 0.0;
    std::atomic<StartupFrameCallback> startupCallback{nullptr};
    std::thread worker;

    explicit Renderer(bool counters) : counters(counters) {}

    void updateCropShade()
    {
        const CGRect bounds = video.bounds;
        cropShade.hidden = CGRectIsEmpty(cropHole) || CGRectIsEmpty(bounds);
        if (cropShade.hidden) return;
        cropShade.frame = bounds;
        const CGFloat w = CGRectGetWidth(bounds), h = CGRectGetHeight(bounds);
        const CGRect hole = CGRectMake(cropHole.origin.x * w,
            (1 - CGRectGetMaxY(cropHole)) * h, cropHole.size.width * w, cropHole.size.height * h);
        // The outer fill extends past the picture. The video layer clips it at its own edge.
        CGMutablePathRef path = CGPathCreateMutable();
        CGPathAddRect(path, nullptr, CGRectInset(cropShade.bounds, -w, -h));
        CGPathAddRect(path, nullptr, hole);
        cropShade.path = path;
        CGPathRelease(path);
    }

    static void updated(void *data)
    {
        auto &self = *static_cast<Renderer *>(data);
        std::lock_guard lock(self.mutex);
        self.pending = true;
        self.ready.notify_all();
    }

    void run(mpv_handle *initialPlayer)
    {
        @autoreleasepool {
            const uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            void *gl = dlopen("/System/Library/Frameworks/OpenGL.framework/OpenGL", RTLD_NOW);
            const uint64_t t1 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            CGLPixelFormatAttribute attrs[] = {
                kCGLPFAOpenGLProfile, (CGLPixelFormatAttribute)kCGLOGLPVersion_3_2_Core,
                kCGLPFAAccelerated, (CGLPixelFormatAttribute)0
            };
            CGLPixelFormatObj format = nullptr;
            CGLContextObj context = nullptr;
            GLint count = 0;
            if (CGLChoosePixelFormat(attrs, &format, &count) == kCGLNoError && format) {
                CGLCreateContext(format, nullptr, &context);
                CGLReleasePixelFormat(format);
            }
            bool glReady = false;
            if (context && gl && CGLSetCurrentContext(context) == kCGLNoError) {
                GLint interval = 1;
                CGLError error = CGLSetParameter(context, kCGLCPSwapInterval, &interval);
                if (counters) fprintf(stderr, "iosurface.swap_interval %d %d\n", interval, error);
                glReady = true;
            }

            const auto cglEnd = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            mpv_handle *player = initialPlayer;
            if (!player) {
                std::unique_lock lock(mutex);
                ready.wait(lock, [&] { return playerBound || stopping; });
                if (stopping) {
                    if (context) {
                        CGLSetCurrentContext(nullptr);
                        CGLReleaseContext(context);
                    }
                    if (gl) dlclose(gl);
                    return;
                }
                player = pendingPlayer;
            }

            mpv_render_context *renderer = nullptr;
            int result = MPV_ERROR_VO_INIT_FAILED;
            const auto bindStart = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            if (glReady && player) {
                mpv_opengl_init_params init = {glSymbol, gl};
                mpv_render_param params[] = {
                    {MPV_RENDER_PARAM_API_TYPE, (void *)MPV_RENDER_API_TYPE_OPENGL},
                    {MPV_RENDER_PARAM_OPENGL_INIT_PARAMS, &init},
                    {MPV_RENDER_PARAM_INVALID, nullptr}
                };
                result = mpv_render_context_create(&renderer, player, params);
                mpvCtxMs = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - bindStart) / 1e6;
                if (renderer) mpv_render_context_set_update_callback(renderer, updated, this);
            }
            {
                std::lock_guard lock(mutex);
                dlopenMs = (t1 - t0) / 1e6;
                cglMs = (cglEnd - t1) / 1e6;
                status = result;
                initialized = true;
                ready.notify_all();
            }
            if (renderer) {
                renderLoop(context, renderer);
                mpv_render_context_set_update_callback(renderer, nullptr, nullptr);
                mpv_render_context_free(renderer);
            }
            if (context) {
                CGLSetCurrentContext(nullptr);
                CGLReleaseContext(context);
            }
            if (gl) dlclose(gl);
        }
    }
    void renderLoop(CGLContextObj context, mpv_render_context *renderer)
    {
        GLuint texture, fbo;
        glGenTextures(1, &texture);
        glGenFramebuffers(1, &fbo);
        uint32_t id = 0;
        const bool skipBlackForce = m4Enabled();
        while (true) {
            Geometry target;
            bool force;
            bool hadFrame;
            {
                std::unique_lock lock(mutex);
                ready.wait(lock, [&] { return pending || redraw || stopping; });
                if (stopping) break;
                pending = false;
                force = redraw;
                redraw = false;
                target = geometry;
                hadFrame = hasVideoFrame;
            }
            const auto flags = mpv_render_context_update(renderer);
            if (flags & MPV_RENDER_UPDATE_FRAME) {
                std::lock_guard lock(mutex);
                hasVideoFrame = true;
                hadFrame = true;
                // A seed may have arrived while update() consumed a paused frame.
                if ((!target.width || !target.height) && geometry.width && geometry.height)
                    redraw = true;
            }
            const bool shouldRender = (flags & MPV_RENDER_UPDATE_FRAME)
                || (force && (!skipBlackForce || hadFrame));
            if (target.width && target.height && shouldRender) {
                @autoreleasepool {
                    publish(context, renderer, texture, fbo, ++id, target);
                }
            }
        }
        glDeleteFramebuffers(1, &fbo);
        glDeleteTextures(1, &texture);
    }

    // Call with mutex held. A hidden seed is eligible only at its original size.
    bool frameMatches() const
    {
        return !stopping && !transitioning && hasVideoFrame && geometry.width > 0
            && publishedFrame.width == geometry.width && publishedFrame.height == geometry.height
            && publishedFrame.presentationEpoch == geometry.presentationEpoch;
    }

    // Called after publication or when a matching hidden seed becomes visible.
    // The Python callback may acquire the GIL and flush the startup log to disk.
    void deliverStartup(std::unique_lock<std::mutex> &lock)
    {
        if (!pendingStartupId || !layerVisible || !frameMatches()) return;
        const auto id = pendingStartupId;
        pendingStartupId = 0;
        const bool nonBlack = pendingNonBlack;
        const auto frame = publishedFrame;
        auto cb = nonBlack ? startupCallback.exchange(nullptr) : startupCallback.load();
        lock.unlock();
        if (cb) cb(id, frame.width, frame.height, nonBlack);
    }

    static bool sampleFrame(IOSurfaceRef surface, int width, int height)
    {
        bool nonBlack = false;
        if (IOSurfaceLock(surface, kIOSurfaceLockReadOnly, nullptr) == kIOReturnSuccess) {
            const uint8_t *base = static_cast<const uint8_t *>(IOSurfaceGetBaseAddress(surface));
            const size_t stride = IOSurfaceGetBytesPerRow(surface);
            if (base && stride >= static_cast<size_t>(width) * 4) {
                for (int gy = 1; gy <= 5 && !nonBlack; ++gy) {
                    const int sy = std::min(height - 1, height * gy / 6);
                    const uint32_t *row = reinterpret_cast<const uint32_t *>(base + sy * stride);
                    for (int gx = 1; gx <= 5; ++gx) {
                        const int sx = std::min(width - 1, width * gx / 6);
                        if ((row[sx] & 0x00FFFFFFu) != 0) {
                            nonBlack = true;
                            break;
                        }
                    }
                }
            }
            IOSurfaceUnlock(surface, kIOSurfaceLockReadOnly, nullptr);
        }
        return nonBlack;
    }

    void publish(CGLContextObj context, mpv_render_context *renderer, GLuint texture,
                 GLuint fbo, uint32_t id, Geometry targetGeometry)
    {
        const int width = targetGeometry.width, height = targetGeometry.height;
        const uint32_t gen = targetGeometry.generation;
        // Give each submission its own storage. WindowServer can retain past
        // contents after commit, and the GL thread must never overwrite them.
        NSDictionary *properties = @{
            (__bridge NSString *)kIOSurfaceWidth: @(width),
            (__bridge NSString *)kIOSurfaceHeight: @(height),
            (__bridge NSString *)kIOSurfaceBytesPerElement: @4,
            (__bridge NSString *)kIOSurfacePixelFormat: @(0x42475241) // BGRA
        };
        IOSurfaceRef surface = IOSurfaceCreate((__bridge CFDictionaryRef)properties);
        if (!surface) {
            fprintf(stderr, "iosurface.create_error\n");
            return;
        }
        static CFPropertyListRef videoProfile = []() -> CFPropertyListRef {
            if (@available(macOS 15.0, *)) {
                CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceCoreMedia709);
                if (space) {
                    CFPropertyListRef profile = CGColorSpaceCopyPropertyList(space);
                    CGColorSpaceRelease(space);
                    return profile;
                }
            }
            return nullptr;
        }();
        if (videoProfile) IOSurfaceSetValue(surface, kIOSurfaceColorSpace, videoProfile);
        glBindTexture(GL_TEXTURE_RECTANGLE, texture);
        CGLError error = CGLTexImageIOSurface2D(context, GL_TEXTURE_RECTANGLE, GL_RGBA8,
            width, height, GL_BGRA, GL_UNSIGNED_INT_8_8_8_8_REV, surface, 0);
        glBindFramebuffer(GL_FRAMEBUFFER, fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_RECTANGLE, texture, 0);
        GLenum fboStatus = glCheckFramebufferStatus(GL_FRAMEBUFFER);
        if (error != kCGLNoError || fboStatus != GL_FRAMEBUFFER_COMPLETE) {
            fprintf(stderr, "iosurface.fbo_error %d %#x\n", error, fboStatus);
            CFRelease(surface);
            return;
        }

        mpv_opengl_fbo target = {(int)fbo, width, height, GL_RGBA8};
        mpv_render_param params[] = {
            {MPV_RENDER_PARAM_OPENGL_FBO, &target},
            {MPV_RENDER_PARAM_INVALID, nullptr}
        };
        int status = mpv_render_context_render(renderer, params);
        if (status >= 0) {
            glBindFramebuffer(GL_FRAMEBUFFER, fbo);
            if (counters) burnID(id, gen, width, height);
            glFinish();
            std::unique_lock lock(mutex);
            if (!transitioning && targetGeometry.presentationEpoch == geometry.presentationEpoch) {
                [CATransaction begin];
                [CATransaction setDisableActions:YES];
                video.contents = (__bridge ::id)surface;
                if (revealOnPublish && targetGeometry.width == geometry.width
                        && targetGeometry.height == geometry.height) {
                    video.opacity = 1;
                    heldFrame.hidden = YES;
                    heldFrame.contents = nil;
                    revealOnPublish = false;
                }
                [CATransaction commit];
                [CATransaction flush];
                if (counters)
                    fprintf(stderr, "iosurface.frame %llu %u %u %dx%d\n",
                            clock_gettime_nsec_np(CLOCK_UPTIME_RAW), id, gen, width, height);
                publishedFrame = hasVideoFrame ? targetGeometry : Geometry{};
                pendingStartupId = 0;
                if (startupCallback.load() && frameMatches()) {
                    lock.unlock();
                    // The worker owns surface until CFRelease, even across a resize.
                    const bool nonBlack = sampleFrame(surface, width, height);
                    lock.lock();
                    if (frameMatches() && startupCallback.load()) {
                        pendingStartupId = id;
                        pendingNonBlack = nonBlack;
                        deliverStartup(lock);
                    }
                }
            }
        } else {
            fprintf(stderr, "iosurface.render_error %s\n", mpv_error_string(status));
        }
        CFRelease(surface);
    }
};

static void attachHostView(Renderer *renderer, void *view)
{
    if (!view || renderer->host)
        return;
    NSView *parent = (__bridge NSView *)view;
    renderer->host = [[ChikChikVideoHost alloc] initWithFrame:parent.bounds];
    renderer->host.layer = [CALayer layer];
    renderer->host.wantsLayer = YES;
    renderer->host.hidden = YES;
    renderer->host.layer.backgroundColor = NSColor.blackColor.CGColor;
    renderer->host.layer.masksToBounds = YES;
    renderer->video.opaque = YES;
    renderer->video.masksToBounds = YES;
    renderer->video.contentsGravity = kCAGravityResizeAspect;
    // Keep the NSView layer hierarchy fixed while the GL worker publishes frames.
    renderer->heldFrame = [CALayer layer];
    renderer->heldFrame.hidden = YES;
    renderer->heldFrame.opaque = YES;
    renderer->heldFrame.masksToBounds = YES;
    renderer->cropShade.hidden = YES;
    renderer->cropShade.fillRule = kCAFillRuleEvenOdd;
    renderer->cropShade.fillColor = [NSColor colorWithWhite:0 alpha:140.0 / 255].CGColor;
    [renderer->video addSublayer:renderer->cropShade];
    renderer->overlay.contentsGravity = kCAGravityResize;
    renderer->cropOutline.hidden = YES;
    renderer->cropHandleFill.hidden = YES;
    [renderer->host.layer addSublayer:renderer->video];
    [renderer->host.layer addSublayer:renderer->heldFrame];
    [renderer->host.layer addSublayer:renderer->overlay];
    [renderer->host.layer addSublayer:renderer->cropOutline];
    [renderer->host.layer addSublayer:renderer->cropHandleFill];
    [parent addSubview:renderer->host positioned:NSWindowBelow relativeTo:nil];
}

extern "C" void *chik_layer_prepare(bool counters)
{
    auto *renderer = new Renderer(counters);
    renderer->worker = std::thread([renderer] { renderer->run(nullptr); });
    return renderer;
}

extern "C" bool chik_layer_bind_player(void *pointer, mpv_handle *player, int *status)
{
    auto *renderer = static_cast<Renderer *>(pointer);
    {
        std::lock_guard lock(renderer->mutex);
        renderer->pendingPlayer = player;
        renderer->playerBound = true;
        renderer->ready.notify_all();
    }
    {
        std::unique_lock lock(renderer->mutex);
        renderer->ready.wait(lock, [&] { return renderer->initialized; });
        if (status) *status = renderer->status;
        return renderer->status >= 0;
    }
}

extern "C" void chik_layer_attach_view(void *pointer, void *view)
{
    auto *renderer = static_cast<Renderer *>(pointer);
    attachHostView(renderer, view);
}

extern "C" void chik_layer_seed_geometry(void *pointer, int width, int height)
{
    auto &self = *static_cast<Renderer *>(pointer);
    std::lock_guard lock(self.mutex);
    if (self.layerVisible)
        return;
    const int w = std::max(0, width);
    const int h = std::max(0, height);
    if (w == 0 || h == 0) {
        self.geometry.width = 0;
        self.geometry.height = 0;
        self.hasVideoFrame = false;
        self.pendingStartupId = 0;
        self.publishedFrame = {};
        ++self.geometry.generation;
        ++self.geometry.presentationEpoch;
        [CATransaction begin];
        [CATransaction setDisableActions:YES];
        self.video.contents = nil;
        [CATransaction commit];
        return;
    }
    if (w != self.geometry.width || h != self.geometry.height) {
        ++self.geometry.presentationEpoch;
        self.pendingStartupId = 0;
    }
    self.geometry.width = w;
    self.geometry.height = h;
    ++self.geometry.generation;
    self.redraw = self.hasVideoFrame;
    self.ready.notify_all();
}

extern "C" void *chik_layer_attach(void *view, mpv_handle *player, bool counters, int *status)
{
    auto *renderer = new Renderer(counters);
    renderer->worker = std::thread([renderer, player] { renderer->run(player); });
    {
        std::unique_lock lock(renderer->mutex);
        renderer->ready.wait(lock, [&] { return renderer->initialized; });
        *status = renderer->status;
    }
    if (*status < 0) {
        renderer->worker.join();
        delete renderer;
        return nullptr;
    }
    attachHostView(renderer, view);
    return renderer;
}

// GUI thread only. Never wait for an in-flight GL/CA publication.
extern "C" bool chik_layer_frame_ready(void *pointer)
{
    auto &self = *static_cast<Renderer *>(pointer);
    std::unique_lock lock(self.mutex, std::try_to_lock);
    return lock && self.layerVisible && self.frameMatches()
        && self.host && !self.host.hidden && self.video.contents != nil;
}

// GUI thread. Keep the outgoing IOSurface at its original position while the
// live layer is laid out and mpv switches files. No pixel copy or GL readback.
extern "C" void chik_layer_hold_frame(void *pointer, bool hold)
{
    auto &self = *static_cast<Renderer *>(pointer);
    if (!self.host)
        return;
    std::lock_guard lock(self.mutex);
    if (hold) {
        // A second load may supersede the first before its frame is published.
        self.revealOnPublish = false;
        if (self.heldFrame.contents || !self.layerVisible || !self.video.contents) return;
        [CATransaction begin];
        [CATransaction setDisableActions:YES];
        self.heldFrame.frame = self.video.frame;
        self.heldFrame.contentsGravity = self.video.contentsGravity;
        self.heldFrame.contents = self.video.contents;
        self.heldFrame.hidden = NO;
        self.video.opacity = 0;
        [CATransaction commit];
    } else if (self.heldFrame.contents) {
        // Reject any render begun before the matching playback restart.
        // A paused first frame may already have been rendered underneath.
        ++self.geometry.presentationEpoch;
        self.revealOnPublish = true;
        self.redraw = true;
        self.ready.notify_all();
    }
}

// Called on the UI thread. The renderer retains the parent for the
// lifetime of the native playback session.
extern "C" CALayer *chik_video_parent(void *pointer)
{
    return static_cast<Renderer *>(pointer)->video;
}

extern "C" void chik_layer_begin(void *pointer, bool atomicTransition)
{
    auto &self = *static_cast<Renderer *>(pointer);
    if (!self.host)
        return;
    const bool m4 = m4Enabled();
    const bool liveResize = !atomicTransition && (self.host.inLiveResize || (m4 && self.host.hidden));
    {
        std::lock_guard lock(self.mutex);
        // During a live drag the layer can scale a frame rendered at a nearby size.
        // Keep rejecting pre-transition frames for fullscreen and Hide UI switches.
        self.transitioning = !liveResize;
    }
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
}

extern "C" void chik_layer_geometry(void *pointer, double x, double y, double w, double h,
                                    bool visible)
{
    auto &self = *static_cast<Renderer *>(pointer);
    if (!self.host)
        return;
    const bool m4 = m4Enabled();
    const bool wasHidden = self.host.hidden;
    self.host.frame = self.host.superview.bounds;
    const NSRect viewport = self.host.bounds;
    const NSRect backing = [self.host convertRectToBacking:NSMakeRect(x, y, w, h)];
    self.video.frame = CGRectMake(x, NSHeight(viewport) - y - h, w, h);
    CALayer *first = self.video.sublayers.firstObject;
    const bool nativeVideo = [first.name isEqualToString:@"ChikNativeVideo"];
    if (nativeVideo) first.frame = self.video.bounds;
    self.updateCropShade();
    self.overlay.frame = viewport;
    self.cropOutline.frame = viewport;
    self.cropHandleFill.frame = viewport;
    self.video.hidden = !visible;
    self.host.hidden = !visible;
    if (!visible) self.video.contents = nil;
    [CATransaction commit];
    if (!m4 || !wasHidden)
        [CATransaction flush];

    // Publish the new size after the window and layer positions have been flushed.
    // A pending mpv callback can bypass redraw. Disable GL allocation
    // even at large zoom while the sample buffer layer owns the picture.
    const bool renderGL = visible && !nativeVideo;
    const int width = renderGL ? std::max(1, (int)std::lround(NSWidth(backing))) : 0;
    const int height = renderGL ? std::max(1, (int)std::lround(NSHeight(backing))) : 0;
    std::unique_lock lock(self.mutex);
    const int prevWidth = self.geometry.width;
    const bool sizeChanged = (width != self.geometry.width || height != self.geometry.height);
    if (nativeVideo) {
        ++self.geometry.presentationEpoch;
        self.hasVideoFrame = false;
        self.revealOnPublish = false;
        [CATransaction begin];
        [CATransaction setDisableActions:YES];
        self.video.contents = nil;
        self.video.opacity = 1;
        self.heldFrame.contents = nil;
        self.heldFrame.hidden = YES;
        [CATransaction commit];
    }
    self.layerVisible = visible;
    self.geometry.width = width;
    self.geometry.height = height;
    ++self.geometry.generation;
    const bool invalidated = self.transitioning || (wasHidden && sizeChanged);
    if (invalidated || sizeChanged || !visible) self.pendingStartupId = 0;
    if (invalidated) {
        ++self.geometry.presentationEpoch;
    } else if (self.counters) {
        fprintf(stderr, "iosurface.resize %llu %u %dx%d\n",
                clock_gettime_nsec_np(CLOCK_UPTIME_RAW), self.geometry.generation, width, height);
    }
    self.transitioning = false;
    // Hiding the host clears the CA surface, not mpv's paused frame.
    // Cancellation already invalidates hasVideoFrame in seed_geometry(0, 0).
    if (!renderGL) {
        self.redraw = false;
    } else if (!m4 || !wasHidden || sizeChanged || prevWidth <= 0 || invalidated) {
        self.redraw = true;
    }
    // When the seed matches, preserve any queued redraw as well as in-flight work.
    self.ready.notify_all();
    self.deliverStartup(lock);
}

extern "C" void chik_layer_overlay(void *pointer, const void *pixels,
                                    size_t width, size_t height, size_t stride,
                                    double cropX, double cropY, double cropW, double cropH)
{
    auto &self = *static_cast<Renderer *>(pointer);
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    self.cropHole = CGRectMake(cropX, cropY, cropW, cropH);
    self.updateCropShade();
    self.cropOutline.hidden = YES;
    self.cropHandleFill.hidden = YES;
    if (pixels) {
        CFDataRef data = CFDataCreate(nullptr, (const UInt8 *)pixels, height * stride);
        CGDataProviderRef provider = CGDataProviderCreateWithCFData(data);
        CGColorSpaceRef color = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CGImageRef image = CGImageCreate(width, height, 8, 32, stride, color,
            kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little,
            provider, nullptr, NO, kCGRenderingIntentDefault);
        self.overlay.contents = (__bridge id)image;
        CGImageRelease(image);
        CGColorSpaceRelease(color);
        CGDataProviderRelease(provider);
        CFRelease(data);
    } else {
        self.overlay.contents = nil;
    }
    [CATransaction commit];
}

static CGColorRef cropColor(uint32_t rgba)
{
    return [NSColor colorWithSRGBRed:((rgba >> 16) & 255) / 255.0
                              green:((rgba >> 8) & 255) / 255.0
                               blue:(rgba & 255) / 255.0
                              alpha:(rgba >> 24) / 255.0].CGColor;
}

extern "C" void chik_layer_fit_crop(void *pointer, double canvasHeight, double stroke,
                                    double x, double y, double w, double h,
                                    double cropX, double cropY, double cropW, double cropH,
                                    double insetHandles, const double *handles, size_t count,
                                    uint32_t outlineColor, uint32_t handleColor)
{
    auto &self = *static_cast<Renderer *>(pointer);
    CGMutablePathRef outline = CGPathCreateMutable();
    CGMutablePathRef fill = CGPathCreateMutable();
    auto addRect = [canvasHeight](CGMutablePathRef path, CGRect rect) {
        rect.origin.y = canvasHeight - CGRectGetMaxY(rect);
        CGPathAddRect(path, nullptr, rect);
    };
    const double pixel = stroke;
    const double half = pixel / 2;
    addRect(outline, CGRectMake(x - half, y - half, w + pixel, pixel));
    addRect(outline, CGRectMake(x - half, y + h - half, w + pixel, pixel));
    addRect(outline, CGRectMake(x - half, y - half, pixel, h + pixel));
    addRect(outline, CGRectMake(x + w - half, y - half, pixel, h + pixel));
    const bool sharedFill = !insetHandles && outlineColor == handleColor;
    for (size_t i = 0; i < count; ++i) {
        const double *box = handles + 4 * i;
        CGRect outer = CGRectMake(box[0], box[1], box[2], box[3]);
        if (insetHandles) {
            addRect(outline, outer);
            addRect(fill, CGRectInset(outer, 1, 1));
        } else {
            addRect(sharedFill ? outline : fill, outer);
        }
    }
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    self.cropHole = CGRectMake(cropX, cropY, cropW, cropH);
    self.updateCropShade();
    self.overlay.contents = nil;
    self.cropOutline.fillColor = cropColor(outlineColor);
    self.cropOutline.path = outline;
    self.cropOutline.hidden = NO;
    self.cropHandleFill.fillColor = cropColor(handleColor);
    self.cropHandleFill.path = fill;
    self.cropHandleFill.hidden = count == 0 || sharedFill;
    [CATransaction commit];
    CGPathRelease(outline);
    CGPathRelease(fill);
}

extern "C" void chik_layer_set_startup_callback(void *pointer, StartupFrameCallback callback)
{
    auto &self = *static_cast<Renderer *>(pointer);
    self.startupCallback.store(callback, std::memory_order_release);
}

extern "C" void chik_layer_init_timings(void *pointer, double *dlopenMs, double *cglMs, double *mpvCtxMs)
{
    auto &self = *static_cast<Renderer *>(pointer);
    if (dlopenMs) *dlopenMs = self.dlopenMs;
    if (cglMs) *cglMs = self.cglMs;
    if (mpvCtxMs) *mpvCtxMs = self.mpvCtxMs;
}

extern "C" void chik_layer_detach(void *pointer)
{
    auto *self = static_cast<Renderer *>(pointer);
    self->startupCallback.store(nullptr, std::memory_order_release);
    {
        std::lock_guard lock(self->mutex);
        self->stopping = true;
        self->ready.notify_all();
    }
    self->worker.join();
    if (self->host)
        [self->host removeFromSuperview];
    delete self;
}

static NSCursor *canvasCursor(const char *shape)
{
    // A mouse move can keep Cocoa's previous resize cursor even after Qt
    // updates the cursor on its embedded native view.
    if (!shape) return nil;
    NSCursor *cursor = nil;
    if (strcmp(shape, "ArrowCursor") == 0) {
        cursor = NSCursor.arrowCursor;
    } else if (strcmp(shape, "CrossCursor") == 0) {
        cursor = NSCursor.crosshairCursor;
    } else if (@available(macOS 15.0, *)) {
        NSCursorFrameResizePosition position;
        if (strcmp(shape, "SizeFDiagCursor") == 0)
            position = NSCursorFrameResizePositionBottomRight;
        else if (strcmp(shape, "SizeBDiagCursor") == 0)
            position = NSCursorFrameResizePositionBottomLeft;
        else if (strcmp(shape, "SizeHorCursor") == 0)
            position = NSCursorFrameResizePositionRight;
        else if (strcmp(shape, "SizeVerCursor") == 0)
            position = NSCursorFrameResizePositionBottom;
        else
            return nil;
        cursor = [NSCursor frameResizeCursorFromPosition:position
                                             inDirections:NSCursorFrameResizeDirectionsAll];
    }
    return cursor;
}

extern "C" void chik_layer_cursor(void *pointer, const char *shape)
{
    ChikChikVideoHost *host = static_cast<Renderer *>(pointer)->host;
    if (!host) return;
    NSCursor *cursor = canvasCursor(shape);
    if (host.hoverCursor != cursor) {
        host.hoverCursor = cursor;
        [host.window invalidateCursorRectsForView:host];
    }
    if (cursor && cursor != NSCursor.currentCursor) [cursor set];
}
