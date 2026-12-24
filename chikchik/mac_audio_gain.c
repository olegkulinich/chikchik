#include <AudioUnit/AudioUnit.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdatomic.h>
#include <string.h>

// E7.1c CoreAudio AudioUnit render-notify gain/gate wrapper for macOS libmpv.
// One player. No locks, allocations, logging or object lifetimes on the render thread.
// A registration cookie is never a pointer into storage owned by an AudioUnit.
static atomic_uintptr_t active;
static atomic_uint rate, layout, gate, ack;
static atomic_bool enabled, paused;
static atomic_flag processing = ATOMIC_FLAG_INIT;
static uintptr_t seen;
static unsigned epoch, length, step, left;
static float last[8], tail[8];

// libmpv links this library even in fallback mode. Only register a render
// callback if the player successfully bound all gain controls before playback.
void e71_enable(void) {
    atomic_store(&enabled, 1);
}

int e71_active(void) {
    return atomic_load(&active) != 0;
}

void e71_pause(int value) {
    atomic_store(&paused, value != 0);
}

void e71_gate(int close) {
    unsigned v = atomic_load(&gate);
    if ((v & 1) != (unsigned)(!!close)) {
        atomic_store(&gate, v + 1);
    }
}

int e71_closed(void) {
    unsigned v = atomic_load(&gate);
    return (v & 1) && atomic_load(&ack) == v;
}

static float smooth(float x) {
    return x * x * (3.0f - 2.0f * x);
}

static OSStatus process(void *ctx, AudioUnitRenderActionFlags *flags,
                        const AudioTimeStamp *ts, UInt32 bus, UInt32 n,
                        AudioBufferList *data) {
    (void)ts;
    uintptr_t id = (uintptr_t)ctx;
    if (!id || id != atomic_load(&active) || !flags
        || !(*flags & kAudioUnitRenderAction_PostRender)
        || (*flags & kAudioUnitRenderAction_PostRenderError)
        || bus || !n || !data) {
        return noErr;
    }
    if (atomic_flag_test_and_set(&processing)) {
        return noErr;
    }
    unsigned fmt = atomic_load(&layout), c = fmt & 255, hz = atomic_load(&rate);
    if (id != atomic_load(&active)) {
        goto done;
    }
    unsigned planes = (fmt >> 8) ? c : 1, stride = c / planes;
    float *p[8];
    if (data->mNumberBuffers != planes) {
        goto invalid;
    }
    for (unsigned j = 0; j < planes; j++) {
        AudioBuffer b = data->mBuffers[j];
        if (!b.mData || b.mNumberChannels != stride
            || b.mDataByteSize != (size_t)n * stride * sizeof(float)) {
            goto invalid;
        }
        for (unsigned k = 0; k < stride; k++) {
            p[j * stride + k] = (float *)b.mData + k;
        }
    }
    unsigned g = atomic_load(&gate);
    int down = (int)(g & 1), silence = !!(*flags & kAudioUnitRenderAction_OutputIsSilence);
    if (id != seen || (g != epoch && !down)) {
        seen = id;
        length = hz / 250;
        step = left = 0;
        memset(last, 0, sizeof last);
    }
    unsigned step_in = step, left_in = left;
    epoch = g;
    unsigned end = silence ? 0 : n;
    // Only bridge transport silence. A silent passage in the soundtrack must not
    // attenuate a later transient or acquire an invented decay.
    if (down || atomic_load(&paused)) {
        while (end) {
            unsigned j = 0;
            while (j < c && p[j][(end - 1) * stride] == 0.0f) {
                j++;
            }
            if (j < c) {
                break;
            }
            end--;
        }
        if (end && n - end < 8) {
            end = n;
        }
    }
    unsigned i = 0;
    if (!step && !down) {
        while (i < end) {
            unsigned j = 0;
            while (j < c && p[j][i * stride] == 0.0f) {
                j++;
            }
            if (j < c) {
                break;
            }
            i++;
        }
    }
    for (; i < end; i++) {
        if (!down && step == length) {
            break;
        }
        if (down) {
            if (step) {
                step--;
            }
        } else {
            step++;
        }
        float gain = smooth((float)step / (float)length);
        for (unsigned j = 0; j < c; j++) {
            p[j][i * stride] *= gain;
        }
    }
    if (end) {
        for (unsigned j = 0; j < c; j++) {
            last[j] = p[j][(end - 1) * stride];
        }
        left = 0;
    }
    if (end < n && (down || atomic_load(&paused) || left)) {
        if (step) {
            memcpy(tail, last, sizeof tail);
            left = length / 2;
            step = 0;
        }
        if (left && silence) {
            for (unsigned j = 0; j < planes; j++) {
                memset(data->mBuffers[j].mData, 0, data->mBuffers[j].mDataByteSize);
            }
            *flags &= ~kAudioUnitRenderAction_OutputIsSilence;
        }
        for (i = end; i < n && left; i++) {
            float gain = smooth((float)--left / (float)(length / 2));
            for (unsigned j = 0; j < c; j++) {
                p[j][i * stride] = tail[j] * gain;
            }
        }
    }
    // Acknowledge closure only on a pure-silence buffer after any fade-out or
    // decay tail has already cleared the previous CoreAudio render cycle.
    if (down && !step_in && !left_in && !step && !left && id == atomic_load(&active)) {
        atomic_store(&ack, g);
    }
    goto done;
invalid:
    atomic_compare_exchange_strong(&active, &id, 0);
done:
    atomic_flag_clear(&processing);
    return noErr;
}

