/* Reuse the vendor networks/weights on preassembled deterministic tensors, released at 4 Hz. */
#include <string.h>
#include "model_replay.h"
#include "har_ign.h"
#include "har_ign_data.h"
#include "asc.h"
#include "asc_data.h"

#define TIM2_US (*(volatile uint32_t *)0x40000024)
#define WORKSPACE __attribute__((section(".model_workspace"), aligned(16)))
static WORKSPACE uint8_t har_activations[AI_HAR_IGN_DATA_ACTIVATIONS_SIZE];
static WORKSPACE uint8_t asc_activations[AI_ASC_DATA_ACTIVATIONS_SIZE];
#ifndef F4_WINDOW_REPLAY
static WORKSPACE ai_float har_inputs[4][AI_HAR_IGN_IN_1_SIZE];
static WORKSPACE ai_u8 asc_inputs[4][AI_ASC_IN_1_SIZE];
static uint32_t har_hash[4], asc_hash[4];
#endif
static ai_handle har, asc;
static ai_buffer har_in[] = AI_HAR_IGN_IN, har_out[] = AI_HAR_IGN_OUT;
static ai_buffer asc_in[] = AI_ASC_IN, asc_out[] = AI_ASC_OUT;
static ai_float har_result[5];
static ai_u8 asc_result[3] __attribute__((aligned(4)));

static uint32_t hash_bytes(const void *ptr, unsigned n)
{
    const uint8_t *p = ptr;
    uint32_t h = 2166136261u;
    for (unsigned i = 0; i < n; ++i) h = (h ^ p[i])*16777619u;
    return h;
}

unsigned models_init(unsigned mode)
{
    volatile uint32_t *ahb1enr = (uint32_t *)0x40023830;
    *ahb1enr |= 1u << 12; /* STM32 CRC, as required by the stock X-CUBE-AI runtime. */
    (void)*ahb1enr;
#ifndef F4_WINDOW_REPLAY
    for (unsigned k=0; k<4; ++k) {
        for (unsigned i=0; i<AI_HAR_IGN_IN_1_SIZE; ++i)
            har_inputs[k][i] = ((int)((i*13u+k*17u)%73u)-36) / 32.0f;
        for (unsigned i=0; i<AI_ASC_IN_1_SIZE; ++i)
            asc_inputs[k][i] = (uint8_t)(i*7u + (i/32u)*5u + 29u*k + 31u);
        har_hash[k] = hash_bytes(har_inputs[k], sizeof(har_inputs[k]));
        asc_hash[k] = hash_bytes(asc_inputs[k], sizeof(asc_inputs[k]));
    }
#endif
    if (mode == HAR_ONLY || mode == BOTH_MODELS || mode == TX_WITH_HAR) {
        memset(har_activations, 0, sizeof(har_activations));
        ai_network_params params = {AI_HAR_IGN_DATA_WEIGHTS(ai_har_ign_data_weights_get()),
                                    AI_HAR_IGN_DATA_ACTIVATIONS(har_activations)};
        ai_error error = ai_har_ign_create(&har, AI_HAR_IGN_DATA_CONFIG);
        if (error.type || !ai_har_ign_init(har, &params)) return 100;
        har_out[0].data = AI_HANDLE_PTR(har_result);
    }
    if (mode == ASC_ONLY || mode == BOTH_MODELS || mode == ADC_WITH_ASC || mode == TX_WITH_ASC) {
        memset(asc_activations, 0, sizeof(asc_activations));
        ai_network_params params = {AI_ASC_DATA_WEIGHTS(ai_asc_data_weights_get()),
                                    AI_ASC_DATA_ACTIVATIONS(asc_activations)};
        ai_error error = ai_asc_create(&asc, AI_ASC_DATA_CONFIG);
        if (error.type || !ai_asc_init(asc, &params)) return 101;
        ai_network_report report;
        if (!ai_asc_get_info(asc, &report) || report.n_inputs != 1 || report.n_outputs != 1) return 102;
        asc_in[0] = report.inputs[0];
        asc_out[0] = report.outputs[0];
        asc_in[0].n_batches = asc_out[0].n_batches = 1;
        asc_out[0].data = AI_HANDLE_PTR(asc_result);
    }
    return 0;
}

static void run_asc(const void *input, volatile struct model_record *r)
{
    asc_in[0].data = AI_HANDLE_PTR(input);
    memset(asc_result, 0xff, sizeof(asc_result));
    r->asc_start = TIM2_US;
    int n = ai_asc_run(asc, asc_in, asc_out);
    r->asc_end = TIM2_US;
    r->asc_batches = (uint32_t)n;
    for (unsigned i=0; i<3; ++i) r->asc_out[i] = asc_result[i];
    if (n != 1) {
        ai_error error = ai_asc_get_error(asc);
        r->asc_out[0] = ((uint32_t)error.type << 16) | error.code;
    }
}

static void run_har(const void *input, volatile struct model_record *r)
{
    har_in[0].data = AI_HANDLE_PTR(input);
    memset(har_result, 0xff, sizeof(har_result));
    r->har_start = TIM2_US;
    int n = ai_har_ign_run(har, har_in, har_out);
    r->har_end = TIM2_US;
    r->har_batches = (uint32_t)n;
    for (unsigned i=0; i<5; ++i) {
        uint32_t bits;
        memcpy(&bits, &har_result[i], sizeof(bits));
        r->har_out_bits[i] = bits;
    }
}

#ifdef F4_WINDOW_REPLAY
int recorded_quantization_matches(float scale, int zero)
{
    if (!asc) return 1;
    const ai_buffer_meta_info *info = asc_in[0].meta_info;
    return (AI_BUFFER_META_INFO_INTQ(info)) != NULL &&
           AI_BUFFER_META_INFO_INTQ_GET_SCALE(info, 0) == scale &&
           AI_BUFFER_META_INFO_INTQ_GET_ZEROPOINT(info, 0) == zero;
}

void replay_window(unsigned kind, const void *tensor, volatile struct model_record *r)
{
    if (kind == 1) {
        r->har_input_hash = hash_bytes(tensor, AI_HAR_IGN_IN_1_SIZE * sizeof(ai_float));
        run_har(tensor, r);
    } else {
        r->asc_input_hash = hash_bytes(tensor, AI_ASC_IN_1_SIZE);
        run_asc(tensor, r);
    }
}
#else
void replay_models(unsigned mode, unsigned seq, volatile struct model_record *r)
{
    (void)mode;
    unsigned k = seq % 4;
    if (asc) {
        r->asc_input_hash = asc_hash[k];
        run_asc(asc_inputs[k], r);
    }
    if (har) {
        r->har_input_hash = har_hash[k];
        run_har(har_inputs[k], r);
    }
}
#endif
