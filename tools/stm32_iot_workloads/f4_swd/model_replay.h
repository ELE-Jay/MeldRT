#ifndef F4_MODEL_REPLAY_H
#define F4_MODEL_REPLAY_H
#include <stdint.h>
enum replay_case { HAR_ONLY = 4, ASC_ONLY, BOTH_MODELS, ADC_WITH_ASC, TX_WITH_HAR, TX_WITH_ASC };
struct model_record {
    uint32_t har_start, har_end, har_batches, har_input_hash, har_out_bits[5];
    uint32_t asc_start, asc_end, asc_batches, asc_input_hash, asc_out[3];
};
unsigned models_init(unsigned mode);
void replay_models(unsigned mode, unsigned seq, volatile struct model_record *rec);
#ifdef F4_WINDOW_REPLAY
void replay_window(unsigned kind, const void *tensor, volatile struct model_record *rec);
int recorded_quantization_matches(float scale, int zero);
#endif
#endif
