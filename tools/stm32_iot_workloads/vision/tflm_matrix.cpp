/* Two independent TFLM interpreters use the same acoustic model and corpus. */
#include <cstring>
#include <new>
#ifdef ESP_PLATFORM
#include <cstdarg>
#include <cstdio>
#endif
#include "tensorflow/lite/micro/micro_interpreter.h"
#include "tensorflow/lite/micro/micro_mutable_op_resolver.h"
#include "tensorflow/lite/schema/schema_generated.h"
#include "acoustic_inputs.h"

extern "C" {
#include "model.h"
extern const unsigned char f4_asc_model[];
}

namespace {
using Resolver = tflite::MicroMutableOpResolver<5>;
alignas(Resolver) unsigned char resolver_storage[sizeof(Resolver)];
struct Context {
    alignas(tflite::MicroInterpreter) unsigned char interpreter_storage[sizeof(tflite::MicroInterpreter)];
    alignas(16) unsigned char arena[24576];
    tflite::MicroInterpreter *interpreter;
    TfLiteTensor *input;
    TfLiteTensor *output;
};
Context contexts[2];
unsigned active;
#ifdef ESP_PLATFORM
char diagnostics[1024];
size_t used_diagnostics;
bool diagnostic_overflow;

int record_diagnostic(const char *format, va_list args)
{
    const size_t room = sizeof(diagnostics) - used_diagnostics;
    const int n = std::vsnprintf(diagnostics + used_diagnostics, room, format, args);
    if (n < 0) {
        diagnostic_overflow = true;
    } else if (static_cast<size_t>(n) >= room) {
        diagnostic_overflow = true;
        used_diagnostics = sizeof(diagnostics) - 1;
    } else {
        used_diagnostics += static_cast<size_t>(n);
    }
    return n;
}
#endif
}

#ifdef ESP_PLATFORM
extern "C" void DebugLog(const char *format, va_list args)
{
    record_diagnostic(format, args);
}

extern "C" int vision_diagnostic_printf(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    const int n = record_diagnostic(format, args);
    va_end(args);
    return n;
}

extern "C" int DebugVsnprintf(char *buffer, size_t size, const char *format, va_list args)
{
    return std::vsnprintf(buffer, size, format, args);
}

extern "C" void vision_flush_diagnostics(void)
{
    if (used_diagnostics) {
        std::printf("TFLM diagnostics\n%.*s\n", static_cast<int>(used_diagnostics), diagnostics);
    }
    if (diagnostic_overflow) {
        std::puts("TFLM diagnostic buffer truncated");
    }
    used_diagnostics = 0;
    diagnostic_overflow = false;
}
#endif

extern "C" int vision_init(unsigned workers)
{
    if (!workers || workers > 2) return -1;
    auto &ops = *new (resolver_storage) Resolver();
    if (ops.AddConv2D() != kTfLiteOk || ops.AddDepthwiseConv2D() != kTfLiteOk ||
        ops.AddMaxPool2D() != kTfLiteOk || ops.AddFullyConnected() != kTfLiteOk ||
        ops.AddSoftmax() != kTfLiteOk) return -1;
    auto *model = tflite::GetModel(f4_asc_model);
    if (model->version() != 3) return -1;
    for (unsigned i = 0; i < workers; ++i) {
        auto &ctx = contexts[i];
        ctx.interpreter = new (ctx.interpreter_storage) tflite::MicroInterpreter(model, ops, ctx.arena, sizeof(ctx.arena));
        if (ctx.interpreter->AllocateTensors() != kTfLiteOk || ctx.interpreter->inputs_size() != 1 ||
            ctx.interpreter->outputs_size() != 1) return -1;
        ctx.input = ctx.interpreter->input(0);
        ctx.output = ctx.interpreter->output(0);
        if (!ctx.input || !ctx.output || ctx.input->type != kTfLiteInt8 || ctx.output->type != kTfLiteInt8 ||
            ctx.input->bytes != sizeof(acoustic_inputs[0]) || ctx.output->bytes != 3 ||
            ctx.input->params.scale != acoustic_input_scale || ctx.input->params.zero_point != acoustic_input_zero) return -1;
    }
    active = workers;
    return 0;
}

extern "C" int vision_run(unsigned worker, unsigned image, struct vision_result *result)
{
    if (worker >= active || image >= sizeof(acoustic_inputs) / sizeof(acoustic_inputs[0]) || !result) return -1;
    auto &ctx = contexts[worker];
    std::memcpy(ctx.input->data.raw, acoustic_inputs[image], ctx.input->bytes);
    if (ctx.interpreter->Invoke() != kTfLiteOk) return -1;
    auto *output = ctx.output->data.int8;
    unsigned top = 0;
    uint32_t digest = 2166136261u;
    for (unsigned i = 0; i < 3; ++i) {
        if (output[i] > output[top]) top = i;
        digest = (digest ^ static_cast<uint8_t>(output[i])) * 16777619u;
    }
    int next = INT8_MIN;
    for (unsigned i = 0; i < 3; ++i) {
        if (i != top && output[i] > next) next = output[i];
    }
    *result = {top, digest, static_cast<uint32_t>(output[top] - next)};
    return 0;
}

extern "C" size_t vision_allocated(void)
{
    size_t allocated = 0;
    for (unsigned i = 0; i < active; ++i) allocated += contexts[i].interpreter->arena_used_bytes();
    return allocated;
}
