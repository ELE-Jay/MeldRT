#ifndef TINYML_VISION_MODEL_H
#define TINYML_VISION_MODEL_H

#include <stddef.h>
#include <stdint.h>

struct vision_result {
    uint32_t label;
    uint32_t digest;
    uint32_t margin;
};

enum { VISION_IMAGE_VARIANTS = 4 };

int vision_init(unsigned workers);
int vision_run(unsigned worker, unsigned image, struct vision_result *result);
size_t vision_allocated(void);

#endif
