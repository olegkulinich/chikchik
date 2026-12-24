// VideoToolbox playback for constant-rate SDR clips. mpv owns the audio
// clock. Only the worker decodes and publishes sample buffers.
#import <AppKit/AppKit.h>
#import <IOSurface/IOSurface.h>
#include <algorithm>
#include <condition_variable>
#include <memory>
#include <mpv/client.h>
#include <mutex>
#include <thread>
#include <vector>
extern "C" CALayer *chik_video_parent(void *);
#import <AVFoundation/AVFoundation.h>
#import <VideoToolbox/VideoToolbox.h>
#define AVMediaType FFMediaType
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/hwcontext.h>
}
#undef AVMediaType
#include <atomic>
#include <chrono>
#include <deque>
#include <stdexcept>
#include <string>
using namespace std::chrono_literals;
static void check(int n)
{
    if (n < 0) {
        char s[128];
        av_strerror(n, s, sizeof s);
        throw std::runtime_error(s);
    }
}
static AVPixelFormat choose(AVCodecContext *, const AVPixelFormat *p)
{
    for (; *p != AV_PIX_FMT_NONE; p++)
        if (*p == AV_PIX_FMT_VIDEOTOOLBOX)
            return *p;
    return AV_PIX_FMT_NONE;
}
struct NativePlayback {
    AVSampleBufferDisplayLayer *layer = [AVSampleBufferDisplayLayer layer];
    AVSampleBufferRenderSynchronizer *sync = [AVSampleBufferRenderSynchronizer new];
    AVFormatContext *in = nullptr;
    AVCodecContext *dec = nullptr;
    AVFrame *frame = av_frame_alloc();
    AVPacket *pkt = av_packet_alloc();
    AVStream *stream = nullptr;
    std::thread worker;
    std::mutex lock;
    std::condition_variable wake;
    std::atomic<bool> dead{false}, failed{false};
    std::atomic<int> last{-1}, count{0}, resets{0};
    std::string path;
    AVRational interval{};
    double fd, pts = 0;
    int width, height;
    std::atomic<int> reason{0};
    struct Metrics {
        std::atomic<int> total{-1}, drops{-1};
    };
    std::shared_ptr<Metrics> stats = std::make_shared<Metrics>();
    std::mutex displayedLock;
    // The loop tail can schedule 24 * 16 frames ahead. Keep IDs only.
    std::deque<std::pair<uint32_t, int>> history;
    double position = 0, rate = 0;
    int cursor = -1, serial = 0;
    int first = 0, limit = 0;
    std::atomic<int> wraps{0};
    std::atomic<int> actualEnd{0};
    std::atomic<double> loopStart{-1};
    std::atomic<double> loopLength{0};
    std::atomic<int> badIndex{-1}, wanted{-1};
    bool draining = false, waitingKey = false;
    int64_t seekPTS = AV_NOPTS_VALUE;
    std::atomic<int> skipped{0}, anomaly{-1}, before{-1};
    int skipCount = 0;
    int previewMode = 0;     // 1 = coarse, 2 = fine, 3 = pin displayed frame, 4 = reverse
    bool resumeLead = false; // Only automatic J/L release may request a forward buffer.
    id pinned = nil;         // ARC retains the displayed CVPixelBuffer until consumed or superseded.