static pthread_mutex_t control = PTHREAD_MUTEX_INITIALIZER;
static AudioUnit owner;
static uintptr_t cookie;

static void detach(void) {
    atomic_store(&active, 0);
    if (owner) {
        // Even a failed removal leaves only an inert, unique cookie.
        AudioUnitRemoveRenderNotify(owner, process, (void *)cookie);
        owner = NULL;
    }
}

static void attach(AudioUnit u) {
    AudioStreamBasicDescription f = {0};
    UInt32 size = sizeof f;
    if (AudioUnitGetProperty(u, kAudioUnitProperty_StreamFormat,
                             kAudioUnitScope_Output, 0, &f, &size)) {
        return;
    }
    unsigned c = f.mChannelsPerFrame;
    int planar = !!(f.mFormatFlags & kAudioFormatFlagIsNonInterleaved);
    if (f.mFormatID != kAudioFormatLinearPCM
        || !(f.mFormatFlags & kAudioFormatFlagIsFloat)
        || (f.mFormatFlags & kAudioFormatFlagIsBigEndian)
        || f.mBitsPerChannel != 32
        || !c || c > 8
        || f.mBytesPerFrame != 4u * (planar ? 1u : c)
        || !(f.mSampleRate >= 8000.0 && f.mSampleRate <= 384000.0)) {
        return;
    }
    if (AudioUnitAddRenderNotify(u, process, (void *)++cookie)) {
        return;
    }
    owner = u;
    atomic_store(&rate, (unsigned)f.mSampleRate);
    atomic_store(&layout, c | (planar << 8));
    atomic_store(&active, cookie);
}

static OSStatus (*startUnit)(AudioUnit);
static OSStatus (*stopUnit)(AudioUnit);
static OSStatus (*disposeUnit)(AudioComponentInstance);

__attribute__((constructor)) static void resolve(void) {
    void *h = dlopen("/System/Library/Frameworks/AudioUnit.framework/AudioUnit",
                     RTLD_LOCAL | RTLD_LAZY);
    if (!h) {
        return;
    }
    startUnit = dlsym(h, "AudioOutputUnitStart");
    stopUnit = dlsym(h, "AudioOutputUnitStop");
    disposeUnit = dlsym(h, "AudioComponentInstanceDispose");
}

int e71_available(void) {
    return startUnit && stopUnit && disposeUnit
        && startUnit != AudioOutputUnitStart
        && stopUnit != AudioOutputUnitStop
        && disposeUnit != AudioComponentInstanceDispose;
}

OSStatus AudioOutputUnitStart(AudioUnit u) {
    if (!e71_available()) {
        return kAudio_ParamError;
    }
    pthread_mutex_lock(&control);
    detach();
    if (atomic_load(&enabled)) {
        attach(u);
    }
    OSStatus r = startUnit(u);
    if (r) {
        detach();
    }
    pthread_mutex_unlock(&control);
    return r;
}

OSStatus AudioOutputUnitStop(AudioUnit u) {
    if (!e71_available()) {
        return kAudio_ParamError;
    }
    pthread_mutex_lock(&control);
    OSStatus r = stopUnit(u);
    if (owner == u && !r) {
        detach();
    }
    pthread_mutex_unlock(&control);
    return r;
}

OSStatus AudioComponentInstanceDispose(AudioComponentInstance u) {
    if (!e71_available()) {
        return kAudio_ParamError;
    }
    pthread_mutex_lock(&control);
    if (owner == u) {
        detach();
    }
    OSStatus r = disposeUnit(u);
    pthread_mutex_unlock(&control);
    return r;
}
