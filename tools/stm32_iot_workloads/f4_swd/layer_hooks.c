/* The generated layer graph calls these exact vendor entry points using function pointers. */
#include <stdint.h>
#include "layers_conv2d.h"
#include "layers_nl.h"
#include "core_convert.h"

void layer_completed(unsigned op, uint32_t entered, uint32_t left);
#define TIMER_NOW (*(volatile uint32_t *)0x40000024u)
#define OBSERVE(op, name, type) \
    void __real_##name(type *arg); \
    void __wrap_##name(type *arg) { \
        uint32_t entered=TIMER_NOW; \
        __real_##name(arg); \
        layer_completed(op,entered,TIMER_NOW); \
    }
OBSERVE(1,forward_conv2d_nl_pool,ai_layer)
OBSERVE(2,forward_dense,ai_layer)
OBSERVE(3,forward_sm,ai_layer)
OBSERVE(4,forward_conv2d_nl_pool_integer,ai_layer)
OBSERVE(5,forward_dense_integer,ai_layer)
OBSERVE(6,node_convert,ai_node)
