#ifndef TINYML_VISION_FRAME_H
#define TINYML_VISION_FRAME_H

#include <stdint.h>

enum { REPORT_BYTES = 16, REPORTS = 8, REPORT_PERIOD_US = 20000 };

static inline uint32_t vision_frame(char *bytes, unsigned mode, unsigned sequence)
{
    const char digits[] = "0123456789abcdef";
    uint32_t payload = (0x51c4a93u ^ (mode * 0x487u + sequence * 0x107u)) & 0xfffffffu;
    bytes[0] = 'P'; bytes[1] = 'K'; bytes[2] = 'T'; bytes[3] = ' ';
    bytes[4] = digits[mode];
    bytes[5] = digits[(sequence >> 4) & 15]; bytes[6] = digits[sequence & 15];
    bytes[7] = ' ';
    for (unsigned i = 0; i < 7; ++i) bytes[8+i] = digits[(payload >> (24-4*i)) & 15];
    bytes[15] = '\n';
    return payload;
}

#endif
