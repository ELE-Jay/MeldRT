#include "nnom_local.h"

typedef __typeof__(local_convolve_HWC_q7_nonsquare) nnom_q7_convolution;
nnom_q7_convolution __real_local_convolve_HWC_q7_nonsquare;

static inline void accumulate_pair(const q7_t *input, const q7_t *a, const q7_t *b,
                                   unsigned count, int32_t *sum_a, int32_t *sum_b)
{
    int32_t sa = *sum_a, sb = *sum_b;
    while (count >= 4) {
        int32_t x0 = input[0], x1 = input[1], x2 = input[2], x3 = input[3];
        sa += x0 * a[0] + x1 * a[1] + x2 * a[2] + x3 * a[3];
        sb += x0 * b[0] + x1 * b[1] + x2 * b[2] + x3 * b[3];
        input += 4;
        a += 4;
        b += 4;
        count -= 4;
    }
    for (unsigned i = 0; i < count; ++i) {
        int32_t x = input[i];
        sa += x * a[i];
        sb += x * b[i];
    }
    *sum_a = sa;
    *sum_b = sb;
}

/* Run the two filter rows over the same activations. Quantization, padding
 * and the output layout are those of NNoM's local Q7 path.
 */
void __wrap_local_convolve_HWC_q7_nonsquare(
    const q7_t *input, uint16_t width, uint16_t height, uint16_t channels,
    const q7_t *weights, uint16_t filters, uint16_t kernel_x, uint16_t kernel_y,
    uint16_t pad_x, uint16_t pad_y, uint16_t stride_x, uint16_t stride_y,
    uint16_t dilation_x, uint16_t dilation_y, const q7_t *bias,
    const nnom_qformat_param_t *bias_shift, const nnom_qformat_param_t *out_shift,
    nnom_qtype_t q_type, q7_t *output, uint16_t out_width, uint16_t out_height,
    q15_t *buffer_a, q7_t *buffer_b)
{
    if (kernel_x != 3 || kernel_y != 3 || stride_x != 1 || stride_y != 1 ||
        dilation_x != 1 || dilation_y != 1 || channels == 0 || channels > 32 ||
        width > 128 || height > 128 || filters > 64 || filters % 2 != 0 ||
        q_type != NNOM_QTYPE_PER_TENSOR || (unsigned)bias_shift[0] > 16 ||
        (unsigned)out_shift[0] > 24) {
        __real_local_convolve_HWC_q7_nonsquare(
            input, width, height, channels, weights, filters, kernel_x, kernel_y,
            pad_x, pad_y, stride_x, stride_y, dilation_x, dilation_y, bias,
            bias_shift, out_shift, q_type, output, out_width, out_height, buffer_a, buffer_b);
        return;
    }

    const unsigned weight_row = 3 * (unsigned)channels;
    const unsigned filter_size = 3 * weight_row;
    const unsigned image_row = (unsigned)width * channels;
    const int32_t bias_scale = 1L << bias_shift[0];
    const int shift = out_shift[0];
    const int32_t round = NNOM_ROUND(shift);
    for (int y = 0; y < out_height; ++y) {
        int top = y - pad_y;
        int first_row = MAX(0, -top);
        int last_row = MIN(3, height - top);
        for (int x = 0; x < out_width; ++x) {
            int left = x - pad_x;
            int first_col = MAX(0, -left);
            int last_col = MIN(3, width - left);
            for (unsigned f = 0; f < filters; f += 2) {
                int32_t a = (int32_t)bias[f] * bias_scale + round;
                int32_t b = (int32_t)bias[f + 1] * bias_scale + round;
                if (first_col < last_col) {
                    const q7_t *filter = weights + f * filter_size + first_col * channels;
                    unsigned row_count = (last_col - first_col) * channels;
                    for (int ky = first_row; ky < last_row; ++ky) {
                        const q7_t *pixels = input + (top + ky) * image_row +
                                             (left + first_col) * channels;
                        const q7_t *fa = filter + ky * weight_row;
                        accumulate_pair(pixels, fa, fa + filter_size, row_count, &a, &b);
                    }
                }
                *output++ = (q7_t)__NNOM_SSAT(a >> shift, 8);
                *output++ = (q7_t)__NNOM_SSAT(b >> shift, 8);
            }
        }
    }
}