    mpv_handle *audio;
    NativePlayback(CALayer *parent, const char *file, mpv_handle *player, double dt, int w, int h)
        : fd(dt), width(w), height(h), path(file), audio(player)
    {
        layer.frame = parent.bounds;
        layer.name = @"ChikNativeVideo";
        layer.videoGravity = AVLayerVideoGravityResizeAspect;

        sync.delaysRateChangeUntilHasSufficientMediaData = NO;
        [sync addRenderer:layer.sampleBufferRenderer];
        worker = std::thread([this] {
            @autoreleasepool {
                try {
                    setup();
                    run();
                } catch (const std::exception &e) {
                    if (!dead) {
                        fprintf(stderr, "NativePlayback error %s\n", e.what());
                        failed = true;
                    }
                }
                [sync setRate:0];
                [layer.sampleBufferRenderer flush];
            }
        });
        [CATransaction begin];
        [CATransaction setDisableActions:YES];
        [parent insertSublayer:layer atIndex:0];
        [CATransaction commit];
    }
    ~NativePlayback()
    {
        {
            std::lock_guard guard(lock);
            dead = true;
        }
        wake.notify_all();
        worker.join();
        [CATransaction begin];
        [CATransaction setDisableActions:YES];
        [layer removeFromSuperlayer];
        [CATransaction commit];
        av_packet_free(&pkt);
        av_frame_free(&frame);
        avcodec_free_context(&dec);
        avformat_close_input(&in);
    }
    void setup()
    {
        reason = 1;
        in = avformat_alloc_context();
        if (!in)
            throw std::bad_alloc();
        in->interrupt_callback = {
            [](void *p) -> int { return static_cast<NativePlayback *>(p)->dead.load(); }, this};
        check(avformat_open_input(&in, path.c_str(), nullptr, nullptr));
        check(avformat_find_stream_info(in, nullptr));
        int index = av_find_best_stream(in, AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
        check(index);
        stream = in->streams[index];
        auto *c = avcodec_find_decoder(stream->codecpar->codec_id);
        reason = 2;
        int nv = 0, na = 0;
        for (unsigned i = 0; i < in->nb_streams; i++) {
            auto *st = in->streams[i];
            switch (st->codecpar->codec_type) {
            case AVMEDIA_TYPE_VIDEO:
                nv++;
                break;
            case AVMEDIA_TYPE_AUDIO:
                na++;
                if (st->start_time == AV_NOPTS_VALUE ||
                    fabs(st->start_time * av_q2d(st->time_base) -
                         stream->start_time * av_q2d(stream->time_base)) > .05)
                    throw std::runtime_error("audio offset");
                break;
            case AVMEDIA_TYPE_SUBTITLE:
                throw std::runtime_error("subtitles");
            default:
                break;
            }
        }
        auto *par = stream->codecpar;
        reason = 3;
        if (nv != 1 || na != 1 || !c || (c->id != AV_CODEC_ID_HEVC && c->id != AV_CODEC_ID_H264) ||
            par->width != width || par->height != height ||
            (par->format != AV_PIX_FMT_YUV420P && par->format != AV_PIX_FMT_YUV420P10LE) ||
            (par->field_order != AV_FIELD_PROGRESSIVE && par->field_order != AV_FIELD_UNKNOWN) ||
            (par->color_trc != AVCOL_TRC_BT709 && par->color_trc != AVCOL_TRC_UNSPECIFIED) ||
            (par->color_primaries != AVCOL_PRI_BT709 && par->color_primaries != AVCOL_PRI_UNSPECIFIED) ||
            (stream->sample_aspect_ratio.num &&
             stream->sample_aspect_ratio.num != stream->sample_aspect_ratio.den) ||
            av_packet_side_data_get(par->coded_side_data, par->nb_coded_side_data,
                                    AV_PKT_DATA_DISPLAYMATRIX) ||
            !frame || !pkt)
            throw std::runtime_error("unsupported source");
        reason = 4;
        interval = av_inv_q(stream->avg_frame_rate);
        if (stream->start_time == AV_NOPTS_VALUE || in->start_time == AV_NOPTS_VALUE ||
            fabs(stream->start_time * av_q2d(stream->time_base) - in->start_time * 1e-6) > .002 ||
            interval.num <= 0 || interval.den <= 0 ||
            av_cmp_q(stream->avg_frame_rate, stream->r_frame_rate) ||
            fabs(fd / av_q2d(interval) - 1) > 1e-6 || av_q2d(stream->time_base) > fd / 8)
            throw std::runtime_error("unsupported timing");
        reason = 5;
        dec = avcodec_alloc_context3(c);
        if (!dec)
            throw std::bad_alloc();
        check(avcodec_parameters_to_context(dec, stream->codecpar));
        dec->pkt_timebase = stream->time_base;
        dec->thread_count = 1;
        dec->get_format = choose;
        check(av_hwdevice_ctx_create(&dec->hw_device_ctx, AV_HWDEVICE_TYPE_VIDEOTOOLBOX, nullptr,
                                     nullptr, 0));
        check(avcodec_open2(dec, c, nullptr));
    }
    void seek(int n)
    {
        auto timestamp = stream->start_time + av_rescale_q(n, interval, stream->time_base);
        check(av_seek_frame(in, stream->index, timestamp, AVSEEK_FLAG_BACKWARD));
        avcodec_flush_buffers(dec);
        cursor = -1;
        draining = false;
        waitingKey = true;
        skipCount = 0;
        seekPTS = AV_NOPTS_VALUE;
    }
    // Keep only the remaining tail during a long seek. A small complete
    // selection can instead be replayed directly from the original VT buffers.
    struct Buffer {
        std::shared_ptr<AVFrame> image;
        int index;
        double time;
        id surface = nil;
        CVPixelBufferRef pixel() const
        {
            return surface ? (__bridge CVPixelBufferRef)surface : (CVPixelBufferRef)image->data[3];
        }
    };
    std::deque<Buffer> pending, recent;
    int recentCapacity = 0, burstCapacity = 0;
    int completedSerial = -1; // protected by lock, last seek the worker finished
    static size_t storageBytes(CVPixelBufferRef pixel)
    {
        // Bi-planar 10-bit surfaces use 16-bit storage, with padded rows.
        size_t planes = 0;
        for (size_t i = 0; i < CVPixelBufferGetPlaneCount(pixel); ++i)
            planes +=
                CVPixelBufferGetBytesPerRowOfPlane(pixel, i) * CVPixelBufferGetHeightOfPlane(pixel, i);
        size_t bytes = std::max(planes, CVPixelBufferGetDataSize(pixel));
        if (auto surface = CVPixelBufferGetIOSurface(pixel))
            bytes = std::max(bytes, IOSurfaceGetAllocSize(surface));
        if (!bytes)
            throw std::runtime_error("unknown pixel storage");
        return bytes;
    }
    std::vector<Buffer> clip;
    std::atomic<int> peak{0}, cached{0};
    Buffer capture(double shift)
    {
        auto copy = av_frame_clone(frame);
        if (!copy)
            throw std::bad_alloc();
        return {std::shared_ptr<AVFrame>(copy, [](AVFrame *f) { av_frame_free(&f); }), cursor,
                pts + shift};
    }
    // FFmpeg waits for each VT packet during playback. For a backwards jump
    // submit dependencies in decode order and collect a short contiguous
    // range in presentation order. Only the worker publishes the results.
    struct Burst {
        CMVideoFormatDescriptionRef fmt = nullptr;
        VTDecompressionSessionRef session = nullptr;
        ~Burst()
        {
            if (session) {
                VTDecompressionSessionInvalidate(session);
                CFRelease(session);
            }
            if (fmt)
                CFRelease(fmt);
        }
        bool open(AVCodecParameters *p)
        {
            auto avcc = [NSData dataWithBytes:p->extradata length:p->extradata_size];
            auto ext = @{
                (__bridge NSString *)
                kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms : @{@"avcC" : avcc},
                (__bridge NSString *)kCMFormatDescriptionExtension_YCbCrMatrix :
                    (__bridge NSString *)kCMFormatDescriptionYCbCrMatrix_ITU_R_709_2
            };
            if (CMVideoFormatDescriptionCreate(NULL, kCMVideoCodecType_H264, p->width, p->height,
                                               (__bridge CFDictionaryRef)ext, &fmt))
                return false;
            auto attrs = @{
                (__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey : @{},
                (__bridge NSString *)
                kCVPixelBufferPixelFormatTypeKey : @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange)
            };
            auto spec = @{
                (__bridge NSString *)
                kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder : @YES
            };
            return !VTDecompressionSessionCreate(NULL, fmt, (__bridge CFDictionaryRef)spec,
                                                 (__bridge CFDictionaryRef)attrs, NULL, &session);
        }
        bool submit(AVPacket *packet, id __strong *out, std::atomic<bool> *error)
        {
            CMBlockBufferRef data = nullptr;
            CMSampleBufferRef sample = nullptr;
            size_t bytes = packet->size;
            if (CMBlockBufferCreateWithMemoryBlock(NULL, nullptr, bytes, NULL, NULL, 0, bytes, 0, &data))
                return false;
            bool ok = !CMBlockBufferReplaceDataBytes(packet->data, data, 0, bytes) &&
                      !CMSampleBufferCreateReady(NULL, data, fmt, 1, 0, NULL, 1, &bytes, &sample);
            CFRelease(data);
            if (!ok)
                return false;
            VTDecodeFrameFlags flags = kVTDecodeFrame_EnableAsynchronousDecompression;
            if (!out)
                flags |= kVTDecodeFrame_DoNotOutputFrame;
            auto status = VTDecompressionSessionDecodeFrameWithOutputHandler(
                session, sample, flags, nullptr,
                ^(OSStatus err, VTDecodeInfoFlags, CVImageBufferRef image, CMTime, CMTime) {
                  if (err || (out && !image))
                      *error = true;
                  else if (out)
                      *out = (__bridge id)image;
                });
            CFRelease(sample);
            return !status;
        }
    };
    std::unique_ptr<Burst> burst;
    bool burstDisabled = false;
    // Drain before the callback slots go out of scope, including on exceptions.
    // Never wait with the UI lock held. Bound outstanding work on cancellation.
    struct Batch {
        VTDecompressionSessionRef session;
        int queued = 0;
        bool drain()
        {
            if (!queued)
                return true;
            queued = 0;
            return !VTDecompressionSessionWaitForAsynchronousFrames(session);
        }
        ~Batch() { drain(); }
    };
    // Direct VT can guess a transfer function and an RGB color space even
    // when they were omitted from the format description. Match the normal
    // decoder's display metadata, including absent tags, before publication.
    NSDictionary *playbackTags = nil;
    void matchPlaybackColor(CVPixelBufferRef pixel)
    {
        for (auto key : {kCVImageBufferColorPrimariesKey, kCVImageBufferTransferFunctionKey,
                         kCVImageBufferYCbCrMatrixKey, kCVImageBufferCGColorSpaceKey,
                         kCVImageBufferChromaLocationTopFieldKey}) {
            id value = playbackTags[(__bridge NSString *)key];
            if (value)
                CVBufferSetAttachment(pixel, key, (__bridge CFTypeRef)value,
                                      kCVAttachmentMode_ShouldPropagate);
            else
                CVBufferRemoveAttachment(pixel, key);
        }
    }
    bool fillRange(int lo, int hi, int &version, std::deque<Buffer> &result, bool ahead = false,
                   int stride = 1)
    {
        auto p = stream->codecpar;
        if (burstDisabled || !playbackTags || width > 1920 || height > 1080 ||
            p->codec_id != AV_CODEC_ID_H264 ||
            p->format != AV_PIX_FMT_YUV420P || p->field_order != AV_FIELD_PROGRESSIVE ||
            p->color_range != AVCOL_RANGE_MPEG || p->color_space != AVCOL_SPC_BT709 ||
            p->extradata_size < 7 || p->extradata[0] != 1 || (p->extradata[4] & 3) != 3 || hi < lo ||
            (hi - lo) % stride || hi - lo + 1 + int(result.size()) > burstCapacity)
            return false;
        if (!burst) {
            burst = std::make_unique<Burst>();
            if (!burst->open(p)) {
                burst.reset();
                burstDisabled = true;
                return false;
            }
        }
        bool cold = !ahead && &result == &recent;
        seek(cold ? hi : lo);
        av_frame_unref(frame);
        std::vector<id> pixels(hi - lo + 1);
        std::vector<double> times(hi - lo + 1);
        std::atomic<bool> error{false};
        Batch batch{burst->session};
        int base = -1, left = 0;
        constexpr int maxRange = 600, reorder = 16;
        bool seen[maxRange + reorder + 1] = {}, cancelled = false;
        auto obsolete = [&] {
            if (stride > 1 && !pending.empty())
                pump(version);
            std::lock_guard guard(lock);
            if (dead)
                return true;
            if (serial == version)
                return false;
            if (!ahead || previewMode != 4)
                return true;
            int target = int(llround(position / fd));
            if (presentRecent(target, serial)) {
                version = serial;
                return false;
            }
            // A miss inside the incoming range still needs this batch.
            return target < lo || target > hi;
        };
        while (!error) {
            if (obsolete()) {
                cancelled = true;
                break;
            }
            av_packet_unref(pkt);
            if (av_read_frame(in, pkt) < 0)
                break;
            if (pkt->stream_index != stream->index)
                continue;
            if (base < 0 && !(pkt->flags & AV_PKT_FLAG_KEY))
                continue;
            if (pkt->pts == AV_NOPTS_VALUE || pkt->flags & AV_PKT_FLAG_CORRUPT ||
                av_packet_get_side_data(pkt, AV_PKT_DATA_NEW_EXTRADATA, nullptr))
                break;
            auto delta = pkt->pts - stream->start_time;
            int i = int(av_rescale_q(delta, stream->time_base, interval));
            double t = delta * av_q2d(stream->time_base);
            if (i < 0 || i > hi + reorder ||
                fabs(t - i * av_q2d(interval)) > 1.05 * av_q2d(stream->time_base))
                break;
            if (base < 0) {
                // An open GOP may depend on a previous picture. Use the normal
                // decoder unless the first packet contains an independent IDR.
                bool idr = false;
                for (int at = 0; at <= pkt->size - 5;) {
                    const uint8_t *nal = pkt->data + at;
                    uint32_t len = (uint32_t(nal[0]) << 24) | (nal[1] << 16) | (nal[2] << 8) | nal[3];
                    if (!len || len > uint32_t(pkt->size - at - 4))
                        break;
                    if ((nal[4] & 31) == 5) {
                        idr = true;
                        break;
                    }
                    at += 4 + len;
                }
                if (!idr)
                    break;
                if (cold && i <= hi) {
                    lo = std::max(lo, i);
                    pixels.resize(hi - lo + 1);
                }
                if (i > lo || hi - i > maxRange)
                    break;
                base = i;
                left = hi - base + 1;
            }
            if (i < base || seen[i - base])
                break;
            seen[i - base] = true;
            bool keep = i >= lo && i <= hi && (i - lo) % stride == 0;
            if (keep)
                times[i - lo] = t;
            ++batch.queued;
            if (!burst->submit(pkt, keep ? &pixels[i - lo] : nullptr, &error)) {
                error = true;
                break;
            }
            if (batch.queued >= 32 && !batch.drain()) {
                error = true;
                break;
            }
            if (i <= hi && --left == 0)
                break;
        }
        av_packet_unref(pkt);
        // Do not release or read callback slots until VT has finished.
        if (!batch.drain())
            error = true;
        if (!cancelled)
            cancelled = obsolete();
        // EOF, a non-IDR key or a long/irregular GOP only reject this range.
        if (error || cancelled || base < 0 || left) {
            if (error && !cancelled)
                burstDisabled = true;
            burst.reset();
            return false;
        }
        bool valid = true;
        size_t total = 0;
        for (auto &b : result)
            total += storageBytes(b.pixel());
        if (stride > 1) {
            for (auto &b : pending)
                total += storageBytes(b.pixel());
        }
        for (int slot = 0; slot <= hi - lo; slot += stride) {
            id surface = pixels[slot];
            auto pixel = (__bridge CVPixelBufferRef)surface;
            if (!pixel || CVPixelBufferGetWidth(pixel) != width ||
                CVPixelBufferGetHeight(pixel) != height || !CVPixelBufferGetIOSurface(pixel) ||
                (total += storageBytes(pixel)) > (288ULL << 20))
                valid = false;
        }
        if (!valid) {
            burstDisabled = true;
            burst.reset();
            return false;
        }
        for (int i = hi; i >= lo; i -= stride) {
            matchPlaybackColor((__bridge CVPixelBufferRef)pixels[i - lo]);
            result.push_front({nullptr, i, times[i - lo], pixels[i - lo]});
        }
        return true;
    }
    // Called on the renderer worker under lock, also between prefetch packets.
    bool presentRecent(int n, int version)
    {
        auto found =
            std::find_if(recent.rbegin(), recent.rend(), [n](const Buffer &b) { return b.index == n; });
        if (found == recent.rend())
            return false;
        [layer.sampleBufferRenderer flush];
        enqueue(found->pixel(), found->index, found->time, true);
        [sync setRate:0 time:CMTimeMakeWithSeconds(found->time, 600000)];
        completedSerial = version;
        return true;
    }
    void prefetch(int n, int &current)
    {
        if (!burst || recent.empty() || !recent.front().surface || !recent.front().index)
            return;
        while (!recent.empty() && recent.back().index > n)
            recent.pop_back();
        int free = burstCapacity - int(recent.size());
        if (free < burstCapacity / 2)
            return;
        int hi = recent.front().index - 1;
        fillRange(std::max(0, hi - free + 1), hi, current, recent, true);
    }
    // At 16x, 24 fps media requires 384 decoded pictures/s. Keep decoding
    // dependencies in order, but only ask VT for pictures the display can use.
    // Fill ahead of the clock so a long GOP does not turn into an IDR jump.
    bool forwardBatch(int &next, int end, double shift, double speed, int version,
                      double &scheduled)
    {
        int stride = std::max(2, int(std::lround(speed / (30 * fd))));
        int room = burstCapacity - int(pending.size());
        if (end)
            room = std::min(room, end - next);
        if (room <= stride)
            return false;
        const int hi = next + (room - 1) / stride * stride;
        std::deque<Buffer> batch;
        if (!fillRange(next, hi, version, batch, false, stride))
            return false;
        for (auto &b : batch) {
            b.time += shift;
            pending.push_back(std::move(b));
        }
        scheduled = pending.back().time;
        next = hi + 1;
        pump(version);
        return true;
    }

    void pump(int version)
    {
        while (!pending.empty() && layer.sampleBufferRenderer.readyForMoreMediaData) {
            std::lock_guard guard(lock);
            if (dead || serial != version)
                return;
            auto &b = pending.front();
            enqueue(b.pixel(), b.index, b.time, false);
            pending.pop_front();
        }
    }
    bool decode(int n, int version, int mode = 0)
    {
        bool coarse = mode == 1;
        bool preroll = coarse || cursor >= n || (n - cursor) * fd > 2 || (cursor < 0 && n > 0);
        if (coarse)
            seek(n);
        if (cursor == n && frame->data[3])
            return true;
        if (!coarse && (waitingKey || cursor >= n || (n - cursor) * fd > 2 || (cursor < 0 && n > 0)))
            seek(n);
        while (!dead) {
            if (!pending.empty())
                pump(version);
            int rc = avcodec_receive_frame(dec, frame);
            if (rc == AVERROR(EAGAIN)) {
                if (draining)
                    return false;
                int ret = av_read_frame(in, pkt);
                if (ret == AVERROR_EOF) {
                    draining = true;
                    check(avcodec_send_packet(dec, nullptr));
                    continue;
                }
                check(ret);
                if (pkt->stream_index == stream->index) {
                    if (waitingKey && !(pkt->flags & AV_PKT_FLAG_KEY)) {
                        av_packet_unref(pkt);
                        continue;
                    }
                    if (waitingKey) {
                        seekPTS = pkt->pts;
                        waitingKey = false;
                    }
                    check(avcodec_send_packet(dec, pkt));
                }
                av_packet_unref(pkt);
                continue;
            }
            if (rc == AVERROR_EOF)
                return false;
            check(rc);
            if (frame->format != AV_PIX_FMT_VIDEOTOOLBOX || !frame->data[3])
                throw std::runtime_error("no VT buffer");
            reason = 6;
            if (frame->best_effort_timestamp == AV_NOPTS_VALUE ||
                frame->flags & AV_FRAME_FLAG_INTERLACED || frame->width != width ||
                frame->height != height || frame->color_trc == AVCOL_TRC_SMPTE2084 ||
                frame->color_trc == AVCOL_TRC_ARIB_STD_B67)
                throw std::runtime_error("unsupported frame");
            auto sourcePTS = frame->pts == AV_NOPTS_VALUE ? frame->best_effort_timestamp : frame->pts;
            if (seekPTS != AV_NOPTS_VALUE) {
                // Some decoders drain an old picture after seeking. Synchronize to
                // the first packet accepted at the new random access point.
                if (sourcePTS != seekPTS) {
                    if (++skipCount > 12)
                        throw std::runtime_error("missing random-access picture");
                    skipped++;
                    continue;
                }
                seekPTS = AV_NOPTS_VALUE;
            }
            auto delta = sourcePTS - stream->start_time;
            pts = delta * av_q2d(stream->time_base);
            int index = (int)av_rescale_q(delta, stream->time_base, interval);
            if (cursor >= 0 && index != cursor + 1) {
                before = cursor;
                anomaly = index;
                // During seek pre-roll only, an IDR is a safe independent restart.
                // Keep strict continuity for every frame of normal playback.
                if (preroll && index <= n && (frame->flags & AV_FRAME_FLAG_KEY))
                    cursor = -1;
            }
            reason = (index > n) ? 71 : ((cursor >= 0 && index != cursor + 1) ? 72 : 73);
            badIndex = index;
            wanted = n;
            if (fabs(pts - index * av_q2d(interval)) > 1.05 * av_q2d(stream->time_base) ||
                (cursor >= 0 && index != cursor + 1) || index > n)
                throw std::runtime_error("irregular PTS");
            reason = 7;
            cursor = index;
            if (!playbackTags)
                playbackTags = CFBridgingRelease(CVBufferCopyAttachments(
                    (CVPixelBufferRef)frame->data[3], kCVAttachmentMode_ShouldPropagate)) ?: @{};
            if (mode == 2 && recentCapacity > 0) {
                if ((int)recent.size() >= recentCapacity)
                    recent.pop_front();
                recent.push_back(capture(0));
            }
            {
                std::lock_guard guard(lock);
                if (dead || version != serial)
                    return false;
            }
            if (coarse || cursor >= n)
                return true;
        }
        return false;
    }
    void enqueue(CVPixelBufferRef pixel, int index, double timestamp, bool paused)
    {
        CMVideoFormatDescriptionRef fmt = nullptr;
        if (CMVideoFormatDescriptionCreateForImageBuffer(NULL, pixel, &fmt))
            throw std::runtime_error("format");
        CMSampleTimingInfo timing = {CMTimeMake(interval.num, interval.den),
                                     CMTimeMakeWithSeconds(timestamp, 6000000), kCMTimeInvalid};
        CMSampleBufferRef sample = nullptr;
        auto err = CMSampleBufferCreateReadyWithImageBuffer(NULL, pixel, fmt, &timing, &sample);
        CFRelease(fmt);
        if (err)
            throw std::runtime_error("sample");
        if (paused) {
            auto attrs = CMSampleBufferGetSampleAttachmentsArray(sample, true);
            CFDictionarySetValue((CFMutableDictionaryRef)CFArrayGetValueAtIndex(attrs, 0),
                                 kCMSampleAttachmentKey_DisplayImmediately, kCFBooleanTrue);
        }
        [layer.sampleBufferRenderer enqueueSampleBuffer:sample];
        CFRelease(sample);
        if (auto surface = CVPixelBufferGetIOSurface(pixel)) {
            std::lock_guard guard(displayedLock);
            if (history.size() >= 512)
                history.pop_front();
            history.emplace_back(IOSurfaceGetID(surface), index);
        }
        last = index;
        count++;
    }
    double clockTime()
    {
        double t = CMTimeGetSeconds(sync.currentTime);
        double len = loopLength.load(), a = loopStart.load();
        return len > 0 && t >= a + len ? a + fmod(t - a, len) : t;
    }
    void setLoop(double a, double b)
    {
        std::lock_guard guard(lock);
        int i = std::max(0, (int)llround(a / fd));
        int j = b > a ? std::max(i + 1, (int)llround(b / fd)) : 0;
        if (i == first && j == limit)
            return;
        first = i;
        limit = j;
        wake.notify_all();
    }
    void run()
    {
        auto r = layer.sampleBufferRenderer;
        int current = -1, tick = 0, begin = 0, end = 0, configuredA = 0, configuredB = 0;
        double shift = 0, span = 0, scheduled = 0;
        int next = 0, capacity = 0;
        bool cacheable = false;
        bool finished = false;
        double appliedRate = 0;
        int retryForward = 0;
        while (!dead)
            @autoreleasepool {
                double pos, speed;
                int ver, mode;
                bool resume;
                {
                    std::unique_lock guard(lock);
                    if (current == serial) {
                        if (!rate)
                            wake.wait(guard, [&] { return dead || current != serial; });
                        else
                            wake.wait_for(guard, 12ms, [&] { return dead || current != serial; });
                    }
                    if (dead)
                        return;
                    ver = serial;
                    pos = position;
                    speed = rate;
                    mode = previewMode;
                    resume = resumeLead && !mode;
                    if (resume)
                        resumeLead = false;
                    // A shuttle ramp changes the clock rate, not the decode position.
                    if (current == ver && speed && speed != appliedRate) {
                        [sync setRate:speed];
                        appliedRate = speed;
                    }
                    if (current == ver && speed && (configuredA != first || configuredB != limit)) {
                        double t = clockTime();
                        if (!shift && !finished && (!limit || next < limit)) {
                            // Already enqueued samples are still valid. Keep decoding in place.
                            begin = configuredA = first;
                            end = configuredB = limit;
                            span = end ? (end - begin) * fd : 0;
                            clip.clear();
                            cached = 0;
                            cacheable = end && end - begin <= capacity;
                            loopStart = begin * fd;
                            loopLength = span;
                        } else {
                            pos = position = std::floor(t / fd) * fd;
                            ver = ++serial;
                        }
                    }
                    if (current != ver) {
                        begin = configuredA = first;
                        end = configuredB = limit;
                    }
                }
                if (current != ver) {
                    {
                        std::unique_lock guard(lock);
                        if (dead || ver != serial)
                            continue;
                        [sync setRate:0];
                        if (mode == 3) {
                            current = completedSerial = ver;
                            if (pinned) {
                                [r flush];
                                enqueue((__bridge CVPixelBufferRef)pinned, (int)llround(pos / fd), pos,
                                        true);
                                pinned = nil;
                            }
                            [sync setRate:0 time:CMTimeMakeWithSeconds(pos, 600000)];
                            guard.unlock();
                            pending.clear();
                            recent.clear();
                            clip.clear();
                            cached = 0;
                            // The decoder may have advanced past the pinned picture.
                            av_frame_unref(frame);
                            burst.reset();
                            continue;
                        }
                        if (!mode)
                            [r flush];
                    }
                    int n = std::max(0, (int)llround(pos / fd));
                    current = ver;
                    retryForward = 0;
                    shift = 0;
                    finished = false;
                    pending.clear();
                    clip.clear();
                    cached = 0;
                    if (!speed || n >= end)
                        end = 0;
                    span = end ? (end - begin) * fd : 0;
                    loopLength = 0;
                    bool reverse = mode == 4;
                    if (reverse) {
                        mode = 2;
                        if (recent.empty() || n < recent.front().index || n > recent.back().index) {
                            recent.clear();
                            fillRange(std::max(0, n - burstCapacity + 1), n, ver, recent);
                        }
                    } else {
                        burst.reset();
                        if (!recent.empty() && recent.front().surface)
                            recent.clear();
                    }
                    if (mode == 2 || (!speed && !mode && !recent.empty())) {
                        std::unique_lock guard(lock);
                        if (dead || ver != serial)
                            continue;
                        if (presentRecent(n, ver)) {
                            guard.unlock();
                            if (reverse)
                                prefetch(n, current);
                            if (!mode)
                                recent.clear();
                            continue;
                        }
                    }
                    if (mode != 2)
                        recent.clear();
                    // On release, play a short contiguous lead while the normal decoder
                    // catches up from the keyframe. pump() feeds it during pre-roll.
                    int lead = std::min(recentCapacity, int(1.5 / fd) + 1);
                    if (resume && !end && lead > 1 && fillRange(n, n + lead - 1, ver, pending)) {
                        burst.reset();
                        std::unique_lock guard(lock);
                        if (dead || ver != serial)
                            continue;
                        auto &b = pending.front();
                        enqueue(b.pixel(), b.index, b.time, false);
                        [sync setRate:speed time:CMTimeMakeWithSeconds(b.time, 600000)];
                        pending.pop_front();
                        scheduled = pending.back().time;
                        next = n + lead;
                        completedSerial = ver;
                        appliedRate = speed;
                        tick = 0;
                        cacheable = false;
                        resets++;
                        guard.unlock();
                        if (!decode(next, current))
                            finished = true;
                        continue;
                    }
                    if (!decode(n, ver, mode)) {
                        std::lock_guard guard(lock);
                        completedSerial = ver;
                        continue;
                    }
                    std::lock_guard publish(lock);
                    if (dead || ver != serial)
                        continue;
                    if (mode)
                        [r flush];
                    // Budget the *additional* buffers by measured surface size.
                    auto pixel = (CVPixelBufferRef)frame->data[3];
                    size_t bytes = storageBytes(pixel);
                    capacity = std::min(60, int((288ULL << 20) / bytes));
                    recentCapacity = capacity;
                    burstCapacity = std::min(90, int((288ULL << 20) / bytes));
                    cacheable = end && end - begin <= capacity;
                    if (cacheable && cursor == begin) {
                        clip.push_back(capture(0));
                        cached = 1;
                    }
                    enqueue((CVPixelBufferRef)frame->data[3], cursor, pts, !speed);
                    completedSerial = ver;
                    scheduled = pts;
                    next = cursor + 1;
                    [sync setRate:speed time:CMTimeMakeWithSeconds(pts, 600000)];
                    appliedRate = speed;
                    loopStart = begin * fd;
                    loopLength = span;
                    resets++;
                    tick = 0;
                }
                // Fold the audio clock into the nearest iteration, including negative
                // pre-roll reported by mpv while sound is still in the output buffer.
                if (speed == 1 && (++tick == 3 || tick % 20 == 0)) {
                    double audioPts = 0;
                    int seeking = 0;
                    if (mpv_get_property(audio, "seeking", MPV_FORMAT_FLAG, &seeking) >= 0 && !seeking &&
                        mpv_get_property(audio, "audio-pts", MPV_FORMAT_DOUBLE, &audioPts) >= 0 &&
                        std::isfinite(audioPts)) {
                        double now = CMTimeGetSeconds(sync.currentTime);
                        double delta = audioPts - now;
                        if (span && now >= begin * fd)
                            delta = std::remainder(delta, span);
                        if (fabs(delta) > .014 && fabs(delta) < .28) {
                            std::lock_guard publish(lock);
                            if (dead || current != serial)
                                continue;
                            [sync setRate:speed time:CMTimeMakeWithSeconds(now + delta, 600000)];
                        }
                    }
                }
                if (r.status == AVQueuedSampleBufferRenderingStatusFailed)
                    throw std::runtime_error("display failure");
                // Decode the head while the tail is still in the display queue. Never
                // flush the renderer at the boundary. PTS must keep increasing.
                pump(current);
                while (speed && !finished && !dead) {
                    double now = CMTimeGetSeconds(sync.currentTime);
                    bool tail = end && !cacheable && next >= end - std::min(36, capacity + 7);
                    int lead = tail ? std::min(24, capacity + 4) : 5;

                    if (scheduled >= now + lead * fd * std::max(1., speed))
                        break;
                    if (speed >= 4 && !cacheable && next >= retryForward && (!end || next < end)) {
                        if (forwardBatch(next, end, shift, speed, current, scheduled))
                            continue;
                        // Failed batches may have moved the demuxer. decode()
                        // re-seeks from its invalidated cursor. Rate-limit retries.
                        retryForward = next + burstCapacity;
                    }
                    bool ready = pending.empty() && r.readyForMoreMediaData;
                    if (!ready && (!tail || int(pending.size()) >= capacity))
                        break;
                    {
                        std::lock_guard guard(lock);
                        if (serial != current || speed != rate)
                            break;
                    }
                    if (end && next >= end) {
                        next = begin;
                        retryForward = 0;
                        shift += span;
                        wraps++;
                    }
                    if (cacheable && next >= begin && next - begin < int(clip.size())) {
                        std::lock_guard publish(lock);
                        if (dead || current != serial)
                            break;
                        auto &b = clip[next - begin];
                        scheduled = b.time + shift;
                        enqueue(b.pixel(), b.index, scheduled, false);
                        ++next;
                        continue;
                    }
                    // At high speed the decoder can fall behind a running presentation
                    // clock. Jump only to an indexed random-access point already due.
                    // Avoid repeated full-GOP pre-roll from periodic audio corrections.
                    if (speed > 1 && !end && now - next * fd > .30) {
                        auto ts = stream->start_time +
                                  av_rescale_q(int(now / fd), interval, stream->time_base);
                        int slot = av_index_search_timestamp(stream, ts, AVSEEK_FLAG_BACKWARD);
                        auto *entry = slot < 0 ? nullptr : avformat_index_get_entry(stream, slot);
                        if (entry && (entry->flags & AVINDEX_KEYFRAME)) {
                            int k = int(av_rescale_q(entry->timestamp - stream->start_time,
                                                     stream->time_base, interval));
                            if (k > next && k * fd <= now) {
                                next = k;
                                cursor = -1;
                            }
                        }
                    }
                    if (!decode(next, current)) {
                        std::lock_guard guard(lock);
                        if (serial != current)
                            break;
                        if (end && cursor >= begin && end > cursor + 1 && (end - cursor - 1) * fd < .4) {
                            end = cursor + 1;
                            span = (end - begin) * fd;
                            loopLength = span;
                            actualEnd = end;
                            continue;
                        }
                        finished = true;
                        break;
                    }
                    std::lock_guard publish(lock);
                    if (dead || current != serial)
                        break;
                    if (cacheable && next == begin + int(clip.size())) {
                        clip.push_back(capture(0));
                        cached = (int)clip.size();
                    }
                    scheduled = pts + shift;
                    if (pending.empty() && r.readyForMoreMediaData)
                        enqueue((CVPixelBufferRef)frame->data[3], cursor, scheduled, false);
                    else {
                        pending.push_back(capture(shift));
                        peak = std::max(peak.load(), (int)pending.size());
                    }
                    ++next;
                }
            }
    }
    void preview(double pos, int mode)
    {
        std::lock_guard guard(lock);
        resumeLead = false;
        pinned = nil;
        previewMode = mode;
        position = pos;
        rate = 0;
        serial++;
        wake.notify_all();
    }
    void update(double pos, double speed, bool hard)
    {
        std::lock_guard guard(lock);
        if (!hard && speed && rate) {
            // The UI polls every 150 ms. A fresh seek can take longer on a long
            // GOP. Never cancel it just because the audio clock has advanced.
            if (speed > 1) {
                rate = speed;
                return;
            }
            if (completedSerial != serial)
                return;
        }
        if (!hard && speed == rate) {
            if (!speed)
                return;
            double t = clockTime();
            if (fabs(t - pos) < .29)
                return;
            // A discontinuity near Out may simply be the queued audio tail.
            if (limit && t < limit * fd && t >= (first - 1) * fd && pos >= first * fd - .55 &&
                pos < limit * fd + .1 && fabs(std::remainder(t - pos, (limit - first) * fd)) < .29)
                return;
        }
        resumeLead = resumeLead && previewMode == 3 && speed == 1 && fabs(pos - position) < fd;
        pinned = nil;
        previewMode = 0;
        position = pos;
        rate = speed;
        serial++;
        wake.notify_all();
    }
};
extern "C" void *chik_playback_open(void *ptr, const char *path, mpv_handle *audio, double dt, int w,
                                    int h)
{
    try {
        return new NativePlayback(chik_video_parent(ptr), path, audio, dt, w, h);
    } catch (const std::exception &e) {
        fprintf(stderr, "Native playback unavailable: %s\n", e.what());
        return nullptr;
    }
}
extern "C" void chik_playback_loop(void *p, double a, double b)
{
    static_cast<NativePlayback *>(p)->setLoop(a, b);
}
extern "C" void chik_playback_preview(void *p, double pos, int mode)
{
    static_cast<NativePlayback *>(p)->preview(pos, mode);
}
extern "C" void chik_playback_close(void *p) { delete static_cast<NativePlayback *>(p); }
extern "C" void chik_playback_set(void *p, double pos, double speed, bool hard)
{
    static_cast<NativePlayback *>(p)->update(pos, speed, hard);
}
extern "C" double chik_playback_info(void *p, int field)
{
    auto &s = *static_cast<NativePlayback *>(p);
    switch (field) {
    case 0:
        return s.failed ? -1 : s.layer.readyForDisplay;
    case 1:
        return s.last;
    case 2:
        return s.count;
    case 3:
        return s.resets;
    case 4:
        return s.clockTime();
    case 13:
        return s.wraps;
    case 14:
        return s.badIndex;
    case 15:
        return s.wanted;
    case 20:
        return s.before;
    case 21:
        return s.anomaly;
    case 19:
        return s.skipped;
    case 16:
        return s.actualEnd;
    case 17:
        return s.peak;
    case 18:
        return s.cached;
    case 5:
        return s.layer.frame.size.width;
    case 6:
        return s.layer.frame.size.height;
    case 7:
        return !s.layer.superlayer.hidden;
    case 11: {
        if (@available(macOS 14.4, *)) {
            auto stats = s.stats;
            [s.layer.sampleBufferRenderer
                loadVideoPerformanceMetricsWithCompletionHandler:^(AVVideoPerformanceMetrics *m) {
                  if (m) {
                      stats->total = m.totalNumberOfFrames;
                      stats->drops = m.numberOfDroppedFrames;
                  }
                }];
        }
        return s.stats->total;
    }
    case 12:
        return s.stats->drops;
    case 9:
        return s.reason;
    case 23: {
        std::lock_guard guard(s.lock);
        return (s.previewMode == 2 || s.previewMode == 4) && s.completedSerial != s.serial;
    }
    case 24: // Pin for immediate J/L release into playback.
    case 22: {
        // Freeze the displayed surface, including when another keyframe is
        // decoded or queued but has not reached the screen.
        std::lock_guard guard(s.lock);
        if (s.previewMode == 3)
            return llround(s.position / s.fd);
        int index = s.last;
        CVPixelBufferRef pixel = nullptr;
        if (@available(macOS 14.4, *)) {
            pixel = [s.layer.sampleBufferRenderer copyDisplayedPixelBuffer];
            if (pixel) {
                auto surf = CVPixelBufferGetIOSurface(pixel);
                auto ident = surf ? IOSurfaceGetID(surf) : 0;
                std::lock_guard mapGuard(s.displayedLock);
                for (auto i = s.history.rbegin(); i != s.history.rend(); ++i)
                    if (i->first == ident) {
                        index = i->second;
                        break;
                    }
            }
        }
        if (index >= 0) {
            s.resumeLead = field == 24;
            s.position = index * s.fd;
            s.rate = 0;
            s.previewMode = 3;
            s.serial++;
            // Only the worker may mutate the renderer, even on release.
            s.pinned = (pixel && index != s.last) ? (__bridge id)pixel : nil;
            s.wake.notify_all();
        }
        if (pixel)
            CVPixelBufferRelease(pixel);
        return index;
    }
    case 10: {
        if (@available(macOS 14.4, *)) {
            auto pixel = [s.layer.sampleBufferRenderer copyDisplayedPixelBuffer];
            if (!pixel)
                return -1;
            auto surf = CVPixelBufferGetIOSurface(pixel);
            auto idNum = surf ? IOSurfaceGetID(surf) : 0;
            CVPixelBufferRelease(pixel);
            std::lock_guard guard(s.displayedLock);
            for (auto i = s.history.rbegin(); i != s.history.rend(); ++i)
                if (i->first == idNum)
                    return i->second;
        }
        return -1;
    }
    case 8:
        return !static_cast<CALayer *>(s.layer.superlayer.sublayers.lastObject).hidden;
    default:
        return -1;
    }
}
