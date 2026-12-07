#include "model.h"

#include "nnom.h"
#include "mnist_weights.h"
#include "mnist_images.h"

#ifdef MELDRT_PROTECTED_MODEL
#include <zephyr/app_memory/app_memdomain.h>
#define VISION_STORAGE K_APP_BMEM(vision_partition)
#else
#define VISION_STORAGE
#endif

#ifndef VISION_WORKERS
#define VISION_WORKERS 2
#endif

static struct {
    nnom_model_t model;
    int8_t input[784], output[10];
} context[VISION_WORKERS] VISION_STORAGE;

#ifdef MELDRT_NNOM_CCM_DATA
#ifdef MELDRT_PROTECTED_MODEL
#error "The CCM placement experiment uses the supervisor model configuration"
#endif
/* Leave the UART/DMA buffers and executable code in their original regions. */
static uint8_t nnom_tensor_arena[VISION_WORKERS][24 * 1024]
    __attribute__((section(".ccm_noinit"), aligned(8)));
extern size_t nnom_memory_taken;

void *meldrt_nnom_workspace(nnom_model_t *model, size_t bytes)
{
    for (unsigned i = 0; i < VISION_WORKERS; ++i) {
        if (model == &context[i].model) {
            if (bytes > sizeof nnom_tensor_arena[i]) {
                return NULL;
            }
            size_t allocated = nnom_alignto(bytes, 4);
            memset(nnom_tensor_arena[i], 0, allocated);
            nnom_memory_taken += allocated;
            return nnom_tensor_arena[i];
        }
    }
    return nnom_mem(bytes);
}

void meldrt_nnom_workspace_free(void *ptr)
{
    for (unsigned i = 0; i < VISION_WORKERS; ++i) {
        if (ptr == nnom_tensor_arena[i]) {
            return;
        }
    }
    free(ptr);
}
#endif

int vision_init(unsigned workers)
{
    if (!workers || workers > VISION_WORKERS) return -1;
    for (unsigned i = 0; i < workers; ++i) {
        if (!nnom_model_create(&context[i].model, context[i].input, context[i].output))
            return -1;
    }
    return 0;
}

int vision_run(unsigned worker, unsigned image, struct vision_result *result)
{
    if (worker >= VISION_WORKERS || image >= TOTAL_IMAGE * VISION_IMAGE_VARIANTS) return -1;
    unsigned variant = image / TOTAL_IMAGE;
    memcpy(context[worker].input, img[image % TOTAL_IMAGE], sizeof context[worker].input);
    if (variant) {
        for (unsigned row = 0; row < 28; ++row) {
            for (unsigned col = 0; col < 28; ++col) {
                if ((variant == 1 && col >= 7 && col < 19) ||
                    (variant == 2 && row >= 7 && row < 19) ||
                    (variant == 3 && row + col >= 19 && row + col < 38)) {
                    context[worker].input[row * 28 + col] = INT8_MIN;
                }
            }
        }
    }
    if (model_run(&context[worker].model) != NN_SUCCESS) return -1;
    unsigned top = 0;
    uint32_t digest = 2166136261u;
    for (unsigned i = 0; i < sizeof context[worker].output; ++i) {
        const int8_t *output = context[worker].output;
        digest = (digest ^ (uint8_t)output[i]) * 16777619u;
        if (output[i] > output[top]) top = i;
    }
    result->label = top;
    result->digest = digest;
    int runner_up = INT8_MIN;
    for (unsigned i = 0; i < sizeof context[worker].output; ++i) {
        if (i != top && context[worker].output[i] > runner_up) runner_up = context[worker].output[i];
    }
    result->margin = (int)context[worker].output[top] - runner_up;
    return 0;
}

size_t vision_allocated(void)
{
    return nnom_mem_stat();
}
