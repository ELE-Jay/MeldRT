#include <stdio.h>
#include <string.h>

#include "model.h"
#include "mnist_images.h"

int main(int argc, char **argv)
{
    int with_margin = argc == 2 && strcmp(argv[1], "--margin") == 0;
    if (vision_init(2)) return 1;
    fprintf(stderr, "NNoM model allocations for two instances: %zu bytes\n", vision_allocated());
    unsigned images = with_margin ? TOTAL_IMAGE * VISION_IMAGE_VARIANTS : TOTAL_IMAGE;
    for (unsigned image = 0; image < images; ++image) {
        struct vision_result output, second;
        if (vision_run(0, image, &output) || vision_run(1, image, &second) ||
            output.label != second.label || output.digest != second.digest ||
            output.margin != second.margin) return 1;
        printf("%u %u %u %u", image, (unsigned)label[image % TOTAL_IMAGE],
               (unsigned)output.label, (unsigned)output.digest);
        if (with_margin) printf(" %u", (unsigned)output.margin);
        putchar('\n');
    }
}
