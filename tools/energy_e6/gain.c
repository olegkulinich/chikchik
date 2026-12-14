#include <AudioUnit/AudioUnit.h>
#include <stdatomic.h>
#include <dlfcn.h>
#include <string.h>
// Single-player experiment. Only the current output unit can process PCM.
static _Atomic(AudioUnit) current;
static atomic_bool closing;
static atomic_flag processing=ATOMIC_FLAG_INIT;
static atomic_uint reset_length;
static unsigned length,step;
static float last[8],tail[8];
static unsigned left;
void e7_close_gain(int value){atomic_store(&closing,value!=0);}
static float smooth(float x){return x*x*(3-2*x);}
static OSStatus process(void *ctx,AudioUnitRenderActionFlags *flags,const AudioTimeStamp *ts,UInt32 bus,UInt32 n,AudioBufferList *data){
 if(!(*flags & kAudioUnitRenderAction_PostRender)||!data||data->mNumberBuffers!=1||ctx!=atomic_load(&current))return noErr;
 AudioBuffer b=data->mBuffers[0];
 unsigned c=b.mNumberChannels;
 if(!b.mData||!c||c>8||!n||b.mDataByteSize!=n*c*sizeof(float))return noErr;
 // Never wait on the realtime thread, even if two devices overlap.
 if(atomic_flag_test_and_set(&processing))return noErr;
 unsigned reset=atomic_exchange(&reset_length,0);
 if(reset){length=reset;step=left=0;}
 float *p=b.mData;
 int down=atomic_load(&closing);
 unsigned end=n;
 // mpv fills the rest of a paused buffer with digital silence.
 while(end){
   unsigned ch=0;
   while(ch<c && p[(end-1)*c+ch]==0)ch++;
   if(ch<c)break;
   end--;
 }
 if(n-end<8 && end)end=n;
 unsigned i=0;
 if(!step)while(i<end){
   unsigned ch=0;
   while(ch<c && p[i*c+ch]==0)ch++;
   if(ch<c)break;
   ++i;
 }
 for(;i<end;i++){
   if(!down && step==length)break;
   if(down){if(step)step--;}else step++;
   float gain=smooth((float)step/length);
   for(unsigned j=0;j<c;j++)p[i*c+j]*=gain;
 }
 if(end){
   memcpy(last,p+(end-1)*c,c*sizeof(float));
   left=0;
 }
 if(end<n){
   // Decay the final value into the silent part without delaying transport.
   if(step){
     memcpy(tail,last,c*sizeof(float));
     left=length/2;
     step=0;
   }
   if(left)*flags &= ~kAudioUnitRenderAction_OutputIsSilence;
   for(i=end;i<n && left;i++){
     float gain=smooth((float)--left/(length/2));
     for(unsigned j=0;j<c;j++)p[i*c+j]=tail[j]*gain;
   }
 }
 atomic_flag_clear(&processing);
 return noErr;
}
OSStatus AudioOutputUnitStart(AudioUnit u){
 void *h=dlopen("/System/Library/Frameworks/AudioUnit.framework/AudioUnit",RTLD_LOCAL|RTLD_LAZY);
 OSStatus (*start)(AudioUnit)=dlsym(h,"AudioOutputUnitStart");
 if(!start||start==AudioOutputUnitStart){if(h)dlclose(h);return kAudio_ParamError;}
 AudioStreamBasicDescription fmt={0};UInt32 size=sizeof(fmt);
 AudioUnitRemoveRenderNotify(u,process,u);
 if(!AudioUnitGetProperty(u,kAudioUnitProperty_StreamFormat,kAudioUnitScope_Output,0,&fmt,&size)
    && fmt.mFormatID==kAudioFormatLinearPCM && (fmt.mFormatFlags&kAudioFormatFlagIsFloat)
    && fmt.mBitsPerChannel==32 && !(fmt.mFormatFlags&kAudioFormatFlagIsNonInterleaved)
    && fmt.mSampleRate>=8000 && fmt.mSampleRate<=384000){
   atomic_store(&reset_length,(unsigned)(.004*fmt.mSampleRate));
   atomic_store(&current,u);
   AudioUnitAddRenderNotify(u,process,u);
 }
 OSStatus r=start(u);
 dlclose(h);
 return r;
}
