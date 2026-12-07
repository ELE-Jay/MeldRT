#include <cstring>
#include <new>
#include "tensorflow/lite/micro/micro_interpreter.h"
#include "tensorflow/lite/micro/micro_mutable_op_resolver.h"
#include "tensorflow/lite/schema/schema_generated.h"
#ifdef ESP_PLATFORM
#include "esp_timer.h"
#endif
extern "C" {
#include "model_replay.h"
#ifdef ESP_PLATFORM
extern const unsigned char f4_har_model[] asm("_binary_har_tflite_start");
extern const unsigned char f4_asc_model[] asm("_binary_asc_tflite_start");
#else
extern const unsigned char f4_har_model[], f4_asc_model[];
#endif
#ifdef F4_LAYER_TRACE
void layer_completed(unsigned op,uint32_t begin,uint32_t end);
#endif
}

namespace {
using Resolver = tflite::MicroMutableOpResolver<5>;
alignas(Resolver) unsigned char resolver_space[sizeof(Resolver)];
#ifdef ESP_PLATFORM
alignas(16) unsigned char har_arena[10240], asc_arena[24576];
#else
alignas(16) unsigned char har_arena[10240] __attribute__((section(".har_arena")));
alignas(16) unsigned char asc_arena[24576] __attribute__((section(".model_workspace")));
#endif
struct Network {
    alignas(tflite::MicroInterpreter) unsigned char storage[sizeof(tflite::MicroInterpreter)];
    tflite::MicroInterpreter *interpreter;
    TfLiteTensor *input, *output;
};
Network har, asc;
uint32_t now_us() {
#ifdef ESP_PLATFORM
    return static_cast<uint32_t>(esp_timer_get_time());
#else
    return *reinterpret_cast<volatile uint32_t *>(0x40000024u);
#endif
}

bool init(Network &net, Resolver &ops, const unsigned char *flatbuffer, unsigned char *arena,
          unsigned size, TfLiteType type, unsigned input_bytes, unsigned output_bytes) {
    auto *model=tflite::GetModel(flatbuffer);
    if (model->version()!=3) return false;
    net.interpreter=new(net.storage) tflite::MicroInterpreter(model,ops,arena,size);
    if (net.interpreter->AllocateTensors()!=kTfLiteOk ||
        net.interpreter->inputs_size()!=1 || net.interpreter->outputs_size()!=1) return false;
    net.input=net.interpreter->input(0);
    net.output=net.interpreter->output(0);
    return net.input && net.output && net.input->type==type && net.output->type==type &&
           net.input->bytes==input_bytes && net.output->bytes==output_bytes;
}
uint32_t digest(const void *ptr, size_t len) {
    auto *bytes=static_cast<const uint8_t *>(ptr);
    uint32_t result=2166136261u;
    for (size_t i=0;i<len;++i) result=(result^bytes[i])*16777619u;
    return result;
}
}

#ifdef F4_LAYER_TRACE
using InvokeFn=TfLiteStatus (*)(TfLiteContext *,TfLiteNode *);
extern "C" __attribute__((noinline)) TfLiteStatus tflm_observed_invoke(
        unsigned id,InvokeFn native,TfLiteContext *context,TfLiteNode *node) {
    const uint32_t begin=now_us();
    TfLiteStatus result=native(context,node);
    if (result==kTfLiteOk) layer_completed(id,begin,now_us());
    return result;
}
template<unsigned id> struct Observed {
    static InvokeFn native;
    static TfLiteStatus invoke(TfLiteContext *context,TfLiteNode *node) {
        return tflm_observed_invoke(id,native,context,node);
    }
    static TfLiteRegistration wrap(TfLiteRegistration registration) {
        native=registration.invoke;
        registration.invoke=invoke;
        return registration;
    }
};
template<unsigned id> InvokeFn Observed<id>::native=nullptr;
#endif

extern "C" unsigned models_init(unsigned mode) {
    auto &ops=*new(resolver_space) Resolver();
#ifdef F4_LAYER_TRACE
    if (ops.AddConv2D(Observed<11>::wrap(tflite::Register_CONV_2D()))!=kTfLiteOk ||
        ops.AddDepthwiseConv2D(Observed<12>::wrap(tflite::Register_DEPTHWISE_CONV_2D()))!=kTfLiteOk ||
        ops.AddMaxPool2D(Observed<13>::wrap(tflite::Register_MAX_POOL_2D()))!=kTfLiteOk ||
        ops.AddFullyConnected(Observed<14>::wrap(tflite::Register_FULLY_CONNECTED()))!=kTfLiteOk ||
        ops.AddSoftmax(Observed<15>::wrap(tflite::Register_SOFTMAX()))!=kTfLiteOk) return 112;
#else
    if (ops.AddConv2D()!=kTfLiteOk || ops.AddMaxPool2D()!=kTfLiteOk ||
        ops.AddFullyConnected()!=kTfLiteOk || ops.AddSoftmax()!=kTfLiteOk ||
        ops.AddDepthwiseConv2D()!=kTfLiteOk) return 112;
#endif
    if (mode!=ASC_ONLY && !init(har,ops,f4_har_model,har_arena,sizeof har_arena,kTfLiteFloat32,288,20)) return 113;
    if (mode!=HAR_ONLY && !init(asc,ops,f4_asc_model,asc_arena,sizeof asc_arena,kTfLiteInt8,960,3)) return 114;
    return 0;
}
extern "C" int recorded_quantization_matches(float scale,int zero) {
    return !asc.input || (asc.input->params.scale==scale && asc.input->params.zero_point==zero &&
                          asc.output->params.scale==1.0f/256 && asc.output->params.zero_point==-128);
}
extern "C" void replay_window(unsigned kind,const void *tensor,volatile model_record *r) {
    auto &net=kind==1 ? har : asc;
    uint32_t hash=digest(tensor,net.input->bytes);
    uint32_t start=now_us();
    std::memcpy(net.input->data.raw,tensor,net.input->bytes);
    bool ok=net.interpreter->Invoke()==kTfLiteOk;
    uint32_t end=now_us();
    if (kind==1) {
        r->har_input_hash=hash; r->har_start=start; r->har_end=end; r->har_batches=ok;
        for (unsigned i=0;i<5;++i) {
            uint32_t bits;
            std::memcpy(&bits,net.output->data.f+i,sizeof bits);
            r->har_out_bits[i]=bits;
        }
    } else {
        r->asc_input_hash=hash; r->asc_start=start; r->asc_end=end; r->asc_batches=ok;
        for (unsigned i=0;i<3;++i) r->asc_out[i]=static_cast<uint8_t>(net.output->data.int8[i]);
    }
}
