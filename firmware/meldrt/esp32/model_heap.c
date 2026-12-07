/* NNoM builds its two process-lifetime model graphs before scheduling starts. */
#include <stdint.h>
#include <stddef.h>

static _Alignas(16) unsigned char arena[64 * 1024];
static size_t used;

void *meldrt_model_alloc(size_t amount)
{
    const size_t room = sizeof arena - used;
    if (amount > room) return NULL;
    const size_t aligned = (amount + 15u) & ~(size_t)15u;
    if (aligned > room) return NULL;
    void *result = arena + used;
    used += aligned;
    return result;
}

void meldrt_model_free(void *pointer)
{
    (void)pointer;
}
